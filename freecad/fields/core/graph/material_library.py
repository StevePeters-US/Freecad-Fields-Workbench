# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.material_library

Ready-made materials: node graphs, built here, that a document gets a copy of
(`api.add_library_material`) and can then change like its own. They need no picture files, only
noise and patterns, in millimetres, sized for something about 100 mm large.

`LIBRARY` maps a category to {name: function making the graph}; `library_graph(name)` calls it.
"""
from freecad.fields.core.graph.material_nodes import OUTPUT_TYPE

LIBRARY = {}
_COLUMN, _ROW = 230.0, 190.0


class _Graph:
    """Builds a material's graph. A wire is (node id, output name); wherever a function takes a
    value or a colour it takes a wire too."""

    def __init__(self):
        self.nodes, self.wires, self._depth = [], [], {}

    def node(self, ntype, out, params, **inputs):
        nid = f"{ntype}{len(self.nodes) + 1}"
        wires = []
        for name, value in inputs.items():
            wires += [(name, v) for v in (value if isinstance(value, list) else [value]) if v is not None]
        depth = 1 + max((self._depth[v[0]] for _n, v in wires), default=-1)
        self._depth[nid] = depth
        row = sum(d == depth for d in self._depth.values()) - 1
        self.nodes.append({"id": nid, "type": ntype, "params": params, "pos": [depth * _COLUMN, row * _ROW]})
        self.wires += [{"from_node": v[0], "from_socket": v[1], "to_node": nid, "to_socket": n}
                       for n, v in wires]
        return nid, out

    @staticmethod
    def _split(**given):
        """({param: number or colour}, {param: wire}) of `given`; None is neither."""
        is_wire = lambda v: isinstance(v, tuple) and len(v) == 2 and isinstance(v[0], str)
        return ({k: list(v) if isinstance(v, tuple) else v for k, v in given.items()
                 if v is not None and not is_wire(v)},
                {k: v for k, v in given.items() if is_wire(v)})

    def noise(self, kind="Perlin", scale=10.0, mapping=None, shift=None, **params):
        return self.node("noise_3d_field", "Value", {"noise_type": kind, "scale": scale, **params},
                         Mapping=mapping, Shift=shift)

    def flat(self, kind="Perlin", scale=10.0, mapping=None, shift=None, **params):
        """A noise that is constant along its direction (Z)."""
        return self.node("noise_2d_field", "Value", {"noise_type": kind, "scale": scale,
                                                     "direction": [0.0, 0.0, 1.0], **params},
                         Mapping=mapping, Shift=shift)

    def edges(self, scale, **params):
        """0 on the borders between random cells, more towards their middles."""
        return self.noise("Voronoi", scale, mode="Distance to Edge", detail=0.0, **params)

    def veins(self, scale, width=0.0, **params):
        """1 along thin branching lines, 0 off them. `width` 0 covers about a tenth of the surface,
        0.1 about a quarter."""
        lines = self.noise("Ridged", scale, detail=2.0, offset=1.0, gain=1.8, **params)
        return self.step(lines, 1.53 - width, 1.66)

    def mapping(self, location=(0, 0, 0), rotation=(0, 0, 0), scale=(1, 1, 1), of=None):
        return self.node("mapping", "Mapping", {"location": [float(v) for v in location],
                                                "rotation": [float(v) for v in rotation],
                                                "scale": [float(v) for v in scale]}, Mapping=of)

    def ramp(self, value, stops, lo=-1.0, hi=1.0, shift=None):
        return self.node("color_ramp", "Color", {"min": lo, "max": hi, "stops": [[t, list(c)] for t, c in stops]},
                         Value=value, Shift=shift)

    def mix(self, a, b, factor=0.5, mode="Mix"):
        plain, wired = self._split(a=a, b=b, factor=factor)
        names = {"a": "color_a", "b": "color_b", "factor": "factor"}
        return self.node("mix_color", "Color", {"mode": mode, **{names[k]: v for k, v in plain.items()}},
                         **{{"a": "A", "b": "B", "factor": "Factor"}[k]: v for k, v in wired.items()})

    def math(self, operation, value, a=1.0, b=1.0):
        plain, wired = self._split(value=value, a=a, b=b)
        return self.node("math", "Value", {"operation": operation, **plain},
                         **{{"value": "Value", "a": "A", "b": "B"}[k]: v for k, v in wired.items()})

    def step(self, value, lo, hi):
        """0 up to `lo`, 1 from `hi` on, smooth between (the other way round if lo > hi)."""
        return self.math("Smooth Step", value, lo, hi)

    def line(self, value, times, plus):
        return self.math("Add", self.math("Multiply", value, times), plus)

    def pattern(self, kind, width, height=None, mapping=None, **params):
        """(value, random) of a pattern."""
        nid, _out = self.node("pattern", "Value", {"kind": kind, "width": float(width),
                                                   "height": float(height or width), **params}, Mapping=mapping)
        return (nid, "Value"), (nid, "Random")

    def surface(self, what, width=2.0):
        return self.node("surface", what, {"edge_width": width})

    def copies(self, lo, hi, seed=0, what="Value"):
        return self.node("random_per_copy", what, {"min": lo, "max": hi, "seed": seed})

    def out(self, color=None, roughness=None, metallic=None, bump=None, subsurface=None,
            transmission=None, emission=None, **params):
        plain, wired = self._split(color=color, roughness=roughness, metallic=metallic,
                                   subsurface=subsurface, transmission=transmission)
        if emission is not None:
            p, w = self._split(emission=emission)
            wired.update(w)
            plain.update({"color_emission": v for v in p.values()})
        if bump is not None:
            wired["bump"] = bump
        self.node(OUTPUT_TYPE, None, {**plain, **params}, **{k.capitalize(): v for k, v in wired.items()})
        self.nodes[-1]["id"] = "out"
        for w in self.wires:
            if w["to_node"].startswith(OUTPUT_TYPE):
                w["to_node"] = "out"
        return {"nodes": self.nodes, "wires": self.wires}


def _material(category, name):
    def add(make):
        LIBRARY.setdefault(category, {})[name] = make
        return make
    return add


def names():
    """Every library material's name, category by category."""
    return [n for group in LIBRARY.values() for n in group]


