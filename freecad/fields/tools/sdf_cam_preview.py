# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/sdf_cam_preview.py

The CNC panel's box in the 3D view: the stock from Final Depth to Start Depth, dashed, and the
height the tool travels at above it.
"""
from pivy import coin

_STOCK_COLOR = (1.0, 0.67, 0.0)
_TRAVEL_COLOR = (0.35, 0.6, 1.0)
_DASHES = 0x0F0F


class SdfCamPreview:
    """Draws the box under `root` in `view`'s scene until `cleanup`."""

    def __init__(self, view):
        self.view = view
        self.root = None
        if view is None:
            return
        self.root = coin.SoSeparator()
        view.getSceneGraph().addChild(self.root)

    @staticmethod
    def loops(lo, hi, clearance_z):
        """The polylines drawn, as (colour, points): the stock's bottom, top and four edges, then
        the travel height."""
        def ring(z):
            return [(lo.x, lo.y, z), (hi.x, lo.y, z), (hi.x, hi.y, z), (lo.x, hi.y, z), (lo.x, lo.y, z)]
        bottom, top = ring(lo.z), ring(hi.z)
        return ([(_STOCK_COLOR, bottom), (_STOCK_COLOR, top)]
                + [(_STOCK_COLOR, [bottom[i], top[i]]) for i in range(4)]
                + [(_TRAVEL_COLOR, ring(clearance_z))])

    def update(self, lo, hi, clearance_z):
        if self.root is None:
            return
        self.root.removeAllChildren()
        light = coin.SoLightModel()
        light.model.setValue(coin.SoLightModel.BASE_COLOR)
        self.root.addChild(light)
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(1.5)
        style.linePattern.setValue(_DASHES)
        self.root.addChild(style)
        for color, points in self.loops(lo, hi, clearance_z):
            sep = coin.SoSeparator()
            base = coin.SoBaseColor()
            base.rgb.setValue(*color)
            sep.addChild(base)
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), points)
            sep.addChild(coords)
            line = coin.SoLineSet()
            line.numVertices.setValue(len(points))
            sep.addChild(line)
            self.root.addChild(sep)
        self.view.redraw()

    def cleanup(self):
        """Take the box out of the scene. Safe to call twice."""
        if self.root is None:
            return
        self.view.getSceneGraph().removeChild(self.root)
        self.root = None
        self.view.redraw()
