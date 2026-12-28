# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2.5D view lock integrated with the 3D Workplane Layer Stack.

Aligns the 3D viewport camera to look straight down ``-frame.normal`` with
``frame.v_axis`` as up, and holds that direction while the lock is on; panning and
zooming remain available.
"""

from __future__ import annotations

from typing import Any

import FreeCAD
import FreeCADGui

from freecad.fields.core import fld_logger
from freecad.fields.core.workplane_layer_stack import (
    WorkplaneFrame,
    WorkplaneLayerStack,
    current_workplane,
    get_active_layer_stack,
)


class WorkplaneViewLock:
    """Helpers for 2.5D view lock tied to a ``WorkplaneLayerStack``."""

    @staticmethod
    def is_locked(stack: WorkplaneLayerStack | None = None) -> bool:
        """Return whether 2.5D view lock is currently enabled."""
        target = stack if stack is not None else get_active_layer_stack()
        return bool(target.lock_2_5d)

    @staticmethod
    def camera_orientation_for_frame(
        frame: WorkplaneFrame,
    ) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        """Return ``(view_direction, up_vector)`` for looking onto ``frame``."""
        nx, ny, nz = frame.normal
        return ((-nx, -ny, -nz), frame.v_axis)

    @staticmethod
    def align_view_to_frame(view: Any, frame: WorkplaneFrame) -> bool:
        """Turn `view`'s camera to look straight at `frame`, its v axis up, about the point the
        view is centred on. Sets the camera itself: FreeCAD's own view calls animate, and a
        running animation would turn it again."""
        if view is None:
            return False
        try:
            from pivy import coin

            view_dir, up = WorkplaneViewLock.camera_orientation_for_frame(frame)
            cam = view.getCameraNode()
            if hasattr(view, "stopAnimating"):
                view.stopAnimating()
            dist = cam.focalDistance.getValue()
            old_dir = cam.orientation.getValue().multVec(coin.SbVec3f(0, 0, -1)).getValue()
            pos = cam.position.getValue().getValue()
            center = [pos[k] + old_dir[k] * dist for k in range(3)]
            # The camera's own axes: x right, y up, z towards the viewer.
            x, y, z = frame.u_axis, up, frame.normal
            cam.orientation.setValue(coin.SbRotation(coin.SbMatrix(
                x[0], x[1], x[2], 0.0, y[0], y[1], y[2], 0.0, z[0], z[1], z[2], 0.0,
                0.0, 0.0, 0.0, 1.0)))
            cam.position.setValue(*[center[k] - view_dir[k] * dist for k in range(3)])
            return True
        except Exception as exc:
            fld_logger.error(f"[WorkplaneViewLock] align_view_to_frame failed: {exc}")
            return False

    @staticmethod
    def set_locked(on: bool, stack: WorkplaneLayerStack | None = None, adopt: bool = True) -> bool:
        """Switch the 2.5D lock; the one place that does (the button and the layer panel).

        On: with `adopt`, the document's current work plane becomes the stack's; the view turns
        to the active layer and cannot be turned until the lock is off. Returns the state after
        the call: a view that can't be aligned stays unlocked."""
        global _pin
        target = stack if stack is not None else get_active_layer_stack()
        if _pin is not None:
            _pin.release()
            _pin = None
        gui_doc = getattr(FreeCADGui, "ActiveDocument", None)
        view = getattr(gui_doc, "ActiveView", None)
        if on and adopt:
            plane = current_workplane(getattr(FreeCAD, "ActiveDocument", None))
            if plane is not None:
                target.adopt_workplane(plane)
        if on and hasattr(view, "getCameraNode"):
            on = WorkplaneViewLock.align_view_to_frame(view, target.active_frame())
            if on:
                _pin = _CameraPin(view.getCameraNode())
        target.toggle_2_5d_lock(bool(on))
        _show_on_button(target.lock_2_5d)
        return target.lock_2_5d


class _CameraPin:
    """Holds a camera's direction while the lock is on.

    It watches the camera rather than the mouse: which gesture orbits depends on FreeCAD's
    navigation style, and the navigation cube and view keys turn the camera too. A change that
    keeps the direction (pan, zoom) stands; one that turns it is put back whole."""

    def __init__(self, cam: Any):
        from pivy import coin

        self._cam = cam
        # A copy: getValue() is a view into the field and turns with it.
        self._rotation = coin.SbRotation(*cam.orientation.getValue().getValue())
        self._position = cam.position.getValue().getValue()
        self._sensor = coin.SoNodeSensor(self._changed, None)
        self._sensor.attach(cam)

    def _changed(self, *_args: Any) -> None:
        cam = self._cam
        if cam.orientation.getValue().equals(self._rotation, 1e-6):
            self._position = cam.position.getValue().getValue()
            return
        cam.orientation.setValue(self._rotation)
        cam.position.setValue(*self._position)

    def release(self) -> None:
        self._sensor.detach()


_pin: _CameraPin | None = None      # while the lock is on in a 3D view


def _show_on_button(locked: bool) -> None:
    """Make the 2.5D Lock button show `locked`, whoever switched it."""
    try:
        command = FreeCADGui.Command.get("Fields_Toggle25DLock")
        for action in (command.getAction() if command is not None else ()):
            blocked = action.blockSignals(True)
            action.setChecked(locked)
            action.blockSignals(blocked)
    except Exception as exc:
        fld_logger.debug(f"[WorkplaneViewLock] button not updated: {exc}")