def library_graph(name):
    """A new graph of the library material `name`. ValueError when there is none."""
    for group in LIBRARY.values():
        if name in group:
            return group[name](_Graph())
    raise ValueError(f"no library material {name!r}; there are: {', '.join(names())}")


# ---- wood ---------------------------------------------------------------------------------

def _wood(g, colors, scale, along="Z", gloss=0.55, distortion=0.5, pores=0.3, relief=0.1):
    """Growth rings about an axis off to the side, so faces show arches; fibres along the grain."""
    turn = {"Z": (0, 0, 0), "X": (0, 90, 0), "Y": (90, 0, 0)}[along]
    place = g.mapping(rotation=turn, location=(37.0, 21.0, 0.0))
    copy = g.copies(-400.0, 400.0, what="Vector")
    rings = g.flat("Wave", scale, place, copy, mode="Rings", detail=2.0, roughness=0.45, distortion=distortion)
    sway = g.noise("Perlin", 34.0, g.mapping(scale=(1, 1, 3), of=place), copy, detail=1.0, amplitude=0.3)
    fibre = g.noise("Perlin", 0.8, g.mapping(scale=(1, 1, 18), of=place), copy, detail=1.0, amplitude=0.16)
    color = g.ramp(rings, colors, shift=[sway, fibre, g.copies(-0.12, 0.12, 3)])
    pore = g.step(g.noise("Perlin", 0.55, g.mapping(scale=(1, 1, 22), of=place), copy, detail=0.0), 0.35, 0.6)
    dark = g.mix(color, tuple(0.45 * c for c in colors[-1][1]), g.math("Multiply", pore, pores))
    height = g.math("Subtract", g.math("Multiply", rings, -0.4), pore)
    return g.out(dark, g.line(rings, 0.08, gloss), bump=height, bump_height=relief)


@_material("Wood", "Oak")
def _oak(g):
    return _wood(g, ((0.0, (0.76, 0.58, 0.38)), (0.4, (0.70, 0.51, 0.32)), (0.75, (0.58, 0.40, 0.23)),
                     (1.0, (0.40, 0.25, 0.13))), 6.0, gloss=0.62, pores=0.55)


@_material("Wood", "Walnut")
def _walnut(g):
    return _wood(g, ((0.0, (0.45, 0.30, 0.20)), (0.45, (0.36, 0.23, 0.15)), (0.8, (0.25, 0.15, 0.10)),
                     (1.0, (0.15, 0.09, 0.06))), 9.0, gloss=0.42, distortion=0.9)


@_material("Wood", "Cherry")
def _cherry(g):
    return _wood(g, ((0.0, (0.74, 0.44, 0.28)), (0.5, (0.66, 0.36, 0.21)), (1.0, (0.50, 0.24, 0.14))),
                 11.0, gloss=0.32, distortion=0.6, pores=0.12, relief=0.03)


@_material("Wood", "Zebrawood")
def _zebrawood(g):
    return _wood(g, ((0.0, (0.80, 0.63, 0.40)), (0.52, (0.72, 0.53, 0.32)), (0.62, (0.28, 0.17, 0.10)),
                     (1.0, (0.20, 0.12, 0.07))), 5.0, gloss=0.35, distortion=0.35, relief=0.05)


@_material("Wood", "Driftwood")
def _driftwood(g):
    long = g.mapping(scale=(1, 1, 9))
    cracks = g.noise("Ridged", 3.5, long, detail=3.0, offset=1.0, gain=2.0)
    tone = g.noise("Perlin", 22.0, g.mapping(scale=(1, 1, 3)), detail=3.0)
    color = g.ramp(tone, ((0.0, (0.26, 0.23, 0.20)), (0.5, (0.52, 0.48, 0.43)), (1.0, (0.76, 0.73, 0.67))),
                   shift=g.line(cracks, -0.45, 0.62))
    return g.out(color, 0.92, bump=g.math("Multiply", cracks, -1.0), bump_height=0.35)


@_material("Wood", "Parquet")
def _parquet(g):
    up, rnd = g.pattern("Herringbone", 32.0, 8.0, joint=0.25, bevel=0.35, blend=0.02)
    long = g.noise("Perlin", 1.6, shift=g.math("Multiply", rnd, 900.0), detail=3.0, roughness=0.6)
    color = g.ramp(long, ((0.0, (0.40, 0.23, 0.12)), (0.5, (0.55, 0.34, 0.18)), (1.0, (0.68, 0.45, 0.26))),
                   shift=g.line(rnd, 0.6, -0.3))
    return g.out(g.mix((0.10, 0.06, 0.04), color, g.step(up, 0.0, 0.5)), 0.28, bump=up, bump_height=0.25)


