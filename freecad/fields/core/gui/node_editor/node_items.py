# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/gui/node_editor/node_items.py

QGraphicsItem implementations for Node cards, Sockets, and Bezier Wires.
"""
import contextlib
import html
import os

from PySide import QtWidgets, QtGui, QtCore
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, make_checkbox
from freecad.fields.core.gui.node_editor.nodes import (
    SocketType, SOCKET_TYPE_NAMES, SOCKET_TYPE_SHORT_LABELS
)

# SDF domain colours: a wire is analytic or voxel; purple marks an input that takes both.
DOMAIN_COLORS = {
    "analytic": QtGui.QColor("#ef4444"),
    "voxel": QtGui.QColor("#3b82f6"),
    "both": QtGui.QColor("#a855f7"),
}

# A vector wire is stacked strands, one per component: x red, y green, z blue.
STRAND_X = QtGui.QColor("#ef4444")
STRAND_Y = QtGui.QColor("#22c55e")
STRAND_Z = QtGui.QColor("#3b82f6")
VECTOR_STRANDS = {
    SocketType.VEC2: (STRAND_X, STRAND_Y),
    SocketType.VEC3: (STRAND_X, STRAND_Y, STRAND_Z),
}
STRAND_GAP = 1.6     # px between strand centres
STRAND_WIDTH = 1.4   # px

SOCKET_COLORS = {
    SocketType.FLOAT: QtGui.QColor("#94a3b8"),  # Slate gray (1D Scalar)
    SocketType.VEC2: STRAND_Y,                  # Green: card label colour only (strands draw the wire)
    SocketType.VEC3: STRAND_Z,                  # Blue: card label colour only
    SocketType.BOOL: QtGui.QColor("#ec4899"),   # Pink / Magenta (Boolean)
    SocketType.FIELD: DOMAIN_COLORS["analytic"],  # Red: an SDF socket before its first recolour
    SocketType.CURVE: QtGui.QColor("#eab308"),  # Amber (Curve)
    SocketType.POINTS: QtGui.QColor("#14b8a6"),  # Teal (Points)
    SocketType.TRANSFORM: QtGui.QColor("#65a30d"),  # Lime (Transform: the Transform card's accent)
    SocketType.SHAPE_2D: QtGui.QColor("#5ad2af"),   # Mint (2D Shape)
    SocketType.VALUE: QtGui.QColor("#a78bfa"),      # Violet (spatial Value)
    SocketType.VECTOR: QtGui.QColor("#f472b6"),     # Rose (spatial Vector)
}
DEFAULT_SOCKET_COLOR = QtGui.QColor("#94a3b8")

WIRE_WIDTHS = {
    SocketType.FLOAT: 2.0,   # 1D Float
    SocketType.VEC2: 2.8,    # 2D Vector
    SocketType.VEC3: 3.6,    # 3D Vector
    SocketType.BOOL: 2.0,    # Boolean
    SocketType.FIELD: 4.4,   # Field
    SocketType.CURVE: 4.4,   # Curve
    SocketType.POINTS: 3.6,  # Points
    SocketType.TRANSFORM: 3.2,  # Transform (a placement, thinner than the geometry wires)
    SocketType.SHAPE_2D: 4.0,   # 2D Shape
    SocketType.VALUE: 2.8,      # spatial Value
    SocketType.VECTOR: 3.6,     # spatial Vector
}


class NodeSocketItem(QtWidgets.QGraphicsItem):
    """Circular socket port on a node card."""
    RADIUS = 6.0

    def __init__(self, socket_def, is_input, parent_node):
        super().__init__(parent_node)
        self.socket_def = socket_def
        self.is_input = is_input
        self.parent_node = parent_node
        self.wires = []
        self.color = SOCKET_COLORS.get(socket_def.socket_type, DEFAULT_SOCKET_COLOR)
        self.setAcceptHoverEvents(True)
        self._is_hovered = False
        self.setZValue(2.0)

        stype = getattr(socket_def, "socket_type", SocketType.FLOAT)
        type_name = SOCKET_TYPE_NAMES.get(stype, "1D Float")
        dir_label = "Input" if is_input else "Output"
        base = f"{type_name} ({dir_label.lower()})"
        sdoc = getattr(socket_def, "doc", "")
        self.setToolTip(rich_tooltip("NodeSocketItem", f"{base}\n{sdoc}" if sdoc else base))

    def update_wires(self):
        """Re-route every wire attached to this socket after it moved."""
        for w in list(self.wires):
            w.update_path()

    def setToolTip(self, text):
        self._tooltip_text = text
        try:
            super().setToolTip(text)
        except Exception as exc:  # safe: base setToolTip may be absent in mock/headless
            fld_logger.debug_throttled("node_items:setToolTip", f"[node_items] setToolTip failed: {exc}")
            pass

    def toolTip(self):
        return getattr(self, "_tooltip_text", "")

    def boundingRect(self):
        r = self.RADIUS + 3.0
        return QtCore.QRectF(-r, -r, 2 * r, 2 * r)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        r = self.RADIUS
        if self._is_hovered:
            r += 1.5
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1.5))
        else:
            painter.setPen(QtGui.QPen(QtGui.QColor("#1e293b"), 1.2))

        if self.wires or self._is_hovered:
            pass
        else:
            painter.setBrush(QtGui.QBrush(QtGui.QColor("#0f172a")))
            painter.drawEllipse(QtCore.QPointF(0, 0), r, r)
            r = self.RADIUS * 0.55

        strands = VECTOR_STRANDS.get(getattr(self.socket_def, "socket_type", None))
        if strands:
            # A vector socket is a pie of its strand colours, equal segments.
            rect = QtCore.QRectF(-r, -r, 2 * r, 2 * r)
            span = 5760 // len(strands)  # 16ths of a degree
            for i, colour in enumerate(strands):
                painter.setBrush(QtGui.QBrush(colour))
                painter.drawPie(rect, 1440 + i * span, span)
        else:
            painter.setBrush(QtGui.QBrush(self.color))
            painter.drawEllipse(QtCore.QPointF(0, 0), r, r)

    def hoverEnterEvent(self, event):
        self._is_hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._is_hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def setPos(self, *args):
        if len(args) == 1:
            self._local_pos = args[0]
        elif len(args) >= 2:
            self._local_pos = QtCore.QPointF(float(args[0]), float(args[1]))
        try:
            super().setPos(*args)
        except Exception as exc:  # safe: base setPos may be absent in mock/headless
            fld_logger.debug_throttled("node_items:setPos", f"[node_items] setPos failed: {exc}")
            pass

    def pos(self):
        try:
            p = super().pos()
            if hasattr(p, "x") and isinstance(p.x(), (int, float)):
                return p
        except Exception as exc:  # safe: base pos may be absent in mock/headless; falls back to _local_pos
            fld_logger.debug_throttled("node_items:pos", f"[node_items] pos failed: {exc}")
            pass
        return getattr(self, "_local_pos", QtCore.QPointF(0.0, 0.0))

    def get_center_scene_pos(self):
        group = getattr(self.parent_node, "group", None)
        if group is not None and group.folded:
            return group.port_pos(self)
        try:
            pt = self.mapToScene(QtCore.QPointF(0, 0))
            if hasattr(pt, "x") and isinstance(pt.x(), (int, float)):
                return pt
        except Exception as exc:  # safe: mapToScene may fail in mock; falls back to parent_node offset
            fld_logger.debug_throttled("node_items:get_center_scene_pos", f"[node_items] mapToScene failed: {exc}")
            pass
        # Fallback when mapToScene is not implemented (e.g. mock)
        try:
            parent_pos = self.parent_node.pos() if self.parent_node else QtCore.QPointF(0, 0)
            my_pos = self.pos()
            return QtCore.QPointF(float(parent_pos.x() + my_pos.x()), float(parent_pos.y() + my_pos.y()))
        except Exception:
            return QtCore.QPointF(0.0, 0.0)


class NodeWireItem(QtWidgets.QGraphicsPathItem):
    """Cubic bezier wire connecting an output socket to an input socket."""

    def __init__(self, start_socket=None, end_socket=None, temp_end_pos=None):
        super().__init__()
        self.start_socket = start_socket
        self.end_socket = end_socket
        self.temp_end_pos = temp_end_pos
        self.setZValue(-1.0)
        self.color = start_socket.color if start_socket else QtGui.QColor("#94a3b8")
        flag_sel = getattr(QtWidgets.QGraphicsItem, "ItemIsSelectable", None)
        if flag_sel is not None:
            try:
                self.setFlag(flag_sel, True)
            except Exception as exc:  # safe: setFlag may fail in mock/headless
                fld_logger.debug_throttled("node_items:NodeWireItem.__init__", f"[node_items] setFlag failed: {exc}")
                pass
        self.update_path()

    def shape(self):
        try:
            stroker = QtGui.QPainterPathStroker()
            stroker.setWidth(14.0)
            cap = getattr(QtCore.Qt, "RoundCap", None)
            if cap is not None:
                try:
                    stroker.setCapStyle(cap)
                except Exception as exc:  # safe: stroker setCapStyle is best-effort styling
                    fld_logger.debug_throttled("node_items:shape", f"[node_items] stroker setCapStyle failed: {exc}")
                    pass
            stroke = stroker.createStroke(self.path())
            if stroke is not None and hasattr(stroke, "boundingRect"):
                return stroke
        except Exception as exc:  # safe: stroker fallback to super().shape()
            fld_logger.debug_throttled("node_items:shape", f"[node_items] stroker createStroke failed: {exc}")
            pass
        return super().shape()

    def _strand_offsets(self, count):
        """Sideways (dx, dy) of each of `count` strands: along the wire's normal at its middle."""
        x1, y1, x2, y2 = getattr(self, "_ends", (0.0, 0.0, 0.0, 0.0))
        # Tangent of the cubic at t = 0.5 (its control arms are horizontal, length _arm).
        tx, ty = (x2 - x1) - getattr(self, "_arm", 40.0), y2 - y1
        length = (tx * tx + ty * ty) ** 0.5
        nx, ny = (-ty / length, tx / length) if length > 1e-9 else (0.0, 1.0)
        return [((i - (count - 1) / 2) * STRAND_GAP * nx, (i - (count - 1) / 2) * STRAND_GAP * ny)
                for i in range(count)]

    def _paint_strands(self, painter, strands):
        """One thin path per component, side by side; white all together when selected."""
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        for colour, (dx, dy) in zip(strands, self._strand_offsets(len(strands))):
            if self.isSelected():
                colour = QtGui.QColor("#ffffff")
            pen = QtGui.QPen(colour, STRAND_WIDTH)
            cap = getattr(QtCore.Qt, "RoundCap", None)
            if cap is not None:
                pen.setCapStyle(cap)
            painter.save()
            painter.translate(dx, dy)
            painter.setPen(pen)
            painter.drawPath(self.path())
            painter.restore()

    def paint(self, painter, option, widget=None):
        stype = getattr(getattr(self.start_socket, "socket_def", None), "socket_type", None)
        if stype in VECTOR_STRANDS:
            self._paint_strands(painter, VECTOR_STRANDS[stype])
            return
        try:
            pen = QtGui.QPen(self.pen())
            if self.isSelected():
                pen.setColor(QtGui.QColor("#ffffff"))
                pen.setWidthF(pen.widthF() + 1.2)
            painter.setRenderHint(QtGui.QPainter.Antialiasing)
            painter.setPen(pen)
            painter.drawPath(self.path())
        except Exception:
            try:
                super().paint(painter, option, widget)
            except Exception as exc:  # safe: fallback paint may fail in headless/mock
                fld_logger.debug_throttled("node_items:paint", f"[node_items] fallback paint failed: {exc}")
                pass

    def _inside_folded_group(self):
        """Both ends are in one folded group: there is nothing of the wire to see."""
        ends = [getattr(getattr(s, "parent_node", None), "group", None)
                for s in (self.start_socket, self.end_socket)]
        return ends[0] is not None and ends[0] is ends[1] and ends[0].folded

    def update_path(self):
        if not self.start_socket:
            return
        hidden = self._inside_folded_group()
        self.setVisible(not hidden)
        if hidden:
            return

        p1 = self.start_socket.get_center_scene_pos()
        if self.end_socket:
            p2 = self.end_socket.get_center_scene_pos()
        elif self.temp_end_pos:
            p2 = self.temp_end_pos
        else:
            p2 = p1

        try:
            x1, y1 = float(p1.x()), float(p1.y())
            x2, y2 = float(p2.x()), float(p2.y())
        except Exception:
            x1, y1, x2, y2 = 0.0, 0.0, 0.0, 0.0

        dx = abs(x2 - x1)
        offset = max(40.0, dx * 0.5)
        self._ends, self._arm = (x1, y1, x2, y2), offset

        # Output extends right, input approaches from left
        ctrl1 = QtCore.QPointF(x1 + offset, y1)
        ctrl2 = QtCore.QPointF(x2 - offset, y2)

        path = QtGui.QPainterPath(QtCore.QPointF(x1, y1))
        path.cubicTo(ctrl1, ctrl2, QtCore.QPointF(x2, y2))
        self.setPath(path)

        stype1 = getattr(getattr(self.start_socket, "socket_def", None), "socket_type", SocketType.FLOAT)
        stype2 = getattr(getattr(self.end_socket, "socket_def", None), "socket_type", SocketType.FLOAT) if self.end_socket else stype1
        w1 = WIRE_WIDTHS.get(stype1, 2.0)
        w2 = WIRE_WIDTHS.get(stype2, 2.0)
        base_width = max(w1, w2)

        c1 = self.start_socket.color if self.start_socket else QtGui.QColor("#94a3b8")
        c2 = self.end_socket.color if self.end_socket else c1
        if stype1 == SocketType.FIELD and stype2 == SocketType.FIELD:
            c2 = c1  # a field wire wears its source's domain colour, never a blend

        if self.end_socket and c1 != c2:
            grad = QtGui.QLinearGradient(x1, y1, x2, y2)
            grad.setColorAt(0.0, c1)
            grad.setColorAt(1.0, c2)
            pen = QtGui.QPen(QtGui.QBrush(grad), base_width)
        else:
            pen = QtGui.QPen(c1, base_width)

        cap = getattr(QtCore.Qt, "RoundCap", None)
        if cap is not None:
            try:
                pen.setCapStyle(cap)
            except Exception as exc:  # safe: pen setCapStyle is best-effort styling
                fld_logger.debug_throttled("node_items:update_path", f"[node_items] pen setCapStyle failed: {exc}")
                pass
        self.setPen(pen)

        # Dynamic tooltip on wire
        try:
            t1 = SOCKET_TYPE_NAMES.get(stype1, "1D Float")
            if self.end_socket:
                t2 = SOCKET_TYPE_NAMES.get(stype2, "1D Float")
                p1_name = getattr(getattr(self.start_socket, "parent_node", None), "node_type", "Node")
                p2_name = getattr(getattr(self.end_socket, "parent_node", None), "node_type", "Node")
                s1_name = getattr(getattr(self.start_socket, "socket_def", None), "name", "")
                s2_name = getattr(getattr(self.end_socket, "socket_def", None), "name", "")
                if stype1 == stype2:
                    self.setToolTip(rich_tooltip("NodeWireItem", f"Wire: {t1} ({p1_name}.{s1_name} → {p2_name}.{s2_name})"))
                else:
                    self.setToolTip(rich_tooltip("NodeWireItem", f"Wire: {t1} → {t2} ({p1_name}.{s1_name} → {p2_name}.{s2_name})"))
            else:
                self.setToolTip(rich_tooltip("NodeWireItem", f"Wire: {t1}"))
        except Exception as exc:  # safe: dynamic tooltip generation is best-effort
            fld_logger.debug_throttled("node_items:update_path", f"[node_items] dynamic tooltip generation failed: {exc}")
            pass

    def setToolTip(self, text):
        self._tooltip_text = text
        try:
            super().setToolTip(text)
        except Exception as exc:  # safe: base setToolTip may be absent in mock/headless
            fld_logger.debug_throttled("node_items:setToolTip", f"[node_items] wire setToolTip failed: {exc}")
            pass

    def toolTip(self):
        return getattr(self, "_tooltip_text", "")


