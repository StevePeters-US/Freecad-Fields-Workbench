# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/sdf/glsl_compiler.py

Assembles a compiled SDF field tree into a complete GLSL shader source.
The compiler does NOT contain primitive-specific GLSL — every primitive
registers its own helper bodies via `ctx.add_custom_helper(name, body)`.
"""

import re
import uuid


def _glsl_ident(text):
    """Legal GLSL identifier text: GLSL reserves any name containing '__' (error C7528)."""
    return re.sub(r"_{2,}", "_", re.sub(r"[^A-Za-z0-9_]", "_", str(text)))


class GlslContext:
    """Collects uniforms and helper functions during SDF→GLSL compilation."""

    def __init__(self, prefix=None):
        self._uniforms = []          # [(name, glsl_type, value)]
        self._counter = 0
        self._surface_ids = {}       # surface id → its uniform's name
        self.ids_asked = []             # every id `surface_id` was asked for, in order
        self._custom_helpers = {}    # name → GLSL function body string (insertion-ordered)
        self._helper_counter = 0
        self._sampler2d_names = []   # sampler2D uniform names (bound by renderer, not set_uniforms_from_ctx)
        self._sampler2d_paths = {}   # name → image_path
        self._sampler2d_data = {}    # name → np.ndarray
        self._sampler3d_names = []   # sampler3D uniform names (bound by renderer, not set_uniforms_from_ctx)
        self._sampler3d_providers = {} # name → provider object providing texture3d_data()
        self._sampler3d_uniforms = {}  # sampler name -> {suffix: uniform name}
        self._ssbo_names = []        # SSBO buffer names (bound by renderer/evaluator, not set_uniforms_from_ctx)
        if prefix is None:
            self._prefix = f"u_{uuid.uuid4().hex[:8]}_"
        else:
            self._prefix = f"u_{_glsl_ident(prefix).strip('_')}_"

    @property
    def prefix(self) -> str:
        return self._prefix

    def get_unique_name(self, base_name: str) -> str:
        name = f"{self._prefix}{_glsl_ident(base_name).strip('_')}_{self._helper_counter}"
        self._helper_counter += 1
        return name

    def uniform(self, glsl_type, value, name=None):
        if name is None:
            name = f"{self._prefix}{self._counter}"
        else:
            # The hint is a readability aid, not an identity. One context compiles a
            # whole field tree, so two fields of the same class asking for "vsize"
            # must not collide -- that is a shader-wide redefinition error.
            name = f"{self._prefix}{_glsl_ident(name).strip('_')}_{self._counter}"
        self._counter += 1
        self._uniforms.append((name, glsl_type, value))
        return name

    def surface_id(self, sid) -> str:
        """The GLSL uint expression of surface id `sid`: a uniform, one per distinct id, so two
        parts that differ in their ids only compile to the same text and share a program.
        The unset id stays a literal (`fld_smin` and friends test for it)."""
        sid = int(sid)
        if sid == 65535:
            return "65535u"
        self.ids_asked.append(sid)
        if sid not in self._surface_ids:
            self._surface_ids[sid] = self.uniform("uint", sid)
        return self._surface_ids[sid]

    def sampler2d(self, hint: str, image_path: str = "") -> str:
        """Register a sampler2D uniform with a file path. The renderer binds the texture each frame."""
        name = self.get_unique_name(hint)
        self._sampler2d_names.append(name)
        self._sampler2d_paths[name] = image_path
        return name

    def sampler2d_data(self, hint: str, array) -> str:
        """Register a sampler2D uniform with an in-memory numpy array. The renderer binds the texture each frame."""
        name = self.get_unique_name(hint)
        self._sampler2d_names.append(name)
        self._sampler2d_data[name] = array
        return name

    @property
    def sampler2d_names(self):
        return list(self._sampler2d_names)

    @property
    def sampler2d_paths(self):
        return dict(self._sampler2d_paths)

    @property
    def sampler2d_data_map(self):
        return dict(self._sampler2d_data)

    def sampler3d(self, hint: str, provider=None) -> str:
        """Register a sampler3D uniform. The renderer binds the texture each frame.

        `provider` is the object that supplies the texture data -- normally the field
        itself. It must implement `texture3d_data()`. Registering without
        a provider means nothing will bind the sampler, which reads as a silently
        black texture rather than an error, so pass one.
        """
        name = self.get_unique_name(hint)
        self._sampler3d_names.append(name)
        if provider is not None:
            self._sampler3d_providers[name] = provider
        return name

    @property
    def sampler3d_names(self):
        return list(self._sampler3d_names)

    @property
    def sampler3d_providers(self):
        """sampler name -> provider object, for the samplers that declared one."""
        return dict(self._sampler3d_providers)

    def sampler3d_uniform(self, sampler_name, suffix, uniform_name):
        """Bind one uniform to one sampler3D, so the renderer can set it per-frame.

        `suffix` is the key the provider's texture3d_data()["uniforms"] uses. Names are
        NOT matched, because one context compiles a whole tree and two
        fields of the same class register the same suffix.
        """
        self._sampler3d_uniforms.setdefault(sampler_name, {})[suffix] = uniform_name

    @property
    def sampler3d_uniforms(self):
        """sampler name -> {suffix: uniform name}."""
        return {k: dict(v) for k, v in self._sampler3d_uniforms.items()}

    def ssbo(self, hint: str, field, struct_type: str = "FaceRecord") -> str:
        """Register a Shader Storage Buffer Object name. The renderer binds the buffer."""
        name = self.get_unique_name(hint)
        self._ssbo_names.append(name)
        if not hasattr(self, "_ssbo_fields"):
            self._ssbo_fields = {}
        self._ssbo_fields[name] = field
        if not hasattr(self, "_ssbo_types"):
            self._ssbo_types = {}
        self._ssbo_types[name] = struct_type
        return name

    @property
    def ssbo_names(self):
        return list(self._ssbo_names)

    @property
    def ssbo_fields(self):
        return dict(getattr(self, "_ssbo_fields", {}))

    def add_custom_helper(self, name: str, body: str):
        """Register a GLSL helper by name. Subsequent calls with the same
        name are no-ops (deduplication)."""
        if name not in self._custom_helpers:
            self._custom_helpers[name] = body

    @property
    def uniforms(self):
        return list(self._uniforms)


def compile_field_to_glsl(field, prefix=None):
    """Compile an SDF field tree to a GLSL expression.
    Returns: (glsl_expression: str, ctx: GlslContext)
    """
    ctx = GlslContext(prefix=prefix)
    expr = field.to_glsl_sample(ctx, "p")
    return expr, ctx


COMPUTE_STRUCT_DECL = """
struct FaceRecord {
    vec4 type_pad;
    vec4 bmin;
    vec4 bmax;
    vec4 v0;
    vec4 v1;
    vec4 v2;
    vec4 v3;
    vec4 h0;
    vec4 h1;
    vec4 h2;
    vec4 h3;
    vec4 h4;
    vec4 h5;
    vec4 h6;
    vec4 h7;
    vec4 b111;
};
struct GridCell {
    uint offset;
    uint count;
    uint pad0;
    uint pad1;
};
struct GridMeta {
    vec4 vmin_G;
    vec4 inv_cell_pad;
};
struct BvhNode {
    vec4 bmin;
    vec4 bmax;
};
struct RingMeta {
    vec4 org;      // xyz = frame origin,    w = index of this ring's first seg
    vec4 e1;       // xyz = frame e1,        w = segment count
    vec4 e2;       // xyz = frame e2,        w = EMBED
    vec4 box;      // xy  = profile bbox lo, zw = profile bbox hi
    vec4 sweep;    // xyz = sweep_dir * len, w = sweep_len
    vec4 slab;     // xyz = slab origin,     w = slab h0
    vec4 slab2;    // xyz = slab axis,       w = slab length
    vec4 flags;    // x = is_surface, y = has_slab
};
struct RingSeg {
    vec4 ab;       // xy = P0, zw = P1
    vec4 cd;       // xy = P2, zw = P3
};
struct ArrayInstance {
    vec4 inv0;     // xyz = inverse row 0, w = inverse translation x
    vec4 inv1;
    vec4 inv2;
    vec4 sphere;   // xyz = world centre of this copy's bounding sphere, w = radius
    vec4 misc;     // x = scale_i, y = enabled (0/1), zw = reserved
};
"""

_GLSL_FLD_SAMPLE = """
// A Lipschitz bound is deliberately NOT a member here. One was added for the
// block scan, measured no faster, and went. The reason is worth keeping: every
// site that ever set it set it to `float(self.lipschitz())` -- a Python constant,
// baked into the literal by the base class and passed as a uniform by the four
// modifiers -- and every combinator composed it as `max(a.lip, b.lip)`, which is
// exactly what `ComposerField.lipschitz()` does on the CPU. It was therefore the
// same number `lipschitz()` already returns, transported a second way, with no
// point dependence anywhere and no reader at all.
//
// A bound that varied WITHIN a field -- a twist being 1-Lipschitz except near
// its axis -- is a real idea, but it needs
// each field to emit a point-dependent expression. It does not follow from
// carrying a constant through the struct. The headroom there is belongs to
// `LIPSCHITZ_SAFETY`, not to this.
struct FldSample {
    float d;
    uint  id;
};