@_material("Wood", "Birch Plywood")
def _plywood(g):
    layer = g.flat("Wave", 6.0, g.mapping(rotation=(0, 90, 0)), mode="Square", roughness=1.0, detail=0.0)
    fibre = g.noise("Perlin", 0.7, g.mapping(scale=(10, 1, 1)), detail=1.0)
    end = g.noise("Perlin", 0.5, detail=1.0)
    light = g.ramp(fibre, ((0.0, (0.80, 0.66, 0.46)), (1.0, (0.90, 0.78, 0.59))))
    dark = g.ramp(end, ((0.0, (0.50, 0.34, 0.20)), (1.0, (0.70, 0.52, 0.34))))
    side = g.math("Subtract", 1.0, g.step(g.math("Absolute", g.surface("Up")), 0.6, 0.8))
    return g.out(g.mix(light, dark, g.math("Multiply", side, g.step(layer, -0.1, 0.1))), 0.55)


# ---- stone --------------------------------------------------------------------------------

def _marble(g, base, vein, scale, width, gloss=0.12, warp=0.7, fine=0.4, **out):
    cloud = g.ramp(g.noise("Perlin", scale * 1.4, detail=4.0), base, -0.5, 0.5)
    line = g.math("Maximum", g.veins(scale, width, distortion=warp),
                  g.math("Multiply", g.veins(scale * 0.4, width - 0.05, distortion=warp, seed=7), fine))
    return g.out(g.mix(cloud, vein, line), gloss, **out)


@_material("Stone", "Green Marble")
def _green_marble(g):
    return _marble(g, ((0.0, (0.03, 0.12, 0.08)), (0.5, (0.07, 0.22, 0.15)), (1.0, (0.16, 0.36, 0.25))),
                   (0.62, 0.78, 0.66), 32.0, 0.04)


@_material("Stone", "Black and Gold Marble")
def _portoro(g):
    return _marble(g, ((0.0, (0.015, 0.015, 0.02)), (1.0, (0.07, 0.065, 0.07))), (0.86, 0.62, 0.26),
                   40.0, 0.0, gloss=0.08, warp=1.0, fine=0.6)


@_material("Stone", "Red Marble")
def _red_marble(g):
    return _marble(g, ((0.0, (0.30, 0.07, 0.05)), (0.5, (0.47, 0.14, 0.10)), (1.0, (0.62, 0.27, 0.20))),
                   (0.90, 0.82, 0.76), 27.0, 0.02)


@_material("Stone", "Travertine")
def _travertine(g):
    flat = g.mapping(scale=(5, 5, 1))
    bands = g.noise("Perlin", 7.0, flat, detail=4.0, roughness=0.55, distortion=0.3)
    holes = g.step(g.noise("Perlin", 2.4, g.mapping(scale=(2.5, 2.5, 1)), detail=2.0, seed=4), 0.34, 0.5)
    color = g.ramp(bands, ((0.0, (0.66, 0.53, 0.39)), (0.45, (0.80, 0.70, 0.55)), (1.0, (0.91, 0.85, 0.74))))
    return g.out(g.mix(color, (0.42, 0.32, 0.22), holes), g.line(holes, 0.4, 0.45),
                 bump=g.math("Multiply", holes, -1.0), bump_height=0.6)


@_material("Stone", "Granite")
def _granite(g):
    grain = g.noise("Voronoi", 2.6, mode="F1", detail=0.0)
    speck = g.noise("Perlin", 1.3, detail=1.0, seed=3)
    color = g.ramp(grain, ((0.0, (0.82, 0.78, 0.76)), (0.4, (0.66, 0.60, 0.58)), (0.7, (0.55, 0.42, 0.39)),
                           (1.0, (0.36, 0.33, 0.33))), 0.0, 0.9)
    return g.out(g.mix(color, (0.05, 0.05, 0.06), g.step(speck, 0.22, 0.32)), 0.22)


@_material("Stone", "Terrazzo")
def _terrazzo(g):
    size = g.edges(7.0, randomness=1.0)
    chip = g.step(size, 0.07, 0.10)
    tone = g.ramp(g.noise("Value", 6.0, detail=0.0, seed=5),
                  ((0.0, (0.20, 0.33, 0.33)), (0.28, (0.80, 0.45, 0.32)), (0.5, (0.90, 0.80, 0.66)),
                   (0.72, (0.93, 0.70, 0.34)), (1.0, (0.35, 0.30, 0.36))))
    keep = g.step(g.noise("Value", 8.5, detail=0.0, seed=9), -0.25, -0.15)
    ground = g.ramp(g.noise("Perlin", 0.8, detail=2.0), ((0.0, (0.80, 0.78, 0.74)), (1.0, (0.92, 0.91, 0.88))))
    return g.out(g.mix(ground, tone, g.math("Multiply", chip, keep)), 0.18)


@_material("Stone", "Malachite")
def _malachite(g):
    field = g.noise("Perlin", 26.0, detail=1.0, distortion=0.4)
    rings = g.math("Sine", g.math("Multiply", field, 34.0))
    fine = g.math("Sine", g.math("Multiply", field, 121.0))
    color = g.ramp(rings, ((0.0, (0.00, 0.16, 0.10)), (0.4, (0.02, 0.36, 0.23)), (0.75, (0.10, 0.56, 0.38)),
                           (1.0, (0.45, 0.80, 0.62))), shift=g.math("Multiply", fine, 0.12))
    return g.out(color, 0.14)


