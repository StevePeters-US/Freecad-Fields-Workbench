# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.lit_shaders

GLSL of the lit view: the lighting pass over the march's G-buffer, the pass that
draws ordinary FreeCAD meshes into that G-buffer, and their shadow map.

The lighting is a physically based surface (GGX highlights; colour, roughness, metallic) under
a sun and an analytic sky. Shadows, ambient light and reflections are rays traced through the
baked volumes, the same ones the march draws, so a reflection shows what is behind the camera
too. Light inside a shape (subsurface) is a walk through the same volumes. Meshes are not in
the volumes: they cast through a shadow map and show in reflections
only where the picture has them.

One frame takes one ray of each kind per pixel. `u_sample` 0 is the picture while something
moves: no random rays, so no noise. Samples 1, 2, ... are averaged while the view stands still.
Constant source, compiled once per process.
"""
from freecad.fields.core.render.voxel_march_shader import LONG_SHADER, VOLUME_GLSL

#: How many volumes light can go through at once; more of them are drawn as solid.
MAX_CLEAR = 32

_LIT = """layout(local_size_x = 8, local_size_y = 8) in;

layout(rgba16f, binding = 0) writeonly uniform image2D img_lit;
layout(rgba32f, binding = 1) uniform image2D img_accum;
layout(rgba16f, binding = 2) writeonly uniform image2D img_overlay_color;
layout(r32f,    binding = 3) writeonly uniform image2D img_overlay_depth;

uniform sampler2D u_color;      // base colour (linear), .a = selection code
uniform sampler2D u_pos;
uniform sampler2D u_norm;       // view normal, .w = surface id (65535 = a mesh or nothing)
uniform sampler2D u_material;   // roughness, metallic, lit (see the march), the voxel size in mm
uniform sampler2D u_depth;
uniform sampler2D u_ssao;
uniform sampler2D u_shadow_map; // depth of the meshes seen from the sun

uniform ivec2 u_resolution;
uniform mat4  u_inv_mvp;
uniform mat4  u_mv;
uniform mat4  u_mvp;
uniform int   u_sample;
uniform vec3  u_sun_dir;        // towards the sun, world
uniform vec3  u_sun_color;
uniform float u_sun_size;       // tangent of the sun's angular radius
uniform vec3  u_zenith;
uniform vec3  u_horizon;
uniform vec3  u_ground;
uniform vec3  u_key;            // a soft light around the sun, seen in reflections
uniform float u_exposure;
uniform int   u_has_meshes;
uniform mat4  u_shadow_mvp;
uniform float u_shadow_bias;
uniform float u_shadow_texel;   // a texel of the shadow map in mm
uniform int   u_floor;          // 1 = shadows on an invisible floor
uniform float u_floor_z;
uniform vec4  u_scene;          // centre, radius of everything drawn
uniform int   u_row;            // the strip of the picture this dispatch lights begins here
#ifdef CLEAR
uniform int   u_clear_count;    // volumes light goes through, and which they are
#else
const int     u_clear_count = 0;    // the compiler leaves out everything about them
#endif
uniform int   u_clear[""" + str(MAX_CLEAR) + """];
""" + VOLUME_GLSL + """
const float PI = 3.14159265;

// ---- the sky ----------------------------------------------------------------------------
vec3 sky(vec3 d, float rough) {
    float soft = 0.02 + 0.5 * rough;
    vec3 above = mix(u_horizon, u_zenith, sqrt(clamp(d.z, 0.0, 1.0)));
    vec3 below = mix(u_horizon * 0.55, u_ground, smoothstep(0.0, 0.4, -d.z));
    vec3 c = mix(below, above, smoothstep(-soft, soft, d.z));
    float w = mix(0.10, 0.6, rough);
    c += u_key * mix(1.0, 0.25, rough) * smoothstep(1.0 - w, 1.0 - 0.6 * w, dot(d, u_sun_dir));
    // A dim strip light opposite, so that a metal shows an edge on its dark side.
    vec3 s = normalize(vec3(-u_sun_dir.y, u_sun_dir.x, 0.35));
    c += u_key * 0.35 * mix(1.0, 0.3, rough) * smoothstep(1.0 - 0.7 * w, 1.0 - 0.4 * w, dot(d, s));
    return c;
}

// The sky's light on a surface facing n, none of it hidden: about its cosine-weighted mean.
vec3 sky_light(vec3 n) {
    vec3 above = mix(u_horizon, u_zenith, 0.55);
    float t = 0.5 + 0.5 * n.z;
    return mix(u_ground, above, t * t * (3.0 - 2.0 * t)) + u_key * 0.12 * max(dot(n, u_sun_dir), 0.0);
}

// ---- random numbers ---------------------------------------------------------------------
bool g_turn;                    // this pixel's sample is one of every third
uint g_seed;
// Number k of this pixel and sample: a random start per pixel, then steps of the golden ratio
// family, which cover 0..1 far more evenly than independent numbers.
float rnd(uint k) {
    uvec3 h = mat_hash(uvec3(g_seed, k, 9176u));
    float step_ = fract(0.6180339887 + 0.1545084972 * float(k));
    if (k == 0u) step_ = 0.7548776662;
    if (k == 1u) step_ = 0.5698402910;
    return fract(float(h.x >> 8u) / 16777216.0 + step_ * float(u_sample));
}

void basis(vec3 n, out vec3 t, out vec3 b) {
    vec3 a = abs(n.z) < 0.99 ? vec3(0.0, 0.0, 1.0) : vec3(1.0, 0.0, 0.0);
    t = normalize(cross(a, n));
    b = cross(n, t);
}

vec3 cone_dir(vec3 axis, float size, vec2 u) {
    vec3 t, b;
    basis(axis, t, b);
    float r = size * sqrt(u.x), a = 2.0 * PI * u.y;
    return normalize(axis + t * r * cos(a) + b * r * sin(a));
}

