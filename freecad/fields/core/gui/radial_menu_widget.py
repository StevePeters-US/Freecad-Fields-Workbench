# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The radial menu: a Blender-style pie at the cursor that renders a menu tree.

FldMenuManager opens it instead of a QMenu when the Menu Style preference is Radial.
The rules (which slot is where, what a release does) are fld_radial_layout's; this
widget paints them and turns mouse and key events into RadialMenuState calls.
"""
import math

from PySide import QtCore, QtGui, QtWidgets
from freecad.fields.core.fld_settings import get_pie_radius
from freecad.fields.core.input.fld_radial_layout import (
    DEADZONE_RADIUS, RadialMenuState, fit_centre, slot_angle)
from freecad.fields.ui_helpers import run_entry, show_reason

translate = QtWidgets.QApplication.translate

_MARGIN = 4          # px round the pie, so its antialiased edge isn't clipped
_ICON_SIZE = 20      # px
_BUTTON_H = 28        # px
_BUTTON_MAX_W = 220   # px; longer labels elide
_BUTTON_PAD = 10      # px inside each end of a button
_SHORTCUT_GAP = 16    # px between a label and its shortcut
_RING_RADIUS = 22     # px; the centre ring
_RING_WIDTH = 9       # px
_ARC_DEG = 50         # degrees of the ring lit toward the pointer


def _run(action, label):
    """Run a chosen entry's action; a failure is reported by `run_entry`."""
    run_entry(action, label)


def _ink(fill):
    """Black or white, whichever reads on `fill`. The palette's text colours don't pair
    with its Window colour under every FreeCAD stylesheet."""
    return QtGui.QColor(0, 0, 0) if fill.lightness() > 128 else QtGui.QColor(255, 255, 255)


