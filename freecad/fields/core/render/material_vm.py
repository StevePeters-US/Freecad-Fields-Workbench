# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.material_vm

A material as numbers: the program a material graph compiles to, and the GLSL that runs it
for one pixel. The shader text is constant, so it compiles once per process whatever
materials a document holds; a program is data in the `MatBlock` buffer.

A program is a list of instructions of four vec4 each:

    v0 = (op + r / 64, a, b, c)     writes register r; a, b, c name registers to read, -1
                                    meaning the constant in v1..v3
    v1, v2, v3                      constants, per op

Noise, Image, Pattern and Color Ramp carry a second or third block of four vec4 (their settings,
the stops), and so does the output:

    OP_OUT  a, b, c = colour, roughness, metallic
            v1 = colour, bump's register       v2 = roughness, metallic, bump height, subsurface's
            v3 = how far red, green and blue light travel inside (mm), subsurface     register
            v4 = the finest picture detail the bump can show (mm), transmission, its register,
                 index of refraction
            v5 = the way through that colours light like `colour` (mm), how wide the edges of
                 Surface are (mm; 0 = not used), emission's register, how strong it glows
            v6 = emission colour, 0            v7 = 0

    OP_NOISE, OP_IMAGE, OP_PATTERN   v1..v3 take the point into the texture's own frame
    OP_MOVE  a = a vector, b = one to add; v1..v3 = the rows of the matrix a goes through
    OP_SURFACE  c = 0 the point, 1 the way the surface faces, 2 how much of an edge it is