vec3 cosine_dir(vec3 n, vec2 u) {
    vec3 t, b;
    basis(n, t, b);
    float r = sqrt(u.x), a = 2.0 * PI * u.y;
    return normalize(t * r * cos(a) + b * r * sin(a) + n * sqrt(max(1.0 - u.x, 0.0)));
}

// ---- rays -------------------------------------------------------------------------------
// Volumes a light ray can go through (glass, water) are listed in u_clear; a scene without any
// pays nothing for them.
bool in_clear(int v) {
    for (int i = 0; i < u_clear_count; ++i) if (u_clear[i] == v) return true;
    return false;
}
bool is_clear(uint fid) {
    if (!has_program(fid)) return false;
    vec4 o = u_mat[program_out(fid) + 4];
    return o.y > 0.0 || o.z >= 0.0;
}

// How far (ro, rd) goes inside field v before it comes out, at most t_max.
float trace_inside(int v, vec3 ro, vec3 rd, float t_max) {
    float vox = vol_voxel(v), div = max(u_vols[v].misc.x, 1.0);
    vec3 rol = to_local(v, ro), rdl = dir_to_local(v, rd);
    float t = 0.0, last = 0.0, step_ = 0.0;
    for (int i = 0; i < 128; ++i) {
        uint e; int cs; uint cso; float csg;
        float d = scene_sdf(v, ro + rd * t, e, cs, cso, csg);
        if (d >= 0.0) return max(t - step_ * d / max(d - last, 1e-9), 0.0);
        step_ = max(-d / div, 0.5 * vox);
        if (e >= INSIDE_BIT && e != PAGE_OUTSIDE && u_vols[v].cuts.y == 0u)
            step_ = max(step_, brick_exit(rol + t * rdl, rdl, u_vols[v].vmin_vox.xyz, vol_voxel_local(v), 0.0)
                               + 0.05 * vox);
        last = d;
        t += step_;
        if (t >= t_max) return t_max;
    }
    return t;
}

// What of the light gets from ro along rd past everything: 0 past something solid, about half
// past something clear.
float g_open = 1.0;             // the last answer
float open_way(vec3 ro, vec3 rd) {
    float open = 1.0;
    for (int v = 0; v < u_vol_count; ++v) {
        if (vol_is_overlay(v)) continue;
        vec3 o = ro;
        for (int k = 0; k < 4; ++k) {
            float t = trace_vol(v, o, rd, 1e9);
            if (t < 0.0) break;
            if (u_clear_count == 0 || !in_clear(v)) return 0.0;
            float vox = vol_voxel(v);
            o += rd * t;
            if (!is_clear(hit_id(v, o, sample_normal(v, o)))) return 0.0;
            open = 0.55;
            o += rd * vox;
            o += rd * (trace_inside(v, o, rd, 1e5) + 1.5 * vox);
        }
    }
    g_open = open;
    return open;
}

// 1 where the sun reaches p past the meshes, 0 where one is in the way.
float mesh_sun(vec3 p, vec2 jitter) {
    if (u_has_meshes == 0) return 1.0;
    vec4 c = u_shadow_mvp * vec4(p, 1.0);
    vec3 q = c.xyz * 0.5 + 0.5;
    if (any(lessThan(q, vec3(0.0))) || any(greaterThan(q, vec3(1.0)))) return 1.0;
    vec2 texel = 1.0 / vec2(textureSize(u_shadow_map, 0));
    float lit = 0.0;
    for (int i = 0; i < 4; ++i) {
        vec2 o = (vec2(float(i & 1), float(i >> 1)) - 0.5 + jitter) * 1.5 * texel;
        lit += (texture(u_shadow_map, q.xy + o).r + u_shadow_bias >= q.z) ? 0.25 : 0.0;
    }
    return lit;
}


// ---- clear shapes ----------------------------------------------------------------
float clear_ior(uint fid) { return u_mat[program_out(fid) + 4].w; }

// How much of each colour a millimetre of `fid`, coloured `color`, in volume v takes away.
vec3 clear_loss(int v, uint fid, vec3 color) {
    float depth = u_mat[program_out(fid) + 5].x * u_vols[v].misc.w;
    return (depth > 0.0) ? -log(clamp(color, vec3(0.002), vec3(1.0))) / depth : vec3(0.0);
}
bool clear_skin(uint fid) { return u_mat[program_out(fid) + 5].x <= 0.0; }     // coloured as it goes in

// The clear volume other than `but` that p lies in, or -1, and its surface id there.
int medium_at(vec3 p, int but, out uint fid) {
    fid = 65535u;
    for (int i = 0; i < u_clear_count; ++i) {
        int v = u_clear[i];
        if (v == but || vol_no_trace(v) || vol_is_overlay(v) || sample_sdf(v, p) > -0.75 * vol_voxel(v)) continue;
        fid = sparse_id(v, p);
        if (is_clear(fid)) return v;
    }
    fid = 65535u;
    return -1;
}

// The next surface along (ro, rd): the way out of `medium` (-1: air) or the way into another
// volume, whichever comes first. Two clear shapes may overlap, as water does with its glass:
// the one entered last counts. Returns the ray parameter, 1e9 for none.
float next_surface(vec3 ro, vec3 rd, int medium, bool clear_only, out int hit, out bool leaves) {
    float t = 1e9;
    hit = -1;
    leaves = false;
    if (medium >= 0) { t = trace_inside(medium, ro, rd, 1e5); hit = medium; leaves = true; }
    int n = clear_only ? u_clear_count : u_vol_count;
    for (int i = 0; i < n; ++i) {
        int v = clear_only ? u_clear[i] : i;
        if (v == medium || vol_is_overlay(v)) continue;
        if (medium >= 0 && sample_sdf(v, ro) < 0.5 * vol_voxel(v) && in_clear(v)) continue;     // in it already
        float th = trace_vol(v, ro, rd, t);
        if (th >= 0.0) { t = th; hit = v; leaves = false; }
    }
    return t;
}

