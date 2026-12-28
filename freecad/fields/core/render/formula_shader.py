# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.formula_shader

GLSL that draws a shape straight from its formula: a compute shader per kind of shape,
run before the march. It finds where each pixel's ray meets the shape and leaves that in a
"hit" picture; the march takes the nearest hit, its own volumes included, and shades it.

The shape still has a volume, a coarse one (`field_volumes.FORMULA_RESOLUTION`): the ray jumps
through empty space with it and asks the formula only near the surface, so a long formula costs
little more than a short one. Shadows and reflections read the coarse volume.

A row's surface is a body and its draw-time cuts (live_csg). Each of them is a formula or a
volume: a sculpted shape cut by a box draws the cut from the box's formula.

A hit is four words: the ray parameter (float bits), the normal (octahedral, 2 x 16 bits), the
descriptor row << 16 | surface id, and what the bake keeps beside a normal: a Color Ramp's
tone or an Array copy's number (float bits; negative = read it from the volume).
"""
import re

import numpy as np

from freecad.fields.core.render.voxel_march_shader import LONG_SHADER, TRACE_GLSL
from freecad.fields.core.sdf.glsl_compiler import COMPUTE_STRUCT_DECL, _GLSL_FLD_SAMPLE

#: Rows one dispatch draws at most.
MAX_ROWS = 64
#: Binding points: the rows' numbers, and the first of the formulas' own buffers. 3-6 are the
#: march's, 15 the uniform pool.
NUMBERS_BINDING, FIRST_BUFFER = 14, 16
#: What a miss holds as its ray parameter.
MISS_T = 1e30

_HEAD = LONG_SHADER + """layout(local_size_x = 8, local_size_y = 8) in;
layout(rgba32ui, binding = 0) uniform uimage2D img_hit;     // the nearest body hit
layout(rgba32ui, binding = 1) uniform uimage2D img_over;    // the nearest ghost or glass hit
uniform ivec2 u_resolution;
uniform ivec2 u_corner;             // the first pixel of this dispatch
uniform mat4  u_inv_mvp;
uniform int   u_row_count;
uniform int   u_rows[""" + str(MAX_ROWS) + """];         // the descriptor rows to draw,
uniform int   u_row_numbers[""" + str(MAX_ROWS) + """];  // where the numbers of each begin,
uniform ivec4 u_row_boxes[""" + str(MAX_ROWS) + """];    // and the pixels it can cover
layout(std430, binding = """ + str(NUMBERS_BINDING) + """) readonly buffer NumberBlock { vec4 u_num[]; };
int g_num = 0;                      // where the numbers of the row at hand begin
uniform int   u_cage_quad_iters;
uniform int   u_cage_tri_iters;
uniform int   u_grad_taps;          // always 3: a literal would be unrolled into three formulas
"""

_MAIN = """
uint pack_normal(vec3 n) {
    n /= abs(n.x) + abs(n.y) + abs(n.z);
    vec2 o = (n.z >= 0.0) ? n.xy
           : (1.0 - abs(n.yx)) * vec2(n.x >= 0.0 ? 1.0 : -1.0, n.y >= 0.0 ? 1.0 : -1.0);
    return packSnorm2x16(o);
}

// How far the point `row_eval` was last asked about is clear of the row's surface at least. The body
// and each cut count with their own Lipschitz bound: a box cut out of a scaly body (bound 8) is
// crossed in the box's strides.
float g_clear = 0.0;
uint  g_own_e = PAGE_OUTSIDE;       // the page entry a body in voxels was read from there

float g_skin = 0.0;                 // `cut_skin`'s width where both surfaces are formulas: a pixel

// `lip`: the largest bound of the cut's members. `skin`: `cut_skin`'s width where it holds, else 0.
void take_cut(inout float d, uint o, float dc, float lip, float skin, inout bool own) {
    float k = uintBitsToFloat(u_cuts[o + 1u]);
    float t = (skin > 0.0) ? 0.7 * skin : (u_cuts[o] == 0u) ? -dc : dc;
    g_clear = max(g_clear, t / lip);
    float r = max(d, t);
    if (u_cuts[o] == 1u && k > 0.0 && abs(d - t) < k) {
        float h = k - abs(d - t);
        r += h * h / (4.0 * k);
    }
    if (t > d) own = false;
    d = r;
}