FldSample fld_min(FldSample a, FldSample b) {
    FldSample r;
    r.d   = min(a.d, b.d);
    r.id  = (a.d <= b.d) ? a.id : b.id;
    return r;
}

// Intersection: max(a, b). Every surface carries A's id -- the result is A cut
// down to B, so like a subtraction it reads as one piece of A's material.
// A's own id is the nearer of A's surfaces, so an A made of several
// parts keeps each part's id.
FldSample fld_max(FldSample a, FldSample b) {
    FldSample r;
    r.d   = max(a.d, b.d);
    r.id  = a.id;
    return r;
}

// Subtraction: max(a, -b). Every surface carries A's id, the cut face included:
// a cut face shows the material it was cut from, and a click on it selects the
// body you see. The cutter is reached through its see-through ghost.
FldSample fld_sub(FldSample a, FldSample b) {
    FldSample r;
    r.d   = max(a.d, -b.d);
    r.id  = a.id;
    return r;
}

// Symmetric difference. |r.d| == min(|a.d|, |b.d|), so the surface a sample lies on is
// the operand with the smaller |distance|: it gives the id (A on a tie).
FldSample fld_xor(FldSample a, FldSample b) {
    FldSample r;
    r.d   = max(min(a.d, b.d), -max(a.d, b.d));
    r.id  = (abs(a.d) <= abs(b.d)) ? a.id : b.id;
    return r;
}