// The share of light a clear surface reflects, `c` = the cosine on the way in, `eta` = the
// index before over the one behind. 1 = all of it.
float mirrors(float c, float eta) {
    float s2 = eta * eta * (1.0 - c * c);
    if (s2 >= 1.0) return 1.0;
    float ct = sqrt(1.0 - s2);
    float a = (eta * c - ct) / (eta * c + ct), b = (c - eta * ct) / (c + eta * ct);
    return 0.5 * (a * a + b * b);
}

// Where light that arrives at p along -d came from, outside every clear shape: the direction,
// zero when it gets lost, and what is left of it.
vec3 bend(vec3 p, vec3 d, int medium, uint fid, out vec3 left_) {
    float ior = (medium >= 0) ? clear_ior(fid) : 1.0;
    vec3 loss = vec3(0.0);
    left_ = vec3(1.0);
    bool first = medium >= 0;
    for (int i = 0; i < 6; ++i) {
        int hit; bool leaves;
        float t = next_surface(p, d, medium, true, hit, leaves);
        if (hit < 0) return d;
        vec3 q = p + d * t;
        vec3 n = sample_normal(hit, q);
        if (!leaves) q += d * clamp(sample_sdf(hit, q) / max(-dot(n, d), 0.2), 0.0, 2.0 * vol_voxel(hit));
        uint to_id = leaves ? 65535u : hit_id(hit, q, n);
        if (!leaves && !is_clear(to_id)) return d;              // the solid part of a mixed shape
        float vox = vol_voxel(hit);
        int next = leaves ? medium_at(q + d * 1.5 * vox, hit, to_id) : hit;
        // The colour, for the light on its way: the constant one, about the mean of a wired one.
        uint of = leaves ? fid : to_id;
        if (first || !leaves) {
            int out_at = program_out(of);
            vec3 color = u_mat[out_at + 1].xyz * u_fields[of].look.rgb;
            vec3 own = clear_loss(hit, of, color);
            if (first && leaves) loss = own;
            if (!leaves && clear_skin(of)) left_ *= color;
            if (medium >= 0) left_ *= exp(-loss * t);
            if (!leaves) loss = own;
        } else left_ *= exp(-loss * t);
        first = false;
        if (leaves) { n = -n; loss = vec3(0.0); }
        float to = (next >= 0) ? clear_ior(to_id) : 1.0, eta = ior / to;
        left_ *= 1.0 - mirrors(clamp(-dot(d, n), 0.0, 1.0), eta);
        vec3 r = refract(d, n, eta);
        if (dot(r, r) < 0.5) return vec3(0.0);
        d = r;
        p = q - n * 1.5 * vox;
        medium = next;
        fid = to_id;
        ior = to;
    }
    return d;
}

// Questions about light at a point, answered together at the end of `main` by one loop: what
// answers them is long, and the compiler copies it to every place that calls it.
const int ASK_SKY = 0;          // does the sky show in direction l
const int ASK_SUN = 1;          // does the sun; a plain shade behind clear shapes
const int ASK_FINE = 2;         // the sun, with the light that clear shapes gather
struct Ask { int kind; int sum; vec3 p; vec3 n; vec3 l; vec3 weight; };
Ask  g_asks[6];
int  g_ask_count = 0;
vec3 g_sums[3];                 // what the answers, times their weights, add up to

void ask(int kind, int sum, vec3 p, vec3 n, vec3 l, vec3 weight) {
    if (g_ask_count < 6 && max(weight.r, max(weight.g, weight.b)) > 1e-5)
        g_asks[g_ask_count++] = Ask(kind, sum, p, n, l, weight);
}

// The light at p (clear of its own voxels), facing n, from direction l past whatever is in the
// way. The shadow map of the meshes is read a texel or two off the surface, or the surface would
// shadow itself in stripes, the more the flatter the light falls on it.
// Light that is bent crowds together in some places and leaves others: `bend` is solved for the
// direction at p in which the sun shows, and how fast it turns with that direction says how
// crowded the light is there. Each sample starts at another direction, so folds, where the sun
// shows twice, fill in.
vec3 answer(int kind, vec3 p, vec3 n, vec3 l) {
    float s = 1.0;
    if (kind != ASK_SKY)
        s = mesh_sun(p + n * u_shadow_texel * (1.0 + 2.0 * (1.0 - max(dot(n, l), 0.0))),
                     (u_sample == 0) ? vec2(0.0) : vec2(rnd(2u), rnd(3u)) - 0.5);
    if (s > 0.0) s *= open_way(p, l);
    if (s <= 0.0 || kind != ASK_FINE || u_clear_count == 0 || u_sample == 0) return vec3(s);
    uint fid;
    int medium = medium_at(p, -1, fid);
    if (medium < 0 && g_open > 0.99) return vec3(s);
    // It costs much and changes little from sample to sample: every third one, three times over.
    if (!g_turn) return vec3(0.0);
    s *= 3.0 / 0.55;
    vec3 tx, ty;
    basis(l, tx, ty);
    vec3 u = vec3(mat_hash(uvec3(g_seed, uint(u_sample), 5501u)) >> 8u) / 16777216.0;
    vec2 x = 0.45 * sqrt(u.x) * vec2(cos(6.2831853 * u.y), sin(6.2831853 * u.y));
    // Newton's method; two probes beside x give the slopes (a, b), and after a step the same
    // slopes, put right by what the step did, serve again (Broyden). The slopes at the end are
    // probed anew: the answer is in them. One `bend` in the text: it is inlined.
    const float D = 0.012;
    vec3 left_ = vec3(0.0);
    vec2 f = vec2(1.0), a = vec2(1.0, 0.0), b = vec2(0.0, 1.0), moved = vec2(0.0);
    float det = 1.0;
    int probe = 0;                              // 0 = at x, 1 and 2 = beside it
    bool slopes = false, found = false, done = false;
    for (int i = 0; i < 11 && !done; ++i) {
        vec2 y = x + D * vec2(probe == 1, probe == 2);
        vec3 w, o = bend(p, normalize(l + tx * y.x + ty * y.y), medium, fid, w);
        float along = dot(o, l);
        if (along <= 0.05) {
            if (i > 3 || probe > 0) return vec3(0.0);
            x *= 0.4;
            slopes = false;
            continue;
        }
        vec2 g = vec2(dot(o, tx), dot(o, ty)) / along;
        if (probe == 0) {
            if (slopes) {
                vec2 off = (g - f - a * moved.x - b * moved.y) / max(dot(moved, moved), 1e-9);
                a += off * moved.x;
                b += off * moved.y;
            }
            f = g;
            left_ = w;
            found = dot(f, f) < 6e-5;
            if (found || !slopes) { probe = 1; continue; }
        } else if (probe == 1) { a = (g - f) / D; probe = 2; continue; }
        else { b = (g - f) / D; probe = 0; slopes = true; }
        det = a.x * b.y - a.y * b.x;
        if (found) { done = true; break; }
        moved = -vec2(b.y * f.x - b.x * f.y, a.x * f.y - a.y * f.x) / ((abs(det) > 1e-3) ? det : 1e-3);
        moved *= min(1.0, 0.35 / max(length(moved), 1e-6));
        x += moved;
        if (dot(x, x) > 4.0) return vec3(0.0);
    }
    if (!done) return vec3(0.0);
    float ior = (medium >= 0) ? clear_ior(fid) : 1.0;
    return s * left_ * min(ior * ior / max(abs(det), 0.02), 14.0);
}