//ROW_EVAL

// Where the ray first meets row v within t_max, or -1. `px0` and `px1`: a pixel's width in mm
// is px0 + px1 * t.
float trace_row(int v, vec3 ro, vec3 rd, float t_max, float px0, float px1) {
    if ((floatBitsToUint(u_vols[v].misc.z) & 1u) != 0u) return -1.0;
    vec3 rol = to_local(v, ro), rdl = dir_to_local(v, rd);
    vec2 tb = intersect_aabb(rol, rdl, u_vols[v].vmin_vox.xyz, u_vols[v].vmax_band.xyz);
    float t = max(tb.x, 0.0), t_far = min(tb.y, t_max);
    if (t > t_far) return -1.0;
    float vox = vol_voxel(v), div = max(u_vols[v].misc.x, 1.0);
    // Rounding: a float carries about 7 digits, of the distance to the origin and to the eye.
    float least = 4e-7 * max(length(ro + rd * t), t);
    float last = -1.0, d_last = 0.0, hi = -1.0, d_hi = 0.0;
    int found = 0;
    for (int i = 0; i < u_max_steps; ++i) {
        vec3 p = ro + t * rd;
        if (hi < 0.0) {
            if (t > t_far) return -1.0;
            uint e;
            float dv = sparse_sdf(v, p, e);
            if (e == PAGE_OUTSIDE) {
                vec3 pl = rol + t * rdl, at;
                if (locate_local(v, pl, at) != PAGE_OUTSIDE) at.x = 0.0;
                t += brick_exit(pl, rdl, u_vols[v].vmin_vox.xyz, vol_voxel_local(v), at.x) + 0.02 * vox;
                last = -1.0;
                continue;
            }
            // Between its samples the volume is off by less than a voxel times the bound.
            if (dv > 1.3 * vox * div) { t += dv / div - 0.9 * vox; last = -1.0; continue; }
        }
        bool own;
        float px = px0 + px1 * t, eps = max(0.1 * px, least);
        g_skin = max(px, 4.0 * least);
        float d = row_eval(v, p, own).d;
        if (abs(d) < eps) return t;
        if (hi < 0.0) {
            if (d > 0.0) {
                last = t; d_last = d;
                float s = max(g_clear, BODY_IS_VOLUME ? FLOOR_VOX * vox
                                                      : clamp(px, 2.0 * least, FLOOR_VOX * vox));
                if (BODY_IS_VOLUME && g_own_e < INSIDE_BIT && g_own_d > 0.0)
                    s = max(s, free_in_slot(v, g_own_e, g_own_in, g_own_d, rdl));
                // No ray may run out of steps short of what is behind: that is a hole in the
                // picture. In the last quarter the rest of the way is shared out over what is left.
                if (4 * i > 3 * u_max_steps) s = max(s, (t_far - t) / float(max(u_max_steps - i - 16, 1)));
                t += s;
                continue;
            }
            if (last < 0.0) return t;           // the ray starts inside
            hi = t; d_hi = d;
        } else if (d > 0.0) { last = t; d_last = d; }
        else { hi = t; d_hi = d; }
        // The surface is between `last` and `hi`: halve every other time, or one end stays put.
        if (++found > 12) return hi;
        float s = d_last / max(d_last - d_hi, 1e-30);
        t = mix(last, hi, ((found & 1) == 0) ? 0.5 : clamp(s, 0.02, 0.98));
    }
    // Out of steps: along a surface seen edge on, it is there for all the eye can tell.
    return (last >= 0.0 && d_last < 2.0 * (px0 + px1 * last)) ? last : -1.0;
}

