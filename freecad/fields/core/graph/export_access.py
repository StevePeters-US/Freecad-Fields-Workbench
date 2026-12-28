# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.export_access

`sdf_to_shape`: mesh an SDF part into a Part::Feature, with no dialog. The SDF to Shape
command collects its dialog's values and calls this; there is no second copy of the steps.
"""
import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.mesh import export_budget
from freecad.fields.core.mesh.fld_mesh_to_shape import _triangles_to_shape
from freecad.fields.core.render.field_appearance import DEFAULT_ADDITIVE_COLOR

#: Algorithm names, in the order of the mesher's `meshing_type` index (the dialog's combo).
ALGORITHMS = ("Marching Cubes", "Surface Nets", "Dual Contouring")


def _field_of(sdf):
    """The part's SdfField, or None."""
    proxy = getattr(sdf, "Proxy", None)
    if not proxy:
        return None
    if hasattr(proxy, "get_sdf_field"):
        return proxy.get_sdf_field(sdf)
    return getattr(proxy, "SdfField", None)


def _meshing_type(algorithm) -> int:
    """The mesher index for `algorithm` (a name from ALGORITHMS, any case, or its index);
    None is Marching Cubes, the dialog's first entry. Raises ValueError otherwise."""
    if algorithm is None:
        return 0
    if isinstance(algorithm, int) and not isinstance(algorithm, bool) and 0 <= algorithm < len(ALGORITHMS):
        return algorithm
    if isinstance(algorithm, str):
        names = [a.lower() for a in ALGORITHMS]
        if algorithm.strip().lower() in names:
            return names.index(algorithm.strip().lower())
    raise ValueError(f"unknown algorithm {algorithm!r}; use one of {', '.join(ALGORITHMS)}")


def sdf_to_shape(sdf, cell_size=None, algorithm=None, decimate=True, deduplicate=True, doc=None):
    """The Part::Feature meshed from the SDF part `sdf`, added to `doc` (default: `sdf`'s
    document, else the active one) as "<Label>_Mesh" and recomputed. Opens no UI.

    `cell_size` None is the dialog's default (export_budget.default_cell_size); `algorithm`
    None is Marching Cubes. The dialog's memory-budget refusal lives in the dialog.

    Raises:
        ValueError: `sdf` has no field, `algorithm` is unknown, the mesh has no surface at
            this cell size, or no Part.Shape could be built from it. Nothing is added then.
    """
    meshing_type = _meshing_type(algorithm)
    label = getattr(sdf, "Label", "SDF")
    field = _field_of(sdf)
    if field is None:
        raise ValueError(f"'{label}' has no SdfField.")
    if cell_size is None:
        cell_size = export_budget.default_cell_size(field)

    from freecad.fields.core.mesh.fld_mesher import get_active_mesher
    mesher = get_active_mesher(type_override=meshing_type)
    fld_logger.info(f"SDF to Shape: meshing '{label}' at {cell_size:.2f} mm...")
    flat_verts, flat_idx = mesher.mesh(field, meshing_type=meshing_type, cell_size=cell_size,
                                       decimate=decimate, deduplicate=deduplicate)
    if len(flat_idx) == 0:
        raise ValueError(f"'{label}' produced no surface at {cell_size:.2f} mm. "
                         "The part may be empty or thinner than the cell size.")
    shape = _triangles_to_shape(flat_verts, flat_idx)
    if decimate and shape is not None and not shape.isNull() and hasattr(shape, "isValid") and not shape.isValid():
        fld_logger.warn(
            f"SDF to Shape: decimated mesh for '{label}' produced an invalid shape; "
            "retrying without decimation."
        )
        raw_verts, raw_idx = mesher.mesh(field, meshing_type=meshing_type, cell_size=cell_size,
                                         decimate=False, deduplicate=deduplicate)
        if len(raw_idx) > 0:
            raw_shape = _triangles_to_shape(raw_verts, raw_idx)
            if raw_shape is not None and not raw_shape.isNull():
                flat_verts, flat_idx, shape = raw_verts, raw_idx, raw_shape
    if shape is None or shape.isNull():
        raise ValueError("failed to build Part.Shape from mesh.")
    if hasattr(shape, "isValid") and not shape.isValid():
        if hasattr(shape, "fix"):
            try:
                shape.fix(0.01, 0.01, 0.01)
            except Exception as e:
                fld_logger.debug(f"sdf_to_shape: shape.fix failed for '{label}': {e}")
        if not shape.isValid():
            fld_logger.warn(
                f"SDF to Shape: resulting shape for '{label}' at cell_size={cell_size:.2f} mm "
                "is not a valid BRep; try a smaller cell_size for thin features."
            )

    doc = doc or getattr(sdf, "Document", None) or FreeCAD.activeDocument()
    new_obj = doc.addObject("Part::Feature", f"{label}_Mesh")
    new_obj.Shape = shape
    if hasattr(new_obj, "ViewObject") and new_obj.ViewObject:
        new_obj.ViewObject.ShapeColor = DEFAULT_ADDITIVE_COLOR
        try:
            new_obj.ViewObject.DisplayMode = "Shaded"
        except Exception as e:
            fld_logger.debug(f"sdf_to_shape: Failed to set DisplayMode: {e}")
    doc.recompute()
    fld_logger.info(f"SDF to Shape: created '{new_obj.Label}' "
                    f"({len(flat_idx) // 4} triangles, cell_size={cell_size:.2f} mm)")
    return new_obj