vec3 ggx_half(vec3 n, float a, vec2 u) {
    vec3 t, b;
    basis(n, t, b);
    float ct = sqrt((1.0 - u.x) / (1.0 + (a * a - 1.0) * u.x)), st = sqrt(max(1.0 - ct * ct, 0.0));
    return normalize(t * st * cos(2.0 * PI * u.y) + b * st * sin(2.0 * PI * u.y) + n * ct);
}

vec3 random3(uint k) {
    return vec3(mat_hash(uvec3(g_seed, uint(u_sample), k)) >> 8u) / 16777216.0;
}

// A mesh a ray meets, found in the picture: the ray is walked across it. Returns the ray
// parameter, or -1, and the pixel.
float trace_picture(vec3 ro, vec3 rd, float t_max, out ivec2 at) {
    at = ivec2(0);
    float far = min(t_max, 2.0 * u_scene.w);
    float t0 = 0.0;
    for (int i = 1; i <= 40; ++i) {
        float t = far * pow((float(i) - 0.5 + rnd(20u)) / 40.0, 2.0);
        vec4 vp = u_mv * vec4(ro + rd * t, 1.0);
        vec4 c = u_mvp * vec4(ro + rd * t, 1.0);
        if (c.w <= 0.0) return -1.0;
        vec2 uv = c.xy / c.w * 0.5 + 0.5;
        if (any(lessThan(uv, vec2(0.0))) || any(greaterThanEqual(uv, vec2(1.0)))) return -1.0;
        ivec2 px = ivec2(uv * vec2(u_resolution));
        vec4 m = texelFetch(u_material, px, 0);
        if (m.z > 1.5 && m.z < 2.5) {                           // 2 = a mesh's pixel
            float gap = texelFetch(u_pos, px, 0).z - vp.z;      // > 0: the ray is behind it
            if (gap > 0.0 && gap < 1.5 * (t - t0) + 0.5) { at = px; return t; }
        }
        t0 = t;
    }
    return -1.0;
}

// Light arriving at ro from direction rd. The ray goes on through clear shapes and off
// mirrors; the first dull surface ends it. In the steady picture nothing is random: it goes
// through whatever it can go through. The sun where it ends is asked for, times `share`.
vec3 radiance(vec3 ro, vec3 rd, float rough, float px, vec3 share) {
    vec3 sum = vec3(0.0), w = vec3(1.0), loss = vec3(0.0);
    float ior = 1.0, start_rough = rough;
    int medium = -1;
    for (int i = 0; i < 10; ++i) {
        if (max(w.r, max(w.g, w.b)) < 0.01) return sum;
        int hit; bool leaves;
        float t = next_surface(ro, rd, medium, false, hit, leaves);
        w *= exp(-loss * min(t, 1e5));
        if (u_has_meshes != 0 && medium < 0) {
            ivec2 at;
            float tm = trace_picture(ro, rd, t, at);
            if (tm >= 0.0) {
                vec3 mn = transpose(mat3(u_mv)) * texelFetch(u_norm, at, 0).xyz;
                return sum + w * texelFetch(u_color, at, 0).rgb
                     * (sky_light(mn) + u_sun_color * max(dot(mn, u_sun_dir), 0.0) / PI
                                      * mesh_sun(ro + rd * tm, vec2(0.0)));
            }
        }
        if (hit < 0) return sum + w * sky(rd, rough);
        vec3 p = ro + rd * t, n = sample_normal(hit, p);
        float vox = vol_voxel(hit);
        if (!leaves && u_clear_count > 0) {             // onto the surface: a bend shows every ripple
            p += rd * clamp(sample_sdf(hit, p) / max(-dot(n, rd), 0.2), 0.0, 2.0 * vox);
            n = sample_normal(hit, p);
        }
        vec3 flat_n = n, u = random3(6007u + uint(i));
        uint fid = hit_id(hit, p, n);
        g_bumps = start_rough < 0.35;
        MatLook m = surface_look(hit, p, n, fid, px + 0.02 * t);
        sum += w * m.emission;
        if (m.transmission > ((u_sample == 0) ? 0.5 : u.z) && is_clear(fid)) {
            if (leaves) { n = -n; flat_n = -flat_n; }
            vec3 h = (u_sample > 0 && m.roughness > 0.03) ? ggx_half(n, m.roughness * m.roughness, u.xy) : n;
            if (dot(h, rd) > -1e-3) h = normalize(h - rd * (dot(h, rd) + 1e-3));
            uint to_id = fid;
            int next = leaves ? medium_at(p + rd * 1.5 * vox, hit, to_id) : hit;
            float to = (next >= 0) ? clear_ior(to_id) : 1.0;
            float back = mirrors(clamp(-dot(rd, h), 0.0, 1.0), ior / to);
            bool turns = (u_sample == 0) ? back > 0.999 : random3(6107u + uint(i)).x < back;
            if (turns) {
                rd = reflect(rd, h);
                if (dot(rd, flat_n) < 0.0) rd = reflect(rd, flat_n);
                ro = p + flat_n * 1.5 * vox;
            } else {
                rd = refract(rd, h, ior / to);
                ro = p - flat_n * 1.5 * vox;
                if (!leaves && clear_skin(fid)) w *= m.color;
                medium = next;
                ior = to;
                // Out of one shape into another it overlaps: that one's constant colour will do.
                loss = (next < 0) ? vec3(0.0)
                     : clear_loss(next, to_id, leaves ? u_mat[program_out(to_id) + 1].xyz : m.color);
            }
            rough = max(rough, m.roughness);
            continue;
        }
        if (u_sample > 0 && i < 4 && m.metallic > 0.5 && m.roughness < 0.5 && !leaves) {
            vec3 h = ggx_half(n, max(m.roughness * m.roughness, 1e-3), u.xy);
            rd = reflect(rd, h);
            if (dot(rd, flat_n) <= 0.0) return sum;
            w *= m.color;
            ro = p + flat_n * 1.5 * vox;
            rough = max(rough, m.roughness);
            continue;
        }
        ask(start_rough < 0.35 ? ASK_FINE : ASK_SUN, 1, p + flat_n * 1.5 * vox, flat_n, u_sun_dir,
            share * w * m.color * u_sun_color * max(dot(n, u_sun_dir), 0.0) / PI);
        // A second bounce is not traced: about half of the sky's light is still there.
        return sum + w * m.color * 0.6 * sky_light(n);
    }
    return sum + w * sky_light(rd);
}

