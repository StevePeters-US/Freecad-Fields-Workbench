# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Fixed compute shader for the scene voxel path.

The source is a constant. It does not depend on the scene, so it compiles once
per process and no scene edit can ever trigger a recompile. Keep it that way:
anything that varies belongs in a uniform.

The shader marches every field's own volume: `u_vols` holds one descriptor per
field (`field_volumes.pack_descriptors`), `u_pages` every field's page table end to end,
and the three atlas textures are shared. The ray slab-tests each descriptor, marches the
ones it hits with that field's voxel, band and Lipschitz bound, and keeps the nearest
body hit and the nearest overlay hit (`is_overlay`: ghosts and glass).
An overlay in front of the body is blended over it and takes the pick id. Still one
constant source, still compiled once.

Each 8x8 work group first culls the descriptors to the ones whose box (plus band
and a voxel) projects onto its tile, into a shared bitmask, and its pixels march only
those. A box with a corner on or behind the eye plane is never culled.
"""

from freecad.fields.core.render.material_vm import MATERIAL_GLSL
from freecad.fields.core.render.studio_light import STUDIO_GLSL

#: The first lines of a long shader. NVIDIA's compiler otherwise writes out the loops, which takes
#: the lighting pass over a minute to compile; others skip the pragma. Not `inline none` too: it
#: compiles in 3 s, but the lighting then runs four times slower and the march draws nothing.
LONG_SHADER = "#version 430\n#pragma optionNV(unroll none)\n"

_MARCH_HEAD = LONG_SHADER + """layout(local_size_x = 8, local_size_y = 8) in;

layout(rgba16f, binding = 0) writeonly uniform image2D img_color;
layout(rgba32f, binding = 1) writeonly uniform image2D img_vspos;
layout(rgba32f, binding = 2) writeonly uniform image2D img_vsnorm;
layout(r32f,    binding = 3) writeonly uniform image2D img_depth;
layout(rgba16f, binding = 4) writeonly uniform image2D img_overlay_color;
layout(r32f,    binding = 5) writeonly uniform image2D img_overlay_depth;
layout(rgba16f, binding = 6) writeonly uniform image2D img_material;

uniform vec3  u_light_dir;
uniform ivec2 u_resolution;
uniform mat4  u_inv_mvp;
uniform mat4  u_mv;
uniform mat4  u_proj;
uniform vec3  u_hatch_color;    // crosshatch line colour
uniform float u_hatch_period;   // stripe period in MARCH pixels; <= 0 disables
uniform float u_hatch_strength; // 0..1 mix of hatch colour over body colour
uniform float u_curv_scale;     // curvature (1/mm) that saturates the curvature readout
uniform float u_overlay_opacity;    // how much of a ghost covers what is behind it
uniform int   u_lit;            // 1 = the lit view: img_color takes the plain base colour
"""

#: The volumes, the tables that describe them and the ray trace. No image or camera uniform
#: here. Needs a `#version` line before it.
TRACE_GLSL = """
// SV-: each field's volume is sparse -- a page table with one entry per 8^3 brick, and
// slots of 10^3 texels (the brick plus a one-texel apron) in the shared atlas for the
// bricks near a surface. See volume_fit.py for the entry encoding.
uniform ivec3 u_atlas_slots;
uniform sampler3D u_volume;
uniform usampler3D u_id_volume;
uniform sampler3D u_norm_volume;
uniform int   u_vol_count;          // rows of u_vols in use
uniform int   u_max_steps;

// One row per field, word for word `field_volumes.pack_descriptors` (DESC_WORDS).
struct FieldVol {
    vec4  vmin_vox;     // words 0-3:   origin xyz, voxel mm (the volume's OWN frame)
    vec4  vmax_band;    // words 4-7:   vol_max xyz, band mm
    uvec4 dims_off;     // words 8-11:  bricks per axis xyz, page_offset
    vec4  misc;         // words 12-15: lip, is_overlay (uint bits), 1 no_trace + 2 by_formula, scale
    vec4  inv0;         // words 16-27: world -> local, rows of the 3x4 matrix
    vec4  inv1;
    vec4  inv2;
    vec4  fw0;          // words 28-39: local -> world
    vec4  fw1;
    vec4  fw2;
    uvec4 cuts;         // words 40-43: offset into u_cuts, cut count, array copy, 0
};
layout(std430, binding = 4) readonly buffer PageBlock { uint u_pages[]; };
layout(std430, binding = 5) readonly buffer FieldVolBlock { FieldVol u_vols[]; };
// Draw-time booleans between parts (live cutters). A cut is three words, op (0 subtract,
// 1 common), k (float bits), n member rows, then the member descriptor rows.
// `field_volumes.pack_cuts` writes it.
layout(std430, binding = 6) readonly buffer CutBlock { uint u_cuts[]; };
// Two words per atlas slot: how steep the stored values are in each 4^3 corner of the brick, a byte
// each, in eighths, rounded up. `field_volume_set.measure_steepness` writes it.
layout(std430, binding = 8) readonly buffer SteepBlock { uint u_steep[]; };

struct FieldMeta {
    vec4 bmin;          // .w = material alpha (1 = opaque)
    vec4 bmax;          // .w = vis_alpha
    vec4 tint;          // .rgb = the node's tint as picked (a ghost's colour), .w = subtractive (0/1)
    vec4 light;         // the unlit view: .x = studio or readout, .y = readout (0/1),
                        // .z = specular, .w = ao_bypass
    vec4 flags;         // .x = selected (0/1), .yzw = selection outline colour
    vec4 ramp_info;     // .x = colour stops of a Color Ramp (0 = none), .yz = material program
                        // (first vec4, count; 0 = none), .w = roughness
    vec4 ramp[8];       // .rgb = colour, .w = position
    vec4 look;          // .rgb = base colour (linear; a program's tint), .w = metallic
};
layout(std430, binding = 3) readonly buffer FieldMetaBlock { FieldMeta u_fields[]; };

const uint PAGE_OUTSIDE = 0xFFFFFFFFu;
const uint INSIDE_BIT   = 0x80000000u;
const uint CLEAR_MIN    = 0xFFFFFFE0u;      // PAGE_OUTSIDE - (volume_fit.MAX_CLEARANCE - 1)

