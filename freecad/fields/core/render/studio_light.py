# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The unlit view's light, and the built-in materials it shows.

numpy only: no FreeCAD or Qt. The march's shader (`STUDIO_GLSL`) and the thumbnails
(`render_material`) shade by the same formula, from the same numbers.

A surface is a base colour, metallic and roughness (`Material`), as in the lit view; only
the light differs. Here it is a studio that turns with the camera, one of `ENVIRONMENTS`, so a
shape reads the same from every side. The light is the sum, in linear light, of:

* **diffuse** = the base colour x the studio's light on a surface facing that way
  (`_irradiance`, nine numbers per channel).
* **gloss** = the specular colour x the studio seen along the mirror direction. `roughness`
  softens it. A dielectric's specular colour is grey, so its highlights stay white whatever
  its base colour; a metal's is its base colour, and it has no diffuse.

`READOUTS` show a number about the surface instead: they take no light and no colour.
"""
import functools
from dataclasses import dataclass, replace

import numpy as np

# ---- the table ---------------------------------------------------------------


@dataclass(frozen=True)
class Environment:
    zenith: tuple
    horizon: tuple
    ground: tuple
    lights: tuple            # three of (direction, colour, width)


@dataclass(frozen=True)
class Material:
    env: str                 # key into ENVIRONMENTS
    color: tuple             # LINEAR rgb base colour: a dielectric's diffuse colour,
                             # a metal's reflection tint
    metallic: float          # 0 = dielectric (white highlights) .. 1 = metal (tinted, no diffuse)
    roughness: float         # 0 = sharp, mirror-like .. 1 = broad sheen
    specular: float = 0.0    # LINEAR dielectric highlight strength; fades out as metallic -> 1

    @property
    def albedo(self):
        """LINEAR diffuse colour: the base colour, fading to black as metallic -> 1."""
        return tuple(c * (1.0 - self.metallic) for c in self.color)

    @property
    def spec(self):
        """LINEAR specular colour: grey `specular` for a dielectric, the base colour for a metal."""
        k = self.metallic
        return tuple(self.specular * (1.0 - k) + c * k for c in self.color)


_DARK = ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), 0.1)

ENVIRONMENTS = {
    "studio": Environment(
        zenith=(0.58, 0.63, 0.74), horizon=(0.62, 0.59, 0.54), ground=(0.16, 0.145, 0.13),
        lights=(((-0.5, 0.7, 0.6), (0.55, 0.52, 0.48), 0.20),     # key
                ((0.7, 0.2, 0.5), (0.18, 0.2, 0.26), 0.25),       # fill
                ((0.2, 0.4, -0.8), (0.3, 0.3, 0.32), 0.18))),     # rim
    "soft": Environment(
        zenith=(0.72, 0.76, 0.84), horizon=(0.7, 0.68, 0.64), ground=(0.32, 0.30, 0.28),
        lights=(((0.0, 0.9, 0.4), (0.3, 0.3, 0.3), 0.45), _DARK, _DARK)),
    "contrast": Environment(
        zenith=(0.2, 0.24, 0.34), horizon=(0.3, 0.26, 0.22), ground=(0.04, 0.035, 0.03),
        lights=(((-0.6, 0.6, 0.5), (1.1, 1.0, 0.9), 0.14),
                ((0.8, 0.1, 0.3), (0.12, 0.16, 0.26), 0.2),
                ((0.0, 0.3, -0.9), (0.5, 0.5, 0.55), 0.12))),
}


def _srgb_decode(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _srgb_encode(lin):
    lin = np.clip(lin, 0.0, 1.0)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)


def _mat(env, color_srgb, metallic, roughness, specular_srgb=0.0):
    """Build a Material from colour-picker (sRGB) values."""
    return Material(env, tuple(float(v) for v in _srgb_decode(color_srgb)), float(metallic),
                    float(roughness), float(_srgb_decode(specular_srgb)))


#: Colours are sRGB, converted to linear by `_mat`.
MATERIALS = {
    # lighting               env         base colour (sRGB)    metal rough spec
    "studio":   _mat("studio",   (0.80, 0.80, 0.80), 0.0, 0.65, 0.5),
    "soft":     _mat("soft",     (0.85, 0.85, 0.85), 0.0, 0.8,  0.25),
    "contrast": _mat("contrast", (0.80, 0.80, 0.80), 0.0, 0.5,  0.7),
    # materials
    "clay":     _mat("studio",   (0.72, 0.45, 0.33), 0.0, 0.9,  0.1),
    "plastic":  _mat("studio",   (0.90, 0.90, 0.90), 0.0, 0.25, 0.9),
    "orange":   _mat("studio",   (1.00, 0.50, 0.00), 0.0, 0.35, 0.8),
    "blue":     _mat("studio",   (0.30, 0.50, 1.00), 0.0, 0.35, 0.8),
    "metal":    _mat("studio",   (0.78, 0.78, 0.80), 1.0, 0.5),
    "chrome":   _mat("contrast", (0.95, 0.95, 0.95), 1.0, 0.0),
    "gold":     _mat("studio",   (1.00, 0.78, 0.34), 1.0, 0.25),
    "jade":     _mat("soft",     (0.30, 0.62, 0.45), 0.0, 0.4,  0.6),
    "pearl":    _mat("soft",     (0.92, 0.90, 0.87), 0.0, 0.55, 0.7),
}
LIGHTING_NAMES = tuple(ENVIRONMENTS)
MATERIAL_NAMES = tuple(n for n in MATERIALS if n not in LIGHTING_NAMES)
#: Readouts: no light involved, so no Material.
READOUTS = ("normals", "zebra", "curvature")
#: Every built-in name a shape's `material` param can hold, as lists show them.
PRESET_NAMES = (*LIGHTING_NAMES, *MATERIAL_NAMES, *READOUTS)

#: Linear colours of the curvature readout: concave, flat, convex.
CURVATURE_COLORS = ((0.13, 0.30, 0.78), (0.62, 0.62, 0.62), (0.80, 0.16, 0.12))


def light_index(name):
    """What `studio_shade` / `studio_readout` take: an environment's number, then a readout's."""
    return (*LIGHTING_NAMES, *READOUTS).index(name)


def variant_of(m, color_srgb, metallic, roughness):
    """`m` with its base colour (sRGB, 0-1), metallic and roughness replaced."""
    return replace(m, color=tuple(float(v) for v in _srgb_decode(color_srgb)),
                   metallic=float(metallic), roughness=float(roughness))


def base_color_srgb(m):
    """`m`'s base colour as colour-picker (sRGB, 0-1) values, for pre-filling an editor."""
    return tuple(float(v) for v in _srgb_encode(np.asarray(m.color)))


