# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/gui/node_editor/node_group_item.py

A group of nodes on the canvas (`core/graph/node_groups.py`): a colored frame behind its cards, or
one small card in their place when it is folded, with a port for each wire that crosses its edge.
"""
from PySide import QtWidgets, QtGui, QtCore

from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
from freecad.fields.core.graph.node_groups import (
    FOLDED_ROW, FOLDED_WIDTH, TITLE_HEIGHT, folded_size, frame_of)

#: One after the other, by the group's number.
COLORS = ("#0ea5e9", "#f59e0b", "#10b981", "#a855f7", "#ec4899", "#84cc16", "#f97316", "#6366f1")


class NodeGroupItem(QtWidgets.QGraphicsItem):
    """The frame or folded card of one group. Its place is that of its cards: dragging the title
    moves them."""

    def __init__(self, group_id, name, cards, folded=False):
        super().__init__()
        self.group_id, self.name, self.folded = group_id, name, folded
        self.cards = list(cards)
        self.inputs, self.outputs = [], []      # the sockets with a wire across the edge, top down
        digits = "".join(c for c in group_id if c.isdigit())
        self.color = QtGui.QColor(COLORS[(int(digits or 1) - 1) % len(COLORS)])
        self._rect = QtCore.QRectF()
        self._drag_from = None
        self._moving = False
        self.setZValue(-2.0)
        self.setToolTip(rich_tooltip("NodeGroupItem", QT_TRANSLATE_NOOP(
            "NodeGroupItem",
            "A group of nodes. Double-click to fold it into one card or unfold it, drag to move\n"
            "it. Right-click to rename or ungroup it.")))
        for c in self.cards:
            c.group = self

    # ---- what it shows ---------------------------------------------------------------

    @staticmethod
    def rect_of(card):
        p = card.pos()
        return float(p.x()), float(p.y()), float(card.WIDTH), float(card.total_height())

    def corner(self):
        """The top left corner, the same folded and unfolded."""
        return frame_of([self.rect_of(c) for c in self.cards])[:2]

    def size(self, folded):
        if folded:
            return folded_size(len(self.inputs), len(self.outputs))
        return frame_of([self.rect_of(c) for c in self.cards])[2:]

    def rect(self):
        """(x, y, w, h) on the canvas as it is shown."""
        return (*self.corner(), *self.size(self.folded))

    def refresh(self):
        """Cards, wires or the folding changed: work out the ports, hide what is inside a folded
        group, and go to where the cards are."""
        inside = set(self.cards)
        if not self.folded:
            for c in self.cards:
                c.build_widgets()

        def crossing(sockets, far):
            return [s for s in sockets if any(
                getattr(getattr(w, far), "parent_node", None) not in inside for w in s.wires)]
        order = sorted(self.cards, key=lambda c: (c.pos().y(), c.pos().x()))
        self.inputs = [s for c in order for s in crossing(
            c.input_sockets + list(c.param_sockets.values()), "start_socket")]
        self.outputs = [s for c in order for s in crossing(c.output_sockets, "end_socket")]
        for c in self.cards:
            c.setVisible(not self.folded)
            if self.folded:
                c.setSelected(False)
        self.place()

    def place(self):
        """Go to where the cards are and take the wires along."""
        if self._moving or not self.cards:
            return
        x, y, w, h = self.rect()
        self.prepareGeometryChange()
        self._rect = QtCore.QRectF(0.0, 0.0, w, h)
        self.setPos(QtCore.QPointF(x, y))
        for c in self.cards:
            for s in c.input_sockets + c.output_sockets + list(c.param_sockets.values()):
                for wire in s.wires:
                    wire.update_path()
        self.update()

    def port_pos(self, socket):
        """Where a wire to `socket`, inside this folded group, ends on the canvas."""
        x, y = self.corner()
        for ports, dx in ((self.inputs, 0.0), (self.outputs, FOLDED_WIDTH)):
            if socket in ports:
                return QtCore.QPointF(x + dx, y + self._port_y(ports.index(socket)))
        return QtCore.QPointF(x, y + 0.5 * TITLE_HEIGHT)

    @staticmethod
    def _port_y(i):
        return TITLE_HEIGHT + 30.0 + (i - 0.1) * FOLDED_ROW

    @staticmethod
    def _port_name(socket, ports):
        """The socket's name, with its card's title when another port has the same one."""
        name = socket.socket_def.name
        if name.startswith("param:"):
            name = name[len("param:"):]
        if sum(p.socket_def.name == socket.socket_def.name for p in ports) < 2:
            return name
        return f"{socket.parent_node._header_title()} {name}"

    def boundingRect(self):
        return self._rect.adjusted(-8.0, -2.0, 8.0, 2.0)

    def shape(self):
        """What the mouse meets: all of a folded card, only the title of a frame. A press in the
        frame then starts a selection there, as on the empty canvas."""
        path = QtGui.QPainterPath()
        path.addRect(self._rect if self.folded
                     else QtCore.QRectF(0.0, 0.0, self._rect.width(), TITLE_HEIGHT))
        return path

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        back = QtGui.QColor("#1e293b") if self.folded else QtGui.QColor(self.color)
        if not self.folded:
            back.setAlpha(28)
        painter.setPen(QtGui.QPen(self.color, 2.0 if self.folded else 1.5))
        painter.setBrush(QtGui.QBrush(back))
        painter.drawRoundedRect(self._rect, 10.0, 10.0)
        title = QtCore.QRectF(0.0, 0.0, self._rect.width(), TITLE_HEIGHT)
        bar = QtGui.QColor(self.color)
        bar.setAlpha(255 if self.folded else 110)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QBrush(bar))
        painter.drawRoundedRect(title, 10.0, 10.0)
        font = painter.font()
        font.setBold(True)
        font.setPointSize(11)
        painter.setFont(font)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff")))
        text = QtGui.QFontMetricsF(font).elidedText(
            ("▸ " if self.folded else "▾ ") + self.name, QtCore.Qt.ElideRight, title.width() - 20.0)
        painter.drawText(title.adjusted(10.0, 0.0, -10.0, 0.0),
                         QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, text)
        if not self.folded:
            return
        font.setBold(False)
        font.setPointSize(8)
        painter.setFont(font)
        painter.setPen(QtGui.QPen(QtGui.QColor("#94a3b8")))
        n = len(self.cards)
        painter.drawText(QtCore.QRectF(10.0, TITLE_HEIGHT, FOLDED_WIDTH - 20.0, 18.0),
                         QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft,
                         f"{n} nodes" if n > 1 else "1 node")
        metrics = QtGui.QFontMetricsF(font)
        for ports, x, side in ((self.inputs, 0.0, QtCore.Qt.AlignLeft),
                               (self.outputs, FOLDED_WIDTH, QtCore.Qt.AlignRight)):
            half = 0.5 * FOLDED_WIDTH if self.inputs and self.outputs else FOLDED_WIDTH
            left = 12.0 if side == QtCore.Qt.AlignLeft else FOLDED_WIDTH - half + 4.0
            for i, s in enumerate(ports):
                y = self._port_y(i)
                painter.setPen(QtGui.QPen(QtGui.QColor("#1e293b"), 1.2))
                painter.setBrush(QtGui.QBrush(s.color))
                painter.drawEllipse(QtCore.QPointF(x, y), 6.0, 6.0)
                painter.setPen(QtGui.QPen(QtGui.QColor("#cbd5e1")))
                box = QtCore.QRectF(left, y - 0.5 * FOLDED_ROW, half - 16.0, FOLDED_ROW)
                name = metrics.elidedText(self._port_name(s, ports), QtCore.Qt.ElideRight, box.width())
                painter.drawText(box, QtCore.Qt.AlignVCenter | side, name)

    # ---- the mouse -------------------------------------------------------------------

    def move_by(self, dx, dy):
        self._moving = True         # once at the end, not for every card
        try:
            for c in self.cards:
                p = c.pos()
                c.setPos(QtCore.QPointF(p.x() + dx, p.y() + dy))
        finally:
            self._moving = False
        self.place()

    def mousePressEvent(self, event):
        if event.button() != QtCore.Qt.LeftButton:
            event.ignore()
            return
        self._drag_from = event.scenePos()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_from is None:
            return
        p = event.scenePos()
        self.move_by(p.x() - self._drag_from.x(), p.y() - self._drag_from.y())
        self._drag_from = p
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_from = None      # the scene reports the move (`nodesMoved`)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self._drag_from = None
        scene = self.scene()
        if scene is not None:
            QtCore.QTimer.singleShot(0, lambda: scene.fold_group(self.group_id, not self.folded))
        event.accept()