// The page entry of the brick holding p. When it is a slot, `at` is p in atlas texel
// units: the brick's voxel i has its centre at local i + 0.5, and sits at texel
// slot * 10 + 1 + i, so trilinear filtering inside the slot matches the dense volume's.
// Field v's brick (x, y, z) is u_pages[page_offset + (z * dims.y + y) * dims.x + x].
// A volume lives in its own frame; every point and direction the march passes is WORLD and is
// converted here. The map is affine and a local ray direction is not re-normalised, so a ray
// parameter t is the same in both frames. A frame may scale: misc.w is its smallest scale s,
// and s times a stored distance never overstates the world distance.
vec3 to_local(int v, vec3 p) {
    vec4 q = vec4(p, 1.0);
    return vec3(dot(u_vols[v].inv0, q), dot(u_vols[v].inv1, q), dot(u_vols[v].inv2, q));
}
vec3 dir_to_local(int v, vec3 d) {
    vec4 q = vec4(d, 0.0);
    return vec3(dot(u_vols[v].inv0, q), dot(u_vols[v].inv1, q), dot(u_vols[v].inv2, q));
}
vec3 to_world(int v, vec3 p) {
    vec4 q = vec4(p, 1.0);
    return vec3(dot(u_vols[v].fw0, q), dot(u_vols[v].fw1, q), dot(u_vols[v].fw2, q));
}
// A normal goes through the inverse transpose, so it stays square to an unevenly scaled face.
vec3 normal_to_world(int v, vec3 n) {
    return normalize(u_vols[v].inv0.xyz * n.x + u_vols[v].inv1.xyz * n.y
                     + u_vols[v].inv2.xyz * n.z);
}

// `pl` is a point in volume v's own frame (locate takes a world point). For PAGE_OUTSIDE,
// at.x is how many bricks beyond this one, on every side, are outside as well.
vec3 g_in = vec3(0.0);      // where in its brick the last point found in a slot is, 0 to 8 voxels
uint locate_local(int v, vec3 pl, out vec3 at) {
    vec3 q = (pl - u_vols[v].vmin_vox.xyz) / u_vols[v].vmin_vox.w;
    ivec3 b = ivec3(floor(q / 8.0));
    ivec3 dims = ivec3(u_vols[v].dims_off.xyz);
    at = vec3(0.0);
    if (any(lessThan(b, ivec3(0))) || any(greaterThanEqual(b, dims)))
        return PAGE_OUTSIDE;
    uint e = u_pages[u_vols[v].dims_off.w + uint((b.z * dims.y + b.y) * dims.x + b.x)];
    if (e >= CLEAR_MIN) { at.x = float(PAGE_OUTSIDE - e); return PAGE_OUTSIDE; }
    if (e >= INSIDE_BIT) return e;
    int s = int(e);
    ivec3 sl = u_atlas_slots;
    ivec3 sc = ivec3(s % sl.x, (s / sl.x) % sl.y, s / (sl.x * sl.y));
    g_in = q - vec3(b * 8);
    at = vec3(sc * 10 + 1) + g_in;
    return e;
}

// How far a ray can go from a point in slot `e` (at `in_` of its brick, its value `d` mm off zero)
// before the stored values can reach zero, or it leaves the 4^3 corner whose steepness this goes
// by. `rdl` is its direction in the volume's own frame. The field's Lipschitz bound is the worst
// of the whole shape; most bricks are far from it.
float free_in_slot(int v, uint e, vec3 in_, float d, vec3 rdl) {
    ivec3 h = ivec3(greaterThanEqual(in_, vec3(4.0)));
    uint b = (u_steep[2u * e + uint(h.z)] >> uint(8 * (h.x + 2 * h.y))) & 0xFFu;
    if (b == 0xFFu) return 0.0;                    // steeper than a byte tells, or not measured
    vec3 r = rdl / u_vols[v].vmin_vox.w;
    r = mix(r, vec3(1e-12), lessThan(abs(r), vec3(1e-12)));
    vec3 lo = vec3(h) * 4.0;
    vec3 tm = max((lo - in_) / r, (lo + 4.0 - in_) / r);
    float leaves = max(min(min(tm.x, tm.y), tm.z), 0.0) + 0.05 * u_vols[v].vmin_vox.w * u_vols[v].misc.w;
    return min(d * 8.0 / max(float(b), 1.0), leaves);
}
uint locate(int v, vec3 p, out vec3 at) { return locate_local(v, to_local(v, p), at); }

float vol_voxel_local(int v) { return u_vols[v].vmin_vox.w; }
float vol_band_local(int v)  { return u_vols[v].vmax_band.w; }
// The same two in world millimetres (along the least scaled axis).
float vol_voxel(int v) { return vol_voxel_local(v) * u_vols[v].misc.w; }
float vol_band(int v)  { return vol_band_local(v) * u_vols[v].misc.w; }
bool  vol_is_overlay(int v) { return floatBitsToUint(u_vols[v].misc.y) != 0u; }

// Field v's value at `pl`, a point in its own frame, in world millimetres.
float sparse_sdf_local(int v, vec3 pl, out uint e) {
    vec3 at;
    e = locate_local(v, pl, at);
    if (e == PAGE_OUTSIDE) return vol_band(v);
    if (e >= INSIDE_BIT) return -vol_band(v);
    return texture(u_volume, at / vec3(textureSize(u_volume, 0))).r * u_vols[v].misc.w;
}
float sparse_sdf(int v, vec3 p, out uint e) { return sparse_sdf_local(v, to_local(v, p), e); }

uint sparse_id(int v, vec3 p) {
    vec3 at;
    uint e = locate(v, p, at);
    if (e == PAGE_OUTSIDE) return 65535u;
    if (e >= INSIDE_BIT) return e & 0xFFFFu;
    return texelFetch(u_id_volume, ivec3(floor(at)), 0).r;
}

// Ray distance from p to where it leaves p's brick and the `clear` bricks around it. A brick
// whose entry is OUTSIDE was proven to hold no surface, so the march may jump this far in one
// step.
float brick_exit(vec3 p, vec3 rd, vec3 vmin, float vox, float clear) {
    float bm = 8.0 * vox;
    vec3 lo = vmin + (floor((p - vmin) / bm) - clear) * bm;
    vec3 safe = mix(rd, vec3(1e-12), lessThan(abs(rd), vec3(1e-12)));
    vec3 t1 = (lo - p) / safe;
    vec3 t2 = (lo + bm * (2.0 * clear + 1.0) - p) / safe;
    vec3 tm = max(t1, t2);
    return max(min(min(tm.x, tm.y), tm.z), 0.0);
}

bool vol_no_trace(int v) { return (floatBitsToUint(u_vols[v].misc.z) & 1u) != 0u; }
bool vol_by_formula(int v) { return (floatBitsToUint(u_vols[v].misc.z) & 2u) != 0u; }

// The coarsest voxel on row v's surface, its cutters' included: how far off the surface a
// ray has to start to be clear of the volumes.
float row_voxel(int v) {
    float w = vol_voxel(v);
    uint o = u_vols[v].cuts.x;
    for (uint c = 0u; c < u_vols[v].cuts.y; c++) {
        uint nm = u_cuts[o + 2u];
        for (uint i = 0u; i < nm; i++) w = max(w, vol_voxel(int(u_cuts[o + 27u + i])));
        o += 27u + nm;
    }
    return w;
}