// ---- the surface ------------------------------------------------------------------------
vec3 fresnel(vec3 f0, float c) { return f0 + (1.0 - f0) * pow(clamp(1.0 - c, 0.0, 1.0), 5.0); }

float g1(float nx, float a) { float k = a * a; return 2.0 * nx / (nx + sqrt(k + (1.0 - k) * nx * nx)); }

// The sun's reflected light over the sun's colour: diffuse and highlight.
vec3 sun_shade(vec3 n, vec3 v, vec3 l, vec3 albedo, float a, float metal, vec3 f0) {
    float nl = dot(n, l);
    if (nl <= 0.0) return vec3(0.0);
    vec3  h  = normalize(l + v);
    float nv = max(dot(n, v), 1e-3), nh = max(dot(n, h), 0.0);
    float a2 = max(a * a, 1e-3);
    float d  = nh * nh * (a2 - 1.0) + 1.0;
    vec3  f  = fresnel(f0, max(dot(h, v), 0.0));
    float spec = a2 / (PI * d * d) * g1(nl, a) * g1(nv, a) / (4.0 * nl * nv);
    return ((1.0 - f) * (1.0 - metal) * albedo / PI + f * min(spec, 30.0)) * nl;
}

// ---- light inside the shape --------------------------------------------------------
// How far (ro, rd) goes inside field v before it leaves, at most t_max; `left` says it left.
float inside_length(int v, vec3 ro, vec3 rd, float t_max, out bool left) {
    float t = 0.0, least = max(t_max / 12.0, 1e-5);
    left = false;
    for (int i = 0; i < 13; ++i) {
        float d = sample_sdf(v, ro + rd * t);
        if (d > 0.0) { left = true; return t; }
        if (t >= t_max) break;
        t = min(t + max(-d, least), t_max);
    }
    return t_max;
}

vec3 walk_random(uint k) { return random3(4177u + k); }

// Light that goes in at p, is scattered about and comes out again: a random walk through the
// shape, so thin parts let light through and edges soften by themselves. Gives where and how it
// leaves (`q`, `qn`) and its colour, which stands in for the base colour. A step's length is
// drawn for one of the three colours and weighed for all of them. `radius` is how far each
// colour travels; `color` the base colour the many bounces add up to (Chiang and others, 2016).
vec3 light_walk(int v, vec3 p, vec3 n, vec3 color, vec3 radius, float vox, out vec3 q, out vec3 qn) {
    vec3 A = clamp(color, 0.0, 0.98);
    vec3 again = 1.0 - exp(A * (-5.09406 + A * (2.61188 - 4.31805 * A)));
    vec3 sigma = 1.0 / radius;
    vec3 c = vec3(1.0), u = walk_random(0u);
    // Just inside. A walk that began outside would leave at once, as white as the light.
    q = p;
    for (int i = 0; i < 3; ++i) q -= n * (sample_sdf(v, q) + 0.1 * vox);
    vec3 d = -cosine_dir(n, u.xy);
    bool left = false;
    for (uint i = 1u; i <= 32u && !left; ++i) {
        u = walk_random(2u * i);
        // The colour is drawn by the light each still has: drawn evenly, a few walks would
        // carry most of the light, which shows as coloured speckle.
        vec3 share = c * again;
        share /= max(share.r + share.g + share.b, 1e-20);
        int pick = (u.x < share.r) ? 0 : (u.x < share.r + share.g) ? 1 : 2;
        float t = inside_length(v, q, d, -log(1.0 - u.y) / sigma[pick], left);
        vec3 w = exp(-sigma * t);
        if (!left) w *= sigma;
        c *= (left ? vec3(1.0) : again) * w / max(dot(w, share), 1e-20);
        q += d * t;
        float z = 1.0 - 2.0 * u.z, a = 2.0 * PI * walk_random(2u * i + 1u).x;
        d = vec3(sqrt(max(1.0 - z * z, 0.0)) * vec2(cos(a), sin(a)), z);
        if (max(c.r, max(c.g, c.b)) < 0.01) { c = vec3(0.0); break; }
    }
    if (!left) q = p;                           // still inside: as if it left where it came in
    qn = sample_normal(v, q);
    q -= qn * sample_sdf(v, q);
    return min(c, vec3(4.0));
}