@_material("Stone", "Lapis Lazuli")
def _lapis(g):
    blue = g.ramp(g.noise("Perlin", 9.0, detail=5.0, roughness=0.6),
                  ((0.0, (0.02, 0.05, 0.25)), (0.5, (0.05, 0.13, 0.50)), (0.85, (0.14, 0.27, 0.66)),
                   (1.0, (0.62, 0.68, 0.80))))
    fleck = g.math("Multiply", g.step(g.noise("Perlin", 1.0, detail=2.0, seed=2), 0.42, 0.5),
                   g.step(g.noise("Perlin", 12.0, seed=8), 0.0, 0.3))
    return g.out(g.mix(blue, (0.95, 0.76, 0.32), fleck), g.line(fleck, 0.15, 0.16), fleck)


@_material("Stone", "Layered Sandstone")
def _sandstone(g):
    layer = g.noise("Perlin", 5.0, g.mapping(scale=(12, 12, 1)), detail=4.0, roughness=0.6)
    grit = g.noise("Perlin", 0.5, detail=1.0)
    color = g.ramp(layer, ((0.0, (0.45, 0.19, 0.11)), (0.35, (0.71, 0.36, 0.20)), (0.6, (0.86, 0.57, 0.36)),
                           (0.8, (0.93, 0.76, 0.55)), (1.0, (0.62, 0.28, 0.17))), shift=g.math("Multiply", grit, 0.05))
    return g.out(color, 0.95, bump=g.math("Add", layer, g.math("Multiply", grit, 0.15)), bump_height=0.9)


@_material("Stone", "Obsidian")
def _obsidian(g):
    sheen = g.ramp(g.noise("Perlin", 30.0, g.mapping(scale=(1, 1, 4)), detail=2.0, distortion=1.0),
                   ((0.0, (0.008, 0.008, 0.012)), (0.7, (0.02, 0.018, 0.03)), (1.0, (0.10, 0.07, 0.13))))
    return g.out(sheen, 0.04)


# ---- metal --------------------------------------------------------------------------------

@_material("Metal", "Brushed Steel")
def _brushed(g):
    lines = g.noise("Perlin", 0.35, g.mapping(scale=(60, 1, 1)), detail=2.0)
    return g.out((0.72, 0.73, 0.75), g.line(lines, 0.10, 0.30), 1.0, bump=lines, bump_height=0.012)


@_material("Metal", "Aged Copper")
def _aged_copper(g):
    corner = g.surface("Edge", 3.0)
    cloud = g.noise("Perlin", 16.0, detail=5.0, roughness=0.6)
    green = g.step(g.math("Subtract", cloud, g.math("Multiply", corner, 1.1)), 0.02, 0.32)
    copper = g.ramp(g.noise("Perlin", 7.0, detail=3.0, seed=3),
                    ((0.0, (0.42, 0.18, 0.10)), (0.6, (0.78, 0.40, 0.25)), (1.0, (0.95, 0.58, 0.40))))
    patina = g.ramp(g.noise("Perlin", 2.5, detail=4.0, seed=6), ((0.0, (0.16, 0.42, 0.37)), (1.0, (0.50, 0.76, 0.66))))
    return g.out(g.mix(copper, patina, green), g.line(green, 0.5, 0.32), g.math("Subtract", 1.0, green),
                 bump=green, bump_height=0.15)


@_material("Metal", "Hammered Brass")
def _hammered_brass(g):
    dents = g.noise("Voronoi", 6.5, mode="Smooth F1", detail=0.0)
    dirt = g.step(g.surface("Edge", 3.0), 0.0, -0.4)
    tone = g.ramp(g.noise("Perlin", 14.0, detail=3.0), ((0.0, (0.66, 0.46, 0.18)), (1.0, (0.90, 0.70, 0.34))))
    return g.out(g.mix(tone, (0.13, 0.09, 0.05), g.math("Multiply", dirt, 0.8)), g.line(dirt, 0.4, 0.22), 1.0,
                 bump=dents, bump_height=0.9)


@_material("Metal", "Damascus Steel")
def _damascus(g):
    field = g.noise("Perlin", 20.0, g.mapping(scale=(2.5, 1, 1)), detail=2.0, distortion=0.6)
    bands = g.math("Sine", g.math("Multiply", field, 44.0))
    dark = g.step(bands, -0.35, 0.35)
    return g.out(g.mix((0.20, 0.20, 0.22), (0.74, 0.75, 0.78), dark), g.line(dark, -0.2, 0.42), 1.0,
                 bump=dark, bump_height=0.03)


@_material("Metal", "Cast Iron")
def _cast_iron(g):
    skin = g.noise("Perlin", 1.6, detail=3.0, roughness=0.6)
    worn = g.step(g.surface("Edge", 2.0), 0.25, 0.7)
    rust = g.math("Multiply", g.step(g.noise("Perlin", 15.0, detail=5.0, seed=4), 0.12, 0.4), 0.7)
    base = g.mix((0.13, 0.13, 0.14), (0.36, 0.16, 0.07), rust)
    return g.out(g.mix(base, (0.62, 0.61, 0.60), worn), g.math("Subtract", g.line(rust, 0.25, 0.62), g.math("Multiply", worn, 0.3)),
                 g.math("Subtract", 0.85, rust), bump=skin, bump_height=0.18)