// Set by the lit view, whose rays start on the exact surface of a shape drawn from its formula.
// In a corner or a groove that point can lie inside the shape's coarse volume; the ray then has
// this many voxels to come out of it before the volume stops it.
float g_leave = 0.0;

// Field v's own baked normal at `pl` (a point in its own frame), in its own frame.
vec3 own_normal_local(int v, vec3 pl) {
    vec3 at;
    uint e = locate_local(v, pl, at);
    if (e >= INSIDE_BIT) return vec3(0.0, 0.0, 1.0);
    vec3 n = texture(u_norm_volume, at / vec3(textureSize(u_norm_volume, 0))).xyz;
    float len2 = dot(n, n);
    return (len2 > 1e-6) ? n * inversesqrt(len2) : vec3(0.0, 0.0, 1.0);
}
// What is kept beside the normal at the point being shaded when a formula answered for it
// (formula_shader.py); negative = the volume has it.
float g_beside = -1.0;
// Field v's baked Color Ramp tone at world point p; the middle of the ramp where none is baked
// (deep in a cut face, away from the shape's own surface).
float own_tone(int v, vec3 p) {
    vec3 at;
    if (g_beside >= 0.0) return min(g_beside, 1.0);
    if (locate_local(v, to_local(v, p), at) >= INSIDE_BIT) return 0.5;
    return clamp(texture(u_norm_volume, at / vec3(textureSize(u_norm_volume, 0))).a, 0.0, 1.0);
}

// Surface `fid`'s ramp colour (linear) at field v's point p; white when it has no ramp.
vec3 ramp_color(int v, vec3 p, uint fid) {
    int n = int(u_fields[fid].ramp_info.x + 0.5);
    if (n == 0) return vec3(1.0);
    float t = own_tone(v, p);
    vec4 a = u_fields[fid].ramp[0];
    for (int i = 1; i < n; ++i) {
        vec4 b = u_fields[fid].ramp[i];
        if (t < b.w) {
            a.rgb = mix(a.rgb, b.rgb, clamp((t - a.w) / max(b.w - a.w, 1e-6), 0.0, 1.0));
            break;
        }
        a = b;
    }
    return pow(a.rgb, vec3(2.2));
}
// Field v's own baked normal at world point p, as a WORLD direction.
vec3 own_normal(int v, vec3 p) { return normal_to_world(v, own_normal_local(v, to_local(v, p))); }

// A cut's move (CutBlock words o+3..o+26, field_volumes.CUT_HEAD): Q = P * C^-1, P the instance's
// world placement and C the cutter part's Placement. Rows at o+3 are Q^-1 (a world point to
// where the cutter PART stands; each cutter volume's own frame then takes it to its texels),
// rows at o+15 are Q (a cutter direction back to the world).
float cut_word(uint i) { return uintBitsToFloat(u_cuts[i]); }
vec3 cut_rows(uint r, vec4 q) {
    return vec3(dot(vec4(cut_word(r), cut_word(r + 1u), cut_word(r + 2u), cut_word(r + 3u)), q),
                dot(vec4(cut_word(r + 4u), cut_word(r + 5u), cut_word(r + 6u), cut_word(r + 7u)), q),
                dot(vec4(cut_word(r + 8u), cut_word(r + 9u), cut_word(r + 10u), cut_word(r + 11u)), q));
}
vec3 cut_point(uint o, vec3 p) { return cut_rows(o + 3u, vec4(p, 1.0)); }
vec3 cut_dir(uint o, vec3 d)   { return cut_rows(o + 15u, vec4(d, 0.0)); }

// Where a cutter's face lies in the part's own face, looking the same way, the two subtract to a
// skin of no thickness that flickers. It is part of what the cut takes away. `d` and `dc`: the part
// and cutter `cv` at p (`pc` for the cutter), each within `w` of its surface there.
bool cut_skin(int v, vec3 p, float d, uint o, int cv, vec3 pc, float dc, float w) {
    return u_cuts[o] == 0u && abs(d) < w && abs(dc) < w
        && dot(own_normal(v, p), cut_dir(o, own_normal(cv, pc))) > 0.9;
}
// How far off a surface such a skin counts, for a surface kept in v's voxels.
float skin_width(int v) { return 1.5 * vol_voxel(v); }

// Draw-time booleans between parts. The value of field v at world p: its own volume, then
// every cut against its cutter part's volumes (CutBlock), each sampled at
// cut_point(o, p): subtract max(d, -dc), common max(d, dc), smooth common when k > 0.
// dc is the nearest of the cutter part's volumes (their union). `src` is the cutter volume
// row whose surface the result lies on (-1: v's own), `so` that cut's CutBlock offset, `sg`
// the sign its normal takes (-1 for a subtract). A cutter is sampled as its own base
// volume: a cutter cut in turn is not recursed into.
float g_own_d;      // what `scene_sdf` found on the way: field v's own value, and where in its brick;
vec3  g_own_in;
float g_src_d;      // the same of the cutter volume `src`, its value as the cut takes it
uint  g_src_e;
vec3  g_src_in;
float scene_sdf(int v, vec3 p, out uint e, out int src, out uint so, out float sg) {
    float d = sparse_sdf(v, p, e);
    g_own_d = d; g_own_in = g_in;
    src = -1; so = 0u; sg = 1.0;
    uint o = u_vols[v].cuts.x;
    for (uint c = 0u; c < u_vols[v].cuts.y; c++) {
        uint op = u_cuts[o];
        float k = uintBitsToFloat(u_cuts[o + 1u]);
        uint nm = u_cuts[o + 2u];
        vec3 pc = cut_point(o, p);
        float dc = 1e30;
        int best = -1;
        uint best_e = 0u;
        vec3 best_in = vec3(0.0);
        for (uint i = 0u; i < nm; i++) {
            int cv = int(u_cuts[o + 27u + i]);
            uint ce;
            float x = sparse_sdf(cv, pc, ce);
            if (x < dc) { dc = x; best = cv; best_e = ce; best_in = g_in; }
        }
        float t = (op == 0u) ? -dc : dc;
        if (best >= 0) {
            float w = max(skin_width(v), skin_width(best));
            if (cut_skin(v, p, g_own_d, o, best, pc, dc, w)) t = 0.7 * w;
        }
        float r = max(d, t);
        if (op == 1u && k > 0.0 && abs(d - t) < k) {
            float h = k - abs(d - t);
            r += h * h / (4.0 * k);
        }
        if (t > d) { src = best; so = o; sg = (op == 0u) ? -1.0 : 1.0; g_src_d = t; g_src_e = best_e; g_src_in = best_in; }
        d = r;
        o += 27u + nm;
    }
    return d;
}