// Karis' fit of the environment part of a GGX surface.
vec3 env_brdf(vec3 f0, float rough, float nv) {
    vec4 r = rough * vec4(-1.0, -0.0275, -0.572, 0.022) + vec4(1.0, 0.0425, 1.04, -0.04);
    float a = min(r.x * r.x, exp2(-9.28 * nv)) * r.x + r.y;
    vec2 ab = vec2(-1.04, 1.04) * a + r.zw;
    return f0 * ab.x + ab.y;
}

// Colours stay the colours that were picked; only what would be brighter than 0.76 rolls off,
// towards white (the shoulder of the Khronos "PBR neutral" curve; its toe, which takes the
// sheen of a dielectric off again, made dark wood too red).
vec3 tone_map(vec3 c) {
    c *= u_exposure;
    float peak = max(c.r, max(c.g, c.b));
    const float start = 0.76, d = 0.24;
    if (peak < start) return c;
    float p = 1.0 - d * d / (peak + d - start);
    c *= p / peak;
    float g = 1.0 - 1.0 / (0.15 * (peak - p) + 1.0);
    return mix(c, vec3(p), g);
}

// The running mean of a pixel's random samples; the steady picture fades into it.
vec4 settle(ivec2 px, vec4 steady, vec4 sampled) {
    if (u_sample == 0) return steady;
    vec4 mean = (u_sample == 1) ? sampled
              : mix(imageLoad(img_accum, px), sampled, 1.0 / float(u_sample));
    imageStore(img_accum, px, mean);
    return mix(steady, mean, clamp(float(u_sample) / 12.0, 0.0, 1.0));
}

void answer_all() {
    g_sums[0] = g_sums[1] = g_sums[2] = vec3(0.0);
    for (int i = 0; i < g_ask_count; ++i) {
        Ask q = g_asks[i];
        // Capped, or a few bright finds would stand out as dots for hundreds of samples.
        g_sums[q.sum] += min(q.weight * answer(q.kind, q.p, q.n, q.l), vec3(9.0));
    }
}

// The invisible floor. It asks for its shadow: sum 0 is the steady one, 1 the sample's. `p` is
// where it is and the result how strongly it shows, 0 for not at all. `open_sky` is the sky's
// share of the light, which the steady sum asks nothing about: left out, all the floor is dark.
float ask_floor(vec3 ro, vec3 rd, out vec3 p, out float open_sky) {
    p = vec3(0.0);
    open_sky = 0.0;
    if (rd.z > -1e-4) return 0.0;               // seen from below there is no floor
    float t = (u_floor_z - ro.z) / rd.z;
    p = ro + rd * t;
    float fade = 1.0 - smoothstep(1.5, 4.0, length(p.xy - u_scene.xy) / max(u_scene.w, 1e-3));
    if (t <= 0.0 || fade <= 0.0) return 0.0;
    p.z += 1e-3 * u_scene.w;
    float sun = dot(u_sun_color, vec3(0.333)) * max(u_sun_dir.z, 0.0) / PI;
    float amb = dot(sky_light(vec3(0.0, 0.0, 1.0)), vec3(0.333));
    const vec3 up = vec3(0.0, 0.0, 1.0);
    vec3 s = vec3(sun / (sun + amb)), o = vec3(1.0) - s;
    open_sky = o.x;
    if (u_sample < 12) ask(ASK_SUN, 0, p, up, u_sun_dir, s);
    if (u_sample > 0) {
        ask(ASK_SUN, 1, p, up, cone_dir(u_sun_dir, u_sun_size, vec2(rnd(0u), rnd(1u))), s);
        ask(ASK_SKY, 1, p, up, cosine_dir(up, vec2(rnd(4u), rnd(5u))), o);
    }
    return fade;
}