@_material("Metal", "Chipped Paint")
def _chipped(g):
    edge = g.surface("Edge", 2.5)
    noise = g.noise("Perlin", 9.0, detail=5.0, roughness=0.62)
    bare = g.step(g.math("Add", g.math("Multiply", edge, 0.75), noise), 0.42, 0.46)
    paint = g.ramp(g.noise("Perlin", 40.0, detail=3.0, seed=5), ((0.0, (0.72, 0.42, 0.04)), (1.0, (0.90, 0.60, 0.08))))
    metal = g.ramp(g.noise("Perlin", 5.0, detail=4.0, seed=8), ((0.0, (0.28, 0.13, 0.07)), (0.55, (0.42, 0.36, 0.33)), (1.0, (0.62, 0.62, 0.63))))
    return g.out(g.mix(paint, metal, bare), g.line(bare, 0.15, 0.38), g.math("Multiply", bare, 0.8),
                 bump=g.math("Subtract", 0.0, bare), bump_height=0.18)


@_material("Metal", "Heat-Tinted Titanium")
def _titanium(g):
    flow = g.noise("Perlin", 55.0, detail=2.0, distortion=0.5)
    color = g.ramp(flow, ((0.0, (0.70, 0.66, 0.62)), (0.2, (0.86, 0.66, 0.32)), (0.4, (0.66, 0.30, 0.52)),
                          (0.6, (0.24, 0.24, 0.74)), (0.8, (0.20, 0.60, 0.80)), (1.0, (0.62, 0.80, 0.72))), -0.7, 0.7)
    return g.out(color, 0.22, 1.0)


# ---- made things ----------------------------------------------------------------------------

@_material("Crafted", "Leather")
def _leather(g):
    grain = g.edges(1.9)
    crease = g.noise("Ridged", 17.0, detail=3.0, offset=1.0, gain=1.6)
    pebble = g.step(grain, 0.0, 0.22)
    rub = g.step(g.surface("Edge", 4.0), 0.1, 0.7)
    tone = g.ramp(g.noise("Perlin", 25.0, detail=3.0), ((0.0, (0.22, 0.09, 0.04)), (1.0, (0.42, 0.20, 0.09))),
                  shift=g.math("Multiply", rub, 0.5))
    return g.out(g.mix((0.09, 0.035, 0.02), tone, g.line(pebble, 0.6, 0.4)), g.line(pebble, -0.18, 0.62),
                 bump=g.math("Subtract", pebble, g.math("Multiply", crease, 0.4)), bump_height=0.16)


@_material("Crafted", "Linen")
def _linen(g):
    up, rnd = g.pattern("Weave", 1.5, joint=0.12, bevel=0.2)
    slub = g.noise("Perlin", 4.0, detail=2.0)
    color = g.ramp(rnd, ((0.0, (0.62, 0.55, 0.44)), (1.0, (0.80, 0.74, 0.62))), 0.0, 1.0, shift=g.math("Multiply", slub, 0.3))
    return g.out(g.mix((0.25, 0.21, 0.16), color, g.step(up, 0.0, 0.7)), 0.95, bump=up, bump_height=0.3)


@_material("Crafted", "Wicker")
def _wicker(g):
    up, rnd = g.pattern("Weave", 7.0, 4.5, joint=0.4, bevel=0.6)
    fibre = g.noise("Perlin", 0.6, shift=g.math("Multiply", rnd, 500.0), detail=2.0)
    color = g.ramp(rnd, ((0.0, (0.46, 0.28, 0.13)), (0.5, (0.64, 0.43, 0.22)), (1.0, (0.78, 0.58, 0.34))), 0.0, 1.0,
                   shift=g.math("Multiply", fibre, 0.2))
    return g.out(g.mix((0.06, 0.035, 0.02), color, g.step(up, 0.05, 0.6)), 0.55, bump=up, bump_height=1.8)


@_material("Crafted", "Carbon Fiber")
def _carbon(g):
    up, rnd = g.pattern("Weave", 3.0, joint=0.0, bevel=0.1)
    return g.out(g.ramp(up, ((0.0, (0.01, 0.01, 0.012)), (1.0, (0.12, 0.12, 0.13))), 0.0, 1.0), 0.12, 0.3,
                 bump=up, bump_height=0.12)


@_material("Crafted", "Crackle Glaze")
def _crackle(g):
    line = g.step(g.edges(9.0), 0.035, 0.0)
    fine = g.step(g.edges(3.6, seed=4), 0.03, 0.0)
    cracks = g.math("Maximum", line, g.math("Multiply", fine, 0.45))
    glaze = g.ramp(g.noise("Perlin", 26.0, detail=3.0), ((0.0, (0.42, 0.66, 0.60)), (1.0, (0.72, 0.86, 0.79))))
    return g.out(g.mix(glaze, (0.20, 0.13, 0.08), cracks), 0.07, bump=g.math("Multiply", cracks, -1.0), bump_height=0.05)


@_material("Crafted", "Kintsugi")
def _kintsugi(g):
    seam = g.step(g.edges(38.0, distortion=0.25), 0.030, 0.018)
    china = g.ramp(g.noise("Perlin", 40.0, detail=2.0), ((0.0, (0.90, 0.90, 0.88)), (1.0, (0.97, 0.97, 0.95))))
    return g.out(g.mix(china, (1.0, 0.74, 0.30), seam), g.line(seam, 0.12, 0.10), seam, bump=seam, bump_height=0.5)