float sample_sdf(int v, vec3 p) {
    uint e; int s; uint so; float sg;
    return scene_sdf(v, p, e, s, so, sg);
}

vec3 sample_normal(int v, vec3 p) {
    uint e; int s; uint so; float sg;
    float d = scene_sdf(v, p, e, s, so, sg);
    return (s < 0) ? own_normal(v, p) : sg * cut_dir(so, own_normal(s, cut_point(so, p)));
}

// Mean curvature = 0.5 * div(n), by central differences of the baked normal volume.
// The normals are already unit length and smoother than the Laplacian of the raw
// distance volume, which is markedly noisier. Six taps per HIT pixel, not per step.
float mean_curvature(int v, vec3 p) {
    vec3 e = vec3(vol_voxel(v));
    float dnx = sample_normal(v, p + vec3(e.x, 0.0, 0.0)).x
              - sample_normal(v, p - vec3(e.x, 0.0, 0.0)).x;
    float dny = sample_normal(v, p + vec3(0.0, e.y, 0.0)).y
              - sample_normal(v, p - vec3(0.0, e.y, 0.0)).y;
    float dnz = sample_normal(v, p + vec3(0.0, 0.0, e.z)).z
              - sample_normal(v, p - vec3(0.0, 0.0, e.z)).z;
    return 0.5 * (dnx / (2.0 * e.x) + dny / (2.0 * e.y) + dnz / (2.0 * e.z));
}

vec2 intersect_aabb(vec3 ro, vec3 rd, vec3 bmin, vec3 bmax) {
    vec3 t1 = (bmin - ro) / rd;
    vec3 t2 = (bmax - ro) / rd;
    vec3 tmin_ = min(t1, t2);
    vec3 tmax_ = max(t1, t2);
    return vec2(max(max(tmin_.x, tmin_.y), tmin_.z),
                min(min(tmax_.x, tmax_.y), tmax_.z));
}

// Where the ray enters field v's box (0 when it starts inside), or 1e30 when it misses it.
float vol_entry(int v, vec3 ro, vec3 rd) {
    if (vol_no_trace(v)) return 1e30;
    vec2 tb = intersect_aabb(to_local(v, ro), dir_to_local(v, rd),
                             u_vols[v].vmin_vox.xyz, u_vols[v].vmax_band.xyz);
    float t = max(tb.x, 0.0);
    return (t > tb.y) ? 1e30 : t;
}

// Ray parameter of field v's first surface along (ro, rd) within [0, t_max], or -1.0.
// The ray is slab-tested against the field's box first, then marched with that field's
// own voxel, band and Lipschitz bound.
float trace_vol(int v, vec3 ro, vec3 rd, float t_max) {
    if (vol_no_trace(v)) return -1.0;     // a hidden cutter: sampled by others, never hit
    // The box and the brick skip are in the volume's own frame; t is the same in both.
    vec3 rol = to_local(v, ro);
    vec3 rdl = dir_to_local(v, rd);
    vec2 tb = intersect_aabb(rol, rdl, u_vols[v].vmin_vox.xyz, u_vols[v].vmax_band.xyz);
    float t = max(tb.x, 0.0);
    float t_far = min(tb.y, t_max);
    if (t > t_far) return -1.0;
    float vox  = vol_voxel(v);
    float band = vol_band(v);
    // The volume stores each field's own value, in millimetres. `eps` is therefore a
    // real length and must stay undivided: a field that pre-scaled itself by its
    // Lipschitz bound L would trip this test 0.5*vox*L mm out, fattening the solid
    // along every axis at once (28 mm on 2D noise at amp 100). What the bound divides
    // is the STEP, below.
    float eps = 0.5 * vox;
    float div = max(u_vols[v].misc.x, 1.0);
    float leave = (g_leave > 0.0 && vol_by_formula(v)) ? g_leave * row_voxel(v) : 0.0;
    for (int i = 0; i < u_max_steps; i++) {
        vec3 p = ro + t * rd;
        uint e; int cs; uint cso; float csg;
        float d = scene_sdf(v, p, e, cs, cso, csg);
        if (d < eps) {
            if (t >= leave) return t;
            t += 0.5 * vox;
            continue;
        }
        // Empty-space skipping -- outside the narrow band the stored value is saturated,
        // so step the band rather than the (meaningless) value. Either way it is a field
        // value, which bounds the distance to the surface from above by L (a warp
        // stretches space), so the sphere trace divides by L or it steps through the
        // wall. The half-voxel floor keeps the loop finite when L is large.
        float s = max(((d >= band - 1e-3) ? band : d) / div, 0.5 * vox);
        // An OUTSIDE brick was proven empty by the scan, so its whole length is safe
        // to cross in one step, Lipschitz bound or not, and so are the empty ones around it.
        if (e == PAGE_OUTSIDE) {
            vec3 pl = rol + t * rdl, at;
            // This point is the same but for rounding, which can put it in the next brick.
            if (locate_local(v, pl, at) != PAGE_OUTSIDE) at.x = 0.0;
            s = max(s, brick_exit(pl, rdl, u_vols[v].vmin_vox.xyz, vol_voxel_local(v), at.x)
                       + 0.05 * vox);
        } else if (e < INSIDE_BIT && g_own_d > 0.0) {
            s = max(s, free_in_slot(v, e, g_own_in, g_own_d, rdl));
        }
        // Inside what a cut takes away: free until the cutter's own surface.
        if (cs >= 0 && csg < 0.0) {
            vec3 rdc = dir_to_local(cs, cut_rows(cso + 3u, vec4(rd, 0.0)));
            if (g_src_e < INSIDE_BIT) s = max(s, free_in_slot(cs, g_src_e, g_src_in, g_src_d, rdc));
            else s = max(s, brick_exit(to_local(cs, cut_point(cso, p)), rdc, u_vols[cs].vmin_vox.xyz,
                                       vol_voxel_local(cs), 0.0) + 0.05 * vol_voxel(cs));
        }
        t += s;
        if (t > t_far) break;
    }
    return -1.0;
}

// The surface id at hit point hp of field v: sampled slightly inside the surface, along
// -n, so the fetch does not land in empty air.
// A cut face too takes the cut part's own id there (fld_sub / fld_max keep a.id): the
// cutter never colours the part. Interior bricks carry their id, so a deep cut still has one.
uint hit_id(int v, vec3 hp, vec3 n) {
    return sparse_id(v, hp - n * (0.75 * vol_voxel(v)));
}
"""

#: `TRACE_GLSL` and what a surface is made of: shared by the march and by the lit view's
#: lighting pass (`lit_shaders.py`).
VOLUME_GLSL = TRACE_GLSL + MATERIAL_GLSL + """
bool has_program(uint fid) { return fid != 65535u && u_fields[fid].ramp_info.z > 0.5; }

