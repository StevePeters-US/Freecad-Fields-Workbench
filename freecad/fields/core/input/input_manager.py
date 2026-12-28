# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from PySide import QtCore, QtGui, QtWidgets
import math
from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_menu_tree import MenuItem
from freecad.fields.core.input.gizmo.models import Phase
from freecad.fields.core.session import recorder as _session_recorder

_LONG_PRESS_MS = 400
# Session recording: at most one drag `move` per this many ms of event time.
_REC_MOVE_INTERVAL_MS = 33
# Under this a press is still. GizmoDriverMixin's _POINT_DRAG_PX is the same 4 px.
_LONG_PRESS_SLOP_PX = 4.0


def _is_view3d_gl_widget(widget):
    """True when `widget` is the GL surface belonging to a 3D view.

    Not every QOpenGLWidget in the window is a viewport -- FreeCAD 1.1 parents a
    small one straight to the main window -- and adopting the wrong one as "the
    viewport" would measure every tool click against it.
    """
    try:
        parent = widget.parent()
        for _ in range(4):
            if parent is None:
                return False
            cls = parent.metaObject().className() if hasattr(parent, "metaObject") else ""
            if "View3DInventor" in cls:
                return True
            parent = parent.parent()
    except Exception as e:
        fld_logger.debug_throttled("viewport.check", f"InputManager: could not tell if a widget is the 3D view: {e}", category="input")
        return False
    return False


def _qt_alive(widget):
    """True if `widget`'s C++ side still exists.

    Closing a document destroys the 3D view widget while this manager -- a
    singleton holding a global event filter -- keeps the Python wrapper. Every
    later event then raised `RuntimeError: Internal C++ object (QWidget)
    already deleted` inside the ancestry and DPI blocks below, one DEBUG line
    each, ~150 per close. Asking first is the fix; catching it afterwards only
    made the noise quieter.

    `isWidgetType()` is the probe rather than `shiboken.isValid` because
    shiboken is a Qt-binding internal, not a declared dependency of this addon,
    and this runs on every event: it is a QObject method implemented in C++
    returning a plain bool, so it reaches the deleted object without allocating.
    """
    if widget is None:
        return False
    try:
        widget.isWidgetType()
    except RuntimeError:
        return False
    return True


def _text_input_focused(obj):
    """True when key events are going to a text input: the application's focus widget or the
    event's receiver is one, or either is a QGraphicsView (or its viewport) whose scene's
    focus item is a QGraphicsProxyWidget with a text input focused inside it. That last case
    is a graph-editor card's number box: Qt's focusWidget() is then the view, not the box.

    The class tuple is read here, per call, not at import: tests swap the QtWidgets names.
    """
    text_inputs = (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
                   QtWidgets.QAbstractSpinBox)
    focus_w = QtWidgets.QApplication.focusWidget()
    for w in (focus_w, obj):
        if isinstance(w, text_inputs):
            return True
        view = w if isinstance(w, QtWidgets.QGraphicsView) else None
        if view is None and isinstance(w, QtWidgets.QWidget):
            parent = w.parentWidget()
            if isinstance(parent, QtWidgets.QGraphicsView):
                view = parent
        scene = view.scene() if view is not None else None
        item = scene.focusItem() if scene is not None else None
        if isinstance(item, QtWidgets.QGraphicsProxyWidget) and item.widget() is not None:
            inner = item.widget().focusWidget()
            if isinstance(inner, text_inputs):
                return True
    return False


def _graph_editor_focused():
    """True when the keyboard is in a node graph: Esc, Enter or Delete there is the graph's,
    not the open tool's."""
    w = QtWidgets.QApplication.focusWidget()
    while w is not None:
        if getattr(type(w), "IS_GRAPH_EDITOR", False) is True:
            return True
        w = w.parentWidget() if hasattr(w, "parentWidget") else None
    return False


def _resolve_edit_tool_for(obj):
    """Return a zero-arg callable that opens the right edit tool for `obj`, or
    None if nothing edits this object type.

    Used by double-click. It is the union of what the old double-click, Tab and
    'E' handlers each covered.
    """
    from freecad.fields.core.graph.curve_access import is_curve_object
    from freecad.fields.core.graph.points_access import is_point_object

    proxy = getattr(obj, "Proxy", None)
    if getattr(proxy, "is_fld_workplane", False):
        def _open():
            from freecad.fields.tools.work_plane_tool import WorkPlaneCreator
            WorkPlaneCreator()
        return _open

    if is_curve_object(obj) or is_point_object(obj):
        def _open():
            from freecad.fields.tools.curve_edit_tool import CurveEditTool
            CurveEditTool().activate()
        return _open

    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    if isinstance(proxy, FldSdfGraphProxy):
        def _open():
            from freecad.fields.tools import edit_tool
            from freecad.fields.core.input.fld_tool_manager import FldSelectionManager
            # The double-click's own selection step has just clicked a hole wall
            # (try_sdf_selection): it selected the cutter and recorded the part clicked and
            # the cut's Boolean (AUP-023F), so the session ghosts that cut, not the first.
            last = FldSelectionManager.get_instance().last_cut
            if last is not None and last[0].Name == obj.Name:
                edit_tool.activate(obj, cut=(last[1], last[2]))
            else:
                edit_tool.activate(obj)
        return _open

    return None


_NAVICUBE_PARAMS = "User parameter:BaseApp/Preferences/NaviCube"
_VIEW_PARAMS = "User parameter:BaseApp/Preferences/View"


def _navicube_rect(view_w, view_h):
    """The nav cube's square in viewport logical pixels, or None when it is hidden.

    Read from FreeCAD's own preferences every call, so moving or resizing the
    cube in Preferences takes effect without a restart.

    Returns:
        (x0, y0, x1, y1) with Qt's top-left origin, or None.
    """
    if not FreeCAD.ParamGet(_VIEW_PARAMS).GetBool("ShowNaviCube", True):
        return None
    p = FreeCAD.ParamGet(_NAVICUBE_PARAMS)
    size = p.GetInt("CubeSize", 132)
    corner = p.GetInt("CornerNaviCube", 1)
    ox = p.GetInt("OffsetX", 0)
    oy = p.GetInt("OffsetY", 0)
    right = corner in (1, 3)
    bottom = corner in (2, 3)
    x0 = view_w - size - ox if right else ox
    y0 = view_h - size - oy if bottom else oy
    return (x0, y0, x0 + size, y0 + size)