@_material("Crafted", "Glazed Tiles")
def _zellige(g):
    up, rnd = g.pattern("Bricks", 11.0, 11.0, offset=0.0, joint=0.5, bevel=0.5)
    color = g.ramp(rnd, ((0.0, (0.02, 0.15, 0.30)), (0.35, (0.03, 0.30, 0.44)), (0.7, (0.07, 0.46, 0.52)), (1.0, (0.30, 0.66, 0.64))), 0.0, 1.0,
                   shift=g.math("Multiply", g.noise("Perlin", 6.0, detail=2.0), 0.12))
    wave = g.noise("Perlin", 5.0, shift=g.math("Multiply", rnd, 700.0), detail=1.0)
    face = g.step(up, 0.0, 0.4)
    return g.out(g.mix((0.62, 0.58, 0.51), color, face), g.line(face, -0.75, 0.85),
                 bump=g.math("Add", up, g.math("Multiply", wave, 0.3)), bump_height=0.4)


@_material("Crafted", "Worn Terracotta")
def _terracotta(g):
    dust = g.step(g.math("Add", g.noise("Perlin", 18.0, detail=5.0, roughness=0.62), g.math("Multiply", g.surface("Edge", 3.0), 0.3)), 0.10, 0.45)
    clay = g.ramp(g.noise("Perlin", 9.0, detail=4.0, seed=3), ((0.0, (0.55, 0.23, 0.12)), (1.0, (0.76, 0.40, 0.24))))
    grit = g.noise("Perlin", 0.7, detail=2.0)
    return g.out(g.mix(clay, (0.84, 0.76, 0.68), g.math("Multiply", dust, 0.7)), 0.95, bump=grit, bump_height=0.10)


# ---- skins --------------------------------------------------------------------------------

@_material("Creature", "Dragon Scales")
def _dragon(g):
    up, rnd = g.pattern("Scales", 8.0, 9.0, joint=0.3, bevel=1.0, projection="Box")
    color = g.ramp(rnd, ((0.0, (0.02, 0.12, 0.10)), (0.5, (0.04, 0.26, 0.17)), (1.0, (0.16, 0.42, 0.20))), 0.0, 1.0,
                   shift=g.math("Multiply", g.noise("Perlin", 40.0, detail=2.0), 0.5))
    return g.out(g.mix((0.02, 0.02, 0.015), g.mix(color, (0.78, 0.62, 0.24), g.math("Multiply", g.step(up, 0.75, 1.0), 0.45)), g.step(up, 0.0, 0.35)),
                 0.28, 0.35, bump=up, bump_height=1.4)


@_material("Creature", "Snake Skin")
def _snake(g):
    up, rnd = g.pattern("Hexagons", 4.0, joint=0.35, bevel=0.7)
    band = g.step(g.math("Sine", g.math("Multiply", g.noise("Perlin", 22.0, detail=1.0), 9.0)), -0.2, 0.25)
    light = g.ramp(rnd, ((0.0, (0.60, 0.48, 0.28)), (1.0, (0.80, 0.70, 0.46))), 0.0, 1.0)
    dark = g.ramp(rnd, ((0.0, (0.12, 0.07, 0.04)), (1.0, (0.28, 0.17, 0.09))), 0.0, 1.0)
    return g.out(g.mix((0.05, 0.035, 0.02), g.mix(light, dark, band), g.step(up, 0.0, 0.5)), 0.30, bump=up, bump_height=0.7)


@_material("Creature", "Bone")
def _bone(g):
    pit = g.step(g.noise("Perlin", 1.5, g.mapping(scale=(1, 1, 3)), detail=2.0), 0.35, 0.6)
    dirt = g.step(g.surface("Edge", 3.0), 0.0, -0.5)
    color = g.ramp(g.noise("Perlin", 16.0, detail=4.0), ((0.0, (0.76, 0.67, 0.50)), (1.0, (0.93, 0.88, 0.76))))
    return g.out(g.mix(color, (0.30, 0.20, 0.11), g.math("Maximum", g.math("Multiply", pit, 0.5), g.math("Multiply", dirt, 0.75))), 0.5,
                 bump=g.math("Multiply", pit, -1.0), bump_height=0.2, subsurface=0.35, subsurface_depth=1.5,
                 color_subsurface=[1.0, 0.75, 0.5])


# ---- light inside (subsurface) --------------------------------------------------------------

@_material("Subsurface", "Jade")
def _jade(g):
    cloud = g.noise("Perlin", 24.0, detail=5.0, roughness=0.55, distortion=0.8)
    vein = g.veins(20.0, 0.02, distortion=0.8, seed=5)
    color = g.ramp(cloud, ((0.0, (0.05, 0.34, 0.17)), (0.45, (0.16, 0.52, 0.30)), (0.8, (0.36, 0.68, 0.45)), (1.0, (0.72, 0.86, 0.68))),
                   -0.6, 0.7)
    return g.out(g.mix(color, (0.86, 0.92, 0.80), g.math("Multiply", vein, 0.5)), 0.14, subsurface=1.0,
                 subsurface_depth=7.0, color_subsurface=[0.45, 1.0, 0.55])