MatLook run_program(uint fid, vec3 pl, vec3 nl, int copy, float px) {
    return material_look(int(u_fields[fid].ramp_info.y + 0.5), int(u_fields[fid].ramp_info.z + 0.5),
                         pl, nl, copy, px);
}

// The first vec4 of the output instruction of `fid`'s program (material_vm.py has its layout).
int program_out(uint fid) {
    return int(u_fields[fid].ramp_info.y + 0.5) + int(u_fields[fid].ramp_info.z + 0.5) - MAT_OUT_VECS;
}

// Surface `fid` without its program: the row's numbers. A Color Ramp multiplies the base colour
// and nothing else: highlights, roughness and metallic stay the material's.
MatLook plain_look(int v, vec3 hp, uint fid) {
    if (fid == 65535u) return MatLook(vec3(0.6), 0.65, 0.0, 0.0, 0.0, 0.0, vec3(0.0));
    vec4 row = u_fields[fid].look;
    return MatLook(row.rgb * ramp_color(v, hp, fid), u_fields[fid].ramp_info.w, row.w, 0.0, 0.0, 0.0,
                   vec3(0.0));
}

// How much of an edge field v's surface is at p: how far its normals fan out over `width` mm,
// 1 where they do by a right angle or so, negative in a corner.
float edge_of(int v, vec3 p, float width) {
    float e = clamp(0.5 * width, vol_voxel(v), 0.7 * vol_band(v));
    vec3 n = sample_normal(v, p), t = normalize(cross(n, abs(n.z) < 0.9 ? vec3(0, 0, 1) : vec3(1, 0, 0)));
    vec3 b = cross(n, t);
    float sum = 0.0;
    for (int k = 0; k < 4; ++k) {
        vec3 d = (k < 2) ? t : b;
        if ((k & 1) == 1) d = -d;
        vec3 q = p + d * e;
        q -= n * clamp(sample_sdf(v, q), -e, e);        // back to the surface, about
        sum += dot(sample_normal(v, q), d);
    }
    return clamp(sum, -1.0, 1.0);
}

bool g_bumps = true;        // false: the light of a dull surface, where no bump would show

// What surface `fid` of field v is made of at world point hp, its normal n bumped in place.
// `px` is a pixel's width in mm there. The program runs in the volume's own frame, so a
// pattern moves with the shape and runs on through a cut face; `cuts.z` is the array copy.
MatLook surface_look(int v, vec3 hp, inout vec3 n, uint fid, float px) {
    MatLook plain = plain_look(v, hp, fid);
    if (!has_program(fid)) return plain;
    int copy = int(u_vols[v].cuts.z);
    vec3 pl = to_local(v, hp), at;
    // An Array baked as one volume has its copy's number stored by the normal (copy_index.py);
    // 127 is a volume with none. A Color Ramp has its tone there.
    if (u_fields[fid].ramp_info.x < 0.5 && (g_beside >= 0.0 || locate_local(v, pl, at) < INSIDE_BIT)) {
        float beside = (g_beside >= 0.0) ? g_beside : texelFetch(u_norm_volume, ivec3(floor(at)), 0).a;
        int stored = int(beside * 127.0 + 0.5);
        if (stored < 127) copy += stored;
    }
    float s = u_vols[v].misc.w;                 // own millimetres to world ones
    float lpx = px / max(s, 1e-6);
    // The program's last instruction holds the bump: wired, and how high. A bump takes the
    // program at three more points. One call in the text, in a loop: each call is inlined.
    int out_at = program_out(fid);
    bool bump = g_bumps && u_mat[out_at + 1].w >= 0.0 && u_mat[out_at + 2].z != 0.0;
    float e = max(max(lpx, 0.02), u_mat[out_at + 4].x);
    float width = u_mat[out_at + 5].y * s;
    if (width > 0.0) g_mat_edge = edge_of(v, hp, width);
    // The normal in the volume's own frame (`normal_to_world` the other way): projections use it.
    vec3 nl = normalize(u_vols[v].fw0.xyz * n.x + u_vols[v].fw1.xyz * n.y + u_vols[v].fw2.xyz * n.z);
    MatLook m;
    vec3 g = vec3(0.0);
    for (int k = 0; k < (bump ? 4 : 1); ++k) {
        MatLook q = run_program(fid, pl + e * vec3(k == 1, k == 2, k == 3), nl, copy, lpx);
        if (k == 0) m = q;
        else g += (q.height - m.height) * vec3(k == 1, k == 2, k == 3);
    }
    m.color *= plain.color;             // the tint and the ramp
    if (bump) {
        // The gradient of a height over a surface: its part along the normal does nothing.
        g *= s / e;
        vec3 gw = u_vols[v].inv0.xyz * g.x + u_vols[v].inv1.xyz * g.y + u_vols[v].inv2.xyz * g.z;
        gw -= n * dot(gw, n);
        n = normalize(n - gw);
    }
    return m;
}
"""

_MARCH_BODY = STUDIO_GLSL + """
// The hits of the shapes drawn from their formula (formula_shader.py): the nearest body and the
// nearest overlay. Their rows are not marched here.
uniform int u_formula;              // 0 = there are none
uniform usampler2D u_hits;
uniform usampler2D u_over_hits;
vec3 unpack_normal(uint bits) {
    vec2 o = unpackSnorm2x16(bits);
    vec3 n = vec3(o, 1.0 - abs(o.x) - abs(o.y));
    float t = max(-n.z, 0.0);
    n.xy += vec2(n.x >= 0.0 ? -t : t, n.y >= 0.0 ? -t : t);
    return normalize(n);
}
bool g_over_formula = false;        // the overlay hit is a formula's, with this normal and id
vec3 g_over_n;
uint g_over_id;

// Screen-tile culling. A work group is one 8x8-pixel tile. Before marching, its
// threads test every descriptor's box against the tile and set that field's bit in
// s_tile_mask; each pixel then marches only the set bits, in descriptor order, so the
// nearest-hit choice (ties included) is the full loop's. Overlays ride in the same mask,
// and picking reads the g-buffer this writes, so both are culled alike.
const int TILE_MASK_WORDS = 2048;           // 65536 fields: every surface id fits
shared uint s_tile_mask[TILE_MASK_WORDS];