# ---- the light -----------------------------------------------------------------

def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _environment(d, env, scale=1.0, soft=0.0, light_gain=1.0):
    """The studio's light along directions d, shape (..., 3): camera space, +Y up, +Z back at
    the viewer. `soft` (0..1) broadens the lights and the horizon, for a rougher surface;
    `light_gain` brightens the lights only (a glossy surface mirrors a light at its full
    radiance, far above the sky's)."""
    up = d[..., 1:2]
    zenith, horizon, ground = (np.asarray(c) * scale for c in (env.zenith, env.horizon, env.ground))
    sky = horizon + (zenith - horizon) * _smoothstep(0.0, 1.0, up)
    below = horizon * 0.25 + (ground - horizon * 0.25) * _smoothstep(0.0, 1.0, -up)
    edge = 0.08 + soft * 0.4          # a soft horizon line, not a hard cut
    out = below + (sky - below) * _smoothstep(-edge, edge, up)
    for direction, colour, width in env.lights:
        ld = np.asarray(direction, dtype=np.float64)
        c = np.sum(d * (ld / np.linalg.norm(ld)), axis=-1, keepdims=True)
        out = out + np.asarray(colour) * light_gain * _smoothstep(1.0 - (width + soft * 0.5), 1.0, c)
    return out


def _basis(n):
    x, y, z = n[..., 0], n[..., 1], n[..., 2]
    return np.stack([np.ones_like(x), x, y, z, x * y, y * z, x * z, 3.0 * z * z - 1.0,
                     x * x - y * y], axis=-1)


@functools.lru_cache(maxsize=None)
def irradiance_coefficients(env_name):
    """(9, 3): the cosine-weighted mean of a studio's light around a normal n is about
    `_basis(n) @ this`. Spherical harmonics up to degree two; a diffuse surface blurs the light
    so much that the rest hardly shows (Ramamoorthi and Hanrahan, 2001)."""
    nt, nf = 64, 128
    z = (np.arange(nt) + 0.5) / nt * 2.0 - 1.0
    f = (np.arange(nf) + 0.5) / nf * 2.0 * np.pi
    z, f = np.meshgrid(z, f, indexing="ij")
    r = np.sqrt(1.0 - z * z)
    d = np.stack([r * np.cos(f), r * np.sin(f), z], axis=-1).reshape(-1, 3)
    b, light = _basis(d), _environment(d, ENVIRONMENTS[env_name])
    blur = np.array([1.0, *[2.0 / 3.0] * 3, *[0.25] * 5])[:, None]
    c = blur * (b.T @ light) / np.sum(b * b, axis=0)[:, None]
    c.setflags(write=False)
    return c