// Smooth union. `k` (mm) is the polynomial blend band width: blends where
// |b.d - a.d| < k (max offset -k/4 at a.d == b.d); preserves operand outer
// poles only while k <= the pole-to-other-operand distance d_ext. `blend_id` is
// the surface id of the blend region itself, or 65535u to keep the nearer
// surface's id. A fillet is a face: it gets its own id so it can be selected,
// coloured, and (later) re-bevelled.
FldSample fld_smin(FldSample a, FldSample b, float k, uint blend_id) {
    FldSample r;
    float h = clamp(0.5 + 0.5 * (b.d - a.d) / k, 0.0, 1.0);
    r.d   = mix(b.d, a.d, h) - k * h * (1.0 - h);
    r.id  = (a.d <= b.d) ? a.id : b.id;
    if (blend_id != 65535u && h > 0.001 && h < 0.999) r.id = blend_id;
    return r;
}

FldSample fld_smax(FldSample a, FldSample b, float k, uint blend_id) {
    FldSample r;
    float h = clamp(0.5 - 0.5 * (b.d - a.d) / k, 0.0, 1.0);
    r.d   = mix(b.d, a.d, h) + k * h * (1.0 - h);
    r.id  = a.id;
    if (blend_id != 65535u && h > 0.001 && h < 0.999) r.id = blend_id;
    return r;
}