@_material("Subsurface", "White Jade")
def _white_jade(g):
    color = g.ramp(g.noise("Perlin", 26.0, detail=4.0, distortion=0.6),
                   ((0.0, (0.74, 0.80, 0.70)), (0.7, (0.90, 0.92, 0.85)), (1.0, (0.80, 0.68, 0.48))))
    return g.out(color, 0.16, subsurface=1.0, subsurface_depth=9.0, color_subsurface=[0.9, 1.0, 0.75])


@_material("Subsurface", "Alabaster")
def _alabaster(g):
    vein = g.veins(34.0, 0.05, distortion=0.9)
    color = g.ramp(g.noise("Perlin", 30.0, detail=4.0), ((0.0, (0.88, 0.80, 0.70)), (1.0, (0.97, 0.94, 0.89))))
    return g.out(g.mix(color, (0.72, 0.48, 0.30), g.math("Multiply", vein, 0.55)), 0.3, subsurface=1.0,
                 subsurface_depth=12.0, color_subsurface=[1.0, 0.72, 0.45])


@_material("Subsurface", "Beeswax")
def _beeswax(g):
    lump = g.noise("Perlin", 8.0, detail=2.0)
    return g.out(g.ramp(lump, ((0.0, (0.86, 0.56, 0.16)), (1.0, (0.96, 0.74, 0.30)))), 0.42, bump=lump, bump_height=0.12,
                 subsurface=1.0, subsurface_depth=8.0, color_subsurface=[1.0, 0.55, 0.12])


@_material("Subsurface", "Candle Wax")
def _candle(g):
    return g.out((0.95, 0.90, 0.80), 0.35, bump=g.noise("Perlin", 12.0, detail=1.0), bump_height=0.15,
                 subsurface=0.8, subsurface_depth=3.5, color_subsurface=[1.0, 0.78, 0.55])


@_material("Subsurface", "Skin")
def _skin(g):
    pore = g.step(g.edges(1.1), 0.0, 0.25)
    blush = g.ramp(g.noise("Perlin", 22.0, detail=3.0), ((0.0, (0.72, 0.42, 0.33)), (0.6, (0.83, 0.58, 0.46)), (1.0, (0.88, 0.66, 0.54))))
    return g.out(blush, 0.45, bump=pore, bump_height=0.035, subsurface=1.0, subsurface_depth=4.0,
                 color_subsurface=[1.0, 0.35, 0.18])


@_material("Subsurface", "Soap")
def _soap(g):
    swirl = g.noise("Perlin", 30.0, detail=3.0, distortion=1.4)
    return g.out(g.ramp(swirl, ((0.0, (0.55, 0.42, 0.72)), (0.5, (0.78, 0.70, 0.88)), (1.0, (0.95, 0.92, 0.97)))), 0.28,
                 subsurface=1.0, subsurface_depth=6.0, color_subsurface=[0.9, 0.7, 1.0])


@_material("Subsurface", "Coral")
def _coral(g):
    pores = g.step(g.noise("Voronoi", 2.4, mode="F1", detail=0.0), 0.42, 0.18)
    color = g.ramp(g.noise("Perlin", 18.0, detail=3.0), ((0.0, (0.80, 0.24, 0.20)), (1.0, (0.96, 0.50, 0.38))))
    return g.out(g.mix(color, (0.42, 0.07, 0.08), pores), 0.6, bump=g.math("Multiply", pores, -1.0), bump_height=0.6,
                 subsurface=0.8, subsurface_depth=3.0, color_subsurface=[1.0, 0.4, 0.3])


@_material("Subsurface", "Salmon")
def _salmon(g):
    band = g.flat("Wave", 13.0, g.mapping(rotation=(90, 0, 0)), mode="Rings", detail=2.0, distortion=0.5)
    fat = g.step(band, 0.72, 0.95)
    return g.out(g.mix((0.93, 0.42, 0.24), (0.99, 0.80, 0.68), fat), 0.25, bump=fat, bump_height=0.08,
                 subsurface=1.0, subsurface_depth=5.0, color_subsurface=[1.0, 0.45, 0.25])


# ---- glass, gems and liquids ----------------------------------------------------------------

def _clear(g, color, depth, ior=1.5, roughness=0.0, **out):
    return g.out(color, roughness, transmission=1.0, transmission_depth=depth, ior=ior, **out)


@_material("Clear", "Clear Glass")
def _glass(g):
    return _clear(g, (0.86, 0.96, 0.92), 60.0)


@_material("Clear", "Bottle Glass")
def _bottle(g):
    return _clear(g, (0.12, 0.50, 0.22), 30.0, bump=g.noise("Perlin", 14.0, detail=1.0), bump_height=0.10)


@_material("Clear", "Cobalt Glass")
def _cobalt(g):
    return _clear(g, (0.10, 0.22, 0.88), 24.0)


@_material("Clear", "Frosted Glass")
def _frosted(g):
    return _clear(g, (0.88, 0.96, 0.98), 40.0, roughness=0.42)


@_material("Clear", "Sea Glass")
def _sea_glass(g):
    pit = g.noise("Perlin", 1.2, detail=2.0)
    return _clear(g, (0.30, 0.82, 0.70), 40.0, roughness=0.5, bump=pit, bump_height=0.05)