// The surface in pixel px, but for what it asks: the steady picture's part goes with sum 0, this
// sample's (`c`) with sum 1. True when light goes through it: it has no steady picture of its own.
bool light_surface(ivec2 px, vec2 uv, vec3 rd, vec4 col, vec4 mat, out vec3 steady, out vec3 c) {
    vec4 q4 =u_inv_mvp * vec4(uv, texelFetch(u_depth, px, 0).r * 2.0 - 1.0, 1.0);
    vec3 p = q4.xyz / q4.w;
    vec3 v = -rd;
    vec3 n = normalize(transpose(mat3(u_mv)) * texelFetch(u_norm, px, 0).xyz);
    float nv = dot(n, v);
    if (nv < 1e-3) { n = normalize(n + v * (1e-3 - nv)); nv = 1e-3; }

    vec3  albedo = col.rgb, glow = vec3(0.0);
    if (mat.z > 2.5) { glow = col.rgb; albedo = vec3(0.03); }       // 3 = a spot that glows
    float rough = clamp(mat.x, 0.03, 1.0), metal = mat.y, a = rough * rough;
    vec3  f0 = mix(vec3(0.04), albedo, metal);
    vec3  o = p + n * 1.5 * mat.w;
    float ssao = texelFetch(u_ssao, px, 0).r;

    // Light inside: how much of the diffuse part, in which field, and how far it travels (mm).
    float inner = (mat.z < 1.5) ? clamp((mat.z - 1.0) / 0.4, 0.0, 1.0) : 0.0;
    uint  fid = uint(texelFetch(u_norm, px, 0).w + 0.5);
    int   body = -1;
    vec3  radius = vec3(1.0);
    if (inner > 0.002 && has_program(fid)) {
        float near = 1e30;
        for (int i = 0; i < u_vol_count; ++i) {
            if (vol_is_overlay(i) || vol_no_trace(i)) continue;
            float d = abs(sample_sdf(i, p));
            if (d < near) { near = d; body = i; }
        }
    }
    if (body < 0) inner = 0.0;
    else radius = max(u_mat[program_out(fid) + 3].xyz * u_vols[body].misc.w, vec3(1e-4));

    bool clear = u_clear_count > 0 && mat.z < 1.9 && is_clear(fid);
    steady = c = vec3(0.0);
    if (mat.z < 1.9 && has_program(fid)) {
        int lamp = program_out(fid);
        if (u_mat[lamp + 5].z < 0.0) glow = u_mat[lamp + 5].w * u_mat[lamp + 6].xyz;
    }
    if (u_sample < 12 && !clear) {
        float nl = dot(n, u_sun_dir);
        vec3 from = o, within = vec3(0.0);
        if (inner > 0.0) {
            // Without random rays: the sun weakened by the way through the shape to here.
            bool left;
            vec3 q = p - n * (sample_sdf(body, p) + 0.1 * mat.w);
            float t = inside_length(body, q, u_sun_dir, 5.0 * max(radius.r, max(radius.g, radius.b)), left);
            vec3 through = exp(-0.5 * t / radius);      // scattered light gets further than a ray
            // What comes straight through a thin wall has hardly met the colour.
            vec3 tone = mix(albedo, vec3(1.0), 0.5 * through * clamp(-2.0 * nl, 0.0, 1.0));
            within = inner * (1.0 - metal) * tone / PI * (0.25 + 0.75 * abs(nl)) * through;
            if (nl <= 0.0) from = q + u_sun_dir * (t + 2.0 * mat.w);
        }
        if (nl > 0.0 || inner > 0.0)
            ask(ASK_SUN, 0, from, nl > 0.0 ? n : u_sun_dir, u_sun_dir,
                u_sun_color * (within + sun_shade(n, v, u_sun_dir, albedo * (1.0 - inner), a, metal, f0)));
        vec3 e = env_brdf(f0, rough, nv);
        steady = glow + ssao * (sky_light(n) * albedo * (1.0 - metal) * (1.0 - e) + sky(reflect(-v, n), rough) * e);
    }
    // Up to two rays on from here. `radiance` is called once in the text: it is inlined.
    vec3 from_[2], along_[2], share_[2];
    float rough_[2], px_[2];
    int rays = 0;
    if (clear) {
        // The ray starts over just before the surface, so it takes the bend there like any other.
        from_[0] = p - rd * 3.0 * mat.w; along_[0] = rd; share_[0] = vec3(1.0); rough_[0] = 0.0; px_[0] = 0.05;
        rays = 1;
        vec3 l = (u_sample == 0) ? u_sun_dir : cone_dir(u_sun_dir, u_sun_size, vec2(rnd(0u), rnd(1u)));
        if (dot(n, l) > 0.0)
            ask(ASK_SUN, 1, o, n, l, u_sun_color * sun_shade(n, v, l, vec3(0.0), a, 0.0, vec3(0.04)));
        if (u_sample == 0) {
            float back = mirrors(nv, 1.0 / clear_ior(fid));
            c += back * sky(reflect(rd, n), rough);
            share_[0] = vec3(1.0 - back);
        }
    } else if (u_sample > 0) {
        vec3 l = cone_dir(u_sun_dir, u_sun_size, vec2(rnd(0u), rnd(1u)));
        float hidden = (u_has_meshes != 0) ? ssao : 1.0;    // meshes are in no volume
        // The diffuse light of this sample leaves at `q`: here, or where a walk inside ends.
        bool walks = rnd(8u) < inner;
        vec3 q = o, qn = n, w_d = (1.0 - fresnel(f0, nv)) * (1.0 - metal) * albedo * hidden;
        if (walks) {
            w_d = (1.0 - fresnel(f0, nv)) * (1.0 - metal)
                * light_walk(body, p, n, albedo, radius, mat.w, q, qn);
            q += qn * 1.5 * mat.w;
        }
        c = glow;
        if (dot(n, l) > 0.0)
            ask(ASK_FINE, 1, o, n, l, u_sun_color * sun_shade(n, v, l, walks ? vec3(0.0) : albedo, a, metal, f0));
        if (walks && dot(qn, l) > 0.0) ask(ASK_FINE, 1, q, qn, l, u_sun_color * w_d * dot(qn, l) / PI);
        // The highlight's half vector, by the GGX distribution; the diffuse light by cosine.
        vec3 h = ggx_half(n, a, vec2(rnd(6u), rnd(7u)));
        vec3 r = reflect(-v, h);
        float nl = dot(n, r), vh = max(dot(v, h), 1e-4), nh = max(dot(n, h), 1e-4);
        vec3 f = fresnel(f0, vh);
        if (nl > 0.0) {
            share_[rays] = f * g1(nl, a) * g1(nv, a) * vh / (nv * nh) * mix(hidden, 1.0, 0.5);
            from_[rays] = o; along_[rays] = r; rough_[rays] = rough; px_[rays++] = 0.1;
        }
        if (metal < 0.99) {
            share_[rays] = w_d;
            from_[rays] = q; along_[rays] = cosine_dir(qn, vec2(rnd(4u), rnd(5u)));
            rough_[rays] = 0.6; px_[rays++] = 0.5;
        }
    }
    for (int k = 0; k < rays; ++k)
        c += min(share_[k] * radiance(from_[k], along_[k], rough_[k], px_[k], share_[k]), vec3(8.0));
    return clear;
}