def _gloss(m, n):
    """The studio along the mirror direction of a viewer straight ahead."""
    k, gloss = m.metallic, 1.0 - m.roughness
    r = 2.0 * n[..., 2:3] * n - np.array([0.0, 0.0, 1.0])
    e = _environment(r, ENVIRONMENTS[m.env], scale=0.5 + 0.5 * k, soft=m.roughness,
                     light_gain=1.0 + 16.0 * gloss ** 2)
    fres = (1.0 - np.clip(n[..., 2:3], 0.0, 1.0)) ** 3
    floor = 0.25 + 0.55 * k
    return np.asarray(m.spec) * e * (floor + (1.0 - floor) * fres)


# ---- thumbnails ------------------------------------------------------------------

def _sphere_normals(size):
    """(unit normals of a sphere seen head-on, (size, size, 3), +Y up; the disc's mask)."""
    half = size / 2.0
    xs = (np.arange(size) - half + 0.5) / half
    nx, ny = np.meshgrid(xs, -xs)
    r2 = nx * nx + ny * ny
    mask = r2 <= 1.0
    scale = np.where(mask, 1.0, 1.0 / np.sqrt(np.maximum(r2, 1e-12)))
    nx, ny = nx * scale, ny * scale
    return np.stack([nx, ny, np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0))], axis=-1), mask


def _image(rgb, mask):
    """uint8 RGBA of sRGB `rgb`; transparent black outside `mask`."""
    img = np.concatenate([rgb, np.ones_like(rgb[..., :1])], axis=-1) * mask[..., None]
    return np.clip(np.round(img * 255.0), 0, 255).astype(np.uint8)


def render_material(m, size=256):
    """The (size, size, 4) uint8 RGBA image of a ball of Material `m`."""
    n, mask = _sphere_normals(size)
    lin = np.asarray(m.albedo) * (_basis(n) @ irradiance_coefficients(m.env)) + _gloss(m, n)
    return _image(_srgb_encode(lin), mask)


def render(name, size=256):
    """The (size, size, 4) uint8 RGBA image of built-in `name`."""
    if name in MATERIALS:
        return render_material(MATERIALS[name], size)
    n, mask = _sphere_normals(size)
    if name == "normals":
        return _image(n * 0.5 + 0.5, mask)
    if name == "zebra":
        s = _smoothstep(-0.05, 0.05, np.sin((n[..., :1] + n[..., 1:2]) * 0.707 * 20.0))
        return _image(np.repeat(s, 3, axis=-1), mask)
    if name != "curvature":
        raise KeyError(name)
    u = (np.arange(size) + 0.5) / size * 2.0 - 1.0
    lo, flat, hi = (np.asarray(c) for c in CURVATURE_COLORS)
    row = flat + np.where(u[:, None] < 0.0, (lo - flat) * -u[:, None], (hi - flat) * u[:, None])
    return _image(_srgb_encode(np.broadcast_to(row, (size, size, 3))), np.ones((size, size), bool))


# ---- the shader ------------------------------------------------------------------

def _vec3(c):
    return "vec3(%s)" % ", ".join(repr(round(float(v), 6)) for v in c)


def _array(kind, name, items):
    """A table in constant memory, never set from Python. As a `const` array the driver would
    copy it into every pixel's registers."""
    return f"uniform {kind} {name}[{len(items)}] = {kind}[{len(items)}]({', '.join(items)});\n"


def _tables():
    envs = list(ENVIRONMENTS.values())
    lights = [light for e in envs for light in e.lights]
    unit = lambda v: np.asarray(v) / np.linalg.norm(v)
    return (_array("vec3", "ST_ZENITH", [_vec3(e.zenith) for e in envs])
            + _array("vec3", "ST_HORIZON", [_vec3(e.horizon) for e in envs])
            + _array("vec3", "ST_GROUND", [_vec3(e.ground) for e in envs])
            + _array("vec3", "ST_LIGHT_DIR", [_vec3(unit(d)) for d, _c, _w in lights])
            + _array("vec3", "ST_LIGHT_COLOR", [_vec3(c) for _d, c, _w in lights])
            + _array("float", "ST_LIGHT_WIDTH", [repr(float(w)) for _d, _c, w in lights])
            + _array("vec3", "ST_DIFFUSE", [_vec3(c) for n in ENVIRONMENTS
                                            for c in irradiance_coefficients(n)]))