class RadialMenuWidget(QtWidgets.QWidget):
    """A popup pie for one opening of a menu. Deletes itself on close.

    Args:
        items: The menu tree (MenuItem and SEPARATOR).
        on_closed: Zero-arg callable, called once from closeEvent whatever closed the pie.
        pick: A long-press pick pie: held by LMB, not RMB. An LMB release over an
            enabled leaf runs it; a release with nothing chosen runs `on_click`.
        on_click: Zero-arg callable (or None) for that release.
        preview: A plain child widget for the menu sketcher: same layout and painting,
            hover highlight, but a click never runs an action or closes it.

    Raises:
        ValueError: nothing in `items` would show (RadialMenuState).
    """

    def __init__(self, items, on_closed, pick=False, on_click=None, preview=False):
        if preview:
            # A plain child widget: no popup, no grab, no top-level window.
            super().__init__(None)
        else:
            # Windows draws a drop shadow round every popup window, translucent or not: a
            # faint frame round the pie's whole square.
            super().__init__(None, QtCore.Qt.Popup | QtCore.Qt.FramelessWindowHint
                             | QtCore.Qt.NoDropShadowWindowHint)
        self._preview = preview
        self._state = RadialMenuState(items)
        self._on_closed = on_closed
        self._pick = pick
        self._on_click = on_click
        self._hover = None
        self._pending_action = None
        self._pending_label = None
        self._holding = False
        self._last_offset = (0.0, 0.0)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.setMouseTracking(True)
        # Read at each opening, so a changed setting applies to the next pie.
        self._radius = get_pie_radius()
        # Half the widest box any level can draw, so a submenu opened later fits as well
        self._fit_w = self._radius + _BUTTON_MAX_W + _MARGIN
        self._fit_h = self._radius + _BUTTON_H + _MARGIN
        side = int(2 * self._fit_w)
        self.setFixedSize(side, side)

    def show_at(self, global_pos):
        """Show the pie centred on `global_pos`, a QPoint in global coordinates.

        Near a screen edge the pie moves inward until its box fits, and the pointer goes
        with it to the new centre, so nothing starts hovered."""
        x, y = global_pos.x(), global_pos.y()
        screen = (QtGui.QGuiApplication.screenAt(global_pos)
                  or QtGui.QGuiApplication.primaryScreen())
        if screen is not None:
            g = screen.availableGeometry()
            fx, fy = fit_centre(x, y, self._fit_w, self._fit_h,
                                (g.left(), g.top(), g.left() + g.width(), g.top() + g.height()))
            fx, fy = int(round(fx)), int(round(fy))
            if (fx, fy) != (x, y):
                # The pointer follows the centre, so nothing starts hovered.
                QtGui.QCursor.setPos(fx, fy)
                x, y = fx, fy
        self.move(x - self.width() // 2, y - self.height() // 2)
        # Opened by an RMB press still held: its release chooses. A pick pie is
        # opened by the LMB hold instead.
        held = QtCore.Qt.LeftButton if self._pick else QtCore.Qt.RightButton
        self._holding = bool(QtWidgets.QApplication.mouseButtons() & held)
        self.show()
        # A Qt popup holds X's keyboard grab, which swallows PrtSc, Alt+Tab and media keys
        # (pass through keys we don't use). Release it; keys still
        # reach the pie, since Qt sends a popup the keys of whatever FreeCAD window has
        # focus.
        handle = self.windowHandle()
        if handle is not None:
            handle.setKeyboardGrabEnabled(False)

    def set_items(self, items):
        """Rebuild the layout from `items` and repaint. PieOverflowError propagates, and
        the previous items stay."""
        self._state = RadialMenuState(items)
        self._hover = self._state.hovered(*self._last_offset)
        self.update()

    def hovered_path(self):
        """Label path of the entry under the pointer (submenus entered, then the entry),
        or None when the pointer is on the centre."""
        entries = self._state.entries
        if self._hover is None or not 0 <= self._hover < len(entries):
            return None
        return list(self._state.path) + [entries[self._hover].label]

    def _offset(self, pos):
        return pos.x() - self.width() / 2.0, pos.y() - self.height() / 2.0

    def mouseMoveEvent(self, event):
        self._last_offset = self._offset(event.pos())
        self._hover = self._state.hovered(*self._last_offset)
        self.update()

    def mousePressEvent(self, event):
        # RMB closes, like Esc. LMB waits for its release, which decides.
        if self._preview:
            return
        if event.button() == QtCore.Qt.RightButton:
            self.close()

    def mouseReleaseEvent(self, event):
        if self._preview:
            return
        if self._pick:
            if event.button() == QtCore.Qt.LeftButton:
                action = self._state.pick(*self._offset(event.pos()))
                if action is not None:
                    self._pending_action = action
                    self._pending_label = self._state.last_label
                else:
                    self._pending_action = self._on_click
                    self._pending_label = None
                self.close()
            return
        if event.button() == QtCore.Qt.RightButton and self._holding:
            self._holding = False
            self._apply(event, *self._state.hold_release(*self._offset(event.pos())))
        elif event.button() == QtCore.Qt.LeftButton and not self._holding:
            self._apply(event, *self._state.release(*self._offset(event.pos())))

    def _apply(self, event, verdict, action):
        if verdict in (RadialMenuState.STAY, RadialMenuState.REASON):
            if verdict == RadialMenuState.REASON:
                show_reason(action)       # the reason text; the pie stays open
            self._hover = self._state.hovered(*self._offset(event.pos()))
            self.update()
            return
        self._pending_action = action
        self._pending_label = self._state.last_label if action is not None else None
        self.close()

    def keyPressEvent(self, event):
        if self._preview:
            return
        if event.key() == QtCore.Qt.Key_Escape:
            self.close()

    def closeEvent(self, event):
        action, self._pending_action =self._pending_action, None
        label, self._pending_label = self._pending_label, None
        on_closed, self._on_closed = self._on_closed, None
        if on_closed is not None:
            on_closed()
        if action is not None:
            name = label or translate("RadialMenuWidget", "Menu")
            QtCore.QTimer.singleShot(0, lambda: _run(action, name))
        super().closeEvent(event)

    def _button_rect(self, index, content_w):
        """Entry `index`'s button, its inner edge self._radius from the centre, hugging the
        centre side as Blender's do: left slots end there, right slots start there, top
        and bottom are centred on it and sit clear of it."""
        cx, cy = self.width() / 2.0, self.height() / 2.0
        a = slot_angle(self._state.slots[index])
        sx, sy = math.sin(a), -math.cos(a)
        w = min(_BUTTON_MAX_W, content_w + 2 * _BUTTON_PAD)
        x, y = cx + self._radius * sx, cy + self._radius * sy
        left = x - w if sx < -0.1 else x if sx > 0.1 else x - w / 2.0
        top = y - _BUTTON_H / 2.0
        if abs(sx) <= 0.1:
            top += sy * _BUTTON_H / 2.0
        return QtCore.QRectF(left, top, w, _BUTTON_H)

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        pal = self.palette()
        cx, cy = self.width() / 2.0, self.height() / 2.0
        fill = QtGui.QColor(pal.color(QtGui.QPalette.Button))
        fill.setAlpha(235)
        hot = fill.lighter(160)
        accent = QtGui.QColor(pal.color(QtGui.QPalette.Highlight))
        fm = p.fontMetrics()

        # The centre: a thick ring, darker than the buttons, its arc lit toward the
        # pointer once it leaves the dead zone.
        ring = QtCore.QRectF(cx - _RING_RADIUS, cy - _RING_RADIUS,
                             2 * _RING_RADIUS, 2 * _RING_RADIUS)
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(fill.darker(140), _RING_WIDTH))
        p.drawEllipse(ring)
        dx, dy = self._last_offset
        if math.hypot(dx, dy) >= DEADZONE_RADIUS:
            # Qt arcs run anticlockwise from 3 o'clock, in 1/16 degree.
            start = 90.0 - math.degrees(math.atan2(dx, -dy)) - _ARC_DEG / 2.0
            p.setPen(QtGui.QPen(accent, _RING_WIDTH))
            p.drawArc(ring, int(round(start * 16)), int(round(_ARC_DEG * 16)))
        title = self._state.title
        if title:
            # On a pill, not bare as Blender has it: the 3D view behind may be busy.
            w = fm.horizontalAdvance(title) + 2 * _BUTTON_PAD
            box = QtCore.QRectF(cx - w / 2.0, cy - _RING_RADIUS - _RING_WIDTH - fm.height() - 8,
                                w, fm.height() + 4)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(box, 4, 4)
            p.setPen(_ink(fill))
            p.drawText(box, QtCore.Qt.AlignCenter, title)

        for i, item in enumerate(self._state.entries):
            text = item.label
            if item.checked:
                text = "✓ " + text
            if item.is_submenu:
                text = text + " ▸"
            icon_w = _ICON_SIZE + 4 if item.icon else 0
            short = item.shortcut or ""
            short_w = fm.horizontalAdvance(short) + _SHORTCUT_GAP if short else 0
            text = fm.elidedText(text, QtCore.Qt.ElideRight,
                                 _BUTTON_MAX_W - 2 * _BUTTON_PAD - icon_w - short_w)
            rect = self._button_rect(i, icon_w + fm.horizontalAdvance(text) + short_w)
            back = hot if (i == self._hover and item.enabled) else fill
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(back)
            p.drawRoundedRect(rect, 6, 6)
            inner = rect.adjusted(_BUTTON_PAD, 0, -_BUTTON_PAD, 0)
            if item.icon:
                pix = QtGui.QIcon(item.icon).pixmap(_ICON_SIZE, _ICON_SIZE)
                p.drawPixmap(int(inner.left()), int(rect.center().y() - _ICON_SIZE / 2), pix)
                inner.setLeft(inner.left() + icon_w)
            ink = _ink(back)
            if not item.enabled:
                ink.setAlpha(110)
            p.setPen(ink)
            p.drawText(inner, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, text)
            if short:
                ink.setAlpha(min(ink.alpha(), 140))
                p.setPen(ink)
                p.drawText(inner, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignRight, short)
        p.end()
