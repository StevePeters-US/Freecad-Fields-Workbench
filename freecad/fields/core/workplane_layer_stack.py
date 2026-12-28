# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""3D Workplane Layer Stack with integrated 2.5D view lock state.

FreeCAD-free core module: represents a stack of 2D/2.5D drawing layers
anchored on an arbitrary 3D ``WorkplaneFrame`` (origin + u/v/normal axes).
Each layer sits at a ``z_offset`` along the base frame's ``normal`` vector,
so 2D tools can work on any tilted or offset 3D workplane.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def _vec3_tuple(v: Any) -> tuple[float, float, float]:
    """Convert a 3-sequence or FreeCAD.Vector-like object to a 3-float tuple."""
    if hasattr(v, "x") and hasattr(v, "y") and hasattr(v, "z"):
        return (float(v.x), float(v.y), float(v.z))
    return (float(v[0]), float(v[1]), float(v[2]))


@dataclass(frozen=True)
class WorkplaneFrame:
    """Orthonormal 3D coordinate frame for a workplane."""

    origin: tuple[float, float, float] = (0.0, 0.0, 0.0)
    u_axis: tuple[float, float, float] = (1.0, 0.0, 0.0)
    v_axis: tuple[float, float, float] = (0.0, 1.0, 0.0)
    normal: tuple[float, float, float] = (0.0, 0.0, 1.0)

    @classmethod
    def xy(cls) -> WorkplaneFrame:
        """Return the standard world XY workplane frame."""
        return cls()

    @classmethod
    def from_placement(cls, placement: Any) -> WorkplaneFrame:
        """Build a ``WorkplaneFrame`` from a FreeCAD ``Placement``-like object."""
        base = placement.Base
        origin = _vec3_tuple(base)
        rot = placement.Rotation
        vec_cls = type(base) if hasattr(base, "x") else (lambda x, y, z: (x, y, z))
        u_axis = _vec3_tuple(rot.multVec(vec_cls(1.0, 0.0, 0.0)))
        v_axis = _vec3_tuple(rot.multVec(vec_cls(0.0, 1.0, 0.0)))
        normal = _vec3_tuple(rot.multVec(vec_cls(0.0, 0.0, 1.0)))
        return cls(origin=origin, u_axis=u_axis, v_axis=v_axis, normal=normal)

    def placement(self) -> Any:
        """The frame as a FreeCAD ``Placement`` (its origin and axes)."""
        import FreeCAD

        u, v, n = (FreeCAD.Vector(*a) for a in (self.u_axis, self.v_axis, self.normal))
        return FreeCAD.Placement(FreeCAD.Vector(*self.origin), FreeCAD.Rotation(u, v, n, "ZXY"))

    def offset_along_normal(self, z_offset: float) -> WorkplaneFrame:
        """Return a new frame shifted by ``z_offset`` along ``self.normal``."""
        ox, oy, oz = self.origin
        nx, ny, nz = self.normal
        d = float(z_offset)
        return WorkplaneFrame(
            origin=(ox + nx * d, oy + ny * d, oz + nz * d),
            u_axis=self.u_axis,
            v_axis=self.v_axis,
            normal=self.normal,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize frame to a JSON-safe dictionary."""
        return {
            "origin": list(self.origin),
            "u_axis": list(self.u_axis),
            "v_axis": list(self.v_axis),
            "normal": list(self.normal),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkplaneFrame:
        """Deserialize frame from a dictionary."""
        return cls(
            origin=_vec3_tuple(data.get("origin", (0.0, 0.0, 0.0))),
            u_axis=_vec3_tuple(data.get("u_axis", (1.0, 0.0, 0.0))),
            v_axis=_vec3_tuple(data.get("v_axis", (0.0, 1.0, 0.0))),
            normal=_vec3_tuple(data.get("normal", (0.0, 0.0, 1.0))),
        )


@dataclass
class WorkplaneLayer:
    """One layer in a ``WorkplaneLayerStack``."""

    name: str
    role: str = "base"
    z_offset: float = 0.0
    thickness: float = 3.0
    visible: bool = True
    locked: bool = False
    color: tuple[float, float, float] = (0.2, 0.6, 1.0)
    workplane_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize layer to a JSON-safe dictionary."""
        return {
            "name": self.name,
            "role": self.role,
            "z_offset": float(self.z_offset),
            "thickness": float(self.thickness),
            "visible": bool(self.visible),
            "locked": bool(self.locked),
            "color": [float(c) for c in self.color],
            "workplane_name": self.workplane_name,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkplaneLayer:
        """Deserialize layer from a dictionary."""
        raw_color = data.get("color", (0.2, 0.6, 1.0))
        return cls(
            name=str(data.get("name", "Base")),
            role=str(data.get("role", "base")),
            z_offset=float(data.get("z_offset", 0.0)),
            thickness=float(data.get("thickness", 3.0)),
            visible=bool(data.get("visible", True)),
            locked=bool(data.get("locked", False)),
            color=(float(raw_color[0]), float(raw_color[1]), float(raw_color[2])),
            workplane_name=str(data.get("workplane_name", "")),
        )


@dataclass
class WorkplaneLayerStack:
    """Ordered stack of workplane layers with integrated 2.5D lock state."""

    base_frame: WorkplaneFrame = field(default_factory=WorkplaneFrame.xy)
    layers: list[WorkplaneLayer] = field(default_factory=list)
    active_index: int = 0
    lock_2_5d: bool = False

    def __post_init__(self) -> None:
        if not self.layers:
            self.layers = [WorkplaneLayer(name="Base", role="base", z_offset=0.0)]
        self.active_index = max(0, min(self.active_index, len(self.layers) - 1))

    @property
    def active_layer(self) -> WorkplaneLayer:
        """Return the currently active ``WorkplaneLayer``."""
        return self.layers[self.active_index]

    def layer_frame(self, index: int) -> WorkplaneFrame:
        """Return the 3D ``WorkplaneFrame`` for layer ``index``."""
        if not 0 <= index < len(self.layers):
            raise IndexError(f"Layer index {index} out of range (0..{len(self.layers) - 1})")
        return self.base_frame.offset_along_normal(self.layers[index].z_offset)

    def active_frame(self) -> WorkplaneFrame:
        """Return the 3D ``WorkplaneFrame`` of the active layer."""
        return self.layer_frame(self.active_index)

    def add_layer(
        self,
        name: str,
        *,
        role: str = "layer",
        z_offset: float | None = None,
        thickness: float = 3.0,
        visible: bool = True,
        locked: bool = False,
        color: tuple[float, float, float] = (0.2, 0.6, 1.0),
    ) -> WorkplaneLayer:
        """Append a new layer; if ``z_offset`` is ``None``, stack above the top layer."""
        if z_offset is None:
            top = self.layers[-1]
            z_offset = float(top.z_offset) + float(top.thickness)
        layer = WorkplaneLayer(
            name=name,
            role=role,
            z_offset=float(z_offset),
            thickness=float(thickness),
            visible=visible,
            locked=locked,
            color=color,
        )
        self.layers.append(layer)
        return layer

    def remove_layer(self, index: int) -> WorkplaneLayer:
        """Remove layer at ``index``; refuses to remove the last remaining layer."""
        if len(self.layers) <= 1:
            raise ValueError("Cannot remove the last remaining workplane layer")
        if not 0 <= index < len(self.layers):
            raise IndexError(f"Layer index {index} out of range (0..{len(self.layers) - 1})")
        removed = self.layers.pop(index)
        if self.active_index >= len(self.layers):
            self.active_index = len(self.layers) - 1
        elif index < self.active_index:
            self.active_index -= 1
        return removed

    def reorder_layer(self, old_index: int, new_index: int) -> None:
        """Move layer from ``old_index`` to ``new_index``, keeping ``active_layer`` tracked."""
        n = len(self.layers)
        if not (0 <= old_index < n and 0 <= new_index < n):
            raise IndexError(f"Indices ({old_index}, {new_index}) out of range (0..{n - 1})")
        if old_index == new_index:
            return
        active = self.active_layer
        item = self.layers.pop(old_index)
        self.layers.insert(new_index, item)
        self.active_index = self.layers.index(active)

    def set_active(self, index: int) -> WorkplaneLayer:
        """Set the active layer index and return the active layer."""
        if not 0 <= index < len(self.layers):
            raise IndexError(f"Layer index {index} out of range (0..{len(self.layers) - 1})")
        self.active_index = index
        return self.layers[index]

    def adopt_workplane(self, plane: Any) -> None:
        """Make the document's work plane `plane` the active one: its own layer when it has one,
        else the plane the stack stands on."""
        for i, layer in enumerate(self.layers):
            if layer.workplane_name == plane.Name:
                self.active_index = i
                if i == 0:      # it may have been moved since
                    self.base_frame = workplane_frame(plane).offset_along_normal(-layer.z_offset)
                return
        self.base_frame = workplane_frame(plane)
        self.layers[0].workplane_name = plane.Name
        self.active_index = 0

    def toggle_2_5d_lock(self, enabled: bool | None = None) -> bool:
        """Toggle or explicitly set the integrated 2.5D view lock state."""
        if enabled is None:
            self.lock_2_5d = not self.lock_2_5d
        else:
            self.lock_2_5d = bool(enabled)
        return self.lock_2_5d

    def to_dict(self) -> dict[str, Any]:
        """Serialize stack to a JSON-safe dictionary."""
        return {
            "base_frame": self.base_frame.to_dict(),
            "layers": [layer.to_dict() for layer in self.layers],
            "active_index": int(self.active_index),
            "lock_2_5d": bool(self.lock_2_5d),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkplaneLayerStack:
        """Deserialize stack from a dictionary."""
        base_frame = WorkplaneFrame.from_dict(data.get("base_frame", {}))
        layers = [WorkplaneLayer.from_dict(item) for item in data.get("layers", [])]
        return cls(
            base_frame=base_frame,
            layers=layers,
            active_index=int(data.get("active_index", 0)),
            lock_2_5d=bool(data.get("lock_2_5d", False)),
        )


def workplane_frame(plane: Any) -> WorkplaneFrame:
    """The world frame of the work plane object `plane`."""
    placed = plane.getGlobalPlacement() if hasattr(plane, "getGlobalPlacement") else plane.Placement
    return WorkplaneFrame.from_placement(placed)


def current_workplane(doc: Any) -> Any:
    """The work plane object of `doc` that new work goes on: the selected one, else the active
    layer's, else the only visible one. None when there is none, or several and no choice."""
    if doc is None:
        return None
    planes = [o for o in getattr(doc, "Objects", ())
              if getattr(getattr(o, "Proxy", None), "is_fld_workplane", False) is True]
    if not planes:
        return None
    import FreeCADGui

    names = [o.Name for o in FreeCADGui.Selection.getSelection()]
    for plane in planes:
        if plane.Name in names:
            return plane
    active = get_active_layer_stack().active_layer.workplane_name
    shown = [p for p in planes if getattr(getattr(p, "ViewObject", None), "Visibility", True)]
    for plane in shown:
        if plane.Name == active:
            return plane
    return shown[0] if len(shown) == 1 else None


def current_frame(doc: Any) -> WorkplaneFrame | None:
    """The frame new 2D work in `doc` goes on: the 2.5D lock's, else `current_workplane`'s, else None."""
    stack = get_active_layer_stack()
    if stack.lock_2_5d:
        return stack.active_frame()
    plane = current_workplane(doc)
    return None if plane is None else workplane_frame(plane)


_ACTIVE_LAYER_STACK: WorkplaneLayerStack | None = None


def get_active_layer_stack() -> WorkplaneLayerStack:
    """Return the session-active ``WorkplaneLayerStack``, creating a default if needed."""
    global _ACTIVE_LAYER_STACK
    if _ACTIVE_LAYER_STACK is None:
        _ACTIVE_LAYER_STACK = WorkplaneLayerStack()
    return _ACTIVE_LAYER_STACK


def set_active_layer_stack(stack: WorkplaneLayerStack) -> None:
    """Set the session-active ``WorkplaneLayerStack``."""
    global _ACTIVE_LAYER_STACK
    _ACTIVE_LAYER_STACK = stack


def spawn_layer_workplane(
    doc: Any,
    layer: WorkplaneLayer,
    frame: WorkplaneFrame,
    *,
    length: float = 100.0,
    width: float = 100.0,
    base_placement: Any = None,
) -> Any:
    """Create a ``FldWorkPlane`` in ``doc`` for ``layer`` at ``frame.origin``."""
    if doc is None:
        return None
    import FreeCAD
    from freecad.fields.core.objects.fld_workplane import (
        FldWorkPlane,
        FldWorkPlaneViewProvider,
    )

    obj_name = f"FldWorkPlane_{layer.name.replace(' ', '_')}"
    obj = doc.addObject("Part::FeaturePython", obj_name)
    FldWorkPlane(obj)
    if getattr(FreeCAD, "GuiUp", False) and getattr(obj, "ViewObject", None) is not None:
        FldWorkPlaneViewProvider(obj.ViewObject)
    obj.Label = f"WorkPlane - {layer.name}"
    obj.Length = float(length)
    obj.Width = float(width)
    rot = base_placement.Rotation if base_placement is not None else FreeCAD.Rotation()
    obj.Placement = FreeCAD.Placement(FreeCAD.Vector(*frame.origin), rot)
    layer.workplane_name = obj.Name
    if hasattr(doc, "recompute"):
        doc.recompute()
    return obj


def remove_layer_workplane(doc: Any, layer: WorkplaneLayer) -> bool:
    """Remove the ``FldWorkPlane`` associated with ``layer`` from ``doc``."""
    if doc is None or not layer.workplane_name:
        return False
    if hasattr(doc, "getObject") and doc.getObject(layer.workplane_name) is not None:
        doc.removeObject(layer.workplane_name)
        return True
    return False
