# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.noise_kernels

Noise kernels (contract v2) and their registry. `base.py` holds the contract and the shared
driver. `NOISE_TYPES` maps a `noise_type` name to its kernel class, in the order of the spec's
type table (the order a UI lists them); `NOISE_MODES` maps it to the kernel's mode names.

Every kernel is validated on import, so a malformed declaration fails on `import freecad.fields`.

Nothing here registers into `formula_eval`'s `EVAL_NS`: that evaluator belongs to the deleted
subgraph path, and a value field never goes through a formula.
"""
from freecad.fields.core.sdf.sdf.noise_kernels import perlin, simplex_value, voronoi, wave
from freecad.fields.core.sdf.sdf.noise_kernels.base import GLSL_COMMON, driver_name, glsl_kernel_source

_ALL = (*perlin.KERNELS, *simplex_value.KERNELS, *voronoi.KERNELS, *wave.KERNELS)

for _k in _ALL:
    _k.validate()

#: name -> kernel class, in the spec's table order.
NOISE_TYPES = {k.name: k for k in _ALL}
if len(NOISE_TYPES) != len(_ALL):
    raise ValueError("noise_kernels: two kernels share a display name")

#: name -> mode names (a tuple; empty when the kernel has no modes).
NOISE_MODES = {k.name: k.modes for k in _ALL}

#: Name of the GLSL helper that holds the `NoiseParams` struct.
PARAMS_HELPER = "fld_noise_params"


def glsl_sources(kernel):
    """`[(name, glsl_source), ...]` for `ctx.add_custom_helper`, each name once, in dependency
    order: the `NoiseParams` struct, the kernel's `dep_helpers` (the shared `fld_pcg3d` /
    `fld_pcg2d` among them), its base `main_fn_name`, then the generated driver
    `driver_name(kernel)` (`float <name>(vec3 p, NoiseParams P)`, `p` in mm).

    Two kernels in one shader share the helpers that carry the same name, because
    `add_custom_helper` ignores a repeated name."""
    out = [(PARAMS_HELPER, GLSL_COMMON)]
    seen = {PARAMS_HELPER}
    for name, src in kernel.dep_helpers:
        if name not in seen:
            seen.add(name)
            out.append((name, src))
    out.append((kernel.main_fn_name, kernel.main_fn_code))
    # The driver is the part of `glsl_kernel_source` after the kernel's own text.
    full = glsl_kernel_source(kernel)
    driver = full[full.index(f"float {driver_name(kernel)}("):]
    out.append((driver_name(kernel), driver))
    return out