void main() {
    ivec2 pixel = ivec2(gl_GlobalInvocationID.xy) + u_corner;
    if (pixel.x >= u_resolution.x || pixel.y >= u_resolution.y) return;
    vec2 uv = (vec2(pixel) + 0.5) / vec2(u_resolution) * 2.0 - 1.0;
    vec4 a = u_inv_mvp * vec4(uv, -1.0, 1.0), b = u_inv_mvp * vec4(uv, 1.0, 1.0);
    vec3 ro = a.xyz / a.w, rd = b.xyz / b.w - ro;
    float ray_tmax = length(rd);
    rd /= ray_tmax;
    // The next pixel's ray: how far apart the two are at the start and how fast they part.
    vec2 uvn = uv + vec2(2.0 / float(u_resolution.x), 0.0);
    vec4 an = u_inv_mvp * vec4(uvn, -1.0, 1.0), bn = u_inv_mvp * vec4(uvn, 1.0, 1.0);
    vec3 rn = an.xyz / an.w, dn = normalize(bn.xyz / bn.w - rn);
    float px0 = length(rn - ro), px1 = length(dn - rd);

    float best = min(uintBitsToFloat(imageLoad(img_hit, pixel).x), ray_tmax);
    float best_over = min(uintBitsToFloat(imageLoad(img_over, pixel).x), ray_tmax);
    int vb = -1, vg = -1, num_b = 0, num_g = 0;
    for (int i = 0; i < u_row_count; ++i) {
        ivec4 box = u_row_boxes[i];
        if (any(lessThan(pixel, box.xy)) || any(greaterThanEqual(pixel, box.zw))) continue;
        int v = u_rows[i];
        g_num = u_row_numbers[i];
        bool over = vol_is_overlay(v);
        float t = trace_row(v, ro, rd, over ? best_over : best, px0, px1);
        if (t < 0.0) continue;
        if (over) { best_over = t; vg = v; num_g = g_num; }
        else      { best = t; vb = v; num_b = g_num; }
    }
    //FINE_ON
    for (int side = 0; side < 2; ++side) {
        int v = (side == 0) ? vb : vg;
        if (v < 0) continue;
        g_num = (side == 0) ? num_b : num_g;
        float t = (side == 0) ? best : best_over;
        vec3 p = ro + t * rd, n = vec3(0.0);
        float e = max(0.5 * (px0 + px1 * t), 2e-5 * max(length(p), t));
        g_skin = 2.0 * e;
        uint id = 65535u;
        float tone = -1.0, d0 = 0.0;
        for (int k = 0; k <= u_grad_taps; ++k) {
            vec3 kk = vec3(k == 1, k == 2, k == 3);
            bool own;
            g_first = k == 0;
            FldSample s = row_eval(v, p + kk * e, own);
            g_first = false;
            if (k > 0) { n += kk * (s.d - d0); continue; }
            d0 = s.d;
            id = s.id;
            tone = g_tone;
            if (BODY_IS_VOLUME && own) { n = own_normal(v, p); break; }
        }
        n = (dot(n, n) > 0.0) ? normalize(n) : -rd;
        if (BODY_IS_VOLUME) id = hit_id(v, p, n);
        uvec4 hit = uvec4(floatBitsToUint(t), pack_normal(n), (uint(v) << 16) | (id & 0xFFFFu),
                          floatBitsToUint(tone));
        if (side == 0) imageStore(img_hit, pixel, hit);
        else           imageStore(img_over, pixel, hit);
    }
}
"""


#: Uniform types whose values go into the buffer of numbers: how many vec4s, how to read them.
_NUMBERS = {"float": (1, "u_num[g_num + {0}].x"), "vec2": (1, "u_num[g_num + {0}].xy"),
            "vec3": (1, "u_num[g_num + {0}].xyz"), "int": (1, "floatBitsToInt(u_num[g_num + {0}].x)"),
            "uint": (1, "floatBitsToUint(u_num[g_num + {0}].x)"),
            "mat4": (4, "mat4(u_num[g_num + {0}], u_num[g_num + {1}], u_num[g_num + {2}], u_num[g_num + {3}])")}


def _vec4s(gtype, value):
    """`value` as (n, 4) float32, n the size of `gtype` in `_NUMBERS`."""
    out = np.zeros((_NUMBERS[gtype][0], 4), dtype=np.float32)
    if gtype in ("int", "uint"):
        out[0, :1] = np.array([int(value)], dtype=np.int64).astype(np.uint32).view(np.float32)
    elif gtype == "mat4":           # rows, or already one column after the other (`set_uniform`)
        out[:] = (np.asarray(value, dtype=np.float32).T if isinstance(value[0], (list, tuple))
                  else np.asarray(value, dtype=np.float32).reshape(4, 4))
    else:
        v = [value] if gtype == "float" else [value[i] for i in range(int(gtype[-1]))]
        out[0, :len(v)] = v
    return out


class Kind:
    """What `ctx`, a compiled field's GlslContext, is made of: kept on it. `text` is equal for two
    fields that differ in their numbers only; `numbers` are those, one name in `names` after the other;
    `loose` the uniforms that are no such numbers; `alone` is set when fields of this kind can't
    share a dispatch: they have loose uniforms, pictures or buffers of their own."""

    def __init__(self, expr, ctx):
        # A 3D texture's uniforms get their values when it is made (`get_field_texture3d`).
        late = {n for m in ctx.sampler3d_uniforms.values() for n in m.values()}
        self.names, self.loose, values = [], [], []
        for name, gtype, value in ctx.uniforms:
            if gtype in _NUMBERS and name not in late:
                self.names.append((name, gtype))
                values.append(_vec4s(gtype, value))
            else:
                self.loose.append((name, gtype, value))
        self.numbers = np.concatenate(values) if values else np.zeros((0, 4), dtype=np.float32)
        self.alone = bool(self.loose or ctx.sampler2d_names or ctx.sampler3d_names or ctx.ssbo_names)
        self.text = (expr, hash(tuple(ctx._custom_helpers.items())), tuple(u[:2] for u in ctx.uniforms))


def kind_of(d):
    """The `Kind` of analytical entry `d`."""
    ctx = d["ctx"]
    held = getattr(ctx, "formula_kind", None)
    if held is None:
        held = ctx.formula_kind = Kind(d["expr"], ctx)
    return held


class Formula:
    """One field's compiled GLSL with its names made its own, so several fit in one shader."""

    def __init__(self, d, tag):
        ctx = d["ctx"]
        self.d = d
        self._old, self._new = ctx.prefix, f"u_{tag}_"
        self.expr = self.rename(d["expr"])
        self.helpers = {self.rename(k): self.rename(v) for k, v in ctx._custom_helpers.items()}

    def rename(self, text):
        return re.sub(r"\b" + re.escape(self._old), self._new, text)