class FldInputManager(QtCore.QObject):
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = FldInputManager()
        return cls._instance


    def __init__(self):
        super().__init__()
        self._left_mouse_down = False
        self._middle_mouse_down = False
        self._right_mouse_down = False
        self._shift_down = False
        self._control_down = False
        self._scale_key_down = False
        self._last_qt_pos = (0, 0)
        self._cached_viewport = None
        self._device_pixel_ratio = 1.0
        self._update_device_pixel_ratio()
        self._is_initialized = False
        # Session recording (_record_input): reset when a new recording starts.
        self._rec_folder = None
        self._rec_last_sig = None
        self._rec_last_move_t = None
        self._rec_pending_move = None
        self._sel_observer = None
        self._sdf_selected_on_press = False
        self._tool_took_press = False   # the LMB press now held was a tool's: FreeCAD never saw it
        # Long press: (event_dict, global QPoint, tool or None, held) while an LMB press may
        # become a long press; `held` = the tool has not had the press yet.
        self._long_press = None
        self._long_press_timer = QtCore.QTimer()
        self._long_press_timer.setSingleShot(True)
        self._long_press_timer.setInterval(_LONG_PRESS_MS)
        self._long_press_timer.timeout.connect(self._on_long_press)

    def _update_device_pixel_ratio(self, view=None, widget=None):
        """Query and cache the current device-pixel ratio from the active view,
        widget, main window, or primary screen.
        """
        try:
            target = widget or self._cached_viewport
            if not _qt_alive(target):
                target = None
            if not target and view is not None:
                if hasattr(view, "graphicsView"):
                    gv = view.graphicsView()
                    if gv:
                        target = gv.viewport() if hasattr(gv, "viewport") else gv
                if not target and hasattr(view, "getWidget"):
                    target = view.getWidget()
                if not _qt_alive(target):
                    target = None
            if not target:
                try:
                    av = FreeCADGui.activeView()
                    if av and hasattr(av, "graphicsView"):
                        gv = av.graphicsView()
                        if gv:
                            target = gv.viewport() if hasattr(gv, "viewport") else gv
                    elif av and hasattr(av, "getWidget"):
                        target = av.getWidget()
                except Exception as e:
                    fld_logger.debug(f"InputManager: activeView in _update_device_pixel_ratio failed: {e}")
                if not _qt_alive(target):
                    target = None
            if not target:
                try:
                    target = FreeCADGui.getMainWindow()
                except Exception as e:
                    fld_logger.debug(f"InputManager: getMainWindow in _update_device_pixel_ratio failed: {e}")
                if not _qt_alive(target):
                    target = None
            if target:
                if hasattr(target, "devicePixelRatioF"):
                    self._device_pixel_ratio = float(target.devicePixelRatioF())
                    return self._device_pixel_ratio
                elif hasattr(target, "devicePixelRatio"):
                    self._device_pixel_ratio = float(target.devicePixelRatio())
                    return self._device_pixel_ratio
            screen = QtWidgets.QApplication.primaryScreen()
            if screen:
                self._device_pixel_ratio = float(screen.devicePixelRatio())
                return self._device_pixel_ratio
        except Exception as e:
            fld_logger.debug(f"InputManager._update_device_pixel_ratio failed: {e}")
        return self._device_pixel_ratio

    def _is_menu_active(self):
        from freecad.fields.core.input.fld_menu import FldMenuManager
        return FldMenuManager.get_instance().is_menu_active()

    @staticmethod
    def _tool_takes_numeric_entry(tool):
        """True while `tool` reads typed digits: a creation stage
        taking typed sizes (`takes_typed_entry`)."""
        takes = getattr(tool, "takes_typed_entry", None)
        return bool(takes()) if callable(takes) else False

    @staticmethod
    def _is_undo_redo(event):
        """Whether `event` is the key FreeCAD's Std_Undo or Std_Redo is bound to.
        Read from the commands, so a rebound key still counts."""
        if not hasattr(event, "keyCombination"):
            return False
        pressed = QtGui.QKeySequence(event.keyCombination())
        for name in ("Std_Undo", "Std_Redo"):
            try:
                bound = FreeCADGui.Command.get(name).getShortcut()
            except Exception as e:
                fld_logger.debug(f"InputManager._is_undo_redo: {name}: {e}")
                continue
            for part in (bound or "").split(","):
                seq = QtGui.QKeySequence(part.strip())
                if part.strip() and seq.matches(pressed) == QtGui.QKeySequence.ExactMatch:
                    return True
        return False

    @staticmethod
    def _gizmo_key_name(event):
        """The universal gizmo's name for a key event (GizmoController.key), or None.

        Any key with Ctrl or Alt held is None: those are shortcuts, never typed values.
        """
        from freecad.fields.core.input.gizmo.typed import TYPED_CHARS
        if event.modifiers() & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier):
            return None
        k = event.key()
        if k == QtCore.Qt.Key_Backspace:
            return "backspace"
        if k == QtCore.Qt.Key_Tab:
            return "tab"
        if k in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            return "enter"
        if k == QtCore.Qt.Key_Escape:
            return "esc"
        text = event.text() if hasattr(event, "text") else ""
        return text if len(text) == 1 and text in TYPED_CHARS else None

    def _wheel_notches(self, dy):
        """Whole wheel notches (120 units each) in `dy`, carrying the remainder.

        Smooth-scrolling mice and touchpads send fractions of a notch; summing them
        keeps one step per notch instead of one per event.
        """
        self._wheel_accum = getattr(self, "_wheel_accum", 0) + dy
        notches = int(self._wheel_accum / 120)
        self._wheel_accum -= notches * 120
        return notches

    @staticmethod
    def _enum_int(v):
        """A Qt button, modifier or key as an int (PySide6 enums carry .value; PySide2's are ints)."""
        return int(getattr(v, "value", v))

    def _record_input(self, event):
        """Write one viewport input event to the session recording.

        Never changes what the filter returns: any failure is a debug line. Drag moves are
        thinned to one per _REC_MOVE_INTERVAL_MS; the latest skipped one is kept and written
        before the next non-move record, so a drag's end point is exact.
        """
        try:
            folder = _session_recorder.current_folder()
            if folder != self._rec_folder:
                self._rec_folder = folder
                self._rec_last_sig = None
                self._rec_last_move_t = None
                self._rec_pending_move = None
            t = event.type()
            QE = QtCore.QEvent
            kinds = ((QE.MouseButtonPress, "press"), (QE.MouseButtonRelease, "release"),
                     (QE.MouseButtonDblClick, "dblclick"), (QE.MouseMove, "move"),
                     (QE.Wheel, "wheel"), (QE.KeyPress, "key_press"),
                     (QE.KeyRelease, "key_release"))
            kind = next((name for et, name in kinds if t == et), None)
            if kind is None:
                return
            ts = event.timestamp()
            pos = list(self._last_qt_pos)
            mods = self._enum_int(event.modifiers())
            if kind == "wheel":
                ident = None
                data = {"delta": event.angleDelta().y(), "mods": mods, "pos": pos}
            elif kind in ("key_press", "key_release"):
                ident = self._enum_int(event.key())
                data = {"key": ident, "text": event.text(), "mods": mods}
            else:
                vp = self._cached_viewport
                view = [vp.width(), vp.height()] if vp is not None else None
                ident = self._enum_int(event.button() if kind != "move" else event.buttons())
                data = {"button": self._enum_int(event.button()),
                        "buttons": self._enum_int(event.buttons()), "mods": mods,
                        "pos": pos, "view": view}
            sig = (kind, ts, ident, tuple(pos))
            if sig == self._rec_last_sig:
                return
            self._rec_last_sig = sig
            if kind == "move":
                if not data["buttons"]:
                    return
                last = self._rec_last_move_t
                if last is not None and ts - last < _REC_MOVE_INTERVAL_MS:
                    self._rec_pending_move = data
                    return
                self._rec_last_move_t = ts
                self._rec_pending_move = None
            else:
                if self._rec_pending_move is not None:
                    _session_recorder.record("input", type="move", **self._rec_pending_move)
                    self._rec_pending_move = None
                if kind == "press":
                    self._rec_last_move_t = None
            _session_recorder.record("input", type=kind, **data)
        except Exception as e:
            fld_logger.debug(f"InputManager._record_input failed: {e}")

    def _long_press_event(self, tool, event):
        """Long press: arm the hold on an LMB press, hand a held press over on a 4 px move or
        the release. True = consumed here; None = dispatch as usual."""
        t, lp = event.type(), self._long_press
        if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
            self._long_press_cancel()
            if self._cached_viewport is not None:
                rect = _navicube_rect(self._cached_viewport.width(), self._cached_viewport.height())
                x, y = self._last_qt_pos
                if rect and rect[0] <= x < rect[2] and rect[1] <= y < rect[3]:
                    return None
            ed = {"Button": event.button(), "Modifiers": event.modifiers(),
                  "Position": self._last_qt_pos}
            items = tool.long_press_items(ed) if hasattr(tool, "long_press_items") else []
            if tool is not None and len(items) < 2:
                return None
            self._long_press = (ed, QtGui.QCursor.pos(), tool, tool is not None)
            self._long_press_timer.start()
            return True if tool is not None else None
        if lp is None:
            return None
        if t == QtCore.QEvent.MouseMove:
            x0, y0 = lp[0]["Position"]
            x, y = self._last_qt_pos
            if math.hypot(x - x0, y - y0) < _LONG_PRESS_SLOP_PX:
                return True if lp[3] else None
            self._long_press_hand_over()
        elif t == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
            self._long_press_hand_over()
        return None

    def _long_press_hand_over(self):
        """Disarm; give a held press to its tool, as it would have arrived. A tool that
        has ended or been replaced since the press gets nothing."""
        lp = self._long_press
        self._long_press_cancel()
        if lp is None or not lp[3]:
            return
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        if FldToolManager.get_instance().get_active_tool() is lp[2]:
            lp[2].on_mouse_press(lp[0])

    def _long_press_cancel(self):
        self._long_press = None
        self._long_press_timer.stop()

    def _on_long_press(self):
        """The hold reached _LONG_PRESS_MS: open the pick pie, or hand the press over."""
        lp = self._long_press
        if lp is None:
            return
        ed, gpos, tool, held = lp
        from freecad.fields.core.input.fld_tool_manager import FldToolManager, FldSelectionManager
        if (not self._left_mouse_down
                or FldToolManager.get_instance().get_active_tool() is not tool):
            self._long_press_cancel()
            return
        if tool is None:
            items = FldSelectionManager.get_instance().long_press_items(ed["Position"])
            on_click = None
        else:
            items = tool.long_press_items(ed)

            def on_click():
                # The pie closed on the LMB release: the ordinary click.
                tool.on_mouse_press(ed)
                tool.on_mouse_release(ed)

        def take(action):
            # The press carries on from where it was made.
            QtGui.QCursor.setPos(gpos)
            action()
        items = [MenuItem(i.label, action=lambda a=i.action: take(a)) for i in items]
        self._long_press = None
        from freecad.fields.core.input.fld_menu import FldMenuManager
        if len(items) < 2 or not FldMenuManager.get_instance().trigger_pick_menu(
                items, on_click=on_click):
            if held:
                tool.on_mouse_press(ed)

    _event_types = None     # what `eventFilter` looks at, made on its first call

    def eventFilter(self, obj, event):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        try:
            # Qt shows this every event of every widget, thousands while a window is built.
            if self._event_types is None:
                E = QtCore.QEvent
                self._event_types = frozenset((
                    E.KeyPress, E.KeyRelease, E.ShortcutOverride, E.MouseMove, E.MouseButtonPress,
                    E.MouseButtonRelease, E.MouseButtonDblClick, E.ContextMenu, E.Wheel,
                    E.ApplicationDeactivate))
            if event.type() not in self._event_types:
                return False
            # Drop auto-repeat key events so a held key can't open menus or run actions many
            # times, except into a text widget, where held Backspace and arrows must repeat
            # (input_filter rule 9).
            if getattr(event, "isAutoRepeat", lambda: False)():
                if event.type() in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease, QtCore.QEvent.ShortcutOverride):
                    if _text_input_focused(obj):
                        return False
                    return True

            if event.type() == QtCore.QEvent.ApplicationDeactivate:
                self._release_held_inputs()
                return False

            # [Event Owner: Qt Event Filter] Coordinate tracking & Viewport detection
            # We must be extremely careful here. eventFilter is called on EVERY event.
            # Avoid expensive FreeCADGui calls on mouse move.
            
            # Key events are always processed for state tracking
            is_key_event = event.type() in [QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease, QtCore.QEvent.ShortcutOverride]
            is_mouse_event = event.type() in [QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick]
            is_context_event = event.type() == QtCore.QEvent.ContextMenu
            is_wheel_event = event.type() == QtCore.QEvent.Wheel

            if not (is_key_event or is_mouse_event or is_context_event or is_wheel_event):
                return False

            # [Event Owner: Qt Event Filter] Modifier & Button state tracking (GLOBAL)
            # We track these BEFORE any 'return False' to ensure drag/modifier state is always correct,
            # even if the mouse leaves the viewport or the press started on a decoration.
            if is_key_event:
                if event.key() == QtCore.Qt.Key_Shift:
                    self._shift_down = (event.type() == QtCore.QEvent.KeyPress)
                elif event.key() == QtCore.Qt.Key_Control:
                    self._control_down = (event.type() == QtCore.QEvent.KeyPress)
                elif event.key() == QtCore.Qt.Key_S and not (
                        event.modifiers() & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
                    self._scale_key_down = (event.type() == QtCore.QEvent.KeyPress)
                # Ensure we refresh the viewport cache if context might have changed
                self._cached_viewport = None

            if event.type() in [QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease]:
                is_press = (event.type() == QtCore.QEvent.MouseButtonPress)
                if event.button() == QtCore.Qt.LeftButton:
                    self._left_mouse_down = is_press
                elif event.button() == QtCore.Qt.MiddleButton:
                    self._middle_mouse_down = is_press
                elif event.button() == QtCore.Qt.RightButton:
                    self._right_mouse_down = is_press
                if hasattr(event, "modifiers"):
                    mods = event.modifiers()
                    self._shift_down = bool(mods & QtCore.Qt.ShiftModifier)
                    self._control_down = bool(mods & QtCore.Qt.ControlModifier)

            # An open Fields menu (list or radial) owns input: its popup takes the keys
            # and clicks, and the tool must see none of them (Esc closes the menu, not
            # the tool). Button and modifier state above stays tracked.
            if self._is_menu_active():
                return False

            # If the user is currently typing in an input widget (QLineEdit, QTextEdit, etc.),
            # do not intercept key events or overrides so they reach the widget cleanly.
            if is_key_event or event.type() == QtCore.QEvent.ShortcutOverride:
                if _text_input_focused(obj) or _graph_editor_focused():
                    return False
                
            # --- Viewport Detection ---
            # We cache the viewport widget to avoid expensive FreeCADGui calls.
            # The cache outlives the widget: closing a document deletes the view
            # while this singleton keeps the wrapper, so check before trusting it.
            if self._cached_viewport is not None and not _qt_alive(self._cached_viewport):
                self._cached_viewport = None
            if self._cached_viewport is None:
                try:
                    # Method 1: Active View
                    av = FreeCADGui.activeView()
                    if av and hasattr(av, "getWidget"):
                        # Get the main view widget
                        self._cached_viewport = av.getWidget()
                except Exception as e:
                    fld_logger.debug(f"InputManager.eventFilter: activeView viewport detection failed: {e}")

            # Method 2: adopt the GL widget the events are actually arriving from --
            # on EVERY event, not only while the cache is empty. FreeCAD is
            # multi-view, and this used to run only inside the `is None` branch
            # above, under a condition ("View3D" in the cached widget's class name)
            # that can never hold once a QOpenGLWidget has been cached. So the
            # first 3D view to deliver an event owned the cache for the rest of the
            # session: open a second document and every click in its view was
            # measured against the first view's widget, mapFromGlobal handing the
            # tools coordinates in the wrong view's space (negative, off-widget) --
            # so tool clicks did nothing at all. Measured live 2026-09-07: pointer
            # at the centre of a 738x370 view arrived as (-97, 442).
            try:
                obj_cls = obj.metaObject().className() if hasattr(obj, "metaObject") else ""
                if ("OpenGL" in obj_cls or "Quarter" in obj_cls) and obj != self._cached_viewport:
                    # Only a viewer's own GL surface. FreeCAD parents unrelated
                    # QOpenGLWidgets to the main window (a 100x30 one is there in
                    # 1.1); adopting one would measure every click against it.
                    if _is_view3d_gl_widget(obj):
                        self._cached_viewport = obj
            except Exception as e:
                fld_logger.debug(f"InputManager.eventFilter: GL viewport detection via metaObject failed: {e}")

            # Is this event for the viewport or one of its child GL widgets?
            is_viewport_event = False
            if self._cached_viewport:
                if obj == self._cached_viewport:
                    is_viewport_event = True
                elif isinstance(obj, QtGui.QWindow):
                    # Some Qt6 viewport surfaces (e.g. the OpenGL view) deliver events
                    # from a QWindow rather than a QWidget. QWidget.isAncestorOf() only
                    # accepts QWidgets, so walk the QWindow parent chain instead and
                    # compare against the viewport's own native window handle.
                    try:
                        vp_handle = self._cached_viewport.windowHandle()
                        w = obj
                        while w is not None:
                            if w is vp_handle:
                                is_viewport_event = True
                                break
                            w = w.parent()
                    except Exception as e:
                        fld_logger.debug(f"InputManager.eventFilter: QWindow ancestry check failed: {e}")
                elif hasattr(self._cached_viewport, "isAncestorOf"):
                    try:
                        is_viewport_event = self._cached_viewport.isAncestorOf(obj)
                    except Exception as e:
                        fld_logger.debug(f"InputManager.eventFilter: isAncestorOf check failed: {e}")

            # Check if event comes from another document's view
            foreign_view = False
            _active_tool = FldToolManager.get_instance().get_active_tool()
            if _active_tool is not None:
                _tv = getattr(_active_tool, "view", None)
                if _tv is not None and hasattr(_tv, "graphicsView"):
                    _gv = _tv.graphicsView()
                    if _gv is not None:
                        # Check target widget (obj) and cached viewport
                        target_widget = self._cached_viewport if self._cached_viewport is not None else obj
                        if target_widget is not None and hasattr(_gv, "isAncestorOf"):
                            if isinstance(target_widget, QtGui.QWindow):
                                # A Qt6 GL surface: own iff it is the view's own window.
                                wh = _gv.windowHandle() if hasattr(_gv, "windowHandle") else None
                                _is_own = target_widget is wh
                            elif isinstance(target_widget, QtWidgets.QGraphicsScene):
                                # The view's scene delivers events too; isAncestorOf takes
                                # QWidgets only, and raising here drops the event.
                                _is_own = target_widget is _gv.scene()
                            elif isinstance(target_widget, QtWidgets.QWidget):
                                _is_own = (target_widget == _gv or _gv.isAncestorOf(target_widget))
                                if (not _is_own and hasattr(target_widget, "isAncestorOf")
                                        and target_widget.isAncestorOf(_gv)):
                                    # Main window / MDI area: Qt bubbles key events through
                                    # them, so they say nothing about the document. The
                                    # active view decides.
                                    _av = FreeCADGui.activeView()
                                    _is_own = _av is None or _av.graphicsView() == _gv
                            else:
                                # Any other QObject says nothing about the document: the
                                # active view decides, as for the main window.
                                _av = FreeCADGui.activeView()
                                _is_own = _av is None or _av.graphicsView() == _gv
                            if not _is_own:
                                foreign_view = True


            # Standardize coordinates relative to viewport & Track DPI
            if is_mouse_event:
                try:
                    # Store DPI ratio from viewport specifically
                    target = self._cached_viewport if self._cached_viewport else obj
                    self._update_device_pixel_ratio(widget=target)

                    # Correct way to store coordinates: always relative to the cached viewport.
                    global_pos = obj.mapToGlobal(event.pos()) if hasattr(obj, "mapToGlobal") else event.pos()
                    if self._cached_viewport and hasattr(self._cached_viewport, "mapFromGlobal"):
                        local_pos = self._cached_viewport.mapFromGlobal(global_pos)
                    else:
                        local_pos = event.pos()
                    self._last_qt_pos = (int(local_pos.x()), int(local_pos.y()))
                except Exception as e:
                    fld_logger.debug(f"InputManager.eventFilter: DPI ratio/coordinate tracking failed: {e}")

            if _session_recorder.ACTIVE and is_viewport_event:
                self._record_input(event)

            # Middle mouse MUST always reach FreeCAD's navigation system.
            # Use event.buttons() (live Qt bitmask) rather than our tracked flag so
            # this is immune to any flag-tracking race.  This early-exit runs before
            # tool dispatch, RMB context menus, AND before the no-tool else-branch,
            # covering every state.
            #
            # `button()` alone is not enough: it names only the button this event is
            # ABOUT, so a left or right press that lands while MMB is already held
            # fell through to the tool -- which swallowed it. Those combinations are
            # navigation gestures (MMB+LMB, MMB+RMB), and the RMB one additionally
            # opened the Fields context menu mid-orbit, whose modal exec_() blocks the
            # GUI thread. `buttons()` is the whole live bitmask, so it covers them.
            if is_mouse_event:
                _mid = QtCore.Qt.MiddleButton
                if (event.type() in (QtCore.QEvent.MouseButtonPress,
                                     QtCore.QEvent.MouseButtonRelease,
                                     QtCore.QEvent.MouseButtonDblClick) and
                        (event.button() == _mid or bool(event.buttons() & _mid))):
                    return False
                if (event.type() == QtCore.QEvent.MouseMove and
                        bool(event.buttons() & _mid)):
                    return False

            # The RMB menu opens on the press, under both menu styles.
            menu_event = QtCore.QEvent.MouseButtonPress

            # [Event Owner: Qt Event Filter] Right-click → Fields context menu.
            # QEvent.ContextMenu is not reliably delivered for the 3D viewport,
            # so the menu is driven directly from the RMB press intercepted here.
            # The QEvent.ContextMenu branches below are swallow-guards only, so
            # platforms that DO deliver it don't pop the menu a second time.
            if (event.type() == menu_event
                    and event.button() == QtCore.Qt.RightButton
                    # Qt delivers mouse events twice: first to the QWidgetWindow
                    # (window level), then to the child widget under the cursor.
                    # The viewport check only matches the widget-level delivery,
                    # so an unmatched window-level event must pass through
                    # untouched — consuming it here would stop Qt from ever
                    # re-delivering the release to the viewport widget.
                    and not (isinstance(obj, QtGui.QWindow) and not is_viewport_event)):
                if foreign_view:
                    return False
                active_tool = FldToolManager.get_instance().get_active_tool()
                _obj_cls = obj.metaObject().className() if hasattr(obj, "metaObject") else type(obj).__name__
                fld_logger.debug(
                    f"InputManager: RMB press — tool={type(active_tool).__name__ if active_tool else None}, "
                    f"viewport={is_viewport_event}, obj={_obj_cls}, pos={self._last_qt_pos}")
                if active_tool is not None:
                    if not is_viewport_event:
                        # Outside the 3D view the widget keeps its own right-click menu
                        return False
                    active_tool.on_context_menu({
                        "Button": event.button(),
                        "Modifiers": event.modifiers(),
                        "Position": self._last_qt_pos,
                    })
                    return True
                if is_viewport_event:
                    if not self._is_menu_active():
                        from freecad.fields.core.input.fld_menu import FldMenuManager
                        from freecad.fields.core.input.fld_tool_manager import FldSelectionManager
                        # Right-click acts on the part under the cursor: pick it first, so
                        # no left-click is needed to select before the menu.
                        FldSelectionManager.get_instance().try_sdf_selection(
                            self._last_qt_pos, keep_if_selected=True)
                        fld_logger.debug("InputManager: RMB press (no tool) -> show_context_menu")
                        FldMenuManager.get_instance().show_context_menu()
                    return True  # Consume so FreeCAD's viewport popup doesn't also open

            # The other half of that same right-click. FreeCAD's navigation, and a tool,
            # must see both halves or neither. The press, the double-click and
            # the release are all consumed in the view.
            if (event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease,
                                 QtCore.QEvent.MouseButtonDblClick)
                    and event.button() == QtCore.Qt.RightButton
                    and is_viewport_event
                    and not foreign_view):  # the press passes through there, so these do too
                return True

            # Filter mouse events: only allow those in the viewport to reach the tools
            if (is_mouse_event or is_context_event or is_wheel_event) and not is_viewport_event:
                return False

            if foreign_view:
                return False

            tool = FldToolManager.get_instance().get_active_tool()

            # Ctrl+wheel in a tool steps a snap increment; the tool decides which
            # (`on_ctrl_wheel`). A plain wheel, or any wheel with no tool, stays
            # FreeCAD's zoom.
            if is_wheel_event:
                handler = getattr(tool, "on_ctrl_wheel", None)
                if handler is None or not (event.modifiers() & QtCore.Qt.ControlModifier):
                    return False
                notches = self._wheel_notches(event.angleDelta().y())
                if notches:
                    handler(notches)
                return True

            if is_mouse_event:
                held = self._long_press_event(tool, event)
                if held is not None:
                    return held

            # --- Dispatch to Active Tool ---
            if tool:
                # Construct clean Qt-native event dict
                event_dict = {
                    "Button": event.button() if hasattr(event, "button") else QtCore.Qt.NoButton,
                    "Modifiers": event.modifiers() if hasattr(event, "modifiers") else QtCore.Qt.NoModifier,
                    "Position": self._last_qt_pos,
                }

                # Middle mouse already returned above, for every event type.
                if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick):
                    # Presses on FreeCAD's nav cube are FreeCAD's.
                    if self._cached_viewport:
                        rect = _navicube_rect(self._cached_viewport.width(),
                                              self._cached_viewport.height())
                        x, y = self._last_qt_pos
                        if rect and rect[0] <= x < rect[2] and rect[1] <= y < rect[3]:
                            return False

                if event.type() == QtCore.QEvent.MouseMove:
                    consumed = tool.on_mouse_move(event_dict)
                    return bool(consumed) if consumed is not None else True
                
                elif event.type() == QtCore.QEvent.MouseButtonPress:
                    consumed = bool(tool.on_mouse_press(event_dict))
                    if event.button() == QtCore.Qt.LeftButton:
                        self._tool_took_press = consumed
                    return consumed
                
                elif event.type() == QtCore.QEvent.MouseButtonRelease:
                    if event.button() == QtCore.Qt.LeftButton:
                        self._tool_took_press = False
                    consumed = tool.on_mouse_release(event_dict)
                    return bool(consumed)
                
                elif event.type() == QtCore.QEvent.MouseButtonDblClick:
                    if hasattr(tool, "on_mouse_double_click"):
                        consumed = tool.on_mouse_double_click(event_dict)
                    else:
                        consumed = tool.on_mouse_press(event_dict)
                    return bool(consumed)
                    
                elif event.type() == QtCore.QEvent.KeyPress:
                    event_dict["Key"] = event.key()
                    event_dict["Text"] = event.text()
                    event_dict["TypedKey"] = self._gizmo_key_name(event)   # The tool's typed entry reads this
                    ctl = getattr(tool, "gizmo_controller", None)
                    if (ctl is not None and ctl.state.phase is not Phase.IDLE
                            and self._is_undo_redo(event)):
                        return True        # dropped while a drag or typed value is live
                    if ctl is not None and ctl.key(self._gizmo_key_name(event)):
                        return True
                    if tool.on_key_press(event_dict):
                        return True
                    # Let through if tool didn't consume it
                    
                elif event.type() == QtCore.QEvent.KeyRelease:
                    event_dict["Key"] = event.key()
                    if tool.on_key_release(event_dict):
                        return True
                        
                elif event.type() == QtCore.QEvent.ContextMenu:
                    # Menu already shown from the RMB release handler above;
                    # swallow so it cannot fire twice on platforms that
                    # deliver QEvent.ContextMenu for the viewport.
                    return True

                elif event.type() == QtCore.QEvent.ShortcutOverride:
                    # Claim keys so FreeCAD's workbench/view shortcuts do not preempt them.
                    # Three reasons to claim:
                    # 1. Gizmo controller claims the key.
                    # 2. Tool menu tree has a leaf with this shortcut.
                    # 3. Typed numeric entry is active.
                    ctl = getattr(tool, "gizmo_controller", None)
                    if (ctl is not None and ctl.state.phase is not Phase.IDLE
                            and self._is_undo_redo(event)):
                        # Claim the shortcut so it arrives as a KeyPress, dropped above.
                        event.accept()
                        return False
                    if ctl is not None and ctl.claims_key(self._gizmo_key_name(event)):
                        event.accept()
                        return False

                    event_dict["Key"] = event.key() if hasattr(event, "key") else 0
                    event_dict["Text"] = event.text() if hasattr(event, "text") else ""
                    from freecad.fields.core.input import fld_shortcuts
                    menu_items = tool.get_context_menu(event_dict) if hasattr(tool, "get_context_menu") else []
                    # log=False: this only claims the key; on_key_press logs a duplicate once.
                    if fld_shortcuts.find(menu_items or [], event_dict, log=False)[1]:
                        event.accept()
                        return False

                    text = event.text().lower() if hasattr(event, "text") else ""
                    # Ctrl/Alt/Meta + a digit is a shortcut (26.3's Ctrl+0), never a typed value.
                    shortcut_mods = (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier
                                     | QtCore.Qt.MetaModifier)
                    if self._tool_takes_numeric_entry(tool) and (
                            (len(text) == 1 and text in "0123456789.-"
                             and not (event.modifiers() & shortcut_mods))
                            or (hasattr(event, "key") and event.key() == QtCore.Qt.Key_Backspace)):
                        event.accept()
                        return False

            # --- Global Handling (No tool active) ---
            else:
                # SDF object selection on LMB press
                if event.type() == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                    self._tool_took_press = False
                    from freecad.fields.core.input.fld_tool_manager import FldSelectionManager
                    if FldSelectionManager.get_instance().try_sdf_selection(self._last_qt_pos):
                        self._sdf_selected_on_press = True
                        self._box_select_start = None
                        self._box_select_pre = None
                        return True # Swallow event to prevent FreeCAD from clearing selection
                    self._sdf_selected_on_press = False
                    self._box_select_start = self._last_qt_pos
                    self._box_select_pre = {
                        (o.Document.Name, o.Name) for o in FreeCADGui.Selection.getSelection()
                    }
                    # Otherwise let through to FreeCAD

                elif event.type() == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
                    if self._tool_took_press:
                        # The click that ended a tool: FreeCAD saw no press, and a release alone
                        # makes it clear the selection, the shape the tool just selected.
                        self._tool_took_press = False
                        return True
                    if getattr(self, "_sdf_selected_on_press", False):
                        self._sdf_selected_on_press = False
                        self._box_select_start = None
                        self._box_select_pre = None
                        return True # Swallow release to prevent FreeCAD from clearing selection
                    start = getattr(self, "_box_select_start", None)
                    pre = getattr(self, "_box_select_pre", None)
                    self._box_select_start = None
                    self._box_select_pre = None
                    if start is not None:
                        end = self._last_qt_pos
                        add = bool(event.modifiers() & QtCore.Qt.ControlModifier)
                        # Defer so FreeCAD writes its own box selection first.
                        from freecad.fields.core.input.fld_tool_manager import FldSelectionManager
                        QtCore.QTimer.singleShot(
                            0,
                            lambda s=start, e=end, a=add, p=pre: FldSelectionManager.get_instance().apply_box_selection(
                                s, e, add=a, pre_selected=p
                            ),
                        )

                # Double-click to edit objects
                elif event.type() == QtCore.QEvent.MouseButtonDblClick and event.button() == QtCore.Qt.LeftButton:
                    from freecad.fields.core.input.fld_tool_manager import FldSelectionManager
                    sel_mgr = FldSelectionManager.get_instance()
                    sel_mgr.try_sdf_selection(self._last_qt_pos)
                    sel = FreeCADGui.Selection.getSelection()
                    if sel:
                        tool_opener = _resolve_edit_tool_for(sel[0])
                        if tool_opener is not None:
                            tool_opener()
                            return True

                elif event.type() == QtCore.QEvent.ContextMenu:
                    # Menu already shown from the RMB release handler above;
                    # swallow to avoid double-fire.
                    return True

                elif (event.type() == QtCore.QEvent.KeyPress
                      and event.key() == QtCore.Qt.Key_Escape
                      and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier
                                                    | QtCore.Qt.AltModifier | QtCore.Qt.MetaModifier))
                      and is_viewport_event):
                    # Esc clears the selection; FreeCAD does not do it in 26.3
                    # (measured 2026-11-06). Not consumed: FreeCAD still gets the key. Not in
                    # an edit session (a Sketch, a task dialog's edit), where Esc is FreeCAD's.
                    gui_doc = FreeCADGui.ActiveDocument
                    if (gui_doc is not None and gui_doc.getInEdit() is None
                            and FreeCADGui.Selection.getSelection()):
                        FreeCADGui.Selection.clearSelection()
                    return False

        except Exception as e:
            fld_logger.exception(f"FldInputManager eventFilter error: {e}")

        return False

    def get_mouse_pos(self, event_dict=None):
        """Standardized Top-Left coordinate retrieval for all tools.
        After refactor, we standardize on Qt-native coordinates.
        """
        if event_dict and "Position" in event_dict:
            self._last_qt_pos = event_dict["Position"]
        return self._last_qt_pos

    def get_gl_pos_phys(self, view, event_dict=None):
        """Returns (x_phys, y_phys) in Bottom-Left (OpenGL) physical pixels.
        Used for FreeCAD view.getPoint() and getRay() which expect flipped Y.
        """
        self._update_device_pixel_ratio(view=view)
        pos = self.get_mouse_pos(event_dict)
        vp_sz = self._get_vp_size(view)
        if not vp_sz:
            return None, None
        
        # Flip in logical space first to avoid rounding drift. h - y, not h - 1 - y: the
        # inverse of project_to_screen, whose y_qt is continuous (the -1 put
        # every ray one logical pixel low).
        y_log_flipped = vp_sz[1] - pos[1]
        ratio = max(1.0, self._device_pixel_ratio)
        return int(round(pos[0] * ratio)), int(round(y_log_flipped * ratio))

    def device_pixel_ratio(self, view=None):
        """Single source of truth for the viewport's device-pixel ratio.

        `_last_qt_pos` is in LOGICAL Qt pixels; anything indexing a GL buffer
        needs DEVICE pixels. `get_gl_pos` (below) already multiplies by this for
        the CPU picker -- this accessor exists so the GPU surface-id picker can
        do the same without reaching into a private attribute.
        """
        self._update_device_pixel_ratio(view=view)
        return max(1.0, self._device_pixel_ratio)

    def is_shift_down(self):
        """Single source of truth for Shift key state."""
        return self._shift_down

    def is_ctrl_down(self):
        """Single source of truth for Control key state."""
        return self._control_down

    def is_scale_key_down(self):
        """True while S is held: a press on the gizmo's centre box then scales."""
        return self._scale_key_down

    def is_left_mouse_down(self):
        """Single source of truth for left mouse button state."""
        return self._left_mouse_down

    def _release_held_inputs(self):
        """A key or button released while another application has focus is
        never seen here, so focus loss releases everything this filter holds."""
        self._left_mouse_down = False
        self._middle_mouse_down = False
        self._right_mouse_down = False
        self._shift_down = False
        self._control_down = False
        self._scale_key_down = False
        self._long_press_cancel()

    def _get_vp_size(self, view):
        """Get viewport (width, height) in logical pixels matching _last_qt_pos space."""
        # Method 0: the actual GL viewport size from the render manager (PHYSICAL),
        # converted to LOGICAL with our tracked ratio. This was also spelled out a
        # second time as a "Method 3" fallback below; that copy was unreachable
        # except when this one had returned early on a zero-sized viewport, in
        # which case it returned (0.0, 0.0) for callers to divide by.
        self._update_device_pixel_ratio(view=view)
        ratio = max(1.0, self._device_pixel_ratio)
        try:
            # Gui.View3D -> Gui.View3DInventorViewer -> SoRenderManager
            rm = view.getViewer().getSoRenderManager()
            sz_pixels = rm.getViewportRegion().getViewportSizePixels()
            if sz_pixels[0] > 0 and sz_pixels[1] > 0:
                return float(sz_pixels[0]) / ratio, float(sz_pixels[1]) / ratio
        except Exception as e:
            fld_logger.debug(f"InputManager._get_vp_size: SoRenderManager viewport size lookup failed: {e}")

        # Fallback Method 1: Use the cached viewport widget ourselves (LOGICAL)
        # Same dead-wrapper trap as the event filter: after a document close the
        # cache names a destroyed widget. Drop it and fall through rather than
        # logging a size lookup that could never have worked.
        if self._cached_viewport is not None and not _qt_alive(self._cached_viewport):
            self._cached_viewport = None
        if self._cached_viewport:
            try:
                return float(self._cached_viewport.width()), float(self._cached_viewport.height())
            except Exception as e:
                fld_logger.debug(f"InputManager._get_vp_size: cached viewport width/height lookup failed: {e}")

        # Fallback Method 2: viewer size methods
        try:
            viewer = view.getViewer()
            for method_name in ("getSize", "getGlxSize"):
                if hasattr(viewer, method_name):
                    try:
                        sz = getattr(viewer, method_name)()
                        # This might return logical or physical depending on platform.
                        # We assume physical if it's much larger than view.width()
                        w = float(sz[0] if isinstance(sz, (list, tuple)) else sz.width())
                        h = float(sz[1] if isinstance(sz, (list, tuple)) else sz.height())
                        
                        # Heuristic: if size is roughly physical, scale it down
                        # (This is safer than blind division if ratio is already applied)
                        # However, for now we follow the instruction to ensure logical.
                        if h > 0:
                            return w / ratio, h / ratio
                    except Exception as e:
                        fld_logger.debug(f"InputManager._get_vp_size: viewer.{method_name}() failed: {e}")
                        continue
        except Exception as e:
            fld_logger.debug(f"InputManager._get_vp_size: viewer size methods (getSize/getGlxSize) failed: {e}")

        return None

    def get_scene_point(self, view, event_dict=None):
        """Returns the 3D scene point under the cursor via view.getPoint().
        Standardizes on physical pixel mapping for the FreeCAD API.
        """
        if not view: return None
        x_phys, y_phys = self.get_gl_pos_phys(view, event_dict)
        if x_phys is None: return None

        try:
            return view.getPoint(x_phys, y_phys)
        except Exception as e:
            fld_logger.debug(f"get_scene_point failed: x={x_phys} y_phys={y_phys} err={e}")
            return None

    def get_ray(self, view, event_dict=None):
        """Centralized ray generation from screen coordinates.

        Delegates to ViewProjector, which owns viewport projection math; kept
        here as a thin wrapper since most tool call sites reach this through
        FldInputManager.get_instance() rather than holding a ViewProjector.
        """
        from freecad.fields.core.input.view_projector import ViewProjector
        return ViewProjector(view).get_ray(event_dict)

    def get_projected_point(self, view, base_point_3d, normal_3d, event_dict):
        """Delegates to ViewProjector.get_projected_point. See that method for details."""
        from freecad.fields.core.input.view_projector import ViewProjector
        return ViewProjector(view).get_projected_point(base_point_3d, normal_3d, event_dict)

    def get_axis_point(self, view, base, normal, event_dict):
        """Delegates to ViewProjector.get_axis_point. See that method for details."""
        from freecad.fields.core.input.view_projector import ViewProjector
        return ViewProjector(view).get_axis_point(base, normal, event_dict)

    def project_to_screen(self, view, world_pt):
        """Delegates to ViewProjector.project_to_screen. See that method for details."""
        from freecad.fields.core.input.view_projector import ViewProjector
        return ViewProjector(view).project_to_screen(world_pt)

    def get_view_transform(self, view, target_pt):
        """
        Returns a Placement parallel to the screen at target_pt.
        Consolidates matrix math for camera-facing visuals.
        """
        if not view: return FreeCAD.Placement()
        
        try:
            vd = view.getViewDirection()
            ud = view.getUpDirection()
            
            # Basis vectors
            z_axis = FreeCAD.Vector(-vd[0], -vd[1], -vd[2]); z_axis.normalize()
            up_axis = FreeCAD.Vector(ud[0], ud[1], ud[2]); up_axis.normalize()
            x_axis = up_axis.cross(z_axis); x_axis.normalize()
            y_axis = z_axis.cross(x_axis); y_axis.normalize()
            
            m = FreeCAD.Matrix(
                x_axis.x, y_axis.x, z_axis.x, target_pt.x,
                x_axis.y, y_axis.y, z_axis.y, target_pt.y,
                x_axis.z, y_axis.z, z_axis.z, target_pt.z,
                0.0,      0.0,      0.0,      1.0
            )
            return FreeCAD.Placement(m)
        except Exception as e:
            fld_logger.debug(f"get_view_transform failed: {e}")
        return FreeCAD.Placement(target_pt, FreeCAD.Rotation())


    def initialize(self):
        try:
            self._update_device_pixel_ratio()
            if not getattr(self, "_is_initialized", False):
                QtWidgets.QApplication.instance().installEventFilter(self)
                from freecad.fields.core.input.fld_tool_manager import FldSelectionObserver
                self._sel_observer = FldSelectionObserver()
                FreeCADGui.Selection.addObserver(self._sel_observer)
                self._is_initialized = True
        except Exception as e:
            fld_logger.error(f"FldInputManager initialization error: {e}")

    def restore(self):
        try:
            # Removal resets every tracked button and modifier (input_filter rule 1),
            # also on a second restore().
            self._release_held_inputs()
            if getattr(self, "_is_initialized", False):
                QtWidgets.QApplication.instance().removeEventFilter(self)
                if self._sel_observer is not None:
                    FreeCADGui.Selection.removeObserver(self._sel_observer)
                    self._sel_observer = None
                self._is_initialized = False
        except Exception as e:
            fld_logger.error(f"FldInputManager restore error: {e}")


