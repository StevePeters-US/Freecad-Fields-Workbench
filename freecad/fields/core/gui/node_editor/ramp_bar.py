# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.gui.node_editor.ramp_bar

The Color Ramp card's colour bar. Click it to add a stop, drag a stop to move it, double-click it
for its colour, drag it off the bar to remove it. `Stops` is the bar's logic without Qt; the
widget reports the stops once per finished gesture, so a drag is one undo step.
"""
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core.sdf.sdf.color_ramp import MAX_STOPS, check_stops
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip

_DEFAULT = ((0.0, (0.0, 0.0, 0.0)), (1.0, (1.0, 1.0, 1.0)))


class Stops:
    """The colour stops being edited: a list of [position, (r, g, b)], in no fixed order, so a
    stop keeps its index while it is dragged past another."""

    def __init__(self, stops):
        try:
            stops = check_stops(stops)
        except ValueError:
            stops = _DEFAULT
        self.items = [[pos, rgb] for pos, rgb in stops]

    def as_param(self):
        """The node's `stops` param: sorted, JSON-ready."""
        return [[round(pos, 4), [round(c, 4) for c in rgb]]
                for pos, rgb in sorted(self.items, key=lambda s: s[0])]

    def color_at(self, t):
        """The ramp's colour at position `t`."""
        s = sorted(self.items, key=lambda it: it[0])
        if t <= s[0][0]:
            return s[0][1]
        for (p0, c0), (p1, c1) in zip(s, s[1:]):
            if t < p1:
                f = (t - p0) / max(p1 - p0, 1e-9)
                return tuple(a + (b - a) * f for a, b in zip(c0, c1))
        return s[-1][1]

    def nearest(self, t, within):
        """The index of the stop nearest `t`, or None when none is `within` that distance."""
        i = min(range(len(self.items)), key=lambda k: abs(self.items[k][0] - t))
        return i if abs(self.items[i][0] - t) <= within else None

    def add(self, t):
        """Add a stop at `t` in the colour the ramp has there. Its index, or None when full."""
        if len(self.items) >= MAX_STOPS:
            return None
        self.items.append([t, tuple(self.color_at(t))])
        return len(self.items) - 1

    def remove(self, i):
        """Remove stop `i`; False (nothing changed) when only two are left."""
        if len(self.items) <= 2:
            return False
        del self.items[i]
        return True


class RampBar(QtWidgets.QWidget):
    HEIGHT = 34
    _BAR = 20           # height of the colours; the handles hang below
    _MARGIN = 6         # room for a handle at either end
    _OFF = 18           # px above or below the widget at which a dragged stop is let go

    def __init__(self, stops, on_changed):
        super().__init__()
        self.stops = Stops(stops)
        self._on_changed = on_changed
        self._drag = None       # index of the stop being dragged
        self._off = False       # the dragged stop is off the bar
        self.setMinimumHeight(self.HEIGHT)
        self.setToolTip(rich_tooltip("RampBar", QT_TRANSLATE_NOOP(
            "RampBar",
            "Click to add a color. Drag a color to move it, or off the bar to remove it. "
            "Double-click it to change it.")))

    # ── geometry ─────────────────────────────────────────────────────────────

    def _x_of(self, t):
        return self._MARGIN + t * max(self.width() - 2 * self._MARGIN, 1)

    def _t_of(self, x):
        t = (x - self._MARGIN) / float(max(self.width() - 2 * self._MARGIN, 1))
        return min(1.0, max(0.0, t))

    def _stop_at(self, x):
        return self.stops.nearest(self._t_of(x), 6.0 / max(self.width() - 2 * self._MARGIN, 1))

    def _report(self):
        self._on_changed(self.stops.as_param())

    # ── the mouse ────────────────────────────────────────────────────────────

    def mousePressEvent(self, event):
        if event.button() != QtCore.Qt.LeftButton:
            event.ignore()
            return
        x = event.position().x()
        self._off = False
        self._before = self.stops.as_param()
        self._drag = self._stop_at(x)
        if self._drag is None:
            self._drag = self.stops.add(self._t_of(x))
        self.update()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is None:
            return
        pos = event.position()
        self._off = (len(self.stops.items) > 2
                     and not -self._OFF <= pos.y() <= self.height() + self._OFF)
        self.stops.items[self._drag][0] = self._t_of(pos.x())
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._drag is None:
            return
        if self._off:
            self.stops.remove(self._drag)
        self._drag, self._off = None, False
        self.update()
        if self.stops.as_param() != self._before:
            self._report()
        event.accept()

    def mouseDoubleClickEvent(self, event):
        i = self._stop_at(event.position().x())
        if i is not None and event.button() == QtCore.Qt.LeftButton:
            self._drag = None
            self.pick_color(i)
        event.accept()

    def pick_color(self, i):
        """Open the colour dialog on stop `i`."""
        c = QtGui.QColor(*(int(round(v * 255)) for v in self.stops.items[i][1]))
        picked = QtWidgets.QColorDialog.getColor(c, None, "Color")
        if picked is None or not picked.isValid():
            return
        self.stops.items[i][1] = (picked.red() / 255.0, picked.green() / 255.0, picked.blue() / 255.0)
        self.update()
        self._report()

    # ── painting ─────────────────────────────────────────────────────────────

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        shown = [s for k, s in enumerate(self.stops.items) if not (self._off and k == self._drag)]
        qc = lambda rgb: QtGui.QColor(*(int(round(v * 255)) for v in rgb))
        grad = QtGui.QLinearGradient(self._x_of(0.0), 0, self._x_of(1.0), 0)
        for pos, rgb in sorted(shown, key=lambda s: s[0]):
            grad.setColorAt(pos, qc(rgb))
        bar = QtCore.QRectF(self._x_of(0.0), 1, self._x_of(1.0) - self._x_of(0.0), self._BAR - 2)
        p.fillRect(bar, QtGui.QBrush(grad))
        p.setPen(QtGui.QPen(QtGui.QColor("#334155"), 1))
        p.drawRect(bar)
        for k, (pos, rgb) in enumerate(self.stops.items):
            if self._off and k == self._drag:
                continue
            x, y = self._x_of(pos), float(self._BAR)
            tri = QtGui.QPolygonF([QtCore.QPointF(x, y - 3), QtCore.QPointF(x + 5, y + 4),
                                   QtCore.QPointF(x + 5, y + 12), QtCore.QPointF(x - 5, y + 12),
                                   QtCore.QPointF(x - 5, y + 4)])
            p.setBrush(qc(rgb))
            p.setPen(QtGui.QPen(QtGui.QColor("#f8fafc" if k == self._drag else "#94a3b8"), 1.2))
            p.drawPolygon(tri)
        p.end()