FldSample fld_ssub(FldSample a, FldSample b, float k, uint blend_id) {
    FldSample r;
    float h = clamp(0.5 - 0.5 * (a.d + b.d) / k, 0.0, 1.0);
    r.d   = mix(a.d, -b.d, h) + k * h * (1.0 - h);
    r.id  = a.id;
    if (blend_id != 65535u && h > 0.001 && h < 0.999) r.id = blend_id;
    return r;
}

FldSample fld_offset(FldSample s, float dist) {
    s.d -= dist;
    return s;
}
"""


def build_compute_shader(expression, ctx, mode):
    """Assemble a complete compute shader source from a compiled SDF expression."""
    uniform_decls_list = [
        f"uniform {glsl_type} {name};"
        for name, glsl_type, _ in ctx.uniforms
    ]
    if mode in ("point", "scene_bake", "block_scan"):
        for sname in getattr(ctx, "sampler2d_names", []):
            uniform_decls_list.append(f"uniform sampler2D {sname};")
        for sname in getattr(ctx, "sampler3d_names", []):
            uniform_decls_list.append(f"uniform sampler3D {sname};")
    uniform_decls = "\n".join(uniform_decls_list)

    ssbo_names = getattr(ctx, "ssbo_names", [])
    ssbo_decls = []
    ssbo_binding = 4
    ssbo_types = getattr(ctx, "_ssbo_types", {})
    for sname in ssbo_names:
        stype = ssbo_types.get(sname, "FaceRecord")
        ssbo_decls.append(
            f"layout(std430, binding = {ssbo_binding}) buffer {sname}_block {{\n"
            f"    {stype} {sname}[];\n"
            f"}};"
        )
        ssbo_binding += 1

    struct_decl = COMPUTE_STRUCT_DECL if ssbo_decls else ""
    ssbo_decls_str = "\n".join(ssbo_decls)
    fld_sample_decl = _GLSL_FLD_SAMPLE
    helper_defs = "\n".join(ctx._custom_helpers.values())

    if mode == "point":
        return f"""#version 430
layout(local_size_x = 256) in;

layout(std430, binding = 0) buffer PointBuffer {{
    vec4 points[];
}};

layout(std430, binding = 1) buffer DistanceBuffer {{
    float distances[];
}};

uniform int u_num_points;
uniform int u_cage_quad_iters;
uniform int u_cage_tri_iters;

{uniform_decls}

{struct_decl}
{ssbo_decls_str}

{fld_sample_decl}

{helper_defs}