// True when field v's box, grown by the march's band plus a voxel, can cover a pixel
// centre inside the NDC rectangle [ndc_lo, ndc_hi]. A trace's hit lies inside the box, and
// the margin absorbs the float gap between this projection and the ray built from
// u_inv_mvp, so the silhouette is never clipped. A corner on or behind the eye plane
// (w <= TILE_MIN_W) makes the projection unbounded: such a box covers every tile.
const float TILE_MIN_W = 1e-6;
bool vol_touches_tile(int v, vec2 ndc_lo, vec2 ndc_hi) {
    if (vol_no_trace(v) || vol_by_formula(v)) return false;     // not traced here: no tile needs it
    float m  = vol_band_local(v) + vol_voxel_local(v);     // the box is in the volume's own frame
    vec3  lo = u_vols[v].vmin_vox.xyz  - vec3(m);
    vec3  hi = u_vols[v].vmax_band.xyz + vec3(m);
    mat4  mvp = u_proj * u_mv;
    vec2  smin = vec2(1e30), smax = vec2(-1e30);
    for (int c = 0; c < 8; c++) {
        vec3 p = vec3((c & 1) != 0 ? hi.x : lo.x,
                      (c & 2) != 0 ? hi.y : lo.y,
                      (c & 4) != 0 ? hi.z : lo.z);
        // The box is in the volume's own frame: its eight corners go through the frame.
        vec4 clip = mvp * vec4(to_world(v, p), 1.0);
        if (clip.w <= TILE_MIN_W) return true;
        vec2 ndc = clip.xy / clip.w;
        smin = min(smin, ndc);
        smax = max(smax, ndc);
    }
    return all(lessThanEqual(smin, ndc_hi)) && all(greaterThanEqual(smax, ndc_lo));
}

// The unlit view: surface `m` of `fid` in its studio light, or its readout. `cv` is the field
// whose normals the curvature readout reads; -1 (an overlay) shows it flat.
vec3 studio_color(MatLook m, uint fid, vec3 hp, vec3 n, vec3 rd, int cv) {
    vec4 light = (fid == 65535u) ? vec4(0.0) : u_fields[fid].light;
    int  what  = int(light.x + 0.5);
    vec3 vs_n  = normalize(mat3(u_mv) * n);
    // The march ray itself, not the direction from the eye to the point: that is the ray only
    // in a perspective view, and FreeCAD opens with an orthographic one.
    vec3 vs_rd = normalize(mat3(u_mv) * rd);
    if (light.y > 0.5) {
        float bend = (what > ST_ZEBRA && cv >= 0) ? mean_curvature(cv, hp) / max(u_curv_scale, 1e-6)
                                                  : 0.0;
        return studio_readout(what, vs_n, vs_rd, bend);
    }
    return studio_shade(what, m.color, m.metallic, m.roughness, light.z, m.subsurface, vs_n, vs_rd)
         + m.emission;
}

// An overlay pixel (ghost or glass): rgb and opacity. A translucent node's glass (its row
// alpha, bmin.w, is below 0.95) shows its row's look at that alpha. Anything else is a
// ghost: Lambert in its node's row colour, then the hatch, unconditionally (a ghost is always
// marked), at u_overlay_opacity.
// The hatch uses the body branch's line and border widths (0.075 each, as its HW and BW),
// written out here because those are locals of the body's hatch block.
vec4 overlay_shade(int vg, vec3 hp_g, vec3 n_g, uint gfid, ivec2 pixel, vec3 rd) {
    if (gfid != 65535u && u_fields[gfid].bmin.w < 0.95) {
        return vec4(studio_color(plain_look(vg, hp_g, gfid), gfid, hp_g, n_g, rd, -1),
                    u_fields[gfid].bmin.w);
    }
    vec3 base = (gfid == 65535u) ? vec3(0.8) : u_fields[gfid].tint.rgb;
    vec3 c = base * (0.35 + 0.60 * max(dot(n_g, u_light_dir), 0.0));
    if (u_hatch_period > 0.0) {
        float invp = 1.0 / u_hatch_period;
        float a = abs(fract(dot(vec2(pixel), vec2(0.70711, 0.70711)) * invp) - 0.5);
        float w = 0.5 * invp;
        float line  = 1.0 - smoothstep(0.075 - w, 0.075 + w, a);
        float outer = 1.0 - smoothstep(0.15 - w, 0.15 + w, a);
        c = mix(c, vec3(0.0), (outer - line));
        c = mix(c, u_hatch_color, line);
    }
    return vec4(c, u_overlay_opacity);
}

// A pixel's width in world millimetres at ray parameter t: how far apart this pixel's ray and
// its neighbour's are there.
float pixel_width(ivec2 pixel, float t, vec3 ro, vec3 rd) {
    vec2 uv = (vec2(pixel) + vec2(1.5, 0.5)) / vec2(u_resolution) * 2.0 - 1.0;
    vec4 a = u_inv_mvp * vec4(uv, -1.0, 1.0);
    vec4 b = u_inv_mvp * vec4(uv, 1.0, 1.0);
    a /= a.w; b /= b.w;
    return length(a.xyz + normalize(b.xyz - a.xyz) * t - (ro + t * rd));
}

void write_miss(ivec2 pixel) {
    imageStore(img_material, pixel, vec4(0.0));
    imageStore(img_color,  pixel, vec4(0.0));
    imageStore(img_vspos,  pixel, vec4(0.0));
    imageStore(img_vsnorm, pixel, vec4(0.0, 0.0, 0.0, 65535.0));
    imageStore(img_depth,         pixel, vec4(1.0, 0.0, 0.0, 0.0));
    imageStore(img_overlay_color, pixel, vec4(0.0));
    imageStore(img_overlay_depth, pixel, vec4(1.0, 0.0, 0.0, 0.0));
}

// A pixel where only an overlay (ghost or glass, or nothing) is hit. img_vspos.w is the
// overlay's opacity (below 0.95), and img_depth its real depth: the composite's second draw
// depth-tests it against Coin's geometry and blends it without writing depth.
void write_overlay_only(ivec2 pixel, vec3 ro, vec3 rd, int vg, float t_g) {
    if (vg < 0) { write_miss(pixel); return; }
    vec3 hp_g = ro + t_g * rd;
    vec3 n_g  = g_over_formula ? g_over_n : sample_normal(vg, hp_g);
    uint gid  = g_over_formula ? g_over_id : hit_id(vg, hp_g, n_g);
    float alpha_g = (gid != 65535u && u_fields[gid].flags.x != 0.0) ? 0.5 : 1.0;
    vec4 vs_g = u_mv * vec4(hp_g, 1.0);
    vec3 vs_gn = normalize(mat3(u_mv) * n_g);
    vec4 o = overlay_shade(vg, hp_g, n_g, gid, pixel, rd);
    imageStore(img_material, pixel, vec4(0.0));
    imageStore(img_color,  pixel, vec4(o.rgb, alpha_g));
    imageStore(img_vspos,  pixel, vec4(vs_g.xyz, o.a));
    imageStore(img_vsnorm, pixel, vec4(vs_gn, float(gid)));
    vec4 clip_g = u_proj * vs_g;
    imageStore(img_depth,         pixel, vec4(clip_g.z / clip_g.w * 0.5 + 0.5, 0.0, 0.0, 0.0));
    imageStore(img_overlay_color, pixel, vec4(o.rgb, o.a));
    imageStore(img_overlay_depth, pixel, vec4(clip_g.z / clip_g.w * 0.5 + 0.5, 0.0, 0.0, 0.0));
}