void main() {
    ivec2 px = ivec2(gl_GlobalInvocationID.xy) + ivec2(0, u_row);
    if (px.x >= u_resolution.x || px.y >= u_resolution.y) return;
    ivec2 tile = px / 8;                        // whole tiles: a lone idle pixel saves nothing
    g_turn = (tile.x + 2 * tile.y + u_sample) % 3 == 0;
    g_leave = 1.0;      // more lets light into grooves thinner than a voxel, less darkens corners
    g_seed = uint(px.y) * 65536u + uint(px.x);
    vec4 col = texelFetch(u_color, px, 0);
    vec4 mat = texelFetch(u_material, px, 0);
    vec2 uv = (vec2(px) + 0.5) / vec2(u_resolution) * 2.0 - 1.0;
    vec4 a4 = u_inv_mvp * vec4(uv, -1.0, 1.0), b4 = u_inv_mvp * vec4(uv, 1.0, 1.0);
    vec3 ro = a4.xyz / a4.w;
    vec3 rd = normalize(b4.xyz / b4.w - ro);

    bool surface = mat.z > 0.5, clear = false;  // else nothing, a ghost, glass, or a readout
    vec3 steady, c, floor_at;
    float fade = 0.0, open_sky = 0.0;
    if (surface) clear = light_surface(px, uv, rd, col, mat, steady, c);
    else {
        imageStore(img_lit, px, col);
        if (col.a < 0.2 && u_floor != 0) fade = ask_floor(ro, rd, floor_at, open_sky);
        if (fade <= 0.0) return;
    }
    answer_all();
    if (surface) {
        steady += g_sums[0];
        c += g_sums[1];
        if (clear && u_sample == 0) steady = c;
        vec4 now = settle(px, vec4(steady, 1.0), vec4(c, 1.0));
        // Through glass the steady picture differs too much from the settled one to fade over.
        if (clear && u_sample > 0) now = imageLoad(img_accum, px);
        imageStore(img_lit, px, vec4(tone_map(now.rgb), col.a));
        return;
    }
    vec2 dark = clamp(1.0 - vec2(g_sums[0].x + open_sky, g_sums[1].x), 0.0, 1.0);
    float a = settle(px, vec4(vec3(0.0), dark.x), vec4(vec3(0.0), dark.y)).a * fade * 0.85;
    vec4 q = u_mvp * vec4(floor_at, 1.0);
    imageStore(img_overlay_color, px, vec4(vec3(0.0), a));
    imageStore(img_overlay_depth, px, vec4(q.z / q.w * 0.5 + 0.5, 0.0, 0.0, 0.0));
}
"""

#: The lighting pass for a scene with nothing light goes through, and for one with glass or water,
#: which is longer to compile and to run.
LIT_SRC = LONG_SHADER + _LIT
LIT_CLEAR_SRC = LONG_SHADER + "#define CLEAR\n" + _LIT

#: Ordinary FreeCAD geometry, in world millimetres: position, normal, colour, material.
MESH_VERT = """#version 430
layout(location = 0) in vec3 a_pos;
layout(location = 1) in vec3 a_norm;
layout(location = 6) in vec3 a_color;
layout(location = 7) in vec2 a_material;        // roughness, metallic
out vec2 v_material;
uniform mat4 u_mv;
uniform mat4 u_proj;
out vec3 v_pos;
out vec3 v_norm;
out vec3 v_color;
void main() {
    vec4 p = u_mv * vec4(a_pos, 1.0);
    v_pos = p.xyz;
    v_norm = mat3(u_mv) * a_norm;
    v_color = a_color;
    v_material = a_material;
    gl_Position = u_proj * p;
}
"""

MESH_FRAG = """#version 430
in vec3 v_pos;
in vec3 v_norm;
in vec3 v_color;
in vec2 v_material;
layout(location = 0) out vec4 o_color;
layout(location = 1) out vec4 o_pos;
layout(location = 2) out vec4 o_norm;
layout(location = 3) out vec4 o_material;
uniform mat4 u_proj;
void main() {
    vec3 n = normalize(v_norm);
    // A face seen from behind is lit from the side it is seen from.
    vec3 to_eye = (u_proj[3][3] > 0.5) ? vec3(0.0, 0.0, 1.0) : -v_pos;
    if (dot(n, to_eye) < 0.0) n = -n;
    o_color = vec4(v_color, 1.0);
    o_pos = vec4(v_pos, 1.0);
    o_norm = vec4(n, 65535.0);
    o_material = vec4(v_material, 2.0, 0.05);
}
"""

SHADOW_VERT = """#version 430
layout(location = 0) in vec3 a_pos;
uniform mat4 u_shadow_mvp;
void main() { gl_Position = u_shadow_mvp * vec4(a_pos, 1.0); }
"""
SHADOW_FRAG = """#version 430
void main() {}
"""

#: Puts a mesh's pixel into the march's G-buffer wherever it is nearer than the field there.
MERGE_SRC = """#version 430
layout(local_size_x = 8, local_size_y = 8) in;
layout(rgba16f, binding = 0) writeonly uniform image2D img_color;
layout(rgba32f, binding = 1) writeonly uniform image2D img_vspos;
layout(rgba32f, binding = 2) writeonly uniform image2D img_vsnorm;
layout(r32f,    binding = 3) uniform image2D img_depth;
layout(rgba16f, binding = 4) writeonly uniform image2D img_material;
uniform sampler2D u_color;
uniform sampler2D u_pos;
uniform sampler2D u_norm;
uniform sampler2D u_material;
uniform sampler2D u_mesh_depth;
uniform ivec2 u_resolution;
void main() {
    ivec2 px = ivec2(gl_GlobalInvocationID.xy);
    if (px.x >= u_resolution.x || px.y >= u_resolution.y) return;
    float d = texelFetch(u_mesh_depth, px, 0).r;
    if (d >= 1.0 || d > imageLoad(img_depth, px).r) return;
    imageStore(img_color,    px, texelFetch(u_color, px, 0));
    imageStore(img_vspos,    px, texelFetch(u_pos, px, 0));
    imageStore(img_vsnorm,   px, texelFetch(u_norm, px, 0));
    imageStore(img_material, px, texelFetch(u_material, px, 0));
    imageStore(img_depth,    px, vec4(d, 0.0, 0.0, 0.0));
}
"""