void main() {{
    uint idx = gl_GlobalInvocationID.x;
    if (idx >= u_num_points) return;
    //FINE_ON
    
    vec3 p = points[idx].xyz;
    // `{expression}` is a bare float here, NOT a FldSample: this mode's only
    // caller is GpuFieldEvaluator, which compiles the field with `to_glsl()`
    // rather than `to_glsl_sample()`. The TR restructure added a `.d` to this
    // mode's `to_glsl`-fed expression without changing that caller, which made
    // every GpuFieldEvaluator construction fail to compile with "invalid swizzle
    // `d'". If this mode is ever moved onto FldSample, move its caller first.
    distances[idx] = {expression};
}}
"""
    elif mode == "scene_bake":
        from freecad.fields.core.sdf.copy_index import HIT_HELPER, STORED_COPIES
        has_tone = "fld_tone" in ctx._custom_helpers
        has_copy = not has_tone and HIT_HELPER in ctx._custom_helpers
        normal_code = f"""            // Tetrahedron finite-difference gradient of the unclamped expression.
            //
            // A closed-form normal for the six primitives where the gradient is one line
            // was measured: +0.2% at best. Only ~3% of volume voxels are inside the band,
            // and the other 97% return before a normal is computed at all, so replacing
            // four evaluations with one in 3% of the work cannot move the bake. Don't
            // add one without measuring it again.
            //
            // The four taps run in a LOOP, not as four textual copies of
            // `{{expression}}`. The expression is a call into the field's helper
            // tree and the driver inlines it at every call site, so spelling it out
            // four times multiplies the WHOLE field -- an extrusion stack's
            // per-lobe cubic-Bezier walls included -- by five, in both instruction
            // count and compile time. `u_grad_taps` is a uniform (always 4) for the
            // same reason the stack machine's bound is: a literal 4 lets the driver
            // unroll the loop straight back into four inlined copies.
            vec3 eps = u_voxel_step * u_normal_tap;
            vec3 orig_p = p;
            vec3 n = vec3(0.0);
            for (int k = 0; k < u_grad_taps; ++k) {{
                vec3 kk = vec3((k == 0 || k == 3) ? 1.0 : -1.0,
                               (k >= 2)           ? 1.0 : -1.0,
                               (k == 1 || k == 3) ? 1.0 : -1.0);
                p = orig_p + kk * eps;
                n += kk * ({expression}).d;
            }}
            p = orig_p;

            float len2 = dot(n, n);
            vec3 norm = (len2 > 1e-12) ? n * inversesqrt(len2) : vec3(0.0, 0.0, 1.0);
            imageStore(u_norm_volume, gid, vec4(norm, {'tone' if has_tone or has_copy else '1.0'}));"""
        # A Color Ramp's tone (sdf/color_ramp.py) is taken with the voxel's one shape
        # evaluation, never with the normal's taps.
        tone_on = "fld_tone_on = true;\n    " if has_tone else ""
        tone_off = "\n    float tone = fld_tone;\n    fld_tone_on = false;" if has_tone else ""
        if has_copy:
            # No Color Ramp: the place holds the number of the Array copy instead.
            tone_on = "fld_copy_on = true;\n    "
            tone_off = (f"\n    float tone = float(fld_copy % {STORED_COPIES}) / {STORED_COPIES}.0;"
                        "\n    fld_copy_on = false;")

        return f"""#version 430
// One invocation per atlas texel of a listed brick. 64 wide and flat, not one workgroup
// per 10^3 slot: a field's helper tree can hold hundreds of registers per invocation, and
// a 1000-wide workgroup of those would not fit on one SM.
layout(local_size_x = 64) in;

// These three qualifiers are not free-form: GL requires the format layout
// qualifier to match the format the image unit was bound with, or every
// imageLoad/imageStore through it is undefined. They mirror, exactly,
// `glTexStorage3D` and `bind_image_texture` in `field_volume_set.py` --
// GL_R16F, GL_R16UI, GL_RGBA8_SNORM. Changing one means changing both.
layout(r16f,        binding = 0) uniform image3D u_volume;
layout(r16ui,       binding = 1) uniform uimage3D u_id_volume;
layout(rgba8_snorm, binding = 2) uniform image3D u_norm_volume;
// Binding 3, not 8: the field's own SSBOs are bound at `4 + idx` with no cap on idx,
// and GL only guarantees binding points 0..7. Images 0-2 are a separate namespace.
// One item per brick to bake: (brick x, y, z, slot | inside << 31). `inside` marks a
// brick the scan proved wholly inside this field: it gets -band without an evaluation.
layout(std430, binding = 3) readonly buffer BrickList {{
    uvec4 u_items[];
}};

uniform uint  u_total;          // items * SLOT^3
uniform uint  u_groups_x;       // workgroups per dispatch row (the dispatch is 2D)
uniform ivec3 u_atlas_slots;    // slots per atlas axis
uniform vec3  u_vol_min;        // world position of brick (0,0,0)'s first voxel corner
uniform vec3  u_voxel_step;     // world size of one voxel, per axis
uniform float u_band;           // clamp distance (mm)
uniform uint  u_root_surface_id; // this field's ROOT surface id -- the same number
                                // the expression's own FldSample carries at the top
                                // of the tree. It exists so the wholly-inside
                                // branch below can write an id without evaluating
                                // the field a second time (trap 1).