A register is a vec3 (a value is the same number three times).
Points are in the shape's own frame, in millimetres.
"""
from dataclasses import dataclass, field

import numpy as np

from freecad.fields.core.graph.field_node import FieldGraphError
from freecad.fields.core.sdf.sdf.noise_kernels import NOISE_TYPES, glsl_sources
from freecad.fields.core.sdf.sdf.noise_kernels.base import _WARP_OFFSETS, driver_name, seed_offset
from freecad.fields.core.render.material_images import IMAGE_UNIT

#: SSBO binding of the program table.
MATERIAL_BINDING = 7

(OP_CONST, OP_NOISE, OP_COMBINE, OP_RANDOM, OP_RAMP, OP_MIX, OP_MATH, OP_OUT, OP_IMAGE,
 OP_MOVE, OP_PATTERN, OP_SURFACE) = range(1, 13)
#: vec4s of the output instruction, always a program's last.
OUT_VECS = 8
#: How a picture is laid on a shape, what is beyond its edge, and what an Image instruction
#: gives; the numbers in the program are places in these.
PROJECTIONS = ("Box", "Flat", "Cylinder", "Sphere")
REPEATS = ("Tile", "Mirror", "Once")
IMAGE_CHANNELS = ("Color", "Value", "Alpha")
#: What a Pattern instruction draws and gives, by number, as above.
PATTERNS = ("Bricks", "Hexagons", "Planks", "Herringbone", "Weave", "Scales", "Dots", "Checker")
PATTERN_CHANNELS = ("Value", "Random")
MAX_REGISTERS = 12
RAMP_STOPS = 8
KERNELS = tuple(NOISE_TYPES.values())

_MATH = ("Add", "Subtract", "Multiply", "Divide", "Minimum", "Maximum", "Power",
         "Sine", "Fraction", "Absolute", "Smooth Step", "Greater Than")


#: Which of (a, b, c) name a value, per op; the rest are plain numbers.
_READS = {OP_CONST: "", OP_NOISE: "b", OP_COMBINE: "abc", OP_RANDOM: "", OP_RAMP: "a",
          OP_MIX: "abc", OP_MATH: "abc", OP_OUT: "abc", OP_IMAGE: "b", OP_MOVE: "ab",
          OP_PATTERN: "b", OP_SURFACE: ""}
#: The output's inputs beyond (a, b, c): name -> (vec4 of the instruction, number in it).
_OUT_READS = {"bump": (1, 3), "subsurface": (2, 3), "transmission": (4, 2), "emission": (5, 2)}


@dataclass(frozen=True)
class Mapping:
    """Where on the shape a texture reads: `linear` @ point + `move`, plus the vector value
    `shift` (None: none). It costs a pixel nothing: a texture folds it into its own frame."""
    linear: np.ndarray = field(default_factory=lambda: np.eye(3))
    move: np.ndarray = field(default_factory=lambda: np.zeros(3))
    shift: object = None

    @property
    def shrink(self):
        """How many texture mm go by per mm on the shape, along the axis where it is most."""
        return float(np.linalg.norm(self.linear, 2))

    def then(self, asm, location, rotation, scale, wired=None):
        """This mapping with the texture on it moved by `location` (mm; the vector value `wired`
        in its place), turned by `rotation` (degrees about X, then Y, then Z) and `scale` times
        as large."""
        turn = np.eye(3)
        for axis, angle in enumerate(np.radians(rotation)):
            i, j = (axis + 1) % 3, (axis + 2) % 3
            r = np.eye(3)
            r[i, i] = r[j, j] = np.cos(angle)
            r[i, j], r[j, i] = -np.sin(angle), np.sin(angle)
            turn = r @ turn
        back = np.diag(1.0 / np.asarray(scale, dtype=float)) @ turn.T
        at = np.zeros(3) if wired is not None else np.asarray(location, dtype=float)
        shift = None if self.shift is None else asm.move(back, self.shift)
        if wired is not None:
            shift = asm.move(-back, wired, shift)
        return Mapping(back @ self.linear, back @ (self.move - at), shift)

    def framed(self, asm, frame, shift=None):
        """(three rows taking a point of the shape through this mapping into the frame `frame`,
        three such rows itself, the vector value to add there); `shift` is one added in `frame`."""
        f = np.asarray(frame, dtype=float)
        rows = np.column_stack([f[:, :3] @ self.linear, f[:, :3] @ self.move + f[:, 3]])
        if self.shift is not None:
            shift = asm.move(f[:, :3], self.shift, shift)
        return [tuple(float(v) for v in row) for row in rows], shift


class Assembler:
    """Collects a program's instructions. A value is named by the number of the instruction
    that makes it; None is "not wired". `table()` gives the values registers, using one again
    as soon as nothing reads it any more."""

    def __init__(self):
        self._rows = []
        self._pictures = {}     # number of an Image instruction -> its ImageRef
        self.images = ()        # after `table`: (vec4 whose y takes the layer, ImageRef) pairs
        self.find_image = lambda path: None     # stored path -> ImageRef; the compiler's
        self.wanted = set()     # the outputs that are wired, of the node being emitted
        self.edge_width = 0.0   # mm: how far Surface's Edge reaches; 0 = nothing asks for it

    @staticmethod
    def src(value):
        return -1 if value is None else value

    def row(self, op, a=0, b=0, c=0, v1=(0, 0, 0, 0), v2=(0, 0, 0, 0), v3=(0, 0, 0, 0), extra=()):
        """Append one instruction (and its `extra` vec4s); returns the value it makes."""
        self._rows.append((op, a, b, c, v1, v2, v3, tuple(extra)))
        return len(self._rows) - 1

    def math(self, name, ra, rb=None, rc=None, a=0.0, b=0.0, c=0.0):
        return self.row(OP_MATH, self.src(ra), self.src(rb), self.src(rc),
                        (a, b, c, _MATH.index(name)))

    def move(self, matrix, value, add=None):
        """`matrix` (3 x 3) times the vector `value`, plus the vector `add`."""
        if add is None and np.allclose(matrix, np.eye(3)):
            return value
        return self.row(OP_MOVE, value, self.src(add), 0, *((*map(float, m), 0.0) for m in matrix))

    def noise(self, field, shift, mapping=Mapping()):
        """`field` is the NoiseValueField the noise node built; `shift` a register or None."""
        center, u, w, d = field.frame()
        frame, shift = mapping.framed(
            self, [(x.x, x.y, x.z, -center.dot(x)) for x in (u, w, d)], shift)
        regs = []
        for P in field._params:
            regs.append(self.row(
                OP_NOISE, KERNELS.index(field.kernel), self.src(shift), mapping.shrink, *frame,
                extra=[(P.scale, P.detail, P.roughness, P.lacunarity),
                       (P.distortion, P.randomness, P.offset, P.gain),
                       (P.exponent, P.mode, P.metric, P.dims),
                       (*seed_offset(P.seed), field.amplitude)]))
        return regs[0] if len(regs) == 1 else self.row(OP_COMBINE, *regs)

    def image(self, ref, channel, mapping, frame, tile, blend, projection, repeat, around, turn):
        """One of `IMAGE_CHANNELS` of picture `ref` (None: a missing one, plain grey). `frame` is
        three rows taking a mapped point to the picture's own frame, in mm; `tile` its (width,
        height) in mm; `turn` in radians."""
        frame, shift = mapping.framed(self, frame)
        value = self.row(OP_IMAGE, -1, self.src(shift), IMAGE_CHANNELS.index(channel), *frame,
                         extra=[(*tile, blend, PROJECTIONS.index(projection)),
                                (REPEATS.index(repeat), around, turn, mapping.shrink),
                                (0, 0, 0, 0), (0, 0, 0, 0)])
        if ref is not None:
            self._pictures[value] = ref
        return value

    def pattern(self, kind, channel, mapping, frame, tile, joint, bevel, offset, seed, blend,
                projection, around, turn):
        """One of `PATTERN_CHANNELS` of the pattern `kind`; `tile` is the (width, height) of one of
        its pieces, `joint` the gap between two and `bevel` how wide their rounded rim is, in mm.
        The rest as for `image`."""
        frame, shift = mapping.framed(self, frame)
        return self.row(OP_PATTERN, PATTERNS.index(kind), self.src(shift),
                        PATTERN_CHANNELS.index(channel), *frame,
                        extra=[(*tile, blend, PROJECTIONS.index(projection)),
                               (0, around, turn, mapping.shrink), (joint, bevel, offset, seed),
                               (0, 0, 0, 0)])

    def surface(self, what):
        """The vector value `what`: 0 the point, 1 the surface's direction, 2 its edges."""
        return self.row(OP_SURFACE, 0, 0, what)

    def part(self, vector, axis):
        """Number `axis` of the vector value `vector`, as a value."""
        pick = tuple(float(i == axis) for i in range(3))
        return self.row(OP_MOVE, vector, -1, 0, *((*pick, 0.0),) * 3)

    def finest_picture(self, value):
        """The smallest picture dot (mm on the shape) that `value` comes from; 0.0 without a
        picture."""
        dots, todo, seen = [], [value], set()
        while todo:
            v = todo.pop()
            if v is None or v in seen:
                continue
            seen.add(v)
            if v in self._pictures:
                tile, settings = self._rows[v][7][:2]
                dots.append(tile[1] / self._pictures[v].height / settings[3])
            todo += self._reads(self._rows[v]).values()
        return min(dots, default=0.0)

    def _reads(self, row):
        """The values instruction `row` reads, by where: {"a": value, ..., "bump": value}."""
        op, a, b, c = row[:4]
        at = {k: v for k, v in zip("abc", (a, b, c)) if k in _READS[op] and v >= 0}
        if op == OP_OUT:
            vecs = (None, *row[4:7], *row[7])
            at.update({k: vecs[i][n] for k, (i, n) in _OUT_READS.items() if vecs[i][n] >= 0})
        return at

    def table(self):
        """(n, 4) float32: the program, its values in registers."""
        last = {}
        for i, row in enumerate(self._rows):
            for v in self._reads(row).values():
                last[v] = i
        free, reg, vecs, images = list(range(MAX_REGISTERS - 1, -1, -1)), {}, [], []
        for i, row in enumerate(self._rows):
            op, a, b, c, v1, v2, v3, extra = row
            reads = self._reads(row)
            named = {k: reg[v] for k, v in reads.items()}
            for v in set(reads.values()):
                if last[v] == i:
                    free.append(reg[v])
            if not free:
                raise FieldGraphError("The material keeps too many values at once; use fewer nodes.")
            reg[i] = free.pop()
            if i not in last:
                free.append(reg[i])             # nothing reads it
            if i in self._pictures:
                images.append((len(vecs), self._pictures[i]))
            made = [[op + reg[i] / 64.0, named.get("a", a), named.get("b", b), named.get("c", c)],
                    *map(list, (v1, v2, v3, *extra))]
            for name, (at, n) in _OUT_READS.items():
                if name in named:
                    made[at][n] = named[name]
            vecs += made
        self.images = tuple(images)
        return np.array(vecs, dtype=np.float32).reshape(-1, 4)