def prune_stale_active_tool(tool_mgr=None) -> bool:
    """Clear the active tool if it is terminated or its task dialog closed externally.

    Returns ``True`` when a stale tool was cleared, ``False`` otherwise.
    """
    if tool_mgr is None:
        from freecad.fields.core.input.fld_tool_manager import FldToolManager

        tool_mgr = FldToolManager.get_instance()
    tool = tool_mgr.get_active_tool()
    if tool is None:
        return False

    stale = bool(getattr(tool, "is_terminated", False))
    if not stale and getattr(tool, "_dialog_open", False):
        ctrl = getattr(FreeCADGui, "Control", None)
        if ctrl is not None and hasattr(ctrl, "activeDialog") and not ctrl.activeDialog():
            stale = True

    if stale:
        tool_mgr.set_active_tool(None)
        fld_logger.debug("[InputManager] Pruned stale active tool")
        return True
    return False


def hit_radius_mm(view, widget, px_radius=None) -> float:
    """Convert a screen-pixel pick radius to world millimetres at the widget centre."""
    from freecad.fields.core.fld_settings import pick_tolerance_px

    px = float(pick_tolerance_px() if px_radius is None else px_radius)
    fallback = max(1.0, px * 0.25)
    if view is None or widget is None or not hasattr(view, "getPoint"):
        return fallback
    try:
        cx = int(widget.width() // 2)
        cy = int(widget.height() // 2)
        p0 = view.getPoint(cx, cy)
        p1 = view.getPoint(cx + int(round(px)), cy)
        return float(p0.distanceToPoint(p1))
    except Exception as exc:
        fld_logger.debug(f"[InputManager] hit_radius_mm fallback: {exc}")
        return fallback