uniform int   u_cage_quad_iters;
uniform int   u_cage_tri_iters;
uniform int   u_grad_taps;      // always 4; a uniform so the tap loop cannot unroll
uniform float u_normal_tap;     // normal tap spacing, in voxels (get_normal_tap_voxels)

{uniform_decls}

{struct_decl}
{ssbo_decls_str}

{fld_sample_decl}

{helper_defs}

// `{{expression}}` appears at most TWICE below -- once for this voxel, and once
// inside the gradient tap loop when no analytic normal was supplied -- and that
// count is a performance contract, not an accident. The driver inlines the whole
// field at every call site, so each additional textual copy multiplies the entire
// expression tree, an extrusion stack's per-lobe Bezier walls included.
//
// A per-workgroup saturation skip was tried here and
// removed: written as a third textual copy it took a one-lobe full bake from
// 15.2 to 94.8 ms. The `block_scan` dispatch does that job instead, and the CPU
// turns its flags into this shader's brick list. Do not reintroduce a third copy.
void main() {{
    uint gi = (gl_WorkGroupID.y * u_groups_x + gl_WorkGroupID.x) * 64u
              + gl_LocalInvocationIndex;
    if (gi >= u_total) return;
    uint  item = gi / 1000u;
    uint  t    = gi - item * 1000u;
    ivec3 tl   = ivec3(int(t % 10u), int((t / 10u) % 10u), int(t / 100u));
    uvec4 it   = u_items[item];
    int   slot = int(it.w & 0x7FFFFFFFu);
    bool  inside = (it.w & 0x80000000u) != 0u;
    ivec3 sc = ivec3(slot % u_atlas_slots.x, (slot / u_atlas_slots.x) % u_atlas_slots.y,
                     slot / (u_atlas_slots.x * u_atlas_slots.y));
    // The atlas texel. Named `gid` because the normal-tap code below stores through it.
    ivec3 gid = sc * 10 + tl;

    // Wholly inside: -band is the min possible value, so it wins `d < prev`
    // without an evaluation. The id written here MUST be the same root surface id
    // the band voxels get from `s.id`, or the march -- which samples the id 0.75
    // voxels INSIDE the hit point -- reads a different key than the one the
    // FieldMeta table was filled at, and the surface renders with another field's colour.
    if (inside) {{
        if (-u_band < imageLoad(u_volume, gid).r) {{
            imageStore(u_volume, gid, vec4(-u_band, 0.0, 0.0, 0.0));
            imageStore(u_id_volume, gid, uvec4(u_root_surface_id, 0u, 0u, 0u));
        }}
        return;                         // no normal: |raw_d| >= u_band, nothing reads it
    }}

    // Texel tl of a slot is voxel (brick * 8 + tl - 1): the slot carries a one-voxel
    // apron on every side, baked from the field like the rest.
    ivec3 vox = ivec3(it.xyz) * 8 + tl - 1;
    vec3 p = u_vol_min + (vec3(vox) + 0.5) * u_voxel_step;
    {tone_on}FldSample s = {expression};{tone_off}
    float raw_d = s.d;
    float d = clamp(raw_d, -u_band, u_band);

    float prev = imageLoad(u_volume, gid).r;
    if (d < prev) {{
        imageStore(u_volume, gid, vec4(d, 0.0, 0.0, 0.0));
        imageStore(u_id_volume, gid, uvec4(s.id, 0u, 0u, 0u));

        // Only voxels whose value does NOT saturate the band get a normal: a
        // saturated voxel stores exactly +/-u_band, the march never resolves a hit
        // from it and never samples its normal, and skipping it saves four
        // evaluations on every interior voxel.
        if (abs(raw_d) < u_band) {{
{normal_code}
        }}
    }}
}}
"""

    elif mode == "block_scan":
        return f"""#version 430
layout(local_size_x = 4, local_size_y = 4, local_size_z = 4) in;