def _kernel_glsl():
    """Every noise kernel's base once, then `mat_noise`: the kernels' shared driver
    (`noise_kernels.base._fractal`, its GLSL twin and the domain warp) for a kernel picked at
    run time. The base is called from ONE place, a loop over the warp samples and the octaves:
    the compiler inlines every call, and one driver per kernel took it over ten seconds."""
    seen, out = set(), []
    for k in KERNELS:
        for name, src in glsl_sources(k):
            if name not in seen and name != driver_name(k):
                seen.add(name)
                out.append(src)
    bases = {}
    for i, k in enumerate(KERNELS):
        bases.setdefault(k.numpy_fn, []).append((i, k.main_fn_name))    # four are Perlin's
    cases = "".join("".join(f"        case {i}:\n" for i, _n in ks) + f"            return {ks[0][1]}(q, P);\n"
                    for ks in bases.values())
    pick = lambda what: " || ".join(f"kernel == {i}" for i, k in enumerate(KERNELS) if what(k)) or "false"
    warp = ", ".join(f"vec3({a!r}, {b!r}, {c!r})" for a, b, c in _WARP_OFFSETS)
    out.append("float mat_base(int kernel, vec3 q, NoiseParams P) {\n    switch (kernel) {\n"
               + cases + "    }\n    return 0.0;\n}")
    out.append(f"""const vec3 MAT_WARP[3] = vec3[3]({warp});
float mat_noise(int kernel, vec3 p, NoiseParams P) {{
    bool fractal = {pick(lambda k: k.fractal)};
    bool ridged  = {pick(lambda k: k.combine == "ridged")};
    bool hybrid  = {pick(lambda k: k.combine == "hybrid")};
    bool hetero  = {pick(lambda k: k.combine == "hetero")};
    int warp = (P.distortion != 0.0 && ({pick(lambda k: k.warps)})) ? 3 : 0;
    vec3 q = p / P.scale;
    if (P.dims == 2) q.z = 0.0;
    q += P.seed_offset;
    int n = fractal ? int(floor(P.detail)) : 0;
    float rmd = fractal ? P.detail - floor(P.detail) : 0.0;
    int last = warp + n + (rmd > 0.0 ? 1 : 0);
    float total = 0.0, amp = 1.0, wt = 1.0;
    vec3 w = vec3(0.0);
    for (int i = 0; i <= last; ++i) {{
        float s = mat_base(kernel, (i < warp) ? q + MAT_WARP[i] : q, P);
        if (i < warp) {{
            w[i] = s;
            if (i == 2) q += P.distortion * w;
            continue;
        }}
        int octave = i - warp;
        float part = (octave > n) ? rmd : 1.0;
        if (ridged) {{
            float sig = P.offset - abs(s);
            sig = sig * sig * wt;
            wt = clamp(sig * P.gain, 0.0, 1.0);
            total += part * amp * sig;
        }} else if (hybrid) {{
            float sig = (s + P.offset) * amp;
            total += part * wt * sig;
            wt = clamp(wt * P.gain * sig, 0.0, 1.0);
        }} else if (hetero) {{
            total = (octave == 0) ? P.offset + s : total + part * (s + P.offset) * amp * total;
        }} else {{
            total += part * amp * s;
        }}
        q *= P.lacunarity;
        amp *= P.roughness;
    }}
    return total;
}}""")
    return "\n".join(out)