STUDIO_GLSL = _tables() + f"""
const vec3 ST_CONCAVE = {_vec3(CURVATURE_COLORS[0])};
const vec3 ST_FLAT    = {_vec3(CURVATURE_COLORS[1])};
const vec3 ST_CONVEX  = {_vec3(CURVATURE_COLORS[2])};
const int  ST_NORMALS = {light_index("normals")};
const int  ST_ZEBRA   = {light_index("zebra")};
""" + """
// Studio `s`'s light along d (camera space); `_environment` above.
vec3 studio_sky(int s, vec3 d, float scale, float soft, float light_gain) {
    vec3 horizon = ST_HORIZON[s] * scale;
    vec3 sky   = mix(horizon, ST_ZENITH[s] * scale, smoothstep(0.0, 1.0, d.y));
    vec3 below = mix(horizon * 0.25, ST_GROUND[s] * scale, smoothstep(0.0, 1.0, -d.y));
    float edge = 0.08 + soft * 0.4;
    vec3 c = mix(below, sky, smoothstep(-edge, edge, d.y));
    for (int i = 3 * s; i < 3 * s + 3; ++i)
        c += ST_LIGHT_COLOR[i] * light_gain
           * smoothstep(1.0 - (ST_LIGHT_WIDTH[i] + soft * 0.5), 1.0, dot(d, ST_LIGHT_DIR[i]));
    return c;
}

vec3 studio_diffuse(int s, vec3 n) {
    int k = 9 * s;
    return max(ST_DIFFUSE[k] + ST_DIFFUSE[k + 1] * n.x + ST_DIFFUSE[k + 2] * n.y
             + ST_DIFFUSE[k + 3] * n.z + ST_DIFFUSE[k + 4] * n.x * n.y + ST_DIFFUSE[k + 5] * n.y * n.z
             + ST_DIFFUSE[k + 6] * n.x * n.z + ST_DIFFUSE[k + 7] * (3.0 * n.z * n.z - 1.0)
             + ST_DIFFUSE[k + 8] * (n.x * n.x - n.y * n.y), vec3(0.0));
}

// Where the ray `rd` goes off a surface facing n, both in camera space. A voxel normal at the
// silhouette can tip just past grazing and face away from the camera, where the reflection
// jumps to the opposite side (an inverted rim one pixel wide): it is held in front of grazing.
vec3 studio_mirror(vec3 n, vec3 rd) {
    float nv = dot(n, rd);
    if (nv > 0.0) {
        vec3  t = n - rd * nv;              // the part across the view ray
        float l = length(t);
        n = (l > 1e-4) ? normalize(t / l - rd * 1e-3) : -rd;
    }
    return reflect(rd, n);
}

// The normal a ball seen straight ahead has where it mirrors along r. Used in place of the
// surface's own, so a shape at the edge of a perspective view is lit like one in its middle.
vec3 studio_ball(vec3 r) {
    vec3 h = r + vec3(0.0, 0.0, 1.0);
    float l = length(h);
    return (l > 1e-4) ? h / l : vec3(0.0, 1.0, 0.0);
}

// The surface in studio `s`: linear colour. `n` and `rd` are in camera space. Light travelling
// inside (`subsurface`, 0..1) evens the shading out: about half way to the studio's mean light.
vec3 studio_shade(int s, vec3 color, float metal, float rough, float specular, float subsurface,
                  vec3 n, vec3 rd) {
    vec3 r = studio_mirror(n, rd);
    vec3 b = studio_ball(r);
    float gloss = 1.0 - rough, fl = 0.25 + 0.55 * metal;
    float fres = pow(1.0 - clamp(b.z, 0.0, 1.0), 3.0);
    vec3 c = color * (1.0 - metal) * mix(studio_diffuse(s, b), ST_DIFFUSE[9 * s], 0.5 * subsurface)
           + mix(vec3(specular), color, metal) * (fl + (1.0 - fl) * fres)
             * studio_sky(s, r, 0.5 + 0.5 * metal, rough, 1.0 + 16.0 * gloss * gloss);
    return min(c, vec3(1.0));
}

// A readout: linear colour. `bend` is the curvature from -1 to 1, read by "curvature" alone.
vec3 studio_readout(int what, vec3 n, vec3 rd, float bend) {
    vec3 b = studio_ball(studio_mirror(n, rd));
    if (what == ST_NORMALS) return pow(b * 0.5 + 0.5, vec3(2.2));
    if (what == ST_ZEBRA)   return vec3(smoothstep(-0.05, 0.05, sin((b.x + b.y) * 0.707 * 20.0)));
    return mix(ST_FLAT, bend < 0.0 ? ST_CONCAVE : ST_CONVEX, min(abs(bend), 1.0));
}
"""