class _TabCommitFilter(QtCore.QObject):
    """Calls `on_tab` (deferred one event-loop turn) after a Tab or Shift+Tab reaches a card box.

    A box in a QGraphicsProxyWidget commits on focus-out. Tab on the last box of a card has
    no next item to go to, so focus stays and nothing commits; `on_tab` then commits what is
    pending. It never consumes the key."""

    def __init__(self, on_tab):
        super().__init__()
        self._on_tab = on_tab

    def eventFilter(self, obj, event):
        if (event.type() == QtCore.QEvent.KeyPress
                and event.key() in (QtCore.Qt.Key_Tab, QtCore.Qt.Key_Backtab)):
            QtCore.QTimer.singleShot(0, self._on_tab)
        return False


class _ColourButton(QtWidgets.QPushButton):
    """A flat button painted in an RGBA colour (0-1 floats), over a checkerboard where alpha < 1."""

    def __init__(self, rgba=(1.0, 1.0, 1.0, 1.0)):
        super().__init__("")
        self.setStyleSheet("min-width: 0px;")      # a theme's own would push it past a card's edge
        self.rgba = tuple(rgba)

    def set_rgba(self, rgba):
        """Show `rgba` and repaint."""
        self.rgba = tuple(rgba)
        self.update()

    def paintEvent(self, event):
        """Checkerboard under the colour, then a thin frame."""
        p = QtGui.QPainter(self)
        r = self.rect().adjusted(1, 1, -1, -1)
        if self.rgba[3] < 1.0:
            cell = 6
            for ix in range(0, r.width(), cell):
                for iy in range(0, r.height(), cell):
                    shade = "#cbd5e1" if ((ix // cell) + (iy // cell)) % 2 == 0 else "#64748b"
                    p.fillRect(QtCore.QRect(r.x() + ix, r.y() + iy, min(cell, r.width() - ix),
                                            min(cell, r.height() - iy)), QtGui.QColor(shade))
        c = QtGui.QColor(*(int(round(max(0.0, min(1.0, v)) * 255)) for v in self.rgba))
        p.fillRect(r, c)
        p.setPen(QtGui.QPen(QtGui.QColor("#334155"), 1))
        p.drawRect(r)
        p.end()


class NodeCardItem(QtWidgets.QGraphicsItem):
    """Visual card widget for a node on the canvas.

    registry: node types to look node_type up in (FIELD_NODE_REGISTRY); None: no node class.
    """
    WIDTH = 190.0
    HEADER_HEIGHT = 28.0
    ROW_HEIGHT = 22.0

    def __init__(self, node_id, node_type, params=None, registry=None, document=None, bare=False):
        """`bare`: without its boxes until `build_widgets`, for a card in a folded group."""
        super().__init__()
        self.node_id = node_id
        self.node_type = node_type
        self._bare = bare and "material_output" not in (registry or {})
        self.group = None               # the NodeGroupItem this card is in
        self.node_cls = (registry or {}).get(node_type)
        self.node_instance = self.node_cls() if self.node_cls else None
        self._in_material = "material_output" in (registry or {})     # a Material's own graph
        if document is not None and self.node_instance is not None:
            self.node_instance.document = document
        self.params = dict(self.node_instance.default_params if self.node_instance else {})
        if params:
            self.params.update(params)

        self.input_sockets = []
        self.output_sockets = []
        self._proxy_widgets = []
        self._material_combo = None   # the Material row's combo, on cards that have a colour
        self._material_values = []
        self._colour_button = None    # the Parameter card's Colour row button
        self._expr_boxes = {}   # expr_key -> (box, [shown value], [typed text pending]) of its boxes
        self.param_sockets = {}         # key -> NodeSocketItem for param:<key>
        self._param_socket_widgets = {} # key -> QWidget
        self.on_changed_cb = None
        self._radial_checkbox = None
        self._radial_socket_item = None
        self._proj_ctrl_dir_widget = None
        self._proj_ctrl_dir_socket_item = None
        self._proj_ctrl_roll_widget = None
        self._proj_ctrl_roll_socket_item = None
        self._op_combo = None
        self._k_spin = None
        self._distance_spin = None
        self._move_spins = []
        self._rotate_spins = []
        self._scale_spins = []
        self._scale_lock = None       # the lock toggle beside the scale boxes
        self._scale_locked = True
        self._transform_body = None
        self._transform_toggle = None
        self._transform_proxy = None
        self._transform_expanded = False

        for flag_name in ("ItemIsMovable", "ItemIsSelectable", "ItemSendsGeometryChanges"):
            flag_val = getattr(QtWidgets.QGraphicsItem, flag_name, None)
            if flag_val is not None:
                try:
                    self.setFlag(flag_val, True)
                except Exception as exc:  # safe: setFlag may fail in mock/headless
                    fld_logger.debug_throttled("node_items:NodeCardItem.__init__", f"[node_items] setFlag failed: {exc}")
                    pass
        self.WIDTH = {"transform": 250.0, "material_output": 230.0, "mapping": 230.0,
                      "image_texture": 220.0}.get(node_type, 190.0)
        # {input name: param} shown as one row, and the rows' boxes (MaterialNode.inline)
        self._inline = dict(getattr(self.node_cls, "inline", None) or {}) if self._in_material else {}
        self._inline_proxies = {}
        self._rows_proxy = None       # the generated rows, and the params they leave out
        self._rows_start = 0.0
        self._rows_unused = ()
        self._card_pos = QtCore.QPointF(0.0, 0.0)
        self._doc_tooltip = ""
        self.has_error = False        # the object's GraphError names this card
        self._error_tooltip = ""
        self._build_ui()

    def setPos(self, *args):
        if len(args) == 1:
            self._card_pos = args[0]
        elif len(args) >= 2:
            self._card_pos = QtCore.QPointF(float(args[0]), float(args[1]))
        try:
            super().setPos(*args)
        except Exception as exc:  # safe: base setPos may be absent in mock/headless
            fld_logger.debug_throttled("node_items:setPos", f"[node_items] card setPos failed: {exc}")
            pass

    def pos(self):
        try:
            p = super().pos()
            if hasattr(p, "x") and isinstance(p.x(), (int, float)):
                return p
        except Exception as exc:  # safe: base pos may fail in mock/headless; falls back to _card_pos
            fld_logger.debug_throttled("node_items:pos", f"[node_items] card pos failed: {exc}")
            pass
        return getattr(self, "_card_pos", QtCore.QPointF(0.0, 0.0))

    def scenePos(self):
        try:
            p = super().scenePos()
            if hasattr(p, "x") and isinstance(p.x(), (int, float)):
                return p
        except Exception as exc:  # safe: base scenePos may fail in mock/headless; falls back to self.pos()
            fld_logger.debug_throttled("node_items:scenePos", f"[node_items] card scenePos failed: {exc}")
            pass
        return self.pos()

    def scene(self):
        try:
            s = super().scene()
            if s is not None and type(s).__name__ != "MockClass":
                return s
        except Exception as exc:  # safe: base scene query may fail in mock; falls back to _scene_ref
            fld_logger.debug_throttled("node_items:scene", f"[node_items] card scene query failed: {exc}")
            pass
        return getattr(self, "_scene_ref", None)

    def setToolTip(self, text):
        self._tooltip_text = text
        try:
            super().setToolTip(text)
        except Exception as exc:  # safe: base setToolTip may be absent in mock/headless
            fld_logger.debug_throttled("node_items:setToolTip", f"[node_items] card setToolTip failed: {exc}")
            pass

    def toolTip(self):
        return getattr(self, "_tooltip_text", "")

    def _build_ui(self):
        if not self.node_instance:
            return

        ndoc = getattr(self.node_instance, "doc", "")
        if ndoc:
            self.setToolTip(rich_tooltip("NodeCardItem", ndoc.replace("\n\n", "\n")))
        self._doc_tooltip = self.toolTip()
        self.setAcceptHoverEvents(True)

        # Create sockets
        in_defs = self.node_instance.get_inputs(self.params) if hasattr(self.node_instance, "get_inputs") else self.node_instance.inputs
        for sdef in in_defs:
            s_item = NodeSocketItem(sdef, is_input=True, parent_node=self)
            self.input_sockets.append(s_item)

        out_defs = self.node_instance.get_outputs(self.params) if hasattr(self.node_instance, "get_outputs") else self.node_instance.outputs
        for sdef in out_defs:
            s_item = NodeSocketItem(sdef, is_input=False, parent_node=self)
            self.output_sockets.append(s_item)

        # Embedded internal controls
        first, num_rows = self._socket_rows()

        y_offset = self.HEADER_HEIGHT + 8.0

        # Position sockets
        for i, s in enumerate(self.input_sockets):
            y = y_offset + (first + i) * self.ROW_HEIGHT
            s.setPos(0, y + self.ROW_HEIGHT * 0.5)
            self._add_inline_box(s, y)

        for i, s in enumerate(self.output_sockets):
            s.setPos(self.WIDTH, y_offset + i * self.ROW_HEIGHT + self.ROW_HEIGHT * 0.5)

        self._widgets_at = y_offset + num_rows * self.ROW_HEIGHT
        if not self._bare:
            self._setup_internal_widgets(self._widgets_at)

    def build_widgets(self):
        """Give a card made `bare` its boxes: it is going to be seen, or one of them is wired."""
        if not self._bare:
            return
        self._bare = False
        self._setup_internal_widgets(self._widgets_at)
        for s in self.input_sockets + list(self.param_sockets.values()):
            if s.wires:
                self.on_socket_wire_changed(s)

    #: How high the boxes of a card are, by what decides which it has.
    _BOX_HEIGHTS = {}

    def _box_height(self):
        """What the boxes add to the card's height, without making them when a card like it has
        them already."""
        if not self._bare:
            return sum(h for _proxy, h in self._proxy_widgets)
        p = self.params
        key = (self.node_type, len(p.get("bevels") or ()),
               *(str(p.get(k)) for k in ("mode", "sdf_type", "profile", "operation", "type")),
               tuple(sorted(p)))
        if key not in self._BOX_HEIGHTS:
            self.build_widgets()
            self._BOX_HEIGHTS[key] = self._box_height()
        return self._BOX_HEIGHTS[key]

    def _socket_rows(self):
        """(row of the first input, number of socket rows). An input with a box beside it needs its
        whole row, so on such a card the inputs come under the outputs."""
        n_in, n_out = len(self.input_sockets), len(self.output_sockets)
        return (n_out, n_out + n_in) if self._inline else (0, max(n_in, n_out))

    def _add_inline_box(self, socket_item, y):
        """The box of the param that stands in for `socket_item` while it isn't wired, on the
        right half of the socket's own row."""
        key = self._inline.get(socket_item.socket_def.name)
        if key is None:
            return
        default = self.node_instance.default_params[key]
        left = self.WIDTH * 0.48
        if key.startswith("color"):
            box = self._color_param_button(key, default)
        elif isinstance(default, list):
            left = 62.0                 # level with the other vector rows of a card
            box = self._field_row([self._axis_spin(key, default, i) for i in range(3)])
            box.setStyleSheet("QWidget { background: transparent; }")
        else:
            unit = self.node_type == "material_output" or key == "factor"      # 0 to 1
            box = self._field_spin(
                self.params.get(key, default), 0.0 if unit else -1.0e6, 1.0 if unit else 1.0e6,
                0.05 if unit else 0.1, 3, lambda v, k=key: self._inline_set(k, v))
            box.setObjectName(f"fld_card_{self.node_id}_{key}")
        self._let_shrink(box)
        proxy = QtWidgets.QGraphicsProxyWidget(self)
        proxy.setWidget(box)
        proxy.setGeometry(QtCore.QRectF(left, y + 1.0, self.WIDTH - left - 12.0, self.ROW_HEIGHT - 2.0))
        self._proxy_widgets.append((proxy, 0.0))        # in the socket's row: it adds no height
        self._inline_proxies[socket_item.socket_def.name] = proxy

    @staticmethod
    def _let_shrink(box):
        """Let `box` be as narrow as its place on the card: a number box asks for some 120 px."""
        box.setMinimumWidth(30)
        box.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)

    def _inline_set(self, key, value):
        self._set_field_param(key, value)
        QtCore.QTimer.singleShot(0, self._refresh_rows)     # not from inside the box's own signal

    def _wired_inputs(self):
        """The names of the inputs that have a wire."""
        return frozenset(s.socket_def.name for s in self.input_sockets if s.wires)

    def _unused_params(self):
        """The params the card shows no row for: `unused_params` of the node, and the inline ones."""
        fn = getattr(self.node_cls, "unused_params", None)
        if fn is None:
            return ()
        return (*fn({**self.node_instance.default_params, **self.params}, self._wired_inputs()),
                *self._inline.values())

    def _refresh_rows(self):
        """Build the generated rows again when a wire or a value changed which params count."""
        if self.scene() is None or self._unused_params() == self._rows_unused:
            return
        old = self._rows_proxy
        self.prepareGeometryChange()
        if old is not None:
            self._proxy_widgets = [(p, h) for p, h in self._proxy_widgets if p is not old]
            widget = old.widget()
            widget.hide()
            old.setWidget(None)
            widget.deleteLater()
            old.setParentItem(None)
            if old.scene() is not None:
                old.scene().removeItem(old)
        self._build_generated_param_rows(self._rows_start)
        self.update()

    _COMBO_STYLE = """
            QComboBox {
                background-color: #0f172a;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 3px;
                padding: 1px 4px;
                font-size: 11px;
            }
            QComboBox QAbstractItemView {
                background-color: #1e293b;
                color: #f8fafc;
                selection-background-color: #0284c7;
            }
        """

    def _setup_internal_widgets(self, start_y):
        ntype = self.node_type
        dark_combo_style = self._COMBO_STYLE

        if ntype != "primitive" and self._has_material_row():
            # The Material row is the first param row (the Primitive card puts it under its
            # type combo); the card's own widgets start below it.
            self._add_embedded_widget(self._field_form(
                [("Material:", self._make_material_combo(dark_combo_style))]), start_y, 28)
            start_y += 36

        if ntype == "primitive":
            from freecad.fields.core.graph.field_nodes import PRIMITIVE_TYPES
            combo = QtWidgets.QComboBox()
            combo.setStyleSheet(dark_combo_style)
            combo.addItems(list(PRIMITIVE_TYPES))
            idx = combo.findText(str(self.params.get("sdf_type", "box")))
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.currentIndexChanged.connect(
                lambda _idx, c=combo: self._on_primitive_type_changed(c.currentText()))
            self._prim_combo = combo

            prim_container = QtWidgets.QWidget()
            prim_container.setObjectName("primContainer")
            prim_container.setStyleSheet("#primContainer { background: transparent; }")
            self._prim_container = prim_container
            prim_layout = QtWidgets.QVBoxLayout(prim_container)
            prim_layout.setContentsMargins(0, 0, 0, 0)
            prim_layout.setSpacing(4)
            prim_layout.addWidget(combo)
            if self._has_material_row():
                prim_layout.addWidget(self._field_form(
                    [("Material:", self._make_material_combo(dark_combo_style))]))

            self._prim_form_container = QtWidgets.QWidget()
            self._prim_form_layout = QtWidgets.QFormLayout(self._prim_form_container)
            self._prim_form_layout.setContentsMargins(2, 2, 2, 2)
            self._prim_form_layout.setSpacing(3)
            self._prim_form_container.setStyleSheet(
                "QWidget { background: transparent; } QLabel { color: #94a3b8; font-size: 10px; }")
            prim_layout.addWidget(self._prim_form_container)

            self._prim_size_spins = {}
            self._rebuild_primitive_size_rows()
            prim_layout.addWidget(self._transform_section(expanded=False))

            total_h = self._prim_rows_height()
            self._prim_proxy = self._add_embedded_widget(prim_container, start_y, total_h)
            self._transform_proxy = self._prim_proxy

        elif ntype == "boolean":
            op_combo = QtWidgets.QComboBox()
            op_combo.setStyleSheet(dark_combo_style)
            from freecad.fields.core.graph.field_nodes import _BOOLEAN_OPERATIONS
            stored = list(_BOOLEAN_OPERATIONS)      # what the graph keeps; the user sees the names
            op_combo.addItems(list(_BOOLEAN_OPERATIONS.values()))
            op = self.params.get("operation", "union")
            # -1 (blank) for an op the list lacks, never Fuse
            op_combo.setCurrentIndex(stored.index(op) if op in stored else -1)
            op_combo.currentIndexChanged.connect(
                lambda i: self._on_operation_changed(stored[i]) if i >= 0 else None)
            self._op_combo = op_combo
            self._k_spin = self._field_spin(self.params.get("k", 0.0), 0.0, 1000.0, 0.5, 2,
                                            lambda v: self._set_field_param("k", v),
                                            expr_key="k")
            form = self._field_form([("Operation:", op_combo), ("k (mm):", self._k_spin)])
            self._add_embedded_widget(self._bevel_block(form), start_y,
                                      52 + self._BEVEL_TABLE_HEIGHT + 30)
            self._sync_xor_controls()

        elif ntype == "offset":
            self._distance_spin = self._field_spin(
                self.params.get("distance", 0.0), -1000.0, 1000.0, 0.5, 3,
                lambda v: self._set_field_param("distance", v),
                expr_key="distance")
            self._add_embedded_widget(
                self._field_form([("Distance (mm):", self._distance_spin)]), start_y, 26)

        elif ntype == "transform":
            section = self._transform_section(expanded=True)
            self._transform_proxy = self._add_embedded_widget(
                section, start_y, self._transform_section_height())

        elif ntype == "bake":
            mode_combo = QtWidgets.QComboBox()
            mode_combo.setStyleSheet(dark_combo_style)
            mode_combo.addItems(["realtime", "on_demand"])
            cur_mode = str(self.params.get("mode", "realtime"))
            idx = mode_combo.findText(cur_mode)
            if idx >= 0:
                mode_combo.setCurrentIndex(idx)
            bake_btn = QtWidgets.QPushButton("Bake")
            bake_btn.setStyleSheet(
                "font-weight: bold; background-color: #0284c7; color: #ffffff; "
                "border: 1px solid #38bdf8; border-radius: 3px; padding: 2px 8px; font-size: 11px;"
            )
            bake_btn.setToolTip(rich_tooltip("Bake", "Bake the incoming field into a discrete voxel grid."))
            bake_btn.clicked.connect(self._on_bake_clicked)
            if cur_mode != "on_demand":     # never shown before it has a parent (a stray window)
                bake_btn.hide()
            self._mode_combo = mode_combo
            self._bake_btn = bake_btn

            def _on_mode_picked(text):
                bake_btn.setVisible(text == "on_demand")
                self._on_field_param("mode", text)
            mode_combo.currentIndexChanged.connect(
                lambda _idx, c=mode_combo: _on_mode_picked(c.currentText()))

            form = self._field_form([("Mode:", mode_combo)])
            container = QtWidgets.QWidget()
            cl = QtWidgets.QVBoxLayout(container)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(4)
            cl.addWidget(form)
            cl.addWidget(bake_btn)
            self._add_embedded_widget(container, start_y, 56)

        elif getattr(self.node_instance, "is_subgraph", False):
            btn = QtWidgets.QPushButton("Edit Subgraph ⤢")
            btn.setStyleSheet(
                "font-weight: bold; background-color: #334155; color: #38bdf8; "
                "border: 1px solid #0284c7; border-radius: 4px; padding: 2px;"
            )
            btn.setToolTip(
                rich_tooltip(
                    "NodeCardItem",
                    QT_TRANSLATE_NOOP(
                        "NodeCardItem",
                        "Opens the subgraph's own node network for editing. Double-clicking the node does the same.",
                    ),
                )
            )
            btn.clicked.connect(self._on_open_subgraph)
            self._add_embedded_widget(btn, start_y, 26)
        elif ntype == "parameter":
            self._build_parameter_card(start_y, dark_combo_style)
        elif ntype == "color_ramp":
            self._build_color_ramp_card(start_y)
        else:
            self._build_generated_param_rows(start_y)
        self._layout_param_sockets()

    def _build_generated_param_rows(self, start_y):
        """A field node type with no hand-written card (Twist, Bend, Array, Lattice, Panel,
        Noise, ...): one number box per numeric default of its `default_params`, labelled from
        the key. A param in the node's `choices` gets a drop-down, a `color*` one a colour button,
        a Material's `image_path` a button that opens a file; the node's `unused_params` get none.
        Other bools, vectors, strings, lists and dicts get no box, except that a Material's own
        nodes show their vectors too: no tool panel edits those. Each box commits like
        the hand-written ones (`_field_spin`: one step on editingFinished, nothing when
        unchanged), into the same graph param the modifier tools read."""
        from freecad.fields.core.graph.field_nodes import FIELD_NODE_REGISTRY
        if self.node_instance is None or not (
                self._in_material or FIELD_NODE_REGISTRY.get(self.node_type) is self.node_cls):
            return
        rows = []
        choices = getattr(self.node_cls, "choices", {})
        names = getattr(self.node_cls, "labels", {})
        unused = self._rows_unused = self._unused_params()
        self._rows_start, self._rows_proxy = start_y, None
        for key, default in self.node_instance.default_params.items():
            if key in unused:
                continue
            label = names.get(key, key.replace("_", " ").capitalize()) + ":"
            if key == "image_path" and self._in_material:
                rows.append(("Image:", self._image_button(key)))
                continue
            if key in choices:
                combo = self._choice_combo(key, choices[key])
                if combo is not None:
                    rows.append((label, combo))
                continue
            if key.startswith("color"):
                rows.append((label, self._color_param_button(key, default)))
                continue
            if (self._in_material and isinstance(default, list) and len(default) == 3
                    and all(isinstance(v, (int, float)) for v in default)):
                rows.append((label, self._field_row(
                    [self._axis_spin(key, default, i) for i in range(3)])))
                continue
            if isinstance(default, bool) or not isinstance(default, (int, float)):
                continue
            is_int = isinstance(default, int)
            spin = self._field_spin(
                self.params.get(key, default), -1.0e6, 1.0e6, 1.0 if is_int else 0.1,
                0 if is_int else 3,
                lambda v, k=key, i=is_int: self._set_field_param(k, int(round(v)) if i else v))
            spin.setObjectName(f"fld_card_{self.node_id}_{key}")
            if self._in_material:
                self._let_shrink(spin)
            rows.append((label, spin))
            setattr(self, f"_gen_spin_{key}", spin)
        if rows:
            self._rows_proxy = self._add_embedded_widget(self._field_form(rows), start_y, 26 * len(rows))

    def _choice_combo(self, key, names):
        """A drop-down of the node's `choices[key]`, or None when there is nothing to choose.
        Picking a noise type sets the mode to the type's first. It and a projection, which have
        rows of their own, build the card again."""
        names = tuple(names(self.params) if callable(names) else names)
        if not names:
            return None
        combo = QtWidgets.QComboBox()
        combo.setStyleSheet(self._COMBO_STYLE)
        combo.setMinimumWidth(38)
        combo.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        combo.setObjectName(f"fld_card_{self.node_id}_{key}")
        combo.addItems([str(n) for n in names])
        combo.setCurrentIndex(max(0, names.index(self.params[key])) if self.params.get(key) in names else 0)

        def picked(i):
            self._set_field_param(key, names[i])
            if key == "noise_type":
                self._set_field_param("mode", None)
            self._notify_changed()
            dialog = self._owning_dialog()
            if key in ("noise_type", "projection") and dialog is not None and hasattr(dialog, "load_from_object"):
                QtCore.QTimer.singleShot(0, dialog.load_from_object)
        combo.currentIndexChanged.connect(picked)
        return combo

    def _image_button(self, key):
        """A button showing the file name of the picture in `params[key]`; a click picks another.
        The path is stored as a Heightmap's is: relative to a saved document's folder."""
        def show():
            path = str(self.params.get(key) or "")
            button.setText(os.path.basename(path.replace("\\", "/")) or "Choose…")
            button.setToolTip(rich_tooltip("NodeCardItem", QT_TRANSLATE_NOOP(
                "NodeCardItem", "The picture. Click to choose a file; keep it beside the document.")))

        def pick(*_):
            from freecad.fields.core.sdf.sdf.heightmap import heightmap_store_path, resolve_heightmap_path
            from freecad.fields.tools import heightmap_tool
            doc = getattr(self.node_instance, "document", None)
            path = heightmap_tool.ask_heightmap_image(
                None, resolve_heightmap_path(self.params.get(key) or "", doc), title="Open Image")
            if path:
                self._set_field_param(key, heightmap_store_path(path, doc))
                show()
                self._notify_changed()

        button = QtWidgets.QPushButton()
        button.setObjectName(f"fld_card_{self.node_id}_{key}")
        button.setStyleSheet(self._BEVEL_BUTTON_STYLE)
        button.setMinimumWidth(38)
        button.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        button.clicked.connect(pick)
        show()
        return button

    def _color_param_button(self, key, default):
        """A colour button editing `params[key]`, three numbers from 0 to 1."""
        value = self.params.get(key, default)
        button = _ColourButton((*[float(c) for c in value[:3]], 1.0))
        button.setObjectName(f"fld_card_{self.node_id}_{key}")

        def pick(*_):
            now = QtGui.QColor.fromRgbF(*[float(c) for c in button.rgba[:3]])
            color = QtWidgets.QColorDialog.getColor(now, None, "Color")
            if color is not None and color.isValid():
                rgb = [color.redF(), color.greenF(), color.blueF()]
                button.set_rgba((*rgb, 1.0))
                self._set_field_param(key, rgb)
                self._notify_changed()
        button.clicked.connect(pick)
        return button

    def _axis_spin(self, key, default, axis):
        """The number box of one axis of the vector param `key`."""
        def store(v):
            vec = list(self.params.get(key, default))
            vec[axis] = v
            self._set_field_param(key, vec)
        spin = self._field_spin(self.params.get(key, default)[axis], -1.0e6, 1.0e6, 0.1, 2, store)
        spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setMinimumWidth(30)
        return spin

    def _build_color_ramp_card(self, start_y):
        """The Color Ramp card: the colour bar, then the Min and Max boxes."""
        from freecad.fields.core.gui.node_editor.ramp_bar import RampBar

        def stored(stops):
            self._set_field_param("stops", stops)
            self._notify_changed()

        self._ramp_bar = RampBar(self.params.get("stops"), stored)
        self._add_embedded_widget(self._ramp_bar, start_y, RampBar.HEIGHT)
        self._build_generated_param_rows(start_y + RampBar.HEIGHT + 8)

    def _build_parameter_card(self, start_y, dark_combo_style):
        """Build the Parameter card: Type combo + value widget(s)."""
        type_combo = QtWidgets.QComboBox()
        type_combo.setStyleSheet(dark_combo_style)
        for label, key in (("Float", "float"), ("Int", "int"), ("Vec3", "vec3"), ("Material", "material"),
                           ("Color", "color")):
            type_combo.addItem(label, key)
        cur_type = str(self.params.get("type", "float"))
        idx = type_combo.findData(cur_type)
        type_combo.setCurrentIndex(max(idx, 0))
        self._param_type_combo = type_combo

        container = QtWidgets.QWidget()
        container.setStyleSheet("QWidget { background: transparent; }")
        vbox = QtWidgets.QVBoxLayout(container)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(2)
        vbox.addWidget(self._field_form([("Type:", type_combo)]))

        val_holder = QtWidgets.QWidget()
        val_holder.setStyleSheet("QWidget { background: transparent; }")
        val_layout = QtWidgets.QVBoxLayout(val_holder)
        val_layout.setContentsMargins(0, 0, 0, 0)
        val_layout.setSpacing(0)
        vbox.addWidget(val_holder)
        self._param_val_holder = val_holder
        self._param_container = container

        def rebuild_value_rows(ptype):
            while val_layout.count():
                item = val_layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            for k in ("value", "value.x", "value.y", "value.z"):
                self._expr_boxes.pop(k, None)
            self._material_combo = None
            self._colour_button = None
            self._drop_param_socket("color")
            if ptype in ("float", "int"):
                raw = self.params.get("value", 0.0)
                val = float(raw) if isinstance(raw, (int, float)) else 0.0
                dec = 0 if ptype == "int" else 3
                step = 1.0 if ptype == "int" else 0.5
                def on_val(v, _pt=ptype):
                    self.params["value"] = int(round(v)) if _pt == "int" else float(v)
                    self._notify_changed()
                spin = self._field_spin(val, -1e6, 1e6, step, dec, on_val, expr_key="value")
                val_layout.addWidget(self._field_form([("Value:", spin)]))
            elif ptype == "vec3":
                raw = self.params.get("value", [0.0, 0.0, 0.0])
                vec = list(raw) if isinstance(raw, (list, tuple)) and len(raw) == 3 else [0.0, 0.0, 0.0]
                rows = []
                for ax_i, ax_name in enumerate(("X:", "Y:", "Z:")):
                    def on_ax(v, _i=ax_i):
                        cur = self.params.get("value", [0.0, 0.0, 0.0])
                        cur_list = list(cur) if isinstance(cur, (list, tuple)) and len(cur) == 3 else [0.0, 0.0, 0.0]
                        cur_list[_i] = float(v)
                        self.params["value"] = cur_list
                        self._notify_changed()
                    spin = self._field_spin(float(vec[ax_i]), -1e6, 1e6, 0.5, 3, on_ax, expr_key=f"value.{ax_name[0].lower()}")
                    rows.append((ax_name, spin))
                val_layout.addWidget(self._field_form(rows))
            elif ptype == "material":
                combo = self._make_material_combo(dark_combo_style)
                btn = self._make_colour_button("color", "param:color")
                val_layout.addWidget(self._field_form([("Material:", combo), ("Color:", btn)]))
            elif ptype == "color":
                btn = self._make_colour_button("value", None)
                val_layout.addWidget(self._field_form([("Color:", btn)]))

        def card_height(ptype):
            return {"vec3": 104, "material": 80}.get(ptype, 56)

        rebuild_value_rows(cur_type)
        h = card_height(cur_type)
        self._param_proxy = self._add_embedded_widget(container, start_y, h)

        def on_type_changed(_idx):
            new_type = type_combo.currentData()
            if new_type == self.params.get("type"):
                return
            self.params["type"] = new_type
            if new_type == "float":
                self.params["value"] = float(self.params["value"]) if isinstance(self.params.get("value"), (int, float)) else 0.0
                new_st = SocketType.FLOAT
            elif new_type == "int":
                self.params["value"] = int(round(float(self.params["value"]))) if isinstance(self.params.get("value"), (int, float)) else 0
                new_st = SocketType.FLOAT
            elif new_type == "vec3":
                if not (isinstance(self.params.get("value"), (list, tuple)) and len(self.params["value"]) == 3):
                    self.params["value"] = [0.0, 0.0, 0.0]
                new_st = SocketType.VEC3
            elif new_type == "color":
                if not self._is_rgba(self.params.get("value")):
                    self.params["value"] = [1.0, 1.0, 1.0, 1.0]
                new_st = SocketType.COLOR
            else:
                from freecad.fields.core.render.field_appearance import DEFAULT_MATERIAL
                if not isinstance(self.params.get("value"), str):
                    self.params["value"] = DEFAULT_MATERIAL
                if not self._is_rgba(self.params.get("color")):
                    self.params["color"] = [1.0, 1.0, 1.0, 1.0]
                new_st = SocketType.MATERIAL

            if self.output_sockets:
                out_s = self.output_sockets[0]
                out_s.socket_def.socket_type = new_st
                scene = self.scene()
                for w in list(out_s.wires):
                    tt = w.end_socket.socket_def.socket_type
                    fits = (new_st == tt)
                    if not fits and scene is not None and hasattr(scene, "remove_wire"):
                        was_loading = getattr(scene, "_is_loading", False)
                        scene._is_loading = True
                        try:
                            scene.remove_wire(w)
                        finally:
                            scene._is_loading = was_loading

            rebuild_value_rows(new_type)
            self._resize_proxy(self._param_proxy, card_height(new_type))
            self._notify_changed()

        type_combo.currentIndexChanged.connect(on_type_changed)

    @staticmethod
    def _is_rgba(v):
        """True for a list/tuple of four numbers."""
        return (isinstance(v, (list, tuple)) and len(v) == 4
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v))

    def _make_colour_button(self, key, socket_name):
        """The Parameter card's Colour button, editing `params[key]` (RGBA 0-1 floats).
        With `socket_name` ("param:color") it also registers that input socket on the row."""
        raw = self.params.get(key)
        rgba = tuple(float(x) for x in raw) if self._is_rgba(raw) else (1.0, 1.0, 1.0, 1.0)
        btn = _ColourButton(rgba)
        btn.setToolTip(rich_tooltip("NodeCardItem", QT_TRANSLATE_NOOP(
            "NodeCardItem", "Click to pick the color. Alpha below 1 makes it see-through.")))
        btn.clicked.connect(lambda *_: self._pick_colour(key))
        self._colour_button = btn
        if socket_name is not None:
            self._ensure_param_socket("color", SocketType.COLOR, btn)
        return btn

    def _pick_colour(self, key):
        """Open the colour dialog on `params[key]`; OK stores [r, g, b, a] and reports once."""
        btn = self._colour_button
        if btn is None:
            return
        r, g, b, a = (int(round(v * 255)) for v in btn.rgba)
        sc = self.scene()
        views = sc.views() if sc is not None and hasattr(sc, "views") else None
        parent = views[0] if isinstance(views, (list, tuple)) and views else None
        picked = QtWidgets.QColorDialog.getColor(
            QtGui.QColor(r, g, b, a), parent, "Color",
            QtWidgets.QColorDialog.ShowAlphaChannel)
        if picked is None or not picked.isValid():
            return
        rgba = [picked.red() / 255.0, picked.green() / 255.0,
                picked.blue() / 255.0, picked.alpha() / 255.0]
        self.params[key] = rgba
        btn.set_rgba(rgba)
        self._notify_changed()

    def _drop_param_socket(self, key):
        """Remove the `param:<key>` socket and its wires (no editor write: the caller reports)."""
        s_item = self.param_sockets.pop(key, None)
        self._param_socket_widgets.pop(key, None)
        if s_item is None:
            return
        scene = self.scene() if callable(getattr(self, "scene", None)) else None
        if scene is not None and hasattr(scene, "remove_wire"):
            was_loading = getattr(scene, "_is_loading", False)
            scene._is_loading = True
            try:
                for w in list(s_item.wires):
                    scene.remove_wire(w)
            finally:
                scene._is_loading = was_loading
        if scene is not None and s_item.scene() is scene:
            scene.removeItem(s_item)

    def _on_radial_toggled(self, val):
        self.params["radial"] = bool(val)
        self._notify_changed()

    def _on_proj_roll_changed(self, val):
        self.params["roll"] = float(val)
        self._notify_changed()

    def on_socket_wire_changed(self, socket_item):
        """Live-updates widgets that mirror a socket's wired state.

        Radial Projection's checkbox (and other wired controls) is built once in
        _build_ui, before any wire exists, so connecting/disconnecting the input
        later needs this separate hook (called from node_scene.py) to keep it in sync.
        """
        if socket_item is self._radial_socket_item and self._radial_checkbox is not None:
            self._radial_checkbox.setVisible(not socket_item.wires)
        if socket_item is self._proj_ctrl_dir_socket_item and self._proj_ctrl_dir_widget is not None:
            vis = not socket_item.wires
            self._proj_ctrl_dir_widget.setVisible(vis)
            parent = self._proj_ctrl_dir_widget.parentWidget()
            if parent and hasattr(parent, "layout"):
                lbl = parent.layout().labelForField(self._proj_ctrl_dir_widget)
                if lbl:
                    lbl.setVisible(vis)
        if socket_item is self._proj_ctrl_roll_socket_item and self._proj_ctrl_roll_widget is not None:
            vis = not socket_item.wires
            self._proj_ctrl_roll_widget.setVisible(vis)
            parent = self._proj_ctrl_roll_widget.parentWidget()
            if parent and hasattr(parent, "layout"):
                lbl = parent.layout().labelForField(self._proj_ctrl_roll_widget)
                if lbl:
                    lbl.setVisible(vis)
        sname = getattr(socket_item.socket_def, "name", "")
        if self._in_material and socket_item.is_input:
            box = self._inline_proxies.get(sname)
            if box is not None:
                box.setVisible(not socket_item.wires)
            self._refresh_rows()
        if sname.startswith("param:"):
            self._update_param_wire_state(sname[len("param:"):], socket_item)

    def _ensure_param_socket(self, key, socket_type, widget):
        """Create or update the `param:<key>` input socket at x=0 for `widget`."""
        from freecad.fields.core.gui.node_editor.nodes.base import SocketDef
        s_item = self.param_sockets.get(key)
        if s_item is None:
            sdef = SocketDef(name=f"param:{key}", socket_type=socket_type)
            s_item = NodeSocketItem(sdef, is_input=True, parent_node=self)
            s_item.setPos(0, self.HEADER_HEIGHT + 8.0)
            self.param_sockets[key] = s_item
        else:
            s_item.socket_def.socket_type = socket_type
        self._param_socket_widgets[key] = widget
        return s_item

    def _layout_param_sockets(self):
        """Position every `param:` socket at x=0, vertically centred on its widget's row."""
        if not self.param_sockets:
            return
        collapsed_transform = (
            self._transform_toggle is not None and not self._transform_expanded
        )
        transform_stack_idx = 0
        for key, s_item in self.param_sockets.items():
            widget = self._param_socket_widgets.get(key)
            if widget is None:
                continue
            is_transform_key = (
                key in ("move", "rotate", "scale")
                or key.startswith(("move.", "rotate.", "scale."))
            )
            if collapsed_transform and is_transform_key:
                target = self._transform_toggle
                y = self._widget_card_y(target)
                if y is not None:
                    y += (transform_stack_idx - 1) * 4.0
                    transform_stack_idx += 1
                    s_item.setPos(0, y)
                    s_item.update_wires()
                continue
            y = self._widget_card_y(widget)
            if y is not None:
                s_item.setPos(0, y)
                s_item.update_wires()

    def _widget_card_y(self, widget):
        """Return `widget`'s vertical centre in card coordinates, or None if not in a proxy."""
        for proxy, _eh in self._proxy_widgets:
            root = proxy.widget()
            if root is None:
                continue
            if widget is root or root.isAncestorOf(widget):
                if root.layout() is not None:
                    root.layout().activate()
                h = widget.height() or widget.sizeHint().height() or 20
                pt = widget.mapTo(root, QtCore.QPoint(0, h // 2))
                return proxy.mapToParent(QtCore.QPointF(0, pt.y())).y()
        return None

    _COMPOSITE_KEYS = {"move": ("move.x", "move.y", "move.z"),
                       "rotate": ("rotate.yaw", "rotate.pitch", "rotate.roll"),
                       "scale": ("scale.x", "scale.y", "scale.z")}

    def _update_param_wire_state(self, key, socket_item):
        """Lock/unlock a `param:` widget when its socket is wired or unwired. A Vec3 on `move` /
        `rotate` locks its three boxes with the source's components; a wired Material combo
        shows the source's material (nothing is written)."""
        from freecad.fields.core.graph.param_expressions import expressions_of

        wired = bool(socket_item.wires)
        if wired:
            src_card = socket_item.wires[0].start_socket.parent_node
            src_title = getattr(src_card, "title", None) or getattr(
                getattr(src_card, "node_instance", None), "title", "Parameter"
            )
            src_params = getattr(src_card, "params", {}) or {}
            tip = f"Wired from {src_title}. Remove the wire to edit it."
            if key == "material" and self._material_combo is not None:
                self._show_wired_material(src_params.get("value"))
                self._material_combo.setEnabled(False)
                self._material_combo.setToolTip(tip)
            elif key == "color" and self._colour_button is not None:
                src_rgba = src_params.get("value")
                if self._is_rgba(src_rgba):
                    self._colour_button.set_rgba(src_rgba)
                self._colour_button.setEnabled(False)
                self._colour_button.setToolTip(tip)
            elif key in self._COMPOSITE_KEYS:
                vec = src_params.get("value")
                if key == "scale":      # one number drives all three boxes
                    vec = [vec] * 3 if isinstance(vec, (int, float)) and not isinstance(vec, bool) else None
                vals = ([float(v) for v in vec] if isinstance(vec, (list, tuple)) and len(vec) == 3
                        else [None, None, None])
                for sub, val in zip(self._COMPOSITE_KEYS[key], vals):
                    self._lock_box(sub, src_title, val, tip)
            elif key in self._expr_boxes:
                val = None
                raw = src_params.get("value")
                expr = expressions_of(src_params).get("value")
                if expr:
                    val = self._eval_wired_expr(expr)
                if val is None and isinstance(raw, (int, float)) and not isinstance(raw, bool):
                    val = float(raw)
                self._lock_box(key, src_title, val, tip)
        else:
            if key == "material" and self._material_combo is not None:
                self._material_combo.setEnabled(True)
                self._material_combo.setToolTip("")
                self._sync_material_combo()
            elif key == "color" and self._colour_button is not None:
                own = self.params.get("color")
                if self._is_rgba(own):
                    self._colour_button.set_rgba(own)
                self._colour_button.setEnabled(True)
                self._colour_button.setToolTip("")
            elif key in self._COMPOSITE_KEYS:
                for sub in self._COMPOSITE_KEYS[key]:
                    own = self.param_sockets.get(sub)
                    if own is None or not own.wires:     # a sub key wired on its own stays locked
                        self._unlock_box(sub)
            elif key in self._expr_boxes:
                self._unlock_box(key)

    def _lock_box(self, key, src_title, val, tip):
        """Lock the card box `key` as wired from `src_title`, showing `val` (None: keep the shown value)."""
        if key not in self._expr_boxes:
            return
        spin, _shown, _pending = self._expr_boxes[key]
        spin.setDriven(f"Wired from {src_title}", val)
        spin.setReadOnly(True)
        spin.setToolTip(tip)

    def _unlock_box(self, key):
        """Free the card box `key` and show the node's own value (its expression's mark, if any)."""
        from freecad.fields.core.graph.param_expressions import key_value
        if key not in self._expr_boxes:
            return
        spin, _shown, _pending = self._expr_boxes[key]
        spin.setReadOnly(False)
        expr = self._expr_text(key)
        try:
            val = float(key_value(self.node_type, self.params, key))
        except Exception as exc:
            fld_logger.debug(f"[node_items] unwire restore failed for {key}: {exc}")
            val = None
        self._mark_box(spin, expr, val)

    def _eval_wired_expr(self, expr):
        """`expr` evaluated against the editor's part; None when there is no part or it fails."""
        from freecad.fields.core.graph.param_expressions import evaluate_expression
        part = self._editor_part()
        if part is None:
            return None
        try:
            return float(evaluate_expression(expr, part))
        except Exception as exc:
            fld_logger.debug(f"[node_items] wired expr eval failed: {exc}")
            return None

    def _show_wired_material(self, name):
        """Show material `name` in the combo without writing (signals blocked). An unknown or
        missing name leaves the combo as it is."""
        combo = self._material_combo
        values = getattr(self, "_material_values", [])
        if not isinstance(name, str) or name not in values:
            return
        old = combo.blockSignals(True)
        try:
            combo.setCurrentIndex(values.index(name))
        finally:
            combo.blockSignals(old)

    def _instanced_part(self):
        """The part a `part_instance` card instances, from its editor's document; else None."""
        if self.node_type != "part_instance":
            return None
        doc = getattr(self.node_instance, "document", None)
        name = self.params.get("part")
        return doc.getObject(name) if doc is not None and name else None

    def _header_title(self):
        """The card's header text: the node's `label` param when non-empty, else an
        instance's part Label, else the node title."""
        custom = self.params.get("label")
        if isinstance(custom, str) and custom:
            return custom
        part = self._instanced_part()
        if part is not None:
            return part.Label
        return self.node_instance.title if self.node_instance else self.node_type

    def _has_eye(self):
        """True when the card has a Field output: its node can be hidden (`visible`)."""
        return any(getattr(s.socket_def, "socket_type", None) == SocketType.FIELD
                   for s in self.output_sockets)

    def is_shown(self):
        """False only when params hold `"visible": False` (how the compiler reads it)."""
        return self.params.get("visible", True) is not False

    def toggle_visible(self):
        """Hide a shown node (`"visible": False`) or show a hidden one (the key removed:
        absent means visible), repaint, and report the change: one editor write."""
        if self.is_shown():
            self.params["visible"] = False
        else:
            self.params.pop("visible", None)
        self.update()
        self._notify_changed()

    def _has_ghost_glyph(self):
        """True on a Boolean card whose operation is subtract or intersect."""
        return (self.node_type == "boolean"
                and self.params.get("operation") in ("subtract", "intersect"))

    def is_ghosted(self):
        """True only when params hold `"ghost": True`."""
        return self.params.get("ghost") is True

    def toggle_ghost(self):
        """Ghost the B side (`"ghost": True`) or stop (the key removed), repaint, report."""
        if self.is_ghosted():
            self.params.pop("ghost", None)
        else:
            self.params["ghost"] = True
        self.update()
        self._notify_changed()

    def _on_operation_changed(self, text):
        """The operation combo: store it, then repaint, since the ghost glyph comes and goes
        with the operation. An XOR refuses bevels, so becoming one drops them (same undo step)."""
        if text == "xor" and self._bevel_list():
            self.params["bevels"] = []
            self._fill_bevel_table()
        self._on_field_param("operation", text)
        self._sync_xor_controls()
        self.update()

    def _sync_xor_controls(self):
        """Grey out k and the bevels on an XOR, which is always sharp."""
        blends = self.params.get("operation") != "xor"
        for w in (self._k_spin, self._bevel_table, *self._bevel_buttons):
            w.setEnabled(blends)

    def _has_material_row(self):
        """True on a node of a type that draws with a material (sdf_parts.APPEARANCE_TYPES)
        and that carries a `material` param, as every node added to a part does."""
        from freecad.fields.core.graph.sdf_parts import APPEARANCE_TYPES
        return (self.node_type in APPEARANCE_TYPES
                and isinstance(self.params.get("material"), str))

    def _card_color(self):
        """The header swatch colour: (r, g, b) floats, the resolved material's mean colour times
        its tint, or None for a card with no material row or a name that resolves to nothing.

        The material is `node_material.node_appearance` on the scene's graph, so a wired
        Material Parameter wins over the card's own dropdown.
        """
        if not self._has_material_row():
            return None
        from freecad.fields.core.graph.node_material import node_appearance
        from freecad.fields.core.graph.material_access import mean_color
        scene = self.scene() if callable(getattr(self, "scene", None)) else None
        graph = scene.get_graph_data() if hasattr(scene, "get_graph_data") else None
        node = {"id": self.node_id, "params": self.params}
        if isinstance(graph, dict):
            node = next((n for n in graph.get("nodes") or ()
                         if isinstance(n, dict) and n.get("id") == self.node_id), node)
        else:
            graph = {"nodes": [node], "wires": []}
        mat = node_appearance(graph, node)
        doc = getattr(self.node_instance, "document", None)
        mean = mean_color(doc, mat.name)
        if mean is None:
            return None
        return tuple(float(m) * float(t) for m, t in zip(mean, mat.color[:3]))

    _GLYPH_TIPS = {
        "eye": QT_TRANSLATE_NOOP("NodeCardItem",
                                 "Shows or hides this node in the 3D view.\n"
                                 "A hidden node builds nothing, and nodes it feeds skip it."),
        "ghost": QT_TRANSLATE_NOOP("NodeCardItem",
                                   "Shows the cutter (the B input) as a see-through, hatched "
                                   "ghost you can click to select it.\n"
                                   "Needs Ghost Cutters on in the Fields settings."),
    }

    def mousePressEvent(self, event):
        """A left press on the eye toggles visibility and on the ghost glyph toggles the
        ghost; both are consumed. Any other press goes to QGraphicsItem (select, drag)."""
        hit = None
        if event.button() == QtCore.Qt.LeftButton:
            p = event.pos()
            hit = self._header_button_at(p.x(), p.y())
        if hit == "eye":
            self.toggle_visible()
            event.accept()
            return
        if hit == "ghost":
            self.toggle_ghost()
            event.accept()
            return
        super().mousePressEvent(event)

    def hoverMoveEvent(self, event):
        """Over a header glyph the tooltip is the glyph's; elsewhere the node's own."""
        p = event.pos()
        hit = self._header_button_at(p.x(), p.y())
        text = self._glyph_tip(hit) if hit else self._body_tip()
        if text != self.toolTip():
            self.setToolTip(text)
        super().hoverMoveEvent(event)

    def _body_tip(self):
        """The card's own tooltip: the error, if flagged, above the node's description."""
        return self._error_tooltip + self._doc_tooltip

    def set_has_error(self, flag: bool, reason: str = "") -> None:
        """Mark the card as the one a graph error names (red border, `reason` in the
        tooltip), or clear the mark."""
        tip = rich_tooltip("NodeCardItem", html.escape(reason)) if flag and reason else ""
        if bool(flag) == self.has_error and tip == self._error_tooltip:
            return
        self.has_error = bool(flag)
        self._error_tooltip = tip
        self.setToolTip(self._body_tip())
        self.update()

    def _glyph_tip(self, hit):
        """The rich tooltip of header glyph `hit`."""
        return rich_tooltip("NodeCardItem", self._GLYPH_TIPS[hit])

    def _header_buttons(self):
        """[(name, x, y, w, h)] of the header's clickable glyphs in card coordinates, right
        to left: "eye" (16x16) when _has_eye(), then "ghost" (16x16) on a subtract or
        intersect Boolean."""
        out = []
        right = self.WIDTH - 8.0
        if self._has_eye():
            out.append(("eye", right - 16.0, 6.0, 16.0, 16.0))
            right -= 22.0
        if self._has_ghost_glyph():
            out.append(("ghost", right - 16.0, 6.0, 16.0, 16.0))
            right -= 22.0
        return out

    def _material_entries(self):
        """[(label, value, checked)] for the material menu: the document's Material objects, then
        the built-ins. A node with no `material`, `"None"`, or an unknown name shows
        DEFAULT_MATERIAL selected without writing."""
        from freecad.fields.core.graph.material_access import material_choices
        from freecad.fields.core.render.field_appearance import DEFAULT_MATERIAL
        choices = material_choices(getattr(self.node_instance, "document", None))
        current = self.params.get("value" if self.node_type == "parameter" else "material")
        if current not in [value for _label, value in choices]:
            current = DEFAULT_MATERIAL
        return [(label, value, value == current) for label, value in choices]

    def _make_material_combo(self, style):
        """The Material row's combo: one item per `_material_entries()`, the current one shown.
        Picking goes through `_set_material`, the one writer."""
        combo = QtWidgets.QComboBox()
        combo.setStyleSheet(style)
        # The widest entry would set the card's minimum width; shrink to the slot instead.
        combo.setMinimumWidth(38)
        combo.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        combo.setToolTip(rich_tooltip("NodeCardItem", QT_TRANSLATE_NOOP(
            "NodeCardItem", "The material this shape is drawn with: one of the document, "
                            "or a built-in one.")))
        self._material_combo = combo
        self._material_values = []
        self._sync_material_combo()
        combo.currentIndexChanged.connect(self._on_material_combo_changed)
        if self.node_type != "parameter":
            self._ensure_param_socket("material", SocketType.MATERIAL, combo)
        return combo

    def _sync_material_combo(self):
        """Fill the Material combo from the params without writing (signals blocked), so an
        undo or a graph reload that changes `params["material"]` shows at once."""
        combo = self._material_combo
        entries = self._material_entries()
        old = combo.blockSignals(True)
        try:
            combo.clear()
            self._material_values = []
            for label, value, _checked in entries:
                combo.addItem(label)
                self._material_values.append(value)
            combo.setCurrentIndex(next(i for i, e in enumerate(entries) if e[2]))
        finally:
            combo.blockSignals(old)

    def _on_material_combo_changed(self, index):
        """The Material combo was changed by the user: `_set_material` with that entry's value."""
        if 0 <= index < len(self._material_values):
            if self.node_type == "parameter":
                self.params["value"] = self._material_values[index]
                self._notify_changed()
            else:
                self._set_material(self._material_values[index])

    def _set_material(self, value):
        """Store a material pick: None pops the key (the default material), a name sets it.
        A pick that changes nothing does nothing; a change repaints and reports once."""
        if value is None:
            if "material" not in self.params:
                return
            self.params.pop("material")
            self.update()
            self._notify_changed()
        else:
            part = self._editor_part()
            if part is not None:
                from freecad.fields.core.graph.node_material import set_node_materials
                if not set_node_materials(part, [self.node_id], value):
                    return
                self.params["material"] = value
                self.update()
                self._notify_changed()
            else:
                self._on_field_param("material", value)
                self.update()

    def _header_button_at(self, x, y):
        """The name of the header glyph containing card point (x, y), edges included; else None."""
        for name, bx, by, bw, bh in self._header_buttons():
            if bx <= x <= bx + bw and by <= y <= by + bh:
                return name
        return None

    def _editor_dialog(self):
        """The graph editor dialog showing this card (it has `target_obj`); else None."""
        sc = self.scene()
        dlg = None
        if sc and hasattr(sc, "parent"):
            p = sc.parent()
            if hasattr(p, "target_obj"):
                dlg = p
        if not dlg and sc and hasattr(sc, "views"):
            v = sc.views()
            if isinstance(v, (list, tuple)) and len(v) > 0 and hasattr(v[0], "window"):
                dlg = v[0].window()
        return dlg

    def _editor_part(self):
        """The SDF part whose root graph this card is drawn in; None in a sub-graph, in an
        editor whose target is not an SDF part, or with no editor."""
        dlg = self._editor_dialog()
        if dlg is None or getattr(dlg, "current_subgraph_node_id", None):
            return None
        target = getattr(dlg, "target_obj", None)
        from freecad.fields.core.graph.modifier_access import is_graph_object
        return target if target is not None and is_graph_object(target) else None

    def _on_bake_clicked(self):
        dlg = self._editor_dialog()
        target_obj = getattr(dlg, "target_obj", None) if dlg else None
        if target_obj:
            from freecad.fields.core.graph.bake_access import bake_now
            bake_now(target_obj, self.node_id)
            if hasattr(dlg, "load_from_object"):
                dlg.load_from_object()

    def _on_open_subgraph(self):
        sc = self.scene()
        if sc and hasattr(sc, "open_subgraph_requested"):
            sc.open_subgraph_requested.emit(self.node_id)

    def mouseDoubleClickEvent(self, event):
        """An instance card opens its part's graph; a sub-graph card opens the sub-graph; any
        other card in an SDF part's root graph opens its node's tool (open_node_tool), unless
        the double-click is on a header glyph. Otherwise the base handler runs."""
        part = self._instanced_part()
        if part is not None:
            from freecad.fields.core.gui.node_editor.field_graph_editor import open_field_graph_editor
            open_field_graph_editor(part)
            event.accept()
            return
        if getattr(self.node_instance, "is_subgraph", False):
            self._on_open_subgraph()
            event.accept()
            return
        on_glyph = (event.button() == QtCore.Qt.LeftButton
                    and self._header_button_at(event.pos().x(), event.pos().y()) is not None)
        sdf = None if on_glyph else self._editor_part()
        if sdf is not None:
            from freecad.fields.tools.sdf_edit_tool import open_node_tool
            if open_node_tool(sdf, self.node_id):
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _add_embedded_widget(self, widget, y_pos, height):
        proxy = QtWidgets.QGraphicsProxyWidget(self)
        proxy.setWidget(widget)
        proxy.setGeometry(QtCore.QRectF(10, y_pos + 2, self.WIDTH - 20, height))
        self._proxy_widgets.append((proxy, height + 8))
        return proxy

    def dispose(self):
        """Release embedded proxy widgets when a card leaves its scene."""
        proxies = list(self._proxy_widgets)
        self._proxy_widgets.clear()
        for proxy, _h in proxies:
            try:
                widget = proxy.widget() if hasattr(proxy, "widget") else None
                if widget is not None:
                    widget.hide()
                    proxy.setWidget(None)
                    widget.deleteLater()
            except RuntimeError as exc:
                fld_logger.debug_throttled("node_items:dispose", f"[node_items] proxy already deleted: {exc}")

    def _owning_dialog(self):
        """The editor dialog this card's scene belongs to, or None."""
        sc = self.scene()
        dlg = None
        if sc and hasattr(sc, "parent"):
            p = sc.parent()
            if hasattr(p, "target_obj"):
                dlg = p
        if not dlg and sc and hasattr(sc, "views"):
            v = sc.views()
            if isinstance(v, (list, tuple)) and len(v) > 0 and hasattr(v[0], "window"):
                dlg = v[0].window()
        return dlg

    _FIELD_SPIN_STYLE = """
        QDoubleSpinBox {
            background-color: #0f172a;
            color: #f8fafc;
            border: 1px solid #334155;
            border-radius: 3px;
            padding: 1px 4px;
            font-size: 11px;
        }
    """

    _BOX_FREE_TIP = QT_TRANSLATE_NOOP(
        "NodeCardItem", "Type a number, or =VarSet.name to drive it from a VarSet.")
    _BOX_DRIVEN_TIP = QT_TRANSLATE_NOOP(
        "NodeCardItem", "Type a plain number to stop driving it.")

    def _box_tip(self, expr=None):
        """A card box's tooltip: the static hint, or (driven by `expr`) `=expr` and how to stop."""
        if not expr:
            return rich_tooltip("NodeCardItem", self._BOX_FREE_TIP)
        import html
        return ("<p style='margin:0 0 4px 0'>=%s</p>" % html.escape(expr)
                + rich_tooltip("NodeCardItem", self._BOX_DRIVEN_TIP))

    def _mark_box(self, spin, expr, value=None):
        """Mark a card box driven by `expr` (the f(x) icon, locked against the wheel and arrows),
        or (falsy `expr`) free again, through the box's `setDriven`, and set its tooltip. A
        `value` is shown without a signal, and without freeing the box: the value is ours, not
        the user's, whatever a typed text left in the box's `_user_edit` flag."""
        spin.setDriven(expr or None, value)
        spin._user_edit = False
        spin.setToolTip(self._box_tip(expr))

    def _field_spin(self, value, lo, hi, step, decimals, on_done, expr_key=None):
        """A number box that reports on editingFinished, and only when its value changed.

        on_done(value) is called once per typed value; leaving the box unedited calls nothing.
        When `expr_key` is set, typing `=<expression>` drives the parameter; a driven box is
        locked against the wheel and arrows (typing still works) and `refresh_driven_boxes`
        keeps its value current.
        """
        from freecad.fields.core.graph.param_expressions import (
            ExpressionError,
            evaluate_expression,
            expressions_of,
            with_expression,
        )
        from freecad.fields.core.input.fld_gui_utils import ExpressionDoubleSpinBox

        if expr_key is not None:
            spin = ExpressionDoubleSpinBox()
            spin._lock_when_driven = True
            spin.setToolTip(self._box_tip())
        else:
            spin = QtWidgets.QDoubleSpinBox()

        spin.setStyleSheet(self._FIELD_SPIN_STYLE)
        spin.setRange(lo, hi)
        spin.setSingleStep(step)
        spin.setDecimals(decimals)

        expr = self._expr_text(expr_key) if expr_key is not None else None
        if expr:
            part = self._editor_part()
            if part is not None:
                try:
                    value = evaluate_expression(expr, part)
                except ExpressionError as e:
                    fld_logger.debug(f"{expr_key}: {e}")
            self._mark_box(spin, expr)

        spin.setValue(float(value))
        shown = [float(spin.value())]
        pending = [False]   # text typed since the last commit
        if expr_key is not None:
            self._expr_boxes[expr_key] = (spin, shown, pending)
            if self.node_type != "parameter":
                self._ensure_param_socket(expr_key, SocketType.FLOAT, spin)

        def finished():
            typed, pending[0] = pending[0], False
            had_expr = False
            if expr_key is not None:
                # Qt has already replaced an "=" text with the box's value by now; the typed
                # text was kept by valueFromText.
                raw_text = spin._typed_expr or spin.lineEdit().text().strip()
                spin._typed_expr = None
                if raw_text.startswith("="):
                    self._on_field_expr(expr_key, raw_text, spin, shown)
                    return
                had_expr = self._expr_text(expr_key) is not None
            v = float(spin.value())
            if v == shown[0] and not (had_expr and typed):
                # Focus left without an edit. A driven box shows its resolved number after every
                # commit, so a second editingFinished (Tab, then focus-out) must not read that
                # number as a typed one and clear the expression.
                return
            shown[0] = v
            if had_expr:
                # A plain number clears the expression. One path for every key: the cleared
                # params, then the number through on_done, then one notify.
                cleared = with_expression(self.params, self._expr_owner_key(expr_key), "")
                self.params.clear()
                self.params.update(cleared)
                self._mark_box(spin, None)
            on_done(v)
            self._notify_changed()

        spin.editingFinished.connect(finished)
        if expr_key is not None:
            # Tab on the card's last box finds no next item, keeps focus and so never commits:
            # a Tab leaves any typed text committed, exactly as Enter does.
            def commit_pending():
                if pending[0]:
                    try:
                        spin.editingFinished.emit()
                    except RuntimeError as exc:
                        fld_logger.debug_throttled("node_items:commit_pending", f"[node_items] card rebuilt under a pending commit: {exc}")
            spin.lineEdit().textEdited.connect(lambda _text: pending.__setitem__(0, True))
            spin._tab_filter = _TabCommitFilter(commit_pending)
            spin.lineEdit().installEventFilter(spin._tab_filter)
        return spin

    def _on_field_expr(self, key, text, spin, shown):
        """Evaluate and store an expression typed into a card's number box."""
        from freecad.fields.core.graph.param_expressions import (
            ExpressionError,
            evaluate_expression,
            expressions_of,
            with_expression,
        )

        part = self._editor_part()
        if part is None:
            fld_logger.warn("Expressions work in a part's top-level graph only.")
            spin.setValue(shown[0])
            return
        try:
            val = evaluate_expression(text[1:].strip(), part)
        except ExpressionError as e:
            fld_logger.warn(f"{key}: {e} — the value is unchanged.")
            spin.setValue(shown[0])
            return
        if key in self._SCALE_KEYS and self._scale_locked:
            # One expression drives all three: stored under `scale`, shown on every box.
            updated = self.params
            for k in self._SCALE_KEYS:
                updated = with_expression(updated, k, "")
            updated = with_expression(updated, "scale", text)
            self.params.clear()
            self.params.update(updated)
            shown[0] = val
            for k in self._SCALE_KEYS:
                entry = self._expr_boxes.get(k)
                if entry is not None:
                    entry[1][0] = val
                    self._mark_box(entry[0], expressions_of(self.params)["scale"], val)
            self._notify_changed()
            return
        updated = with_expression(self.params, key, text)
        if key in self._SCALE_KEYS:
            # Per axis from here on: a `scale` expression becomes one on each other axis.
            whole = expressions_of(self.params).get("scale")
            updated = with_expression(updated, "scale", "")
            for k in self._SCALE_KEYS:
                if whole and k != key:
                    updated = with_expression(updated, k, whole)
        self.params.clear()
        self.params.update(updated)
        shown[0] = val
        self._mark_box(spin, expressions_of(self.params)[key], val)
        self._notify_changed()

    def refresh_driven_boxes(self):
        """Show the current value of every driven box: the part rebuilt, so a VarSet
        property it reads may have changed. Writes nothing and sends no signal. A box being
        typed into (text not yet committed), one with no expression and one whose expression
        fails keep what they show."""
        from freecad.fields.core.graph.param_expressions import (
            ExpressionError,
            evaluate_expression,
            expressions_of,
        )
        part = self._editor_part()
        if part is None:
            return
        for key, (spin, shown, pending) in list(self._expr_boxes.items()):
            expr = self._expr_text(key)
            try:
                if not expr or pending[0]:
                    continue
                val = float(evaluate_expression(expr, part))
                shown[0] = val
                self._mark_box(spin, expr, val)
            except ExpressionError as e:
                fld_logger.debug(f"{key}: {e}")
            except RuntimeError as exc:
                fld_logger.debug_throttled("node_items:refresh_box", f"[node_items] box deleted by a rebuild of its rows: {exc}")
                continue
        for key, s_item in list(self.param_sockets.items()):
            if s_item.wires:
                self._update_param_wire_state(key, s_item)

    @staticmethod
    def _field_form(rows):
        """A transparent widget laying out (label, widget) rows in a QFormLayout."""
        container = QtWidgets.QWidget()
        container.setStyleSheet(
            "QWidget { background: transparent; } QLabel { color: #94a3b8; font-size: 10px; }")
        layout = QtWidgets.QFormLayout(container)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(3)
        for label, widget in rows:
            layout.addRow(label, widget)
        return container

    @staticmethod
    def _field_row(widgets):
        """The widgets side by side in one transparent row."""
        row = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        for w in widgets:
            layout.addWidget(w)
        return row

    # Boolean card bevels: one row per {"id_a", "id_b", "radius", "chamfer"} entry.
    _BEVEL_COLUMNS = (("id_a", "A"), ("id_b", "B"), ("radius", "Radius"), ("chamfer", "Chamfer"))
    _BEVEL_TABLE_HEIGHT = 96   # the header and three visible rows; the table scrolls past that
    # The Edit Subgraph button's style; min-width 0 so two fit side by side on the card.
    _BEVEL_BUTTON_STYLE = ("font-weight: bold; background-color: #334155; color: #38bdf8; "
                           "border: 1px solid #0284c7; border-radius: 4px; padding: 2px; min-width: 0px;")
    _BEVEL_TABLE_STYLE = """
        QTableWidget {
            background-color: #0f172a;
            color: #f8fafc;
            border: 1px solid #334155;
            gridline-color: #334155;
            font-size: 10px;
        }
        QHeaderView::section {
            background-color: #1e293b;
            color: #94a3b8;
            border: none;
            padding: 1px 2px;
            font-size: 10px;
        }
    """

    def _bevel_block(self, form):
        """The Operation / k form, the bevel table under it, and Add and Remove under the table."""
        self._bevel_loading = False
        self._bevel_table = QtWidgets.QTableWidget(0, len(self._BEVEL_COLUMNS))
        self._bevel_table.setStyleSheet(self._BEVEL_TABLE_STYLE)
        self._bevel_table.setHorizontalHeaderLabels([label for _key, label in self._BEVEL_COLUMNS])
        self._bevel_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self._bevel_table.verticalHeader().setVisible(False)
        self._bevel_table.setFixedHeight(self._BEVEL_TABLE_HEIGHT)
        self._bevel_table.cellChanged.connect(self._on_bevel_cell_changed)
        add_btn = QtWidgets.QPushButton("Add")
        add_btn.setStyleSheet(self._BEVEL_BUTTON_STYLE)
        add_btn.setToolTip(rich_tooltip("NodeCardItem", QT_TRANSLATE_NOOP(
            "NodeCardItem", "Adds a bevel row: the edge between surface ids A and B is rounded by Radius.")))
        add_btn.clicked.connect(self._on_bevel_add)
        remove_btn = QtWidgets.QPushButton("Remove")
        remove_btn.setStyleSheet(self._BEVEL_BUTTON_STYLE)
        remove_btn.setToolTip(rich_tooltip("NodeCardItem", QT_TRANSLATE_NOOP(
            "NodeCardItem", "Removes the selected bevel row.")))
        remove_btn.clicked.connect(self._on_bevel_remove)
        self._bevel_buttons = (add_btn, remove_btn)
        container = QtWidgets.QWidget()
        container.setStyleSheet("QWidget { background: transparent; }")
        # The table's minimum width is wider than the card; a proxy grows to its widget's minimum.
        container.setFixedWidth(self.WIDTH - 20)
        layout = QtWidgets.QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(form)
        layout.addWidget(self._bevel_table)
        layout.addWidget(self._field_row([add_btn, remove_btn]))
        self._fill_bevel_table()
        return container

    def _bevel_list(self):
        """The params' bevels as a new list; anything that is not a list shows as no bevels."""
        raw = self.params.get("bevels", [])
        return list(raw) if isinstance(raw, list) else []

    @staticmethod
    def _bevel_cell_text(entry, key):
        """A stored bevel value as cell text; a missing key is a blank cell."""
        value = entry.get(key)
        return "" if value is None else str(value)

    def _fill_bevel_table(self):
        """Show the params' bevels in the table. A malformed entry shows what it has, blanks the rest."""
        bevels = self._bevel_list()
        self._bevel_loading = True
        try:
            self._bevel_table.setRowCount(len(bevels))
            for row, raw in enumerate(bevels):
                entry = raw if isinstance(raw, dict) else {}
                for col, (key, _label) in enumerate(self._BEVEL_COLUMNS):
                    self._bevel_table.setItem(
                        row, col, QtWidgets.QTableWidgetItem(self._bevel_cell_text(entry, key)))
        finally:
            self._bevel_loading = False

    @staticmethod
    def _parse_bevel_cell(col, text):
        """The typed text as the value of column `col`, or None when it is not valid.

        Ids are integers; radius and chamfer are finite floats >= 0.
        """
        import math
        key = NodeCardItem._BEVEL_COLUMNS[col][0]
        try:
            if key in ("id_a", "id_b"):
                return int(text.strip())
            value = float(text.strip())
        except ValueError:
            return None
        if not math.isfinite(value) or value < 0.0:
            return None
        return value

    def _on_bevel_cell_changed(self, row, col):
        """A bevel cell was edited: store the value when it parses, else revert the cell. One write."""
        if self._bevel_loading:
            return
        bevels = self._bevel_list()
        if not 0 <= row < len(bevels):
            return
        item = self._bevel_table.item(row, col)
        value = self._parse_bevel_cell(col, item.text() if item is not None else "")
        if value is None:
            self._fill_bevel_table()
            return
        raw = bevels[row]
        entry = dict(raw) if isinstance(raw, dict) else {}
        entry[self._BEVEL_COLUMNS[col][0]] = value
        bevels[row] = entry
        self._on_field_param("bevels", bevels)

    def _on_bevel_add(self):
        """Add a bevel at the defaults: one write."""
        bevels = self._bevel_list()
        bevels.append({"id_a": 0, "id_b": 0, "radius": 1.0, "chamfer": 0.0})
        self._on_field_param("bevels", bevels)
        self._fill_bevel_table()

    def _on_bevel_remove(self):
        """Remove the selected bevel row: one write. No selected row, no write."""
        bevels = self._bevel_list()
        row = self._bevel_table.currentRow()
        if not 0 <= row < len(bevels):
            return
        del bevels[row]
        self._on_field_param("bevels", bevels)
        self._fill_bevel_table()

    def _on_field_param(self, key, value):
        """A field card control was set: store it, and report a change only if it is one."""
        if self.params.get(key) == value:
            return
        self._set_field_param(key, value)
        self._notify_changed()

    def _set_field_param(self, key, value):
        """Store a field card control's value; the caller notifies."""
        self.params[key] = value

    def _rebuild_primitive_size_rows(self):
        """Rebuild QDoubleSpinBox rows for primitive sizes from current points."""
        import FreeCAD
        from freecad.fields.core.sdf.primitive_sizes import sizes_from_points

        old_keys = set(getattr(self, "_prim_size_spins", None) or {})

        # Clear existing rows in layout (removeRow deletes each row's label and spin)
        while self._prim_form_layout.rowCount():
            self._prim_form_layout.removeRow(0)

        self._prim_size_spins = {}
        sdf_type = self.params.get("sdf_type", "box")
        raw_pts = self.params.get("points") or []
        pts = [p if isinstance(p, FreeCAD.Vector) else FreeCAD.Vector(*p) for p in raw_pts]
        sizes = sizes_from_points(sdf_type, pts)

        # A driven size shows its own expression's value (`_field_spin`); the sizes are
        # independent of each other, so no re-resolve of `points` is needed.
        for key, val in sizes.items():
            label = f"{key} (mm):"
            spin = self._field_spin(
                val, 0.01, 10000.0, 1.0, 2,
                lambda v, k=key: self._set_primitive_size(k, v),
                expr_key=key,
            )
            self._prim_form_layout.addRow(label, spin)
            self._prim_size_spins[key] = spin

        # A size the new type does not have: its socket pointed at a spin removeRow just
        # deleted. Drop it with its wires.
        for gone in old_keys - set(sizes):
            self._drop_param_socket(gone)

    def _set_primitive_size(self, key, value):
        """Update local points when a size dimension is committed; the caller notifies."""
        import FreeCAD
        from freecad.fields.core.sdf.primitive_sizes import sizes_from_points, points_with_sizes

        sdf_type = self.params.get("sdf_type", "box")
        raw_pts = self.params.get("points") or []
        pts = [p if isinstance(p, FreeCAD.Vector) else FreeCAD.Vector(*p) for p in raw_pts]
        current_sizes = sizes_from_points(sdf_type, pts)
        current_sizes[key] = value

        new_pts = points_with_sizes(sdf_type, pts, current_sizes)
        if new_pts is not None:
            self.params["points"] = [list(v) for v in new_pts]

    def _prim_rows_height(self):
        """The Primitive rows' slot height: the container's own size hint (the type combo, the
        Material row, the size rows and the Transform section). Where it has none (the headless
        mock), the 28 + 24-per-row estimate plus the Material row and the Transform section."""
        hint = float(self._prim_container.sizeHint().height())
        if hint > 0.0:
            return hint
        rows = max(len(self._prim_size_spins), 1)
        material_h = 28 if self._material_combo is not None else 0
        return 28 + material_h + rows * 24 + self._transform_section_height()

    def _on_primitive_type_changed(self, sdf_type):
        """A new type starts at that type's default points; an origin mode goes with the old ones."""
        if sdf_type == self.params.get("sdf_type"):
            return
        from freecad.fields.core.graph.field_nodes import default_primitive_points
        self.params["sdf_type"] = sdf_type
        self.params["points"] = default_primitive_points(sdf_type)
        self.params.pop("origin_mode", None)
        if hasattr(self, "_prim_form_layout") and self._prim_form_layout is not None:
            self._rebuild_primitive_size_rows()
            # Update proxy widget height if needed
            self._resize_proxy(self._prim_proxy, self._prim_rows_height())
        self._notify_changed()

    _TRANSFORM_HEADER_H = 22.0
    _TRANSFORM_BODY_H = 80.0
    _TRANSFORM_KEYS = ("move.x", "move.y", "move.z", "rotate.yaw", "rotate.pitch", "rotate.roll")

    @staticmethod
    def _placement_is_valid(pl):
        """True for a `placement` dict with a 3-number base and a 4-number rotation."""
        try:
            base = [float(v) for v in pl["base"]]
            rot = [float(v) for v in pl["rotation"]]
        except (KeyError, TypeError, ValueError):
            return False
        return len(base) == 3 and len(rot) == 4

    def _transform_section(self, expanded):
        """The Move / Rotate / Scale section both the Transform and the Primitive card show:
        a flat "Transform" toggle over three rows of boxes bound to `placement` and `scale`
        (`move.x|y|z`, `rotate.yaw|pitch|roll`, `scale.x|y|z`). A driven box shows its resolved
        value. Sets `_move_spins`, `_rotate_spins`, `_scale_spins` and `_scale_lock`; the
        open/closed state is not saved. The lock starts on unless the stored scale is uneven;
        while it is on a scale box writes `scale` as one number, otherwise its own axis."""
        from freecad.fields.core.graph.param_expressions import (
            ExpressionError,
            key_value,
            resolve_params,
        )

        source = self.params
        try:
            source = resolve_params(self.node_type, self.params, self._editor_part())
        except ExpressionError as e:
            fld_logger.debug(f"{self.node_type} transform resolve: {e}")
        # A malformed placement shows as the identity; the first edit replaces it.
        if not self._placement_is_valid(source.get("placement")):
            source = {k: v for k, v in source.items() if k != "placement"}

        def shown(key, default):
            try:
                return float(key_value(self.node_type, source, key))
            except (KeyError, TypeError, ValueError):
                return default

        def box(key, default, lo, hi, step, decimals):
            return self._field_spin(
                shown(key, default), lo, hi, step, decimals,
                lambda v, k=key: self._set_transform(k, v), expr_key=key)

        self._move_spins = [box(k, 0.0, -100000.0, 100000.0, 1.0, 3) for k in self._TRANSFORM_KEYS[:3]]
        self._rotate_spins = [box(k, 0.0, -360.0, 360.0, 5.0, 2) for k in self._TRANSFORM_KEYS[3:]]
        self._scale_locked = self._scale_is_even(source)
        self._scale_spins = [
            self._field_spin(shown(k, 1.0), 0.001, 1000.0, 0.1, 3,
                             lambda v, k=k: self._set_scale_axis(k, v), expr_key=k)
            for k in self._SCALE_KEYS]
        # The lock is the row's label, so the three boxes keep the width of the Move row.
        lock = QtWidgets.QPushButton()
        lock.setFlat(True)
        lock.setStyleSheet(
            "QPushButton { color: #94a3b8; font-size: 10px; text-align: left; "
            "border: none; background: transparent; padding: 0px 2px; min-width: 0px; }")
        lock.setCheckable(True)
        lock.setChecked(self._scale_locked)
        self._set_scale_lock_text(lock)
        lock.setToolTip(rich_tooltip(
            "NodeCardItem", "Scale along X, Y and Z, about the node's origin. Lock: one value for all three."))
        lock.toggled.connect(self._on_scale_lock_toggled)
        self._scale_lock = lock
        # The three boxes of a row would each ask for ~116 px and push the section past the
        # card: let them shrink to a share of the row (measured live: fits at 170 px).
        for spin in self._move_spins + self._rotate_spins + self._scale_spins:
            spin.setMinimumWidth(38)
            spin.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        body = self._field_form([("Move:", self._field_row(self._move_spins)),
                                 ("Rotate:", self._field_row(self._rotate_spins)),
                                 (lock, self._field_row(self._scale_spins))])
        # Only ever hidden here: showing a widget that has no parent yet opens it as a window
        # of its own, which takes the focus and ends a drag in the 3D view.
        if not expanded:
            body.hide()
        self._transform_body = body
        self._transform_expanded = expanded

        toggle = QtWidgets.QPushButton()
        toggle.setFlat(True)
        toggle.setStyleSheet(
            "QPushButton { color: #94a3b8; font-size: 10px; text-align: left; "
            "border: none; background: transparent; padding: 0px 2px; }")
        toggle.setToolTip(rich_tooltip(
            "NodeCardItem", "Move, rotate and scale this node. Type =expression into a box to drive it."))
        toggle.clicked.connect(lambda *_a: self._on_transform_toggled(not self._transform_expanded))
        self._transform_toggle = toggle
        self._set_transform_toggle_text()

        section = QtWidgets.QWidget()
        section.setStyleSheet("QWidget { background: transparent; }")
        layout = QtWidgets.QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(toggle)
        layout.addWidget(body)
        self._transform_section_widget = section
        self._ensure_param_socket("move", SocketType.VEC3, toggle)
        self._ensure_param_socket("rotate", SocketType.VEC3, toggle)
        self._ensure_param_socket("scale", SocketType.FLOAT, toggle)
        return section

    _SCALE_KEYS = ("scale.x", "scale.y", "scale.z")

    @staticmethod
    def _scale_is_even(params) -> bool:
        """True when `params`' `scale` is a number, absent, or a triple of equal numbers."""
        scale = params.get("scale", 1.0)
        return not (isinstance(scale, (list, tuple)) and len(set(scale)) > 1)

    def _set_scale_lock_text(self, button):
        """The lock button's label: the row's name, and whether the three boxes are one value."""
        button.setText("Scale \U0001F512" if self._scale_locked else "Scale \U0001F513")

    def _on_scale_lock_toggled(self, locked):
        """The lock was switched. Locking makes the three boxes one value: the X box's, written
        as `scale`; unlocking changes nothing stored."""
        self._scale_locked = bool(locked)
        self._set_scale_lock_text(self._scale_lock)
        if self._scale_locked:
            self._set_scale_axis("scale.x", float(self._scale_spins[0].value()))
            self._notify_changed()

    def _set_scale_axis(self, key, value):
        """A scale box was committed with a plain number. Locked: `scale` becomes that one
        number and the other two boxes show it. Unlocked: only `key` (`scale.x|y|z`) is written,
        which turns a stored number into a triple."""
        if not self._scale_locked:
            self._set_transform(key, value)
            return
        self._set_transform("scale", value)
        for k, spin in zip(self._SCALE_KEYS, self._scale_spins):
            entry = self._expr_boxes.get(k)
            wired = bool(getattr(self.param_sockets.get(k), "wires", None))
            if entry is None or wired:
                continue
            self._mark_box(spin, None, float(value))     # free again, showing the one value
            entry[1][0] = float(spin.value())

    def _expr_owner_key(self, key):
        """The key of the expression that drives box `key`: `key` itself, or `scale` for a
        `scale.x|y|z` box when only `scale` is driven (the lock was on when it was typed)."""
        from freecad.fields.core.graph.param_expressions import expressions_of
        exprs = expressions_of(self.params)
        if key not in exprs and key in self._SCALE_KEYS and "scale" in exprs:
            return "scale"
        return key

    def _expr_text(self, key):
        """The expression driving box `key` (see `_expr_owner_key`), or None."""
        from freecad.fields.core.graph.param_expressions import expressions_of
        return expressions_of(self.params).get(self._expr_owner_key(key))

    def _set_transform_toggle_text(self):
        self._transform_toggle.setText("Transform ▾" if self._transform_expanded else "Transform ▸")

    def _transform_section_height(self):
        """The section's height now: its layout's size hint (the header, plus the rows when
        expanded). Where a widget has no real size hint (the headless mock), the estimate:
        `_TRANSFORM_HEADER_H`, plus `_TRANSFORM_BODY_H` when expanded."""
        hint = float(self._transform_section_widget.sizeHint().height())
        if hint > 0.0:
            return hint
        return self._TRANSFORM_HEADER_H + (self._TRANSFORM_BODY_H if self._transform_expanded else 0.0)

    def _on_transform_toggled(self, expanded):
        """Show or hide the Move/Rotate/Scale rows and resize the card to fit."""
        self._transform_expanded = bool(expanded)
        self._transform_body.setVisible(self._transform_expanded)
        self._set_transform_toggle_text()
        # Hiding the rows does not refresh the cached size hints, or the minimum size a layout
        # sets on its widget, until the next event-loop turn; the proxy cannot shrink below it.
        # Re-lay out now: the section, then the widget the proxy holds.
        section = self._transform_section_widget
        section.layout().invalidate()
        section.layout().activate()
        section.updateGeometry()
        if self.node_type == "primitive":
            self._prim_container.layout().invalidate()
            self._prim_container.layout().activate()
        if self.node_type == "primitive":
            self._resize_proxy(self._prim_proxy, self._prim_rows_height())
        else:
            self._resize_proxy(self._transform_proxy, self._transform_section_height())

    def _resize_proxy(self, proxy, height):
        """Give an embedded widget a new slot height and let the card follow."""
        self.prepareGeometryChange()
        proxy.updateGeometry()
        proxy.setGeometry(QtCore.QRectF(10, proxy.pos().y(), self.WIDTH - 20, height))
        self._proxy_widgets = [(pw, height + 8) if pw is proxy else (pw, eh)
                               for pw, eh in self._proxy_widgets]
        self.update()
        self._layout_param_sockets()

    def _set_transform(self, key, value):
        """A Move/Rotate/Scale box was committed: write that one key through `with_key_value`,
        then put back every driven key's stored value (`keep_driven`), so an evaluated number
        is never stored. The caller notifies."""
        from freecad.fields.core.graph.branch_graph import wired_param_keys
        from freecad.fields.core.graph.param_expressions import keep_driven, with_key_value
        before = dict(self.params)
        if not self._placement_is_valid(before.get("placement")):
            before.pop("placement", None)   # replaced by the identity on the first edit
        scene = self.scene() if callable(getattr(self, "scene", None)) else None
        graph = scene.get_graph_data() if hasattr(scene, "get_graph_data") else None
        wired = wired_param_keys(graph, self.node_id) if isinstance(graph, dict) else ()
        written = keep_driven(self.node_type, before, with_key_value(self.node_type, before, key, value), wired)
        self.params.clear()
        self.params.update(written)

    def _notify_changed(self):
        if self.on_changed_cb:
            self.on_changed_cb()

    def total_height(self):
        num_rows = self._socket_rows()[1]
        return max(self.HEADER_HEIGHT + 12.0 + num_rows * self.ROW_HEIGHT + self._box_height(), 60.0)

    def boundingRect(self):
        return QtCore.QRectF(0, 0, self.WIDTH, self.total_height())

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        rect = self.boundingRect()

        # Background card
        bg_color = QtGui.QColor("#1e293b")
        if self.isSelected():
            border_color = QtGui.QColor("#38bdf8")
            border_width = 2.0
        else:
            border_color = QtGui.QColor("#334155")
            border_width = 1.0

        painter.setBrush(QtGui.QBrush(bg_color))
        painter.setPen(QtGui.QPen(border_color, border_width))
        painter.drawRoundedRect(rect, 8.0, 8.0)

        # Header bar
        header_rect = QtCore.QRectF(0, 0, self.WIDTH, self.HEADER_HEIGHT)
        header_path = QtGui.QPainterPath()
        header_path.addRoundedRect(header_rect, 8.0, 8.0)
        # Flatten bottom corners of header
        header_path.addRect(QtCore.QRectF(0, self.HEADER_HEIGHT - 8.0, self.WIDTH, 8.0))
        # Fill the union of the two subpaths; the default odd-even fill leaves their
        # overlap empty.
        header_path.setFillRule(QtCore.Qt.WindingFill)

        cat_colors = {
            "Inputs": QtGui.QColor("#0ea5e9"),
            "Vector": QtGui.QColor("#6366f1"),
            "Math": QtGui.QColor("#8b5cf6"),
            "Trig": QtGui.QColor("#ec4899"),
            "Functions": QtGui.QColor("#f59e0b"),
            "Range": QtGui.QColor("#10b981"),
            "Generators": QtGui.QColor("#f97316"),
            "Subgraph": QtGui.QColor("#14b8a6"),
            "Primitives": QtGui.QColor("#ea580c"),
            "Combine": QtGui.QColor("#0891b2"),
            "Modify": QtGui.QColor("#65a30d"),
            "Output": QtGui.QColor("#ef4444"),
        }
        head_color = cat_colors.get(self.node_instance.category if self.node_instance else "", QtGui.QColor("#475569"))

        if not self.is_shown():
            head_color = QtGui.QColor("#475569")

        painter.setBrush(QtGui.QBrush(head_color))
        painter.setPen(QtCore.Qt.NoPen)
        painter.drawPath(header_path)

        # Header title and glyphs
        buttons = self._header_buttons()
        title_right = min([b[1] for b in buttons], default=self.WIDTH - 10.0) - 4.0
        swatch = self._card_color()
        if swatch is not None:
            # The resolved material at a glance; not clickable.
            title_right -= 16.0
            painter.setBrush(QtGui.QBrush(QtGui.QColor(
                *[int(round(255 * min(1.0, max(0.0, c)))) for c in swatch])))
            painter.setPen(QtGui.QPen(QtGui.QColor("#0f172a"), 1.0))
            painter.drawRoundedRect(QtCore.QRectF(title_right + 4.0, 8.0, 12.0, 12.0), 3.0, 3.0)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff" if self.is_shown() else "#94a3b8")))
        font = painter.font()
        font.setBold(True)
        font.setPointSize(9)
        painter.setFont(font)
        title = self._header_title()
        painter.drawText(QtCore.QRectF(10, 0, title_right - 10.0, self.HEADER_HEIGHT),
                         QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, title)
        for name, bx, by, bw, bh in buttons:
            if name == "eye":
                pen_col = QtGui.QColor("#ffffff" if self.is_shown() else "#94a3b8")
                painter.setPen(QtGui.QPen(pen_col, 1.5))
                painter.setBrush(QtCore.Qt.NoBrush)
                painter.drawEllipse(QtCore.QRectF(bx, by + 4.0, bw, bh - 8.0))
                painter.setBrush(QtGui.QBrush(pen_col))
                painter.drawEllipse(QtCore.QPointF(bx + bw / 2.0, by + bh / 2.0), 2.5, 2.5)
                if not self.is_shown():
                    painter.drawLine(QtCore.QPointF(bx, by + bh), QtCore.QPointF(bx + bw, by))
            elif name == "ghost":
                gcol = QtGui.QColor("#ffffff" if self.is_ghosted() else "#94a3b8")
                painter.setPen(QtGui.QPen(gcol, 1.5, QtCore.Qt.DashLine))
                painter.setBrush(QtCore.Qt.NoBrush)
                painter.drawEllipse(QtCore.QRectF(bx + 1, by + 1, bw - 2, bh - 2))
                if self.is_ghosted():
                    painter.setPen(QtCore.Qt.NoPen)
                    painter.setBrush(QtGui.QBrush(gcol))
                    painter.drawEllipse(QtCore.QPointF(bx + bw / 2.0, by + bh / 2.0), 3.0, 3.0)

        # Socket labels and type badges
        font.setBold(False)
        font.setPointSize(8)
        painter.setFont(font)

        badge_font = QtGui.QFont(font)
        badge_font.setPointSize(7)
        badge_font.setBold(True)

        def badge_of(s):
            stype = getattr(s.socket_def, "socket_type", SocketType.FLOAT)
            # A type with no short label (Transform) draws no badge: "" not a default.
            return (SOCKET_TYPE_SHORT_LABELS.get(stype, ""),
                    SOCKET_COLORS.get(stype, DEFAULT_SOCKET_COLOR))

        y_offset = self.HEADER_HEIGHT + 8.0
        first, num_rows = self._socket_rows()
        for i in range(num_rows):
            s_in = self.input_sockets[i - first] if 0 <= i - first < len(self.input_sockets) else None
            s_out = self.output_sockets[i] if i < len(self.output_sockets) else None
            in_badge, in_color = badge_of(s_in) if s_in is not None else (None, None)
            out_badge, out_color = badge_of(s_out) if s_out is not None else (None, None)
            lay = self._row_layout(font, badge_font,
                                   s_in.socket_def.name if s_in is not None else None, in_badge,
                                   s_out.socket_def.name if s_out is not None else None, out_badge)
            dy = y_offset + i * self.ROW_HEIGHT
            for name_key, badge_key, text_key, badge, color in (
                    ("in_name", "in_badge", "in_text", in_badge, in_color),
                    ("out_name", "out_badge", "out_text", out_badge, out_color)):
                if badge is None:      # no socket on this side
                    continue
                painter.setFont(font)
                painter.setPen(QtGui.QPen(QtGui.QColor("#cbd5e1")))
                painter.drawText(lay[name_key].translated(0.0, dy),
                                 QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, lay[text_key])
                if not badge:          # a socket type with no short label: name only
                    continue
                painter.setFont(badge_font)
                painter.setPen(QtGui.QPen(color))
                painter.drawText(lay[badge_key].translated(0.0, dy),
                                 QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, badge)

        # Last, so the header fill doesn't cover it.
        if self.has_error:
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor("#ef2929"), 2.0))
            painter.drawRoundedRect(rect, 8.0, 8.0)

    _ROW_GAP = 4.0       # between a socket's name and its type badge
    _ROW_MARGIN = 12.0   # from the card's left and right edges to the first glyph

    def _row_layout(self, font, badge_font, in_name, in_badge, out_name, out_badge):
        """The rects (card x, row-local y = 0, height ROW_HEIGHT) of one socket row, from
        the fonts' metrics: `in_name`/`in_badge`, `out_name`/`out_badge` (QRectF), and
        `in_text`/`out_text`, the names as drawn (elided when needed). A side is absent when
        its name is None.

        An input is its name at the left margin, then its badge `_ROW_GAP` after the name's
        measured width. An output is right-aligned at the right margin: its name, with its
        badge `_ROW_GAP` to the left of the name. When both sides would collide, the names
        are elided (ElideRight) to share the room and the badges keep their gap."""
        fm = QtGui.QFontMetricsF(font)
        bm = QtGui.QFontMetricsF(badge_font)
        gap = self._ROW_GAP
        left, right = self._ROW_MARGIN, self.WIDTH - self._ROW_MARGIN
        h = self.ROW_HEIGHT
        names = {"in": in_name, "out": out_name}
        badges = {"in": in_badge or "", "out": out_badge or ""}
        badge_w = {k: bm.horizontalAdvance(badges[k]) for k in names}
        full_w = {k: fm.horizontalAdvance(names[k]) + gap + badge_w[k]
                  for k in names if names[k] is not None}
        room = {k: right - left for k in full_w}
        if len(full_w) == 2 and sum(full_w.values()) + 2 * gap > right - left:
            budget = right - left - 2 * gap
            if full_w["in"] <= budget / 2.0:
                room = {"in": full_w["in"], "out": budget - full_w["in"]}
            elif full_w["out"] <= budget / 2.0:
                room = {"in": budget - full_w["out"], "out": full_w["out"]}
            else:
                room = {"in": budget / 2.0, "out": budget / 2.0}
        out = {}
        text, name_w = {}, {}
        for k in full_w:
            text[k] = fm.elidedText(names[k], QtCore.Qt.ElideRight,
                                    max(room[k] - gap - badge_w[k], 0.0))
            name_w[k] = fm.horizontalAdvance(text[k])
            out[k + "_text"] = text[k]
        if "in" in full_w:
            out["in_name"] = QtCore.QRectF(left, 0.0, name_w["in"], h)
            out["in_badge"] = QtCore.QRectF(left + name_w["in"] + gap, 0.0, badge_w["in"], h)
        if "out" in full_w:
            out["out_name"] = QtCore.QRectF(right - name_w["out"], 0.0, name_w["out"], h)
            out["out_badge"] = QtCore.QRectF(right - name_w["out"] - gap - badge_w["out"], 0.0,
                                             badge_w["out"], h)
        return out

    def itemChange(self, change, value):
        if change == QtWidgets.QGraphicsItem.ItemPositionHasChanged:
            # Update all attached wires. ItemPositionChange fires before the move,
            # so the sockets would still report the old position.
            for s in self.input_sockets + self.output_sockets:
                for w in s.wires:
                    w.update_path()
            if self.group is not None:
                self.group.place()
        return super().itemChange(change, value)

    def to_dict(self):
        try:
            px, py = float(self.pos().x()), float(self.pos().y())
        except Exception:
            px, py = 0.0, 0.0
        return {
            "id": self.node_id,
            "type": self.node_type,
            "pos": [px, py],
            "params": dict(self.params),
        }