void main() {
    ivec2 pixel = ivec2(gl_GlobalInvocationID.xy);

    // Tile pass. Every thread of the group reaches both barriers, so the
    // out-of-range return comes after them.
    int lid = int(gl_LocalInvocationIndex);
    int group_size = int(gl_WorkGroupSize.x * gl_WorkGroupSize.y);
    int n_vols  = min(u_vol_count, TILE_MASK_WORDS * 32);
    int n_words = (n_vols + 31) / 32;
    for (int w = lid; w < n_words; w += group_size) s_tile_mask[w] = 0u;
    memoryBarrierShared();
    barrier();
    vec2 tile_px = vec2(gl_WorkGroupID.xy * gl_WorkGroupSize.xy);
    vec2 ndc_lo = tile_px / vec2(u_resolution) * 2.0 - 1.0;
    vec2 ndc_hi = (tile_px + vec2(gl_WorkGroupSize.xy)) / vec2(u_resolution) * 2.0 - 1.0;
    for (int v = lid; v < n_vols; v += group_size)
        if (vol_touches_tile(v, ndc_lo, ndc_hi)) atomicOr(s_tile_mask[v >> 5], 1u << uint(v & 31));
    memoryBarrierShared();
    barrier();

    if (pixel.x >= u_resolution.x || pixel.y >= u_resolution.y) return;

    vec2 uv = (vec2(pixel) + 0.5) / vec2(u_resolution) * 2.0 - 1.0;

    vec4 world_near = u_inv_mvp * vec4(uv, -1.0, 1.0);
    world_near /= world_near.w;
    vec4 world_far = u_inv_mvp * vec4(uv, 1.0, 1.0);
    world_far /= world_far.w;

    vec3 ro = world_near.xyz;
    vec3 rd = normalize(world_far.xyz - world_near.xyz);
    float ray_tmax = length(world_far.xyz - world_near.xyz);

    // Every descriptor in this tile's mask whose box the ray passes is marched; the nearest
    // body hit and the nearest overlay hit win. Each trace stops at the best hit of its kind
    // so far, so a field behind it costs only its slab test: the three boxes the ray enters
    // first go first, then the rest in descriptor order.
    int   vb = -1, vg = -1;
    float t  = ray_tmax, t_g = ray_tmax;
    uvec4 hit = uvec4(0u);
    bool  exact = false;                    // the body hit is a formula's
    if (u_formula != 0) {
        hit = texelFetch(u_hits, pixel, 0);
        if (uintBitsToFloat(hit.x) < t) { t = uintBitsToFloat(hit.x); vb = int(hit.z >> 16); exact = true; }
        uvec4 over = texelFetch(u_over_hits, pixel, 0);
        if (uintBitsToFloat(over.x) < t_g) {
            t_g = uintBitsToFloat(over.x);
            vg = int(over.z >> 16);
            g_over_formula = true;
            g_over_n = unpack_normal(over.y);
            g_over_id = over.z & 0xFFFFu;
        }
    }
    ivec3 early = ivec3(-1);
    int   k = 0, w = 0;
    uint  bits = (n_words > 0) ? s_tile_mask[0] : 0u;
    while (true) {
        int v = -1;
        if (k < 3) {
            float best = 1e29;
            for (int i = 0; i < n_words; i++) {
                for (uint b = s_tile_mask[i]; b != 0u; b &= b - 1u) {
                    int c = i * 32 + findLSB(b);
                    if (c == early.x || c == early.y) continue;
                    float te = vol_entry(c, ro, rd);
                    if (te < best) { best = te; v = c; }
                }
            }
            if (v < 0) { k = 3; continue; }
            early[k++] = v;
        } else {
            while (bits == 0u && ++w < n_words) bits = s_tile_mask[w];
            if (bits == 0u) break;
            v = w * 32 + findLSB(bits);
            bits &= bits - 1u;
            if (v == early.x || v == early.y || v == early.z) continue;
        }
        bool ov = vol_is_overlay(v);
        float th = trace_vol(v, ro, rd, ov ? t_g : t);
        if (th < 0.0) continue;
        if (ov) { if (vg < 0 || th < t_g || (th == t_g && v < vg)) { t_g = th; vg = v; g_over_formula = false; } }
        else    { if (vb < 0 || th < t || (th == t && v < vb))     { t   = th; vb = v; exact = false; } }
    }
    if (vg < 0) t_g = -1.0;

    if (vb < 0) { write_overlay_only(pixel, ro, rd, vg, t_g); return; }

    float vmax = exact ? row_voxel(vb) : vol_voxel(vb);

    // Refine onto the isosurface via Newton-Raphson along the ray using the normal:
    // dt = d / max(-dot(n, rd), 0.1). The polish is a real length: undivided.
    for (int r = 0; r < (exact ? 0 : 3); r++) {
        vec3 p_cur = ro + t * rd;
        float d_cur = sample_sdf(vb, p_cur);
        vec3 n_cur = sample_normal(vb, p_cur);
        float slope = max(-dot(n_cur, rd), 0.1);
        float dt = clamp(d_cur / slope, -vmax, 2.0 * vmax);
        t += dt;
    }

    vec3 hp = ro + t * rd;
    vec3 n  = exact ? unpack_normal(hit.y) : sample_normal(vb, hp);
    uint fid = exact ? hit.z & 0xFFFFu : hit_id(vb, hp, n);
    if (exact) g_beside = uintBitsToFloat(hit.w);
    float vis_alpha = (fid == 65535u) ? 1.0          : u_fields[fid].bmax.w;

    // vis_alpha is real opacity and must stay exactly 1.0 for opaque fields:
    // the composite pass treats anything < 0.95 as transparent and forces
    // gl_FragDepth to 0.9999, which destroys depth ordering. Do not fold a
    // coverage/AA term into it. Silhouette coverage would have to come from the
    // *minimum* distance seen along the ray, tracked during the march -- the
    // distance at the hit point is ~0 on every surface pixel and carries no
    // edge information at all.

    // img_color.a is the selection channel the composite pass edge-detects on:
    // 1.0 = unselected, 0.5 = selected. It is not opacity -- that rides in
    // img_vspos.w.
    //
    // There was a third code, 0.3, for "selected AND subtractive", and its only
    // reader chose between two hardcoded outline colours. The outline colour is
    // now the object's own, read from its FieldMeta row through the surface id in
    // img_vsnorm.w, so the code has no reader and is gone rather than kept in
    // case something wants it back.
    float alpha = (fid != 65535u && u_fields[fid].flags.x != 0.0) ? 0.5 : 1.0;

    vec4 vs   = u_mv * vec4(hp, 1.0);

    bool readout = fid != 65535u && u_fields[fid].light.y > 0.5;   // normals, zebra, curvature
    MatLook look = MatLook(vec3(1.0), 1.0, 0.0, 0.0, 0.0, 0.0, vec3(0.0));
    if (!readout) look = surface_look(vb, hp, n, fid, pixel_width(pixel, t, ro, rd));
    vec3 vs_n = normalize(mat3(u_mv) * n);
    // The lit view lights the surface in a pass of its own, and shows a readout as it is.
    vec3 color = (u_lit != 0 && !readout) ? look.color : studio_color(look, fid, hp, n, rd, vb);

    // Subtractive shapes are marked by screen-space diagonal lines rather than by
    // hue (the body colour is the user's, set on the object) and rather than by
    // translucency (which would drive every such pixel through the transparency
    // branch in _FRAG_COMP and force gl_FragDepth = 0.9999, destroying depth
    // order -- see the comment on view-space position above).
    //
    // ONE family of diagonals, not two. The crossed version was hard
    // on the eyes, and crossing is what did it: two families at 90
    // degrees beat against the pixel grid and against each other, so the moire
    // moves whenever the camera does. A single family has no second frequency to
    // beat with, and it is the ordinary drafting convention for a cut face.
    //
    // Antialiased without fwidth, which compute shaders do not portably provide:
    // in screen space the phase gradient of a stripe of period P pixels is exactly
    // 1/P, so the smoothstep width is known analytically.
    //
    // Skipped for a readout: on a zebra the hatch is a second stripe family beating
    // against the first, and on the curvature it injects colours the readout does not define.
    if (fid != 65535u && u_fields[fid].tint.w != 0.0
        && !readout
        && u_hatch_period > 0.0 && u_hatch_strength > 0.0) {
        vec2  pf   = vec2(pixel);
        float invp = 1.0 / u_hatch_period;
        float a = abs(fract(dot(pf, vec2(0.70711, 0.70711)) * invp) - 0.5);

        // `a` is the distance from a stripe centre in phase units and runs 0..0.5,
        // so the line covers 2*HW of the period and its two border edges 2*BW more:
        // 2*(HW + BW) = 30% ink at these values. Both are FRACTIONS of the period,
        // not pixel counts, so the line and its border thin out together as the
        // period tightens and the one size preference still controls the look.
        // At the default 8 px period that is a 1.2 px line inside a 0.6 px border.
        //
        // The border is black and sits OUTSIDE the line, which is the whole reason
        // it exists: the body colour belongs to the user, and a bare blue line on a
        // blue object is invisible. A dark edge separates the marking from any
        // colour underneath without tinting the body itself.
        const float HW = 0.075;   // half-width of the line
        const float BW = 0.075;   // border thickness on each side of it
        float w = 0.5 * invp;                       // AA ramp, ~1 px across
        float line   = 1.0 - smoothstep(HW - w, HW + w, a);
        float outer  = 1.0 - smoothstep(HW + BW - w, HW + BW + w, a);
        // Border first, line over it: painted the other way round the line's own
        // antialiased edge would be darkened by the border it is supposed to sit in.
        color = mix(color, vec3(0.0),      (outer - line) * u_hatch_strength);
        color = mix(color, u_hatch_color,  line          * u_hatch_strength);
    }

    // An overlay in front of the body (by more than half a voxel) is blended over it at
    // u_overlay_opacity and takes the pick id. Position, normal, vis_alpha and depth stay
    // the body's: the body is opaque and keeps its real depth.
    uint pick = fid;
    vec4 overlay_col = vec4(0.0);
    float overlay_depth = 1.0;
    if (vg >= 0 && t_g < t - (exact && g_over_formula ? 0.02 : 0.5) * vmax) {
        vec3 hp_g = ro + t_g * rd;
        vec3 n_g  = g_over_formula ? g_over_n : sample_normal(vg, hp_g);
        uint gid  = g_over_formula ? g_over_id : hit_id(vg, hp_g, n_g);
        vec4 o= overlay_shade(vg, hp_g, n_g, gid, pixel, rd);
        bool is_glass = (gid != 65535u && u_fields[gid].bmin.w < 0.95);
        if (is_glass) {
            overlay_col = o;
            vec4 clip_g = u_proj * (u_mv * vec4(hp_g, 1.0));
            overlay_depth = clip_g.z / clip_g.w * 0.5 + 0.5;
        } else {
            color = mix(color, o.rgb, o.a);
        }
        if (gid != 65535u && u_fields[gid].flags.x != 0.0) alpha = 0.5;
        pick = gid;
    }

    // .z: 0 = not lit, 1 to 1.4 = lit, with 0 to 1 of subsurface light; 2 is a mesh's (MESH_FRAG);
    // 3 = a spot that glows as the graph says there, and img_color holds the light it gives instead
    // of its base colour. A glow that is the same all over is read from the program instead.
    bool glows = u_lit != 0 && !readout && has_program(fid) && u_mat[program_out(fid) + 5].z >= 0.0 && max(look.emission.r, max(look.emission.g, look.emission.b)) > 0.02;
    if (glows) color = look.emission;
    imageStore(img_material, pixel, vec4(look.roughness, glows ? 0.0 : look.metallic,
                                         readout ? 0.0 : glows ? 3.0 : 1.0 + 0.4 * look.subsurface, vmax));
    imageStore(img_color,  pixel, vec4(color, alpha));
    imageStore(img_vspos,  pixel, vec4(vs.xyz, vis_alpha));
    // .w is the surface-id pick channel, read back by pick_surface_at.
    // It is `rgba32f` and not `rgba16f` precisely for this: half-float represents
    // integers exactly only to 2048, and ids run to 65534. 65535.0 is the miss
    // sentinel and is not even finite in fp16 (max 65504).
    imageStore(img_vsnorm, pixel, vec4(vs_n,   float(pick)));

    vec4 clip = u_proj * vs;
    float depth_val = (vis_alpha >= 0.95) ? (clip.z / clip.w * 0.5 + 0.5) : 1.0;
    imageStore(img_depth,         pixel, vec4(depth_val, 0.0, 0.0, 0.0));
    imageStore(img_overlay_color, pixel, overlay_col);
    imageStore(img_overlay_depth, pixel, vec4(overlay_depth, 0.0, 0.0, 0.0));
}
"""

VOXEL_MARCH_SRC = _MARCH_HEAD + VOLUME_GLSL + _MARCH_BODY