MATERIAL_GLSL = f"""
layout(std430, binding = {MATERIAL_BINDING}) readonly buffer MatBlock {{ vec4 u_mat[]; }};
layout(binding = {IMAGE_UNIT}) uniform sampler2DArray u_mat_images;    // material_images.py
""" + _kernel_glsl() + f"""
const int MAT_REGS = {MAX_REGISTERS};
const int MAT_OUT_VECS = {OUT_VECS};
""" + """
struct MatLook {
    vec3  color;        // linear light
    float roughness;
    float metallic;
    float height;       // bump, mm
    float subsurface;   // 0..1: how much of the diffuse light travels inside
    float transmission; // 0..1: how much of what is not reflected goes straight through
    vec3  emission;     // light it gives off, linear
};

// How much of an edge the surface is where the program runs: 1 on a sharp outer edge, -1 in a
// sharp corner, 0 where it is flat. `surface_look` sets it for the programs that ask.
float g_mat_edge = 0.0;

float mat_hash1(ivec2 cell, float seed);

// A pattern at `uv`, counted in pieces of `mm` (width, height). `e2` = joint, bevel, offset,
// seed; `around` pieces close a ring. Gives (how high the piece is there, 0 in a joint to 1; a
// random number for the piece).
vec2 mat_pattern(int what, vec2 uv, vec2 mm, vec4 e2, int around, float px) {
    ivec2 cell = ivec2(floor(uv));
    vec2 f = uv - vec2(cell);
    float d = 0.0, h = 1.0, half_joint = 0.5 * e2.x;
    if (what == 0 || what == 2) {               // bricks; planks: rows moved at random
        uv.x += (what == 0) ? e2.z * float(cell.y & 1) : 7.0 * mat_hash1(ivec2(cell.y, 311), e2.w);
        cell.x = int(floor(uv.x));
        f.x = fract(uv.x);
        vec2 g = min(f, 1.0 - f) * mm;
        d = min(g.x, g.y);
    } else if (what == 1) {                     // hexagons, `mm.x` from flat side to flat side
        const vec2 r = vec2(1.0, 1.7320508);
        vec2 q = uv * vec2(1.0, mm.y / mm.x);
        vec2 a = mod(q, r) - 0.5 * r, b = mod(q - 0.5 * r, r) - 0.5 * r;
        vec2 g = dot(a, a) < dot(b, b) ? a : b;
        cell = ivec2(round((q - g) * vec2(2.0, 2.0 / 1.7320508)));
        around *= 2;
        d = (0.5 - max(abs(g.x), dot(abs(g), vec2(0.5, 0.8660254)))) * mm.x;
    } else if (what == 3) {                     // herringbone
        int n = max(int(mm.x / mm.y + 0.5), 1);
        vec2 q = uv * vec2(mm.x / mm.y, 1.0);
        ivec2 c = ivec2(floor(q));
        int k = (c.x - c.y) % (2 * n);
        if (k < 0) k += 2 * n;
        vec2 at = q - vec2(c), size = vec2(float(n), 1.0);
        if (k < n) { at.x += float(k); cell = ivec2(c.x - k, c.y); }
        else { int m = 2 * n - 1 - k; at.y += float(m); size = size.yx; cell = ivec2(c.x + 7919, c.y - m); }
        vec2 g = min(at, size - at) * mm.y;
        d = min(g.x, g.y);
        around = 0;
    } else if (what == 4) {                     // weave: strands over and under in turn
        bool lies = ((cell.x + cell.y) & 1) == 0;
        vec2 g = lies ? f : f.yx;               // .x along the strand on top, .y across it
        float across = (0.5 - abs(g.y - 0.5)) * (lies ? mm.y : mm.x);
        d = across;
        h = (0.55 + 0.45 * sin(3.14159265 * g.x)) * sqrt(max(sin(3.14159265 * g.y), 0.0));
        cell = lies ? ivec2(cell.y, 101) : ivec2(cell.x, 211);
        around = 0;
    } else if (what == 5) {                     // scales: rows hang over the row below
        float y = 2.0 * uv.y;
        int row = int(floor(y)) + 1;            // a row's centres are at uv.y = row / 2
        for (int i = 0; i < 2; ++i, --row) {
            float x = uv.x + 0.5 * float(row & 1);
            vec2 q = vec2(fract(x) - 0.5, uv.y - 0.5 * float(row));
            float len = length(q);
            if (len < 0.5 || i == 1) {
                cell = ivec2(int(floor(x)), row);
                d = (i == 1 && q.y > 0.0) ? 1e3 : (0.5 - len) * min(mm.x, mm.y);
                h = clamp(0.55 - 0.9 * q.y, 0.0, 1.0);
                break;
            }
        }
    } else if (what == 6) {                     // dots
        float r = 0.5 * min(mm.x, mm.y) - half_joint;
        float len = length((f - 0.5) * mm);
        d = r - len + half_joint;
    } else {                                    // checker
        d = 1e3;
        h = float((cell.x + cell.y) & 1);
        vec2 g = min(f, 1.0 - f) * mm;
        h = mix(0.5, h, clamp(0.5 + min(g.x, g.y) / max(px, 1e-6), 0.0, 1.0));
    }
    if (around > 0) cell.x = ((cell.x % around) + around) % around;
    float rim = max(e2.y, px);
    float up = clamp((d - half_joint) / max(rim, 1e-6) + ((e2.y > px) ? 0.0 : 0.5), 0.0, 1.0);
    if (e2.y > px) up = sqrt(up * (2.0 - up));                  // a round rim
    // Where a piece is hardly larger than a pixel the pattern goes flat and does not flicker.
    float seen = clamp(0.4 * min(mm.x, mm.y) / max(px, 1e-6) - 0.4, 0.0, 1.0);
    return vec2(mix(0.8, up * h, seen), mat_hash1(cell, e2.w));
}

// A picture on a shape that has no texture coordinates. `q` is the point in the picture's
// own frame, in mm, its third axis the picture's up (Box) or the axis it is laid along or
// around; `n` is the surface's normal there. A Box lays it on from all six sides, never
// mirrored, and blends where two sides meet; a Cylinder closes its ends with the Box's top. The
// level of detail comes from `px` (a pixel in mm), not from neighbouring pixels, so a seam where
// the coordinate jumps doesn't show. Returns linear rgb (raw for a value) and coverage.
// Layer -1 is a missing picture, -2 and down pattern number -2 - layer, laid on the same way:
// `mat_pattern`'s numbers in .x and .y.
vec4 mat_image(int channel, int layer, vec3 q, vec3 n, vec4 e0, vec4 e1, vec4 e2, float px) {
    if (layer == -1) return vec4(vec3(channel == 0 ? 0.2 : 0.5), 1.0);
    vec2 tile = max(e0.xy, vec2(1e-6));
    int kind = int(e0.w), repeats = int(e1.x);
    float ct = cos(e1.z), st = sin(e1.z);
    vec3 w = abs(n);
    if (kind == 0) {
        float top = max(w.x, max(w.y, w.z));
        w = max(w - (top - max(e0.z, 1e-4)), 0.0);
    } else if (kind == 1) {
        w = vec3(0.0, 0.0, 1.0);
    } else if (kind == 2) {
        float h = max(e0.z, 1e-4);
        float cap = clamp((w.z - length(w.xy)) / h * 0.5 + 0.5, 0.0, 1.0);
        w = vec3(1.0 - cap, 0.0, cap);
    } else {
        w = vec3(1.0, 0.0, 0.0);
    }
    w /= w.x + w.y + w.z;
    vec4 sum = vec4(0.0);
    float side = float(textureSize(u_mat_images, 0).x);
    for (int k = 0; k < 3; ++k) {
        float share = (k == 0) ? w.x : (k == 1) ? w.y : w.z;
        if (share <= 0.0) continue;
        vec2 uv, mm = tile;                     // mm: the size of one picture here
        if (kind >= 2 && k == 0) {
            float r = max(length(q.xy), 1e-6), around = max(e1.y, 1.0);
            float len = max(length(q), 1e-6);
            uv.x = (atan(q.y, q.x) + e1.z) / 6.28318531;
            if (repeats == 2) uv.x -= floor(uv.x + 0.5);        // the one picture faces angle 0
            uv.x *= around;
            mm.x = 6.28318531 * r / around;
            if (kind == 2) uv.y = q.z / tile.y;
            else {
                mm.y = 6.28318531 * len / around * tile.y / tile.x;
                uv.y = asin(clamp(q.z / len, -1.0, 1.0)) * len / mm.y;
            }
        } else {
            uv = (k == 0) ? vec2(n.x < 0.0 ? -q.y : q.y, q.z)
               : (k == 1) ? vec2(n.y < 0.0 ? q.x : -q.x, q.z)
                          : vec2((kind == 0 || kind == 2) && n.z < 0.0 ? -q.x : q.x, q.y);
            uv = vec2(ct * uv.x + st * uv.y, ct * uv.y - st * uv.x) / tile;
        }
        uv += 0.5;                              // its middle at the origin
        if (layer < -1) {
            bool ring = kind >= 2 && k == 0;
            sum += share * vec4(mat_pattern(-2 - layer, uv, mm, e2, ring ? int(e1.y) : 0, px), 0.0, 1.0);
            continue;
        }
        float cover = 1.0;
        if (repeats == 1) uv = 1.0 - abs(1.0 - mod(uv, 2.0));
        if (repeats == 2) {
            vec2 edge = min(uv, 1.0 - uv) * mm / max(px, 1e-6) + 0.5;
            cover = clamp(min(edge.x, edge.y), 0.0, 1.0);
            if (kind == 1 && n.z <= 0.0) cover = 0.0;           // not through to the back
        }
        float lod = log2(max(px * side / min(mm.x, mm.y), 1.0));
        if (repeats != 0) uv = clamp(uv, 0.5 / side, 1.0 - 0.5 / side);
        vec4 t = textureLod(u_mat_images, vec3(uv.x, 1.0 - uv.y, float(layer)), lod);
        sum += share * vec4(t.rgb, t.a * cover);
    }
    if (channel == 0 && layer >= 0)
        sum.rgb = mix(sum.rgb / 12.92, pow((sum.rgb + 0.055) / 1.055, vec3(2.4)),
                      greaterThan(sum.rgb, vec3(0.04045)));
    return sum;
}

uvec3 mat_hash(uvec3 v) {
    v = v * 1664525u + 1013904223u;
    v.x += v.y * v.z; v.y += v.z * v.x; v.z += v.x * v.y;
    v ^= v >> 16u;
    v.x += v.y * v.z; v.y += v.z * v.x; v.z += v.x * v.y;
    return v;
}

float mat_hash1(ivec2 cell, float seed) {
    return float(mat_hash(uvec3(uvec2(cell), uint(int(seed)) + 5u)).x >> 8u) / 16777216.0;
}

float mat_math(int op, float a, float b, float c) {
    switch (op) {
        case 0:  return a + b;
        case 1:  return a - b;
        case 2:  return a * b;
        case 3:  return a / ((abs(b) > 1e-9) ? b : (b < 0.0 ? -1e-9 : 1e-9));
        case 4:  return min(a, b);
        case 5:  return max(a, b);
        case 6:  return pow(max(abs(a), 1e-9), b);
        case 7:  return sin(a);
        case 8:  return fract(a);
        case 9:  return abs(a);
        case 10: { float t = clamp((a - b) / ((abs(c - b) > 1e-9) ? c - b : 1e-9), 0.0, 1.0);
                   return t * t * (3.0 - 2.0 * t); }
        default: return a > b ? 1.0 : 0.0;
    }
}

// The program of `count` vec4s at `start`, at point `p` of the shape's own frame, where its
// surface faces `n`, for copy `copy` of an array. `px` is a pixel's width in mm there: finer
// octaves of a noise are left out, so a far away grain goes flat and does not flicker.
MatLook material_look(int start, int count, vec3 p, vec3 n, int copy, float px) {
    MatLook look = MatLook(vec3(0.8), 0.5, 0.0, 0.0, 0.0, 0.0, vec3(0.0));
    vec3 r[MAT_REGS];
    int at = start, end = start + count;
    while (at < end) {
        vec4 v0 = u_mat[at], v1 = u_mat[at + 1], v2 = u_mat[at + 2], v3 = u_mat[at + 3];
        at += 4;
        int op = int(v0.x);
        int dst = int(fract(v0.x) * 64.0 + 0.5);
        int a = int(v0.y), b = int(v0.z), c = int(v0.w);
        vec3 o = vec3(0.0);
        switch (op) {
        case 1: o = v1.xyz; break;
        case 2: {
            vec4 n0 = u_mat[at], n1 = u_mat[at + 1], n2 = u_mat[at + 2], n3 = u_mat[at + 3];
            at += 4;
            vec3 q = vec3(dot(v1.xyz, p) + v1.w, dot(v2.xyz, p) + v2.w, dot(v3.xyz, p) + v3.w);
            if (b >= 0) q += r[b];
            float fine = n0.x / max(2.0 * px * v0.w, 1e-9);     // features per two pixels
            float fade = clamp(fine, 0.0, 1.0);
            float detail = (n0.w > 1.0) ? min(n0.y, max(log(max(fine, 1.0)) / log(n0.w), 0.0)) : n0.y;
            NoiseParams P = NoiseParams(n0.x, detail, n0.z, n0.w, n1.x, n1.y, n1.z, n1.w, n2.x,
                                        int(n2.y), int(n2.z), int(n2.w), n3.xyz);
            o = vec3(fade > 0.05 ? n3.w * fade * mat_noise(a, q, P) : 0.0);
            break; }
        case 3: o = vec3(r[a].x, r[b].x, r[c].x); break;
        case 4: {
            vec3 h = vec3(mat_hash(uvec3(uint(copy) + 1u, uint(int(v1.z)), 77u)) >> 8u) / 16777216.0;
            o = mix(vec3(v1.x), vec3(v1.y), (c == 1) ? h : vec3(h.x));
            break; }
        case 5: {
            float t = r[a].x;
            vec4 s = u_mat[at];
            o = s.rgb;
            for (int i = 1; i < b; ++i) {
                vec4 e = u_mat[at + i];
                if (t < e.w) { o = mix(s.rgb, e.rgb, clamp((t - s.w) / max(e.w - s.w, 1e-6), 0.0, 1.0)); break; }
                o = e.rgb;
                s = e;
            }
            at += 8;
            break; }
        case 6: {
            vec3 A = (a >= 0) ? r[a] : v1.xyz;
            vec3 B = (b >= 0) ? r[b] : v2.xyz;
            float f = clamp((c >= 0) ? r[c].x : v3.x, 0.0, 1.0);
            int mode = int(v1.w);
            vec3 m = (mode == 0) ? B : (mode == 1) ? A * B : (mode == 2) ? A + B
                   : (mode == 3) ? 1.0 - (1.0 - A) * (1.0 - B) : (mode == 4) ? min(A, B) : max(A, B);
            o = mix(A, m, f);
            break; }
        case 7:
            o = vec3(mat_math(int(v1.w), (a >= 0) ? r[a].x : v1.x, (b >= 0) ? r[b].x : v1.y,
                              (c >= 0) ? r[c].x : v1.z));
            break;
        case 8:
            look.color     = max((a >= 0) ? r[a] : v1.xyz, vec3(0.0));
            look.roughness = clamp((b >= 0) ? r[b].x : v2.x, 0.0, 1.0);
            look.metallic  = clamp((c >= 0) ? r[c].x : v2.y, 0.0, 1.0);
            look.height    = (v1.w >= 0.0) ? r[int(v1.w)].x * v2.z : 0.0;
            look.subsurface = clamp((v2.w >= 0.0) ? r[int(v2.w)].x : v3.w, 0.0, 1.0);
            {
                vec4 o1 = u_mat[at], o2 = u_mat[at + 1];
                look.transmission = clamp((o1.z >= 0.0) ? r[int(o1.z)].x : o1.y, 0.0, 1.0);
                look.emission = o2.w * max((o2.z >= 0.0) ? r[int(o2.z)] : u_mat[at + 2].xyz, vec3(0.0));
            }
            return look;
        case 9: case 11: {
            vec3 q = vec3(dot(v1.xyz, p) + v1.w, dot(v2.xyz, p) + v2.w, dot(v3.xyz, p) + v3.w);
            if (b >= 0) q += r[b];
            // A normal goes by the inverse transpose, which matters where the Mapping stretches.
            vec3 m = normalize(vec3(dot(cross(v2.xyz, v3.xyz), n), dot(cross(v3.xyz, v1.xyz), n),
                                    dot(cross(v1.xyz, v2.xyz), n)));
            vec4 t = mat_image(c, (op == 9) ? a : -2 - a, q, m, u_mat[at], u_mat[at + 1], u_mat[at + 2],
                               px * u_mat[at + 1].w);
            at += 4;
            if (op == 11) { o = vec3((c == 0) ? t.x : t.y); break; }
            o = (c == 0) ? t.rgb : (c == 1) ? vec3(t.a * dot(t.rgb, vec3(0.299, 0.587, 0.114)))
              : vec3(t.a);
            break; }
        case 10:
            o = vec3(dot(v1.xyz, r[a]), dot(v2.xyz, r[a]), dot(v3.xyz, r[a]));
            if (b >= 0) o += r[b];
            break;
        case 12: o = (c == 0) ? p : (c == 1) ? n : vec3(g_mat_edge); break;
        }
        r[dst] = o;
    }
    return look;
}
"""