layout(std430, binding = 3) buffer BlockFlagBlock {{
    uint u_block_flag[];
}};

uniform vec3  u_vol_min;        // world position of voxel (0,0,0)
uniform vec3  u_voxel_step;     // world size of one voxel, per axis
uniform ivec3 u_sub_offset;     // voxel index of the bake dispatch's origin
uniform ivec3 u_block_count;    // block extent, = ceil(u_sub_count / 8)
uniform vec3  u_reach;          // how far from zero the middle of a brick, of an eighth of it and
                                // of an eighth of that must read to have no texel in the band
uniform int   u_scan_points;    // always 73: a literal would be unrolled into as many formulas
uniform int   u_cage_quad_iters;
uniform int   u_cage_tri_iters;
uniform int   u_grad_taps;

{uniform_decls}

{struct_decl}
{ssbo_decls_str}

{fld_sample_decl}

{helper_defs}

// `{{expression}}` appears exactly ONCE below, and that is the entire point of
// this shader existing separately. See the note in `scene_bake`: a third copy
// there took a one-lobe full bake 15.2 -> 94.8 ms. Whatever is asked, ask it in the loop.
//
// One look at the middle settles a brick of a smooth shape. A rough one's Lipschitz bound is
// large, so the look has to read far from zero: the dragon (bound 8) had 85000 bricks baked
// for the 6000 its surface runs through. A brick that is not settled is asked in its eighths, and
// an eighth in its own; the first of those left open ends it, so a brick on the surface costs a
// few looks and the most is 73, against the bake's 1000.
void main() {{
    ivec3 b = ivec3(gl_GlobalInvocationID);
    if (any(greaterThanEqual(b, u_block_count))) return;

    // Centre of the 8x8x8 block: voxel centres run 8b+0.5 .. 8b+7.5, so the
    // midpoint is 8b+4.0 in voxel units, relative to the dispatch origin.
    vec3 middle = u_vol_min + (vec3(u_sub_offset) + vec3(b) * 8.0 + 4.0) * u_voxel_step;

    // 0 = evaluate every voxel. 1 = wholly outside, leave the cleared +band.
    // 2 = wholly inside, fill -band without evaluating. These are NOT
    // interchangeable: leaving an interior block cleared makes the march read
    // solid as empty.
    uint flag = 0u, side = 0u, id = 0xFFFFu;
    int level = 0, i = 0, j = 0;
    for (int n = 0; n < u_scan_points; ++n) {{
        // The slot's texel centres span 9 voxels (an apron each side): the eighths' middles are
        // 2.25 voxels off the brick's, and theirs 1.125 off those.
        vec3 off = vec3(0.0);
        if (level > 0) off += (vec3(i & 1, (i >> 1) & 1, i >> 2) - 0.5) * 4.5;
        if (level > 1) off += (vec3(j & 1, (j >> 1) & 1, j >> 2) - 0.5) * 2.25;
        vec3 p = middle + off * u_voxel_step;
        FldSample s = {expression};
        if (n == 0) id = s.id & 0xFFFFu;
        uint here = (s.d > u_reach[level]) ? 1u : (s.d < -u_reach[level]) ? 2u : 0u;
        if (here == 0u) {{
            if (level == 2) break;
            ++level;
            if (level == 2) j = 0;
            continue;
        }}
        if (side != 0u && side != here) break;
        side = here;
        if (level == 2) {{
            if (++j < 8) continue;
            level = 1;
        }}
        if (level == 0 || ++i == 8) {{ flag = side; break; }}
    }}
    // An interior block has no texels, so its page carries the id: bits 2 and up are the
    // surface id at the block's centre, which is what the texels beside it carry.
    if (flag == 2u) flag |= id << 2;

    uint idx = uint((b.z * u_block_count.y + b.y) * u_block_count.x + b.x);
    u_block_flag[idx] = flag;
}}
"""

    else:
        raise ValueError(f"Unknown compute shader mode: {mode}")
