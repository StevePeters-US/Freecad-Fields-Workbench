# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/sdf/sdf/brush_library.py

Per-user sculpt brush library: <UserAppData>/Fields/brushes/<name>.npz.
Shared by every FreeCAD document -- brushes are assets, not document content.
"""
import os
import FreeCAD
import numpy as np
from freecad.fields.core import fld_logger
from freecad.fields.core.npz_io import read_grid
from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
from freecad.fields.core.sdf.sdf.sculpt_brush import SculptBrush
from freecad.fields.core.sdf.sdf import brush_shapes

# The brush a stroke uses when nothing else has been chosen. A sphere is the only
# shape whose stamp is orientation-free, so a dab is the same whichever way the
# surface faces and the tool needs no brush rotation to be usable on day one.
DEFAULT_BRUSH_NAME = "Sphere"

# The brushes ensure_default_brushes seeds; Save Brush As refuses these names.
BUILTIN_BRUSH_NAMES = brush_shapes.BUILTIN_SHAPES

# Settings of the built-ins that differ from SculptBrush's own defaults. Spacing is a
# fraction of the radius.
BUILTIN_SETTINGS = {
    "Cube": {"follow": True},
    "Cylinder": {"follow": True},
    "Torus": {"follow": True},
    "Crease": {"falloff": 0.1, "spacing": 0.15, "follow": True, "carve": True},
    "Clay Strip": {"falloff": 1.6, "spacing": 0.25, "follow": True},
    "Flatten": {"falloff": 0.1, "spacing": 0.25, "follow": True, "carve": True},
    "Scale": {"falloff": 0.1, "spacing": 0.9, "follow": True, "jitter": 0.05},
    "Rock": {"falloff": 0.4, "spacing": 0.8, "follow": True, "jitter": 1.0},
    "Stud": {"falloff": 0.1, "spacing": 1.4, "follow": True},
    "Bark": {"falloff": 0.4, "spacing": 0.45, "follow": True, "jitter": 0.1},
    "Leaf": {"falloff": 0.1, "spacing": 1.0, "follow": True, "jitter": 0.4},
}

# Voxels per side of a built-in brush. 32 left visible facets on a dab; 64 is smooth
# and still a ~1 MB stamp. Seeded files below this are rebuilt, see _is_stale.
BUILTIN_RESOLUTION = 64
# Counts the changes of BUILTIN_SETTINGS: a file seeded with older ones is rebuilt.
SETTINGS_VERSION = 2


def brush_dir():
    base = FreeCAD.ConfigGet("UserAppData") or os.path.expanduser("~")
    return os.path.join(base, "Fields", "brushes")


def brush_exists(name):
    """True when a brush file of this name is in the library folder, ignoring case.

    Windows filesystems are case-insensitive, so "mybrush" would overwrite
    "MyBrush.npz"; the folder is listed and compared by lowered name instead.
    """
    if os.path.basename(name) != name:
        return False
    d = brush_dir()
    if not os.path.isdir(d):
        return False
    wanted = (name + ".npz").lower()
    return any(f.lower() == wanted for f in os.listdir(d))


def list_brushes():
    d = brush_dir()
    if not os.path.isdir(d) or not os.listdir(d):
        ensure_default_brushes()
    if not os.path.isdir(d):
        return []
    return sorted(os.path.splitext(f)[0] for f in os.listdir(d) if f.endswith(".npz"))


def brushes_by_kind():
    """(exact, voxel): the brush names stamped from a formula, the built-ins first, and those
    made from another shape, which are voxels."""
    names, voxel = list_brushes(), []
    exact = [n for n in BUILTIN_BRUSH_NAMES if n in names]
    for name in names:
        if name in BUILTIN_BRUSH_NAMES:
            continue
        try:
            with np.load(os.path.join(brush_dir(), name + ".npz")) as z:
                made_of = str(z["shape"]) if "shape" in z else ""
        except Exception as e:
            fld_logger.debug(f"brush_library: can't read the kind of {name}: {e}")
            made_of = ""
        (exact if made_of in BUILTIN_BRUSH_NAMES else voxel).append(name)
    return exact, voxel


def save_brush(brush):
    if os.path.basename(brush.name) != brush.name:
        fld_logger.error(f"brush_library: refusing unsafe brush name {brush.name!r}")
        return False
    d = brush_dir()
    try:
        os.makedirs(d, exist_ok=True)
        from freecad.fields.core.npz_io import atomic_savez
        atomic_savez(
            os.path.join(d, brush.name + ".npz"),
            data=brush.grid.data,
            resolution=np.array(brush.grid.resolution, dtype=np.int32),
            params=np.array([brush.strength, brush.falloff, brush.spacing], dtype=np.float64),
            follow=np.array(brush.follow),
            jitter=np.array(brush.jitter, dtype=np.float64),
            carve=np.array(brush.carve),
            shape=np.array(brush.shape or ""),
            loft=np.array(brush.loft),
            settings=np.array(SETTINGS_VERSION),
            depth=np.array(np.nan if brush.depth is None else brush.depth))
        return True
    except Exception as e:
        fld_logger.error(f"brush_library: failed to save {brush.name}: {e}")
        return False


def load_brush(name):
    if os.path.basename(name) != name:
        fld_logger.error(f"brush_library: refusing unsafe brush name {name!r}")
        return None
    path = os.path.join(brush_dir(), name + ".npz")
    if not os.path.exists(path):
        fld_logger.error(f"brush_library: no brush named {name} at {path}")
        return None
    try:
        with np.load(path) as z:
            data, resolution = read_grid(z)
            grid = SdfVoxelField(size=(1.0, 1.0, 1.0), resolution=resolution, data=data)
            s, f, sp = z["params"]
            follow = bool(z["follow"]) if "follow" in z else False
            jitter = float(z["jitter"]) if "jitter" in z else 0.0
            carve = bool(z["carve"]) if "carve" in z else False
            shape = str(z["shape"]) if "shape" in z else ""
            depth = float(z["depth"]) if "depth" in z else np.nan
            loft = bool(z["loft"]) if "loft" in z else None
        if name in BUILTIN_BRUSH_NAMES:
            shape = name
        return SculptBrush(name, grid, strength=s, falloff=f, spacing=sp,
                           follow=follow, jitter=jitter, carve=carve, shape=shape, loft=loft,
                           depth=None if np.isnan(depth) else depth)
    except Exception as e:
        fld_logger.error(f"brush_library: failed to load {path}: {e}")
        return None


def _is_stale(path):
    """True when a seeded built-in was written at a lower resolution than today's or with older
    settings."""
    try:
        with np.load(path) as z:
            return int(min(z["resolution"])) < BUILTIN_RESOLUTION or (
                int(z["settings"]) if "settings" in z else 1) < SETTINGS_VERSION
    except Exception:
        return True


def ensure_default_brushes():
    """Seed the library with the built-in brushes that are not already present."""
    d = brush_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except Exception as e:
        fld_logger.debug(f"brush_library: could not create brush dir {d}: {e}")
        return

    created = []
    for name in BUILTIN_BRUSH_NAMES:
        path = os.path.join(d, name + ".npz")
        if os.path.exists(path) and not _is_stale(path):
            continue
        brush = SculptBrush(name, brush_shapes.shape_grid(name, BUILTIN_RESOLUTION), shape=name,
                            **BUILTIN_SETTINGS.get(name, {}))
        if save_brush(brush):
            created.append(name)

    if created:
        fld_logger.info(f"brush_library: created default brushes: {', '.join(created)}")


def default_brush():
    """The default brush, seeding the library first if it is empty."""
    ensure_default_brushes()
    brush = load_brush(DEFAULT_BRUSH_NAME)
    if brush is None:
        # The user deleted or corrupted Sphere.npz. Rebuild it in memory rather than
        # returning None -- a tool with no brush is a tool that cannot be activated,
        # and this is recoverable without one.
        fld_logger.warn(f"brush_library: {DEFAULT_BRUSH_NAME} missing; rebuilding in memory")
        brush = SculptBrush(DEFAULT_BRUSH_NAME, brush_shapes.shape_grid(DEFAULT_BRUSH_NAME, BUILTIN_RESOLUTION),
                            shape=DEFAULT_BRUSH_NAME)
    return brush
