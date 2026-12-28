# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The note screenshot: the screen area of the FreeCAD window, open menu included.

Why the screen and not the widget: a popup (the right-click list or pie) is a window of its
own, so grabbing the main window or its GL framebuffer never shows it, and a framebuffer
grab scrambles the voxel render at 125% scaling. Grabbing the screen over the window's
rectangle gets what the user sees.
"""
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger


def _intersect(a, b):
    """Overlap of two (x, y, w, h) rectangles, or None when it is empty."""
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def grab_rect(rects, screen):
    """The area to grab, as (x, y, w, h) in global logical pixels: the union of `rects`
    (the main window first, then extra windows and an open popup), clipped to the screen's
    rectangle. Each entry is (x, y, w, h) or None (skipped), except the first, the main
    window: None, or wholly off the screen, gives None. None when the result is empty."""
    if not rects or rects[0] is None or screen is None or _intersect(rects[0], screen) is None:
        return None
    present = [r for r in rects if r is not None]
    x0 = min(r[0] for r in present)
    y0 = min(r[1] for r in present)
    x1 = max(r[0] + r[2] for r in present)
    y1 = max(r[1] + r[3] for r in present)
    return _intersect((x0, y0, x1 - x0, y1 - y0), screen)


def _rect(widget_or_rect):
    r = widget_or_rect
    return (r.x(), r.y(), r.width(), r.height())


def _screen_for(window_rect, main_window):
    """The screen holding the window's centre, else the window's own, else the primary."""
    cx = window_rect[0] + window_rect[2] // 2
    cy = window_rect[1] + window_rect[3] // 2
    screen = QtGui.QGuiApplication.screenAt(QtCore.QPoint(cx, cy))
    if screen is None:
        screen = main_window.screen()
    if screen is None:
        screen = QtGui.QGuiApplication.primaryScreen()
    return screen


def _visible_rect(widget):
    if widget is not None and widget.isVisible():
        return _rect(widget.frameGeometry())
    return None


def grab_main_window(path, popup_widget=None, extra_windows=()):
    """Save the screen area of the main window, each visible window in `extra_windows`
    (e.g. a node editor) and `popup_widget` (an open menu) to `path` as a PNG. Returns
    (width, height) of the saved image in pixels, or None (logged) when there is no main
    window, the area is empty or the save failed.

    The screen is the one holding the main window's centre. A window on another screen is
    clipped off the grab; there is no multi-screen stitching."""
    import FreeCADGui
    try:
        main_window = FreeCADGui.getMainWindow()
        if main_window is None:
            fld_logger.error("[Session] note screenshot skipped: no main window")
            return None
        window_rect = _rect(main_window.frameGeometry())
        rects = [window_rect] + [_visible_rect(w) for w in extra_windows]
        rects.append(_visible_rect(popup_widget))
        screen = _screen_for(window_rect, main_window)
        if screen is None:
            fld_logger.error("[Session] note screenshot skipped: no screen")
            return None
        sg = screen.geometry()
        area = grab_rect(rects, _rect(sg))
        if area is None:
            fld_logger.error("[Session] note screenshot skipped: the window is off the screen")
            return None
        QtWidgets.QApplication.processEvents()
        # grabWindow offsets are screen-local; the rectangles above are global.
        pixmap = screen.grabWindow(0, area[0] - sg.x(), area[1] - sg.y(), area[2], area[3])
        if not pixmap.save(path, "PNG"):
            fld_logger.error(f"[Session] note screenshot not saved to {path}")
            return None
        return (pixmap.width(), pixmap.height())
    except Exception as e:
        fld_logger.error(f"[Session] note screenshot failed: {e}")
        return None
