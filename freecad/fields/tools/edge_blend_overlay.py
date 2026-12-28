# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""tools/edge_blend_overlay.py -- the Edge Blend tool's edge lines."""
try:
    from pivy import coin
except ImportError:
    coin = None

from freecad.fields.core.objects.fld_line import FldLineSet

# look -> (colour, width) of the visible line; the hidden line is the colour * HIDDEN_DIM,
# width HIDDEN_WIDTH, dashed HIDDEN_PATTERN.
LOOKS = {
    "idle": ((0.85, 0.85, 0.85), 2.0),
    "hover": ((1.0, 0.85, 0.2), 4.0),
    "selected": ((1.0, 0.45, 0.0), 4.0),
}
HIDDEN_DIM = 0.45
HIDDEN_WIDTH = 1.0
HIDDEN_PATTERN = 0x0F0F


class EdgeBlendOverlay:
    """A shape's blendable edges drawn in world space, each idle, hovered or selected."""

    def __init__(self, view, edges, to_world):
        """`edges`: [EdgeInfo]; `to_world(p)`: a polyline point (node frame) -> world Vector."""
        self.view = view
        self._hover = None
        self._selected = set()
        self.depth_root = coin.SoSeparator() if coin else None
        self.xray_root = (coin.SoAnnotation() if (coin and hasattr(coin, "SoAnnotation"))
                          else None)
        sg = view.getSceneGraph() if view else None
        if sg:
            for root in (self.depth_root, self.xray_root):
                if root is not None:
                    sg.addChild(root)
        self._lines = {}
        for e in edges:
            pts = [to_world(p) for p in e.polyline]
            vis = FldLineSet(self.depth_root)
            hid = FldLineSet(self.xray_root, pattern=HIDDEN_PATTERN)
            vis.update_lines(pts)
            hid.update_lines(pts)
            self._lines[e.name] = (vis, hid)
        self._restyle()

    def look(self, name):
        """"hover", "selected" or "idle" for edge `name`."""
        if name == self._hover:
            return "hover"
        return "selected" if name in self._selected else "idle"

    def set_edges(self, edges, to_world):
        """Same names, new geometry (a resize): move the drawn lines of `edges` to their
        new world points. Names not drawn are ignored; the looks are kept."""
        for e in edges:
            lines = self._lines.get(e.name)
            if lines is None:
                continue
            pts = [to_world(p) for p in e.polyline]
            for line in lines:
                line.update_lines(pts)

    def set_hover(self, name):
        """Hover edge `name` (None, or a name not drawn: no hover). True when it changed."""
        if name not in self._lines:
            name = None
        if name == self._hover:
            return False
        self._hover = name
        self._restyle()
        return True

    def set_selected(self, names):
        """Show exactly `names` (those drawn) as selected."""
        self._selected = {n for n in names if n in self._lines}
        self._restyle()

    def _restyle(self):
        for name, (vis, hid) in self._lines.items():
            colour, width = LOOKS[self.look(name)]
            vis.set_style(color=colour, width=width)
            hid.set_style(color=tuple(c * HIDDEN_DIM for c in colour), width=HIDDEN_WIDTH,
                          pattern=HIDDEN_PATTERN)

    def remove(self):
        """Take every line and both roots out of the scene. Safe to call twice."""
        for vis, hid in self._lines.values():
            vis.undraw()
            hid.undraw()
        self._lines = {}
        sg = self.view.getSceneGraph() if self.view else None
        for attr in ("depth_root", "xray_root"):
            root = getattr(self, attr)
            if sg is not None and root is not None and sg.findChild(root) >= 0:
                sg.removeChild(root)
            setattr(self, attr, None)