def build(body, cuts):
    """The shader of a row. `body` is its `Formula`, or None when it is drawn from its volume;
    `cuts` a tuple of cuts, each a tuple of members, each a `Formula` or None likewise. A row's
    numbers are those of its formulas one after the other, each once, in the order met."""
    parts = [f for f in (body, *(m for cut in cuts for m in cut)) if f is not None]
    seen, parts_once = set(), []
    for f in parts:
        if id(f) not in seen:
            seen.add(id(f))
            parts_once.append(f)
    decls, helpers, funcs, buffers, at = [], {}, [], 0, 0
    for i, f in enumerate(parts_once):
        ctx, kind = f.d["ctx"], kind_of(f.d)
        for n, t in kind.names:
            size, read = _NUMBERS[t]
            decls.append(f"#define {f.rename(n)} {read.format(*range(at, at + 4))}")
            at += size
        decls += [f"uniform {t} {f.rename(n)};" for n, t, _v in kind.loose]
        decls += [f"uniform sampler2D {f.rename(n)};" for n in ctx.sampler2d_names]
        decls += [f"uniform sampler3D {f.rename(n)};" for n in ctx.sampler3d_names]
        for n in ctx.ssbo_names:
            name = f.rename(n)
            decls.append(f"layout(std430, binding = {FIRST_BUFFER + buffers}) readonly buffer "
                         f"{name}_block {{ {ctx._ssbo_types.get(n, 'FaceRecord')} {name}[]; }};")
            buffers += 1
        for name, text in f.helpers.items():
            if helpers.setdefault(name, text) != text:
                raise RuntimeError(f"two shapes define {name} differently")
        f.name = f"formula_{i}"
        funcs.append(f"FldSample {f.name}(vec3 p) {{ return {f.expr}; }}")

    # What the bake keeps beside the normal (glsl_compiler, scene_bake), asked of the body only.
    on = off = ""
    if body is not None:
        from freecad.fields.core.sdf.copy_index import HIT_HELPER, STORED_COPIES
        off = "g_tone = 1.0;"
        if "fld_tone" in body.helpers:
            on, off = "fld_tone_on = true;", "g_tone = fld_tone; fld_tone_on = false;"
        elif HIT_HELPER in body.helpers:
            on = "fld_copy_on = true;"
            off = (f"g_tone = float(fld_copy % {STORED_COPIES}) / {STORED_COPIES}.0;"
                   " fld_copy_on = false;")
    lines = ["bool g_first = false;", "float g_tone = -1.0;",
             "FldSample row_eval(int v, vec3 p, out bool own) {",
             "    own = true; uint e; FldSample s;"]
    if body is not None:
        lines += [f"    if (g_first) {{ {on} }}", f"    s = {body.name}(to_local(v, p));",
                  f"    if (g_first) {{ {off} }}", "    s.d *= u_vols[v].misc.w;"]
    else:
        lines += ["    s.d = sparse_sdf(v, p, e); s.id = 65535u;",
                  "    g_own_d = s.d; g_own_in = g_in; g_own_e = e;"]
    lines += ["    g_clear = s.d / max(u_vols[v].misc.x, 1.0);"]
    if cuts:
        lines += ["    uint o = u_vols[v].cuts.x; vec3 q; float dc, x, lip, w, own_d = s.d; int cv, cb;"]
    for cut in cuts:
        lines += ["    q = cut_point(o, p); dc = 1e30; lip = 1.0; w = 0.0; cb = -1;"]
        for j, m in enumerate(cut):
            lines += [f"    cv = int(u_cuts[o + {27 + j}u]);", "    x = sparse_sdf(cv, q, e);"]
            if m is not None:       # well clear of its surface the volume is as good an answer
                lines += [f"    if (e < INSIDE_BIT) x = {m.name}(to_local(cv, q)).d * u_vols[cv].misc.w;"]
            near = "0.0" if m is not None else "skin_width(cv)"
            lines += [f"    if (x < dc) {{ dc = x; cb = cv; w = {near}; }}", "    lip = max(lip, u_vols[cv].misc.x);"]
        own_w = "g_skin" if body is not None else "max(g_skin, skin_width(v))"
        lines += [f"    w = max(w, {own_w});",
                  "    if (cb < 0 || !cut_skin(v, p, own_d, o, cb, q, dc, w)) w = 0.0;",
                  f"    take_cut(s.d, o, dc, lip, w, own); o += {27 + len(cut)}u;"]
    lines += ["    return s;", "}"]

    consts = (f"#define BODY_IS_VOLUME {'false' if body is not None else 'true'}\n"
              f"#define FLOOR_VOX {'0.15' if body is not None else '0.5'}\n")
    main = _MAIN.replace("//ROW_EVAL", "\n".join(lines))
    from freecad.fields.core.sdf.sdf.voxel_field import FINE_HELPER
    if FINE_HELPER in helpers:
        main = main.replace("//FINE_ON", "fld_fine = true;")
    return "\n".join([_HEAD, consts, TRACE_GLSL,
                      COMPUTE_STRUCT_DECL if buffers else "", _GLSL_FLD_SAMPLE,
                      "\n".join(decls), "\n".join(helpers.values()), "\n".join(funcs),
                      main])
