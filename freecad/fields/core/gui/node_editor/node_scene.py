# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/gui/node_editor/node_scene.py

QGraphicsScene subclass managing node cards, wire connections, and interactive wiring.
"""
import contextlib
import json
import uuid
from PySide import QtWidgets, QtGui, QtCore
from freecad.fields.core import fld_logger
from freecad.fields.core.gui.node_editor.node_items import (
    NodeCardItem, NodeSocketItem, NodeWireItem
)
from freecad.fields.core.gui.node_editor.node_group_item import NodeGroupItem
from freecad.fields.core.gui.node_editor.nodes import SocketType
from freecad.fields.core.gui.node_editor.nodes.base import OBJECT_SOCKET_TYPES


class NodeGraphScene(QtWidgets.QGraphicsScene):
    """Scene managing graph nodes and interactive wiring."""
    graphChanged = QtCore.Signal()
    nodesMoved = QtCore.Signal()   # a press-to-release drag moved a card; the noise editor doesn't listen
    open_subgraph_requested = QtCore.Signal(str)

    def __init__(self, parent=None, registry=None):
        super().__init__(parent)
        self.nodes = {}  # node_id -> NodeCardItem
        self.wires = []  # list of NodeWireItem
        self.groups = {}  # group id -> NodeGroupItem
        self._drag_wire = None
        self._drag_start_socket = None
        self._pending_connection_socket = None
        self._press_pos = None
        self._press_sock = None
        self._press_wire = None
        self._ctrl_promoted = False
        self._is_loading = False
        self.document = None  # the editor's document; cards pass it to nodes that read objects
        self.registry = registry  # FIELD_NODE_REGISTRY; None: cards with no node class
        self.connect_filter = None  # f(from_socket, to_socket) -> bool; False refuses a wire
        self.protected_types = frozenset()  # node types the user cannot delete, cut or paste
        self.delete_handler = None  # f(cards) -> None; when set, user deletes go to it (not remove_node)

    @contextlib.contextmanager
    def batch(self):
        """Run several edits as one: graphChanged is emitted once, at the end.

        Inside a load or another batch it emits nothing of its own.
        """
        was_loading = self._is_loading
        self._is_loading = True
        try:
            yield
        finally:
            self._is_loading = was_loading
            if not was_loading:
                self._refresh_groups()
                self.graphChanged.emit()

    def add_node(self, node_type, pos=None, params=None, node_id=None, bare=False):
        """A new card; `bare` makes its boxes when they are needed (NodeCardItem)."""
        if not node_id:
            node_id = f"node_{uuid.uuid4().hex[:6]}"
        card = NodeCardItem(node_id, node_type, params, registry=self.registry,
                            document=self.document, **({"bare": True} if bare else {}))
        if pos:
            card.setPos(QtCore.QPointF(pos[0], pos[1]))
        card.on_changed_cb = self._on_node_changed
        card._scene_ref = self
        self.addItem(card)
        self.nodes[node_id] = card
        if not self._is_loading:
            self.graphChanged.emit()
        return card

    def delete_cards(self, cards, wires=()):
        """The user deleted `cards` and `wires` (card menu, Delete key) in one go. An editor
        that sets `delete_handler` decides (one undo step); with none the scene removes them
        itself in one batch. A protected type is skipped."""
        cards = [c for c in cards if c.node_type not in self.protected_types]
        wires = list(wires)
        if not cards and not wires:
            return
        if self.delete_handler is not None:
            self.delete_handler(cards, wires)
            return
        with self.batch():
            for wire in wires:
                self.remove_wire(wire)
            for card in cards:
                self.remove_node(card)

    def remove_node(self, node_item, force=False):
        """Remove a card and its wires. A protected type stays unless `force` (clear_graph)."""
        if isinstance(node_item, str):
            node_item = self.nodes.get(node_item)
        if not node_item:
            return
        if not force and node_item.node_type in self.protected_types:
            return

        with self.batch():
            # Remove all attached wires
            for s in node_item.input_sockets + node_item.output_sockets:
                for w in list(s.wires):
                    self.remove_wire(w)

            nid = node_item.node_id
            if nid in self.nodes:
                del self.nodes[nid]
            self.removeItem(node_item)
            dispose = getattr(node_item, "dispose", None)
            if callable(dispose):
                dispose()

    def connect_sockets(self, from_socket, to_socket):
        """Connect an output socket to an input socket; the new wire, or None if refused.

        Refused: in-to-in, out-to-out, a node to itself, a Field socket with a
        non-Field one (either direction), and a second wire from the same output into
        a multi-input socket, and whatever `connect_filter` (if set) refuses. An input takes one wire unless its node lists it in
        `multi_inputs`; wiring a single input replaces its wire, as one graphChanged.
        """
        if from_socket.is_input and not to_socket.is_input:
            from_socket, to_socket = to_socket, from_socket

        if from_socket.is_input or not to_socket.is_input:
            return None  # Cannot connect in-to-in or out-to-out

        if from_socket.parent_node == to_socket.parent_node:
            return None  # Cannot connect node to itself

        # Field, Curve and Points wires carry objects: each connects only to its own type,
        # and a value socket can neither give nor take one.
        ft = from_socket.socket_def.socket_type
        tt = to_socket.socket_def.socket_type
        if (ft in OBJECT_SOCKET_TYPES or tt in OBJECT_SOCKET_TYPES) and ft != tt:
            return None
        if to_socket.socket_def.name.startswith("param:"):
            if ft != tt:
                return None
        if self.connect_filter is not None and not self.connect_filter(from_socket, to_socket):
            return None

        node = getattr(to_socket.parent_node, "node_instance", None)
        if to_socket.socket_def.name in getattr(node, "multi_inputs", ()):
            if any(w.start_socket is from_socket for w in to_socket.wires):
                return None  # already wired
        else:
            # Input socket can only have one connection: remove the existing one
            # without a graphChanged of its own, so the replacement is one edit.
            was_loading = self._is_loading
            self._is_loading = True
            try:
                for w in list(to_socket.wires):
                    self.remove_wire(w)
            finally:
                self._is_loading = was_loading

        wire = NodeWireItem(start_socket=from_socket, end_socket=to_socket)
        self.addItem(wire)
        self.wires.append(wire)
        from_socket.wires.append(wire)
        to_socket.wires.append(wire)
        wire.update_path()
        from_socket.update()
        to_socket.update()
        self._notify_socket_wire_changed(from_socket)
        self._notify_socket_wire_changed(to_socket)

        if not self._is_loading:
            self._refresh_groups()
            self.graphChanged.emit()
        return wire

    def remove_wire(self, wire_item):
        if wire_item in self.wires:
            self.wires.remove(wire_item)
        if wire_item.start_socket and wire_item in wire_item.start_socket.wires:
            wire_item.start_socket.wires.remove(wire_item)
            wire_item.start_socket.update()
            self._notify_socket_wire_changed(wire_item.start_socket)
        if wire_item.end_socket and wire_item in wire_item.end_socket.wires:
            wire_item.end_socket.wires.remove(wire_item)
            wire_item.end_socket.update()
            self._notify_socket_wire_changed(wire_item.end_socket)
        self.removeItem(wire_item)
        if not self._is_loading:
            self._refresh_groups()
            self.graphChanged.emit()

    def _notify_socket_wire_changed(self, socket_item):
        node = getattr(socket_item, "parent_node", None)
        if node is not None and hasattr(node, "on_socket_wire_changed"):
            node.on_socket_wire_changed(socket_item)

    def _on_node_changed(self):
        if not self._is_loading:
            self.graphChanged.emit()

    def clear_graph(self):
        with self.batch():
            for w in list(self.wires):
                self.remove_wire(w)
            for n in list(self.nodes.values()):
                self.remove_node(n, force=True)
            self.nodes.clear()
            self.wires.clear()

    @staticmethod
    def _wire_to_dict(w):
        return {
            "from_node": w.start_socket.parent_node.node_id,
            "from_socket": w.start_socket.socket_def.name,
            "to_node": w.end_socket.parent_node.node_id,
            "to_socket": w.end_socket.socket_def.name,
        }

    def _connect_wires_from_data(self, wires_data, id_map=None):
        for wdata in wires_data:
            fn_id = wdata.get("from_node")
            tn_id = wdata.get("to_node")
            if id_map is not None:
                fn_id = id_map.get(fn_id)
                tn_id = id_map.get(tn_id)
            fn = self.nodes.get(fn_id)
            tn = self.nodes.get(tn_id)
            if not (fn and tn):
                continue
            fs_name = wdata.get("from_socket")
            ts_name = wdata.get("to_socket")
            fs = next((s for s in fn.output_sockets if s.socket_def.name == fs_name), None)
            ts = next((s for s in tn.input_sockets if s.socket_def.name == ts_name), None)
            if ts is None and ts_name and ts_name.startswith("param:"):
                tn.build_widgets()
                ts = getattr(tn, "param_sockets", {}).get(ts_name[len("param:"):])
            if fs and ts:
                self.connect_sockets(fs, ts)

    def get_graph_data(self):
        nodes_data = [card.to_dict() for card in self.nodes.values()]
        wires_data = [self._wire_to_dict(w) for w in self.wires if w.start_socket and w.end_socket]
        data = {"version": 1, "nodes": nodes_data, "wires": wires_data}
        if self.groups:
            data["groups"] = [{"id": g.group_id, "name": g.name, "nodes": [c.node_id for c in g.cards],
                               "folded": g.folded} for g in self.groups.values()]
        return data

    # ---- groups (core/graph/node_groups.py) --------------------------------------------

    def _set_groups(self, listed, for_now=False):
        """Show exactly the groups `listed` (`groups_of` form). `for_now`: others follow at once, so
        cards without their boxes stay so."""
        for card in self.nodes.values():
            if card.group is not None:
                card.group = None
                card.setVisible(True)
        for g in self.groups.values():
            self.removeItem(g)
        self.groups = {}
        for g in listed:
            item = NodeGroupItem(g["id"], g["name"], [self.nodes[n] for n in g["nodes"]], g["folded"])
            self.addItem(item)
            self.groups[g["id"]] = item
        if for_now:
            return
        for card in self.nodes.values():
            if card.group is None:
                card.build_widgets()
        self._refresh_groups()
        for w in self.wires:
            w.update_path()

    def _refresh_groups(self):
        """Cards or wires came or went: a group without cards goes too."""
        for gid, g in list(self.groups.items()):
            g.cards = [c for c in g.cards if self.nodes.get(c.node_id) is c]
            if g.cards:
                g.refresh()
            else:
                self.removeItem(self.groups.pop(gid))

    def _edit_groups(self, change):
        """Apply `change(graph)` of `node_groups` to what is shown, as one edit."""
        from freecad.fields.core.graph.node_groups import groups_of
        data = self.get_graph_data()
        out = change(data)
        self._set_groups(groups_of(data))
        if not self._is_loading:
            self.graphChanged.emit()
        return out

    def group_cards(self, cards, name):
        """Frame `cards` as a new group; returns its id."""
        from freecad.fields.core.graph.node_groups import add_group
        return self._edit_groups(lambda g: add_group(g, [c.node_id for c in cards], name))

    def rename_group(self, group_id, name):
        from freecad.fields.core.graph.node_groups import edit_group
        self._edit_groups(lambda g: edit_group(g, group_id, name=name))

    def ungroup(self, group_id):
        """Take the frame away. A folded group is unfolded first, so its cards find room."""
        from freecad.fields.core.graph.node_groups import remove_group
        with self.batch():
            self.fold_group(group_id, False)
            self._edit_groups(lambda g: remove_group(g, group_id))

    def fold_group(self, group_id, folded):
        """Fold a group into one card or unfold it. What is right of it or under it moves along."""
        from freecad.fields.core.graph.node_groups import make_room
        group = self.groups.get(group_id)
        if group is None or group.folded == bool(folded):
            return
        others = {c: group.rect_of(c) for c in self.nodes.values() if c.group is None}
        others.update({g: g.rect() for g in self.groups.values() if g is not group})
        moves = make_room(group.corner(), group.size(True), group.size(False), others,
                          unfolding=not folded)
        group.folded = bool(folded)
        for item, (dx, dy) in moves.items():
            if isinstance(item, NodeGroupItem):
                item.move_by(dx, dy)
            else:
                item.setPos(QtCore.QPointF(item.pos().x() + dx, item.pos().y() + dy))
        group.refresh()
        if not self._is_loading:
            self.graphChanged.emit()

    def fold_all_groups(self, folded):
        """Fold or unfold every group and lay the graph out again, as one edit."""
        with self.batch():
            for g in self.groups.values():
                g.folded = bool(folded)
                g.refresh()
            self.lay_out()

    def itemsBoundingRect(self):
        """The rectangle round what can be seen: not the cards inside folded groups."""
        items = [c for c in self.nodes.values() if c.group is None] + list(self.groups.values())
        if not self.groups:
            return super().itemsBoundingRect()
        rect = QtCore.QRectF()
        for i in items:
            rect = rect.united(i.sceneBoundingRect())
        return rect

    def place_clear_of_cards(self, card):
        """Move the just-added `card` right (then down) until it overlaps no other card."""
        from freecad.fields.core.graph.graph_layout import free_position
        others = [(c.pos().x(), c.pos().y(), c.WIDTH, c.total_height())
                  for c in self.nodes.values() if c is not card]
        x, y = free_position((card.pos().x(), card.pos().y()),
                             (card.WIDTH, card.total_height()), others)
        if (x, y) != (card.pos().x(), card.pos().y()):
            card.setPos(QtCore.QPointF(x, y))

    def tidy(self):
        """Lay every card out again (`lay_out`) and report the move as one edit: nodesMoved is
        emitted once, and not at all when no card moved."""
        moved = self.lay_out()
        if moved:
            self.nodesMoved.emit()
        return moved

    def lay_out(self):
        """Put every card in its place by the sizes the cards have; True when one moved."""
        from freecad.fields.core.graph.graph_layout import sized_layout
        places = sized_layout(self.get_graph_data(), lambda n: (
            float(self.nodes[n].WIDTH), float(self.nodes[n].total_height())))
        moved = False
        for g in self.groups.values():
            g._moving = True
        for nid, new in places.items():
            card = self.nodes[nid]
            if (card.pos().x(), card.pos().y()) != new:
                card.setPos(QtCore.QPointF(*new))
                moved = True
        for g in self.groups.values():
            g._moving = False
            g.place()
        return moved

    #: Cards that show something of another object: always made again.
    _SHOWS_OTHERS = frozenset(("object_input", "part_instance", "object_points", "shape_source"))

    def _keeps(self, card, ndata):
        """True when `card` already shows the node `ndata`."""
        if card.node_type != ndata.get("type") or card.node_type in self._SHOWS_OTHERS:
            return False
        fresh = dict(getattr(card.node_instance, "default_params", None) or {})
        fresh.update(ndata.get("params") or {})
        return card.params == fresh

    def load_graph_data(self, data):
        """Show the graph `data`. Cards and wires that are the same in it stay: making one takes
        some 40 ms, and an edit elsewhere changes few. Returns how many cards stayed."""
        from freecad.fields.core.graph.node_groups import groups_of
        nodes = [(n.get("id") or n.get("name"), n) for n in data.get("nodes", [])]
        wanted = dict(nodes)
        unseen = {n for g in groups_of(data) if g["folded"] for n in g["nodes"]}
        with self.batch():
            self._set_groups([], for_now=True)
            for nid, card in list(self.nodes.items()):
                if nid not in wanted or not self._keeps(card, wanted[nid]):
                    self.remove_node(card, force=True)
            keys = ("from_node", "from_socket", "to_node", "to_socket")
            wires = [tuple(w.get(k) for k in keys) for w in data.get("wires", [])]
            for w in list(self.wires):
                if tuple(self._wire_to_dict(w).values()) not in wires:
                    self.remove_wire(w)
            kept = len(self.nodes)
            for nid, ndata in nodes:
                pos = ndata.get("pos", [0, 0])
                card = self.nodes.get(nid)
                if card is None:
                    self.add_node(ndata.get("type"), pos, ndata.get("params", {}), node_id=nid,
                                  bare=nid in unseen)
                elif [card.pos().x(), card.pos().y()] != list(pos):
                    card.setPos(QtCore.QPointF(pos[0], pos[1]))
            there = {tuple(self._wire_to_dict(w).values()) for w in self.wires}
            self._connect_wires_from_data(
                [w for w, key in zip(data.get("wires", []), wires) if key not in there])
            # In the order of `data`: the editor compares what it shows with what is stored.
            self.nodes = {nid: self.nodes[nid] for nid, _n in nodes if nid in self.nodes}
            at = {key: i for i, key in enumerate(wires)}
            self.wires.sort(key=lambda w: at.get(tuple(self._wire_to_dict(w).values()), len(at)))
            self._set_groups(groups_of(data))
        return kept

    CLIPBOARD_PREFIX = "FIELDS_NODE_CLIPBOARD:\n"

    def copy_selection(self, set_clipboard=True):
        """Serialize selected nodes and internal wires. If set_clipboard is True, writes to system clipboard."""
        selected_nodes = [item for item in self.selectedItems() if isinstance(item, NodeCardItem)]
        if not selected_nodes:
            return None
        selected_ids = {node.node_id for node in selected_nodes}
        nodes_data = [card.to_dict() for card in selected_nodes]
        wires_data = [
            self._wire_to_dict(w) for w in self.wires
            if w.start_socket and w.end_socket
            and w.start_socket.parent_node.node_id in selected_ids
            and w.end_socket.parent_node.node_id in selected_ids
        ]
        data = {"version": 1, "nodes": nodes_data, "wires": wires_data}
        if set_clipboard and hasattr(QtWidgets.QApplication, "clipboard"):
            cb = QtWidgets.QApplication.clipboard()
            if cb is not None:
                cb.setText(self.CLIPBOARD_PREFIX + json.dumps(data))
        return data

    def cut_selection(self):
        """Copies selection to clipboard and removes the selected nodes and wires."""
        data = self.copy_selection(set_clipboard=True)
        if not data:
            return None
        selected_nodes = [item for item in self.selectedItems() if isinstance(item, NodeCardItem)]
        with self.batch():
            for node in selected_nodes:
                self.remove_node(node)
        return data

    def paste(self, data=None, offset=QtCore.QPointF(30, 30)):
        """Paste node graph data, reminting IDs, offsetting positions, and selecting newly pasted nodes."""
        if data is None:
            cb = QtWidgets.QApplication.clipboard()
            if cb is None:
                return []
            text = cb.text()
            if not text or not text.startswith(self.CLIPBOARD_PREFIX):
                return []
            try:
                data = json.loads(text[len(self.CLIPBOARD_PREFIX):])
            except (ValueError, TypeError, json.JSONDecodeError) as e:
                from freecad.fields.core import fld_logger
                fld_logger.render_debug(f"NodeGraphScene.paste: invalid clipboard data: {e}")
                return []

        nodes_data = data.get("nodes", [])
        if not nodes_data:
            return []

        id_map = {}
        new_nodes = []
        with self.batch():
            # Remint node IDs: f"{old_id}_copy{n}" until unused
            for ndata in nodes_data:
                if ndata.get("type") in self.protected_types:
                    continue   # never a second copy; its wires are dropped with it
                old_id = ndata.get("id", "node")
                n = 1
                cand = f"{old_id}_copy"
                while cand in self.nodes or cand in id_map.values():
                    n += 1
                    cand = f"{old_id}_copy{n}"
                id_map[old_id] = cand

                ntype = ndata.get("type")
                pos = ndata.get("pos", [0, 0])
                new_pos = [pos[0] + offset.x(), pos[1] + offset.y()]
                params = dict(ndata.get("params", {}))

                if ntype in ("voxel_field", "sculpt_layer") and "storage_key" in params:
                    old_key = params.get("storage_key")
                    parent = self.parent()
                    target_obj = getattr(parent, "target_obj", None) or getattr(self, "target_obj", None)
                    doc = getattr(target_obj, "Document", None)
                    if doc is None:
                        try:
                            import FreeCAD
                            doc = FreeCAD.ActiveDocument
                        except Exception:
                            doc = None

                    from freecad.fields.core.objects.sculpt_store import new_storage_key
                    new_key = new_storage_key(getattr(target_obj, "Name", "obj"), cand)
                    params["storage_key"] = new_key

                    from freecad.fields.core.objects import sculpt_store
                    sculpt_store.copy_grid(doc, old_key, new_key)

                card = self.add_node(ntype, new_pos, params, node_id=cand)
                new_nodes.append(card)

            # Wire connections using mapped IDs
            self._connect_wires_from_data(data.get("wires", []), id_map=id_map)

            # Clear selection and select newly pasted nodes
            self.clearSelection()
            for card in new_nodes:
                card.setSelected(True)
        return new_nodes

    def duplicate_selection(self, offset=QtCore.QPointF(30, 30)):
        """Ctrl+D: duplicates selection without modifying system clipboard."""
        data = self.copy_selection(set_clipboard=False)
        if not data:
            return []
        return self.paste(data=data, offset=offset)

    # ── Interactive Wire Dragging ──────────────────────────────────────────────

    def _find_socket_at(self, scene_pos, exclude_socket=None):
        """Finds any NodeSocketItem near scene_pos within a comfortable snapping radius."""
        try:
            nearby_items = self.items(QtCore.QRectF(scene_pos.x() - 12, scene_pos.y() - 12, 24, 24))
            for item in nearby_items:
                if isinstance(item, NodeSocketItem) and item != exclude_socket:
                    return item
        except Exception as exc:  # safe: items(QRectF) is best-effort spatial query
            fld_logger.debug(f"[node_scene] find_socket_at items query failed: {exc}")
            pass

        try:
            item = self.itemAt(scene_pos, QtGui.QTransform())
            if isinstance(item, NodeSocketItem) and item != exclude_socket:
                return item
        except Exception as exc:  # safe: itemAt fallback query is best-effort
            fld_logger.debug(f"[node_scene] find_socket_at itemAt fallback failed: {exc}")
            pass
        return None

    def mousePressEvent(self, event):
        # Card positions at the press: mouseReleaseEvent emits nodesMoved if any changed.
        self._press_positions = {nid: (card.pos().x(), card.pos().y()) for nid, card in self.nodes.items()}
        # If already dragging a wire, a click drops/connects/cancels it
        if self._drag_wire and self._drag_start_socket:
            target_sock = self._find_socket_at(event.scenePos(), self._drag_start_socket)
            self.removeItem(self._drag_wire)
            self._drag_wire = None
            start_sock = self._drag_start_socket
            self._drag_start_socket = None

            if target_sock is not None:
                self.connect_sockets(start_sock, target_sock)
            event.accept()
            return

        btn = getattr(event, "button", lambda: QtCore.Qt.NoButton)()
        event_mods = getattr(event, "modifiers", lambda: QtCore.Qt.NoModifier)()
        app_mods = getattr(QtWidgets.QApplication, "keyboardModifiers", lambda: QtCore.Qt.NoModifier)()
        modifiers = event_mods | app_mods
        ctrl_mod = getattr(QtCore.Qt, "ControlModifier", 0x04000000)
        left_btn = getattr(QtCore.Qt, "LeftButton", 0x00000001)

        sock = self._find_socket_at(event.scenePos())
        item = self.itemAt(event.scenePos(), QtGui.QTransform())
        if sock is None and isinstance(item, NodeSocketItem):
            sock = item

        wire_item = item if isinstance(item, NodeWireItem) else None
        if not wire_item and item is None:
            try:
                nearby = self.items(QtCore.QRectF(event.scenePos().x() - 10, event.scenePos().y() - 10, 20, 20))
                for it in nearby:
                    if isinstance(it, NodeWireItem):
                        wire_item = it
                        break
            except Exception as exc:  # safe: nearby wire hit-test query is best-effort
                fld_logger.debug(f"[node_scene] mousePressEvent wire hit-test failed: {exc}")
                pass

        self._press_sock = sock
        self._press_wire = wire_item
        self._press_pos = event.scenePos()
        self._press_modifiers = modifiers
        self._ctrl_promoted = False

        if btn == left_btn:
            # ── 1. Socket Click / Drag ─────────────────────────────────────────
            if sock is not None:
                if not sock.is_input:
                    # Output socket: start wire drag
                    self._drag_start_socket = sock
                    self._drag_wire = NodeWireItem(start_socket=sock, temp_end_pos=event.scenePos())
                    self.addItem(self._drag_wire)
                    event.accept()
                    return
                elif not sock.wires:
                    # Unconnected input: drag from input
                    self._drag_start_socket = sock
                    self._drag_wire = NodeWireItem(start_socket=sock, temp_end_pos=event.scenePos())
                    self.addItem(self._drag_wire)
                    event.accept()
                    return
                # Linked input: a plain click/drag here must NOT touch the
                # existing wire (that used to unplug it on an ordinary
                # click). Ctrl turns the gesture into a pick-up, but the actual
                # detach happens later -- in mouseMoveEvent once real movement
                # clears a threshold, or in mouseReleaseEvent for a stationary
                # Ctrl+click -- never eagerly here, where a click and the start
                # of a drag look identical.

            # ── 2. Wire Click / Drag ───────────────────────────────────────────
            # Same deal for clicking a wire's body directly: only Ctrl detaches
            # it, decided by mouseMoveEvent/mouseReleaseEvent below, not here.

        super().mousePressEvent(event)

    def _find_press_wire(self, require_input_sock):
        """Resolve the wire (if any) that mousePressEvent recorded under the cursor."""
        press_sock = getattr(self, "_press_sock", None)
        press_wire = getattr(self, "_press_wire", None)
        if press_sock is not None and press_sock.wires and (not require_input_sock or press_sock.is_input):
            return press_sock.wires[-1]
        if press_wire is not None and press_wire in self.wires:
            return press_wire
        return None

    def _detach_wire_to_drag(self, wire, event_pos):
        """Remove `wire` and start a new drag wire from its source socket."""
        source_out = wire.start_socket
        self.remove_wire(wire)
        self._drag_start_socket = source_out
        self._drag_wire = NodeWireItem(start_socket=source_out, temp_end_pos=event_pos)
        self.addItem(self._drag_wire)

    def mouseMoveEvent(self, event):
        if self._drag_wire is None:
            # A Ctrl-drag that started on a linked input socket or directly on
            # a wire's body detaches that wire once the drag clears a small
            # threshold -- a stationary Ctrl+click is handled by
            # mouseReleaseEvent instead, so a single click can pick a wire up
            # and hold it for a later drop (see mousePressEvent above).
            ctrl_mod = getattr(QtCore.Qt, "ControlModifier", 0x04000000)
            get_mods = getattr(QtWidgets.QApplication, "keyboardModifiers", lambda: QtCore.Qt.NoModifier)
            press_pos = getattr(self, "_press_pos", None)
            if (get_mods() & ctrl_mod) and press_pos is not None:
                dx = event.scenePos().x() - press_pos.x()
                dy = event.scenePos().y() - press_pos.y()
                if (dx * dx + dy * dy) ** 0.5 >= 6:
                    wire = self._find_press_wire(require_input_sock=True)
                    if wire is not None and wire.start_socket is not None:
                        self._detach_wire_to_drag(wire, event.scenePos())
                        self._ctrl_promoted = True
                        event.accept()
                        return

        if self._drag_wire and self._drag_start_socket:
            self._drag_wire.temp_end_pos = event.scenePos()
            self._drag_wire.update_path()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        btn = getattr(event, "button", lambda: QtCore.Qt.NoButton)()
        event_mods = getattr(event, "modifiers", lambda: QtCore.Qt.NoModifier)()
        app_mods = getattr(QtWidgets.QApplication, "keyboardModifiers", lambda: QtCore.Qt.NoModifier)()
        modifiers = event_mods | app_mods
        ctrl_mod = getattr(QtCore.Qt, "ControlModifier", 0x04000000)

        press_pos = getattr(self, "_press_pos", None)
        moved_dist = 0
        if press_pos is not None:
            dx = event.scenePos().x() - press_pos.x()
            dy = event.scenePos().y() - press_pos.y()
            moved_dist = (dx * dx + dy * dy) ** 0.5

        # Ctrl + click (no drag) detaches the connection and leaves it on the cursor.
        # The next click drops it -- mousePressEvent's first branch handles that. Delete
        # is Del / Backspace on a selected wire, or the Ctrl+RMB knife; Ctrl+click used to
        # delete, which made re-routing a wire a delete-then-redraw.
        # `not _ctrl_promoted` excludes a real Ctrl-drag that mouseMoveEvent already
        # detached -- without it, a drag that ends up back within 6px of the press
        # point (e.g. dragged out and back) would re-detach a wire that's already
        # gone, or clobber the in-progress drag wire outright.
        if (modifiers & ctrl_mod) and moved_dist < 6 and not self._ctrl_promoted:
            wire = self._find_press_wire(require_input_sock=False)

            if self._drag_wire:
                self.removeItem(self._drag_wire)
                self._drag_wire = None
                self._drag_start_socket = None

            if wire is not None and wire.start_socket is not None:
                self._detach_wire_to_drag(wire, event.scenePos())
                event.accept()
                return

        if self._drag_wire and self._drag_start_socket:
            start_sock = self._drag_start_socket
            target_sock = self._find_socket_at(event.scenePos(), start_sock)
            if target_sock is not None:
                self.removeItem(self._drag_wire)
                self._drag_wire = None
                self._drag_start_socket = None
                self.connect_sockets(start_sock, target_sock)
                event.accept()
                return

            # Releasing in empty space:
            wire_start = start_sock.get_center_scene_pos()
            dx = event.scenePos().x() - wire_start.x()
            dy = event.scenePos().y() - wire_start.y()
            if (dx * dx + dy * dy) > 100:  # dragged > 10px into empty space
                self.removeItem(self._drag_wire)
                self._drag_wire = None
                self._drag_start_socket = None

                # Store pending connection socket for auto-attach to new node
                self._pending_connection_socket = start_sock

                # Request context menu at this position
                if self.views():
                    view = self.views()[0]
                    dlg = view.window()
                    if hasattr(dlg, "show_canvas_context_menu"):
                        vpos = view.mapFromScene(event.scenePos())
                        gpos = view.mapToGlobal(vpos)
                        QtCore.QTimer.singleShot(0, lambda vp=vpos, gp=gpos: dlg.show_canvas_context_menu(vp, gp))
                event.accept()
                return
            else:
                self.removeItem(self._drag_wire)
                self._drag_wire = None
                self._drag_start_socket = None
                event.accept()
                return

        super().mouseReleaseEvent(event)

        # A move is one edit: nodesMoved, never graphChanged (the noise editor listens to that).
        pressed = getattr(self, "_press_positions", {})
        self._press_positions = {}
        moved = any(
            nid in self.nodes and (self.nodes[nid].pos().x(), self.nodes[nid].pos().y()) != old
            for nid, old in pressed.items()
        )
        if moved:
            self.nodesMoved.emit()

    def cut_wires_intersecting(self, p1, p2):
        """Knife cut: removes any wires that intersect line segment (p1, p2)."""
        seg_path = QtGui.QPainterPath(p1)
        seg_path.lineTo(p2)
        stroker = QtGui.QPainterPathStroker()
        stroker.setWidth(6.0)
        seg_stroke = stroker.createStroke(seg_path)

        to_remove = []
        for w in list(self.wires):
            try:
                if hasattr(w, "collidesWithPath") and w.collidesWithPath(seg_stroke):
                    to_remove.append(w)
                elif hasattr(w, "shape") and hasattr(w.shape(), "intersects") and w.shape().intersects(seg_stroke):
                    to_remove.append(w)
                elif hasattr(w, "path") and hasattr(w.path(), "intersects") and w.path().intersects(seg_stroke):
                    to_remove.append(w)
            except Exception as exc:  # safe: wire path collision query is best-effort
                fld_logger.debug(f"[node_scene] _cut_wires_along_segment collision query failed: {exc}")
                pass

        # Fallback segment intersection test
        if not to_remove and hasattr(p1, "x") and hasattr(p2, "x"):
            def ccw(A, B, C):
                return (C.y() - A.y()) * (B.x() - A.x()) > (B.y() - A.y()) * (C.x() - A.x())

            def seg_intersect(A, B, C, D):
                return ccw(A, C, D) != ccw(B, C, D) and ccw(A, B, C) != ccw(A, B, D)

            for w in list(self.wires):
                if w in to_remove:
                    continue
                try:
                    if w.start_socket and w.end_socket:
                        wp1 = w.start_socket.get_center_scene_pos()
                        wp2 = w.end_socket.get_center_scene_pos()
                        if seg_intersect(p1, p2, wp1, wp2):
                            to_remove.append(w)
                            continue
                except Exception as exc:  # safe: wire endpoint intersection test is best-effort
                    fld_logger.debug(f"[node_scene] _cut_wires_along_segment endpoint intersection failed: {exc}")
                    pass

                try:
                    path = w.path()
                    if hasattr(path, "pointAtPercent"):
                        num_samples = 10
                        pts = [path.pointAtPercent(i / num_samples) for i in range(num_samples + 1)]
                        for i in range(num_samples):
                            if seg_intersect(p1, p2, pts[i], pts[i + 1]):
                                to_remove.append(w)
                                break
                except Exception as exc:  # safe: wire path sampling intersection test is best-effort
                    fld_logger.debug(f"[node_scene] _cut_wires_along_segment path sampling intersection failed: {exc}")
                    pass

        if to_remove:
            with self.batch():
                for w in to_remove:
                    self.remove_wire(w)
        return len(to_remove)

    def keyPressEvent(self, event):
        # A focused embedded widget (the Name field on a Custom Parameter node, say)
        # is being typed into: Backspace there is a character, not "delete the
        # selected node". Only super() forwards the key to it, so this must run
        # before the Delete/Backspace branch, not after.
        focus_item = self.focusItem()
        if isinstance(focus_item, QtWidgets.QGraphicsProxyWidget):
            super().keyPressEvent(event)
            return
        if event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            items = self.selectedItems()
            if items:
                cards = [i for i in items if isinstance(i, NodeCardItem)]
                wires = [i for i in items if isinstance(i, NodeWireItem) and i in self.wires]
                self.delete_cards(cards, wires)    # one Delete press: one undo step
            event.accept()
            return
        super().keyPressEvent(event)