@_material("Clear", "Stained Glass")
def _stained(g):
    lead = g.step(g.edges(17.0), 0.06, 0.045)
    color = g.ramp(g.noise("Value", 15.0, detail=0.0, seed=3),
                   ((0.0, (0.85, 0.06, 0.06)), (0.25, (0.96, 0.62, 0.05)), (0.5, (0.12, 0.60, 0.20)),
                    (0.75, (0.05, 0.25, 0.85)), (1.0, (0.55, 0.10, 0.70))), -0.8, 0.8)
    return g.out(g.mix(color, (0.10, 0.10, 0.11), lead), g.line(lead, 0.5, 0.05), g.math("Multiply", lead, 0.6),
                 transmission=g.math("Subtract", 1.0, lead), transmission_depth=14.0, bump=lead, bump_height=0.4)


@_material("Clear", "Water")
def _water(g):
    return _clear(g, (0.42, 0.82, 0.86), 80.0, ior=1.33)


@_material("Clear", "Rippled Water")
def _rippled(g):
    return _clear(g, (0.42, 0.82, 0.86), 80.0, ior=1.33, bump=g.noise("Perlin", 9.0, detail=2.0, roughness=0.4), bump_height=0.5)


@_material("Clear", "Ice")
def _ice(g):
    crack = g.veins(24.0, 0.0, distortion=0.6)
    frost = g.step(g.noise("Perlin", 20.0, detail=5.0, seed=3), 0.05, 0.5)
    return g.out(g.mix((0.66, 0.87, 0.95), (0.95, 0.98, 1.0), crack), g.line(frost, 0.40, 0.03), ior=1.31,
                 transmission=g.math("Subtract", 1.0, g.math("Multiply", crack, 0.65)), transmission_depth=35.0,
                 bump=g.noise("Perlin", 7.0, detail=3.0), bump_height=0.25)


@_material("Clear", "Amber")
def _amber(g):
    return _clear(g, (0.96, 0.55, 0.12), 34.0, ior=1.54, roughness=0.02, bump=g.noise("Perlin", 16.0, detail=1.0), bump_height=0.15)


@_material("Clear", "Honey")
def _honey(g):
    return _clear(g, (0.97, 0.62, 0.12), 26.0, ior=1.49)


@_material("Clear", "Ruby")
def _ruby(g):
    return _clear(g, (0.92, 0.10, 0.16), 26.0, ior=1.77)


@_material("Clear", "Emerald")
def _emerald(g):
    inside = g.noise("Perlin", 6.0, detail=3.0)
    return _clear(g, (0.10, 0.74, 0.36), 26.0, ior=1.58, bump=inside, bump_height=0.02)


@_material("Clear", "Amethyst")
def _amethyst(g):
    high = g.step(g.surface("Z"), -20.0, 45.0)
    return _clear(g, g.mix((0.93, 0.90, 0.97), (0.55, 0.24, 0.80), high), 32.0, ior=1.54)


@_material("Clear", "Diamond")
def _diamond(g):
    return _clear(g, (0.97, 0.98, 1.0), 80.0, ior=2.42)


# ---- glow ---------------------------------------------------------------------------------

@_material("Glow", "Lava")
def _lava(g):
    crack = g.edges(15.0, distortion=0.35)
    rough = g.noise("Perlin", 5.0, detail=4.0)
    heat = g.step(g.math("Add", crack, g.math("Multiply", rough, 0.05)), 0.13, 0.0)
    crust = g.ramp(rough, ((0.0, (0.02, 0.015, 0.015)), (1.0, (0.12, 0.09, 0.08))))
    light = g.ramp(heat, ((0.0, (0.0, 0.0, 0.0)), (0.35, (0.45, 0.03, 0.0)), (0.7, (1.0, 0.33, 0.02)), (1.0, (1.0, 0.82, 0.32))), 0.0, 1.0)
    return g.out(crust, 0.85, emission=light, emission_strength=3.0,
                 bump=g.math("Add", g.math("Multiply", rough, 0.35), g.step(crack, 0.0, 0.22)), bump_height=1.8)


@_material("Glow", "Embers")
def _embers(g):
    cell = g.edges(6.0)
    breath = g.step(g.noise("Perlin", 14.0, detail=3.0), -0.1, 0.5)
    heat = g.math("Multiply", breath, g.step(cell, 0.02, 0.3))
    ash = g.ramp(g.noise("Perlin", 2.0, detail=3.0), ((0.0, (0.05, 0.045, 0.045)), (1.0, (0.38, 0.36, 0.35))))
    light = g.ramp(heat, ((0.0, (0.0, 0.0, 0.0)), (0.5, (0.65, 0.07, 0.0)), (1.0, (1.0, 0.42, 0.06))), 0.0, 1.0)
    return g.out(ash, 0.95, emission=light, emission_strength=2.0, bump=g.step(cell, 0.0, 0.25), bump_height=0.8)


@_material("Glow", "Neon")
def _neon(g):
    return g.out((0.05, 0.05, 0.05), 0.2, emission=(1.0, 0.10, 0.42), emission_strength=1.3)


@_material("Glow", "Rune Stone")
def _rune(g):
    stone = g.noise("Perlin", 3.0, detail=5.0, roughness=0.6)
    corner = g.step(g.surface("Edge", 2.0), -0.25, -0.75)
    base = g.ramp(stone, ((0.0, (0.13, 0.14, 0.16)), (1.0, (0.40, 0.42, 0.44))))
    return g.out(base, 0.9, emission=g.mix((0.0, 0.0, 0.0), (0.08, 0.62, 1.0), corner), emission_strength=3.0,
                 bump=stone, bump_height=0.35)
