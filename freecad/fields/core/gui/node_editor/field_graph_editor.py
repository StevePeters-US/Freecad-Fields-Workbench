# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/gui/node_editor/field_graph_editor.py

The graph editor for an SDF object: FieldGraphJson as nodes, every edit written back
as one undo step.
"""
import json
import re

import FreeCAD
from PySide import QtWidgets, QtCore

from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
from freecad.fields.core.graph import FIELD_NODE_REGISTRY
from freecad.fields.core.graph.field_domain import (
    input_accepts, input_socket_domain, node_domains)
from freecad.fields.core.graph.graph_layout import auto_layout
from freecad.fields.core.graph.material_nodes import MATERIAL_NODE_REGISTRY, OUTPUT_TYPE
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.gui.node_editor.node_editor_base import NodeEditorDialogBase, _same_object
from freecad.fields.core.gui.node_editor.node_items import DOMAIN_COLORS
from freecad.fields.core.gui.node_editor.node_scene import NodeGraphScene
from freecad.fields.core.gui.node_editor.nodes.base import SocketType
from freecad.fields.core.gui.node_editor.node_view import NodeGraphView


def _strip_layout(data):
    """Return a copy of a graph dict with node ``pos`` and ``collapsed`` stripped."""
    if not isinstance(data, dict):
        return data
    out = {}
    for k, v in data.items():
        if k == "groups":
            continue                    # how the nodes are framed, not what they make
        if k == "nodes" and isinstance(v, list):
            cleaned_nodes = []
            for node in v:
                if not isinstance(node, dict):
                    cleaned_nodes.append(node)
                    continue
                nc = {nk: nv for nk, nv in node.items() if nk not in ("pos", "collapsed")}
                if isinstance(nc.get("params"), dict):
                    nc["params"] = {
                        pk: _strip_layout(pv)
                        if isinstance(pv, dict) and "nodes" in pv
                        else pv
                        for pk, pv in nc["params"].items()
                    }
                cleaned_nodes.append(nc)
            out[k] = cleaned_nodes
        else:
            out[k] = v
    return out


def is_layout_only_change(old_data, new_data) -> bool:
    """Return True when ``old_data`` and ``new_data`` differ only in layout fields."""
    if old_data is None or new_data is None:
        return False
    return _strip_layout(old_data) == _strip_layout(new_data)

# A graph has exactly one Field Output: the user cannot delete, cut or paste it.
PROTECTED_TYPES = frozenset(("field_output", "curve_output", "points_output", "shape_2d_output"))


def _graph_shape_error(graph):
    """Why `graph` cannot be shown as nodes, or "" when it can."""
    if not isinstance(graph, dict):
        return "FieldGraphJson is not a JSON object."
    nodes, wires = graph.get("nodes", []), graph.get("wires", [])
    if not isinstance(nodes, list) or not all(isinstance(n, dict) for n in nodes):
        return "FieldGraphJson has no list of nodes."
    if not isinstance(wires, list) or not all(isinstance(w, dict) for w in wires):
        return "FieldGraphJson has no list of wires."
    return ""


_OPEN_EDITORS = {}


def _nodes_named_in(error, titles):
    """The node ids `error` names, out of `titles` ({node id: card title}).

    A compiler message starts "<id>: ", and then only that node is meant (the rest names
    node types, which other cards carry as titles). Otherwise whole ids, and failing
    those whole titles; the longest is taken first, so "Box" is not found in "Box 2".
    """
    if not error:
        return set()
    head = error.split(": ", 1)[0]
    if head != error and head in titles:
        return {head}
    for names in ({nid: nid for nid in titles}, titles):
        rest, found = error, set()
        for name in sorted({n for n in names.values() if n}, key=len, reverse=True):
            rest, count = re.subn(rf"(?<!\w){re.escape(name)}(?!\w)", "\0", rest)
            if count:
                found.update(nid for nid, n in names.items() if n == name)
        if found:
            return found
    return set()


class FldFieldGraphEditorDialog(NodeEditorDialogBase):
    """Node editor for one SDF object's FieldGraphJson.

    Every edit that changes the graph is one FieldGraphJson assignment in its own
    transaction, then a recompute. Moving one or more nodes is one edit, written on
    release (nodesMoved). A stored graph that cannot be shown is never written over.
    `frame_ids`: node ids the first fit after opening frames (frame_nodes).
    """

    CATEGORY_ORDER = ("Primitives", "Combine", "Modify")
    # What a subclass for another kind of graph changes (FldMaterialGraphEditorDialog).
    GRAPH_PROPERTY = "FieldGraphJson"
    REGISTRY = FIELD_NODE_REGISTRY
    PROTECTED = PROTECTED_TYPES

    def __init__(self, target_obj, parent=None, frame_ids=None):
        super().__init__(parent)
        self.target_obj = target_obj
        self._is_updating = False
        self._read_only = False
        self._written_json = None
        self._key = None
        self._frame_ids = list(frame_ids or [])
        # A closed editor is deleted, with its cards' widgets. Its holders:
        # `_OPEN_EDITORS` and the document observer, both dropped in `_teardown`.
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        self.setWindowTitle(f"Fields - Graph Editor: {getattr(target_obj, 'Label', '')}")
        self.resize(920, 620)
        self.setMinimumSize(300, 200)     # docked: it must not widen the Tasks panel's column
        self._dock = None   # the QDockWidget holding this editor; None when floating
        self._reload_pending = False   # a deferred reload is queued (_queue_reload)
        self._build_ui()
        self.load_from_object()
        self._install_observer()

    def _build_ui(self):
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(6)

        # The scene first: the Add menu reads its protected types.
        self.scene = NodeGraphScene(self, registry=self.REGISTRY)
        self.scene.protected_types = self.PROTECTED
        self.scene.document = getattr(self.target_obj, "Document", None)
        self.scene.connect_filter = self._connect_filter
        self.scene.delete_handler = self._delete_cards
        self.scene.graphChanged.connect(self._on_graph_changed)
        self.scene.nodesMoved.connect(self._on_graph_changed)
        self.scene.open_subgraph_requested.connect(self.open_subgraph)
        self.view = NodeGraphView(self.scene, self)

        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)
        self.add_node_btn = QtWidgets.QPushButton("+ Add Node")
        self.add_node_btn.setStyleSheet("font-weight: bold; padding: 4px 10px;")
        self.add_node_btn.setToolTip(rich_tooltip(
            "FldFieldGraphEditorDialog",
            QT_TRANSLATE_NOOP("FldFieldGraphEditorDialog",
                              "Adds a node at the centre of the view. Right-click the canvas "
                              "to add one under the cursor.")))
        self.add_node_menu = QtWidgets.QMenu(self)
        self._populate_add_menu(self.add_node_menu)
        self.add_node_btn.setMenu(self.add_node_menu)
        toolbar.addWidget(self.add_node_btn)
        toolbar.addStretch()
        self.zoom_fit_btn = QtWidgets.QToolButton()
        self.zoom_fit_btn.setText("⤢ Fit View")
        self.zoom_fit_btn.setToolTip(rich_tooltip(
            "FldFieldGraphEditorDialog",
            QT_TRANSLATE_NOOP("FldFieldGraphEditorDialog",
                              "Zooms and pans to fit all nodes in the view.")))
        self.zoom_fit_btn.clicked.connect(lambda: self.view.zoom_to_fit())
        toolbar.addWidget(self.zoom_fit_btn)
        main_layout.addLayout(toolbar)

        breadcrumb_bar = self._create_breadcrumb_bar()
        main_layout.addLayout(breadcrumb_bar)

        main_layout.addWidget(self.view, 1)

        self.status_lbl = QtWidgets.QLabel("Status: Ready")
        self.status_lbl.setStyleSheet("font-weight: bold; color: #38bdf8;")
        main_layout.addWidget(self.status_lbl)

    def _subgraph_param_key(self):
        return "graph"

    def _node_classes(self, in_subgraph=False):
        classes = []
        for node_type, cls in self.REGISTRY.items():
            if node_type in self.PROTECTED or not cls.in_add_menu:
                continue
            if getattr(cls, "is_subgraph_only", False) and not in_subgraph:
                continue
            classes.append(cls)
        return classes

    def _graph_json(self):
        return getattr(self.target_obj, self.GRAPH_PROPERTY, "") or ""

    def _set_status(self, text, ok):
        self.status_lbl.setText(f"Status: {text}")
        color = "#4ade80" if ok else "#f87171"
        self.status_lbl.setStyleSheet(f"font-weight: bold; color: {color};")

    def _show_graph_error(self):
        """The status line shows the object's GraphError, or that the graph built, and the
        cards the error names are marked."""
        err = getattr(self.target_obj, "GraphError", "") or ""
        if err:
            self._set_status(err, ok=False)
        else:
            self._set_status("Valid graph", ok=True)
        self._mark_error_cards(err)

    def _mark_error_cards(self, err):
        """Flag the cards `err` names and clear the others. Inside a subgraph nothing is
        flagged: the error is about the root graph, whose ids the inner nodes may repeat."""
        cards = self.scene.nodes
        named = set()
        if not self.current_subgraph_node_id:
            named = _nodes_named_in(err, {nid: c._header_title() for nid, c in cards.items()})
        for nid, card in cards.items():
            card.set_has_error(nid in named, err if nid in named else "")

    def open_subgraph(self, node_id, read_only=False):
        super().open_subgraph(node_id, read_only=read_only)
        self._mark_error_cards(getattr(self.target_obj, "GraphError", "") or "")

    def close_subgraph(self):
        super().close_subgraph()
        self._mark_error_cards(getattr(self.target_obj, "GraphError", "") or "")

    def load_from_object(self):
        """Show the object's graph; lay it out first when any node has no position."""
        text = self._graph_json()
        try:
            graph = json.loads(text or "{}")
            error = _graph_shape_error(graph)
        except ValueError as e:
            graph, error = None, f"FieldGraphJson is not valid JSON: {e}"
        kept = 0        # cards that stay: an edit from outside leaves the view where it is
        self._is_updating = True
        try:
            if error:
                self._read_only = True
                self.scene.clear_graph()
            else:
                self._read_only = False
                laid_out = auto_layout(graph)
                shown = graph
                if self.current_subgraph_node_id:
                    # Re-derive the open sub-graph from the loaded root graph.
                    self.root_graph_data = graph
                    node = next((n for n in graph.get("nodes", [])
                                 if n.get("id") == self.current_subgraph_node_id), None)
                    inner = ((node or {}).get("params") or {}).get(self._subgraph_param_key())
                    if inner:
                        laid_out = auto_layout(inner)
                        shown = inner
                    else:
                        self._show_root_chrome()
                kept = self.scene.load_graph_data(shown)
                if laid_out:
                    self.scene.lay_out()        # again, now that the cards' sizes are known
        finally:
            self._is_updating = False
        self._written_json = text
        if error:
            fld_logger.warn(f"Graph editor: {getattr(self.target_obj, 'Label', '?')}: {error}")
            self._set_status(error, ok=False)
        else:
            self._show_graph_error()
        self._recolor_domains()
        if not kept or self._frame_ids:
            QtCore.QTimer.singleShot(50, self._frame_view)

    def frame_nodes(self, node_ids):
        """Select the cards of `node_ids` shown in the scene (others deselected) and zoom
        the view onto them; ids not in the scene are skipped. With none shown, fit every
        node. Returns the ids framed, in `node_ids` order."""
        cards = [self.scene.nodes[n] for n in node_ids if n in self.scene.nodes]
        if not cards:
            self.view.zoom_to_fit()
            return []
        self.scene.clearSelection()
        rect = None
        for card in cards:
            folded = card.group is not None and card.group.folded
            if not folded:
                card.setSelected(True)
            r = (card.group if folded else card).sceneBoundingRect()
            rect = r if rect is None else rect.united(r)
        self.view.zoom_to_rect(rect)
        return [c.node_id for c in cards]

    def _frame_view(self):
        """The deferred fit after a load that showed another graph: frame the ids given at opening,
        once; after that fit every node."""
        ids, self._frame_ids = self._frame_ids, []
        self.frame_nodes(ids)

    def _document(self):
        return getattr(self.target_obj, "Document", None)

    def _recolor_domains(self):
        """Colour every SDF output by its domain and every SDF input by what it accepts."""
        domains = node_domains(self.scene.get_graph_data(), self._document())
        for node_id, card in self.scene.nodes.items():
            for sock in card.output_sockets:
                if sock.socket_def.socket_type == SocketType.FIELD:
                    sock.color = DOMAIN_COLORS[domains.get(node_id, "analytic")]
            for sock in card.input_sockets:
                if sock.socket_def.socket_type == SocketType.FIELD:
                    sock.color = DOMAIN_COLORS[input_socket_domain(card.node_type, sock.socket_def.name)]
            for sock in card.input_sockets + card.output_sockets:
                sock.update()
        for wire in self.scene.wires:
            wire.update_path()

    def _connect_filter(self, from_socket, to_socket):
        """Scene hook: a Field wire may enter an input only if the input accepts its domain."""
        if (from_socket.socket_def.socket_type != SocketType.FIELD
                or to_socket.socket_def.socket_type != SocketType.FIELD):
            return True
        domains = node_domains(self.scene.get_graph_data(), self._document())
        domain = domains.get(from_socket.parent_node.node_id, "analytic")
        return input_accepts(to_socket.parent_node.node_type, to_socket.socket_def.name, domain)

    def _card_actions(self, menu, card):
        """A curve inside the graph can be taken out to edit it in the 3D view, and put back."""
        super()._card_actions(menu, card)
        from freecad.fields.core.graph.curve_access import is_curve_object
        from freecad.fields.core.graph.modifier_access import is_graph_object
        if self.current_subgraph_node_id or not is_graph_object(self.target_obj):
            return
        if card.node_type == "bezier_curve":
            menu.addAction("Edit in 3D View").triggered.connect(lambda: self._release_curve(card.node_id))
        elif card.node_type == "object_input":
            doc = self._document()
            curve = doc.getObject(card.params.get("object_name") or "") if doc is not None else None
            if curve is not None and is_curve_object(curve):
                menu.addAction("Move Curve into Graph").triggered.connect(
                    lambda: self._embed_curve(card.node_id))

    def _release_curve(self, node_id):
        from freecad.fields import api
        from freecad.fields.tools import edit_tool
        try:
            curve = api.release_curve(self.target_obj, node_id)
        except ValueError as exc:
            self._set_status(str(exc), ok=False)
            return
        edit_tool.activate(curve)

    def _embed_curve(self, node_id):
        from freecad.fields import api
        api.embed_curves(self.target_obj, [node_id])

    def _delete_cards(self, cards, wires=()):
        """Delete `cards` through `api.delete_node` (rewires pass-throughs, refuses a node others
        depend on), then `wires`, as one undo step. A refusal shows its message and changes
        nothing, the wires included. Inside an open sub-graph the nodes are not part nodes: the
        scene removes them (one batch, so one graph write)."""
        if self._read_only:
            return
        if self.current_subgraph_node_id:
            with self.scene.batch():
                for wire in wires:
                    self.scene.remove_wire(wire)
                for card in cards:
                    self.scene.remove_node(card)
            return
        from freecad.fields import api
        doc = self._document()
        obj = self.target_obj
        dead = {c.node_id for c in cards}
        # A wire of a deleted card goes with it (api.delete_node); the others are removed alone.
        gone = [d for d in (self.scene._wire_to_dict(w) for w in wires)
                if d["from_node"] not in dead and d["to_node"] not in dead]
        try:
            with doc_step(doc, "Delete Node"):
                # Cards first: a refusal raises before anything is written.
                for card in cards:
                    api.delete_node(obj, card.node_id, recompute=False)
                for d in gone:
                    api.remove_wire(obj, d["from_node"], d["from_socket"], d["to_node"],
                                    d["to_socket"], recompute=False)
                if doc is not None:
                    doc.recompute()
        except ValueError as exc:
            self._set_status(str(exc), ok=False)
            return
        self.load_from_object()
        self._tell_tool()

    def _on_graph_changed(self):
        """Write the scene's graph back when, and only when, it differs from the object's."""
        if self._is_updating or self._read_only:
            return
        self._recolor_domains()
        if self.current_subgraph_node_id and self.root_graph_data:
            key = self._subgraph_param_key()
            curr_subgraph_data = self.scene.get_graph_data()
            for n in self.root_graph_data.get("nodes", []):
                if n.get("id") == self.current_subgraph_node_id:
                    if "params" not in n:
                        n["params"] = {}
                    n["params"][key] = curr_subgraph_data
                    break
            data = self.root_graph_data
        else:
            data = self.scene.get_graph_data()
        try:
            current = json.loads(self._graph_json() or "{}")
        except ValueError:
            current = None
        if data == current:
            return
        layout_only = is_layout_only_change(current, data)
        self._commit(self.GRAPH_PROPERTY, json.dumps(data), layout_only=layout_only)

    def _commit(self, prop, value, layout_only=False):
        """Assign one property as one undo step, recompute, and show the build result."""
        obj = self.target_obj
        doc = getattr(obj, "Document", None)
        old_json = self._graph_json()
        if prop == self.GRAPH_PROPERTY:
            if prop == "FieldGraphJson":
                from freecad.fields.core.graph.part_combine import with_instance_ids
                value = with_instance_ids(doc, value, old_json)
            # Before the assignment: a document observer sees it synchronously and
            # must recognise it as this editor's own write.
            self._written_json = value
        with doc_step(doc, "Edit Graph"):
            setattr(obj, prop, value)
            if layout_only:
                if hasattr(obj, "purgeTouched"):
                    obj.purgeTouched()
            elif doc is not None:
                doc.recompute()
        if prop == self.GRAPH_PROPERTY:
            # After the commit, so the recording's tx lines come first.
            from freecad.fields.core.session import graph_capture
            graph_capture.record_graph_edit(self, prop, old_json, value, "edit")
            if not layout_only:
                self._tell_tool()
        self._show_graph_error()

    def _tell_tool(self):
        """The Fields tool editing this object reloads it, or it would write its old values
        back over this edit."""
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        tool = FldToolManager.get_instance().get_active_tool()
        edited = tool.edited_graph() if hasattr(tool, "edited_graph") else None
        if edited is not None and _same_object(edited[0], self.target_obj):
            QtCore.QTimer.singleShot(0, tool.graph_edited)

    def session_target(self):
        obj = self.target_obj
        return {"editor": "field", "doc": obj.Document.Name, "obj": obj.Name}

    def _on_object_changed(self, prop):
        """Undo, redo or a tool changed the object: show what it holds now.

        This editor's own FieldGraphJson write is recognised by `_written_json` and not
        reloaded. Work is deferred: the observer runs inside FreeCAD's property change.
        """
        if prop == self.GRAPH_PROPERTY:
            if self._graph_json() != self._written_json:
                self._queue_reload(0)
        elif prop == "GraphError":
            QtCore.QTimer.singleShot(0, self._show_graph_error)

    #: ms between looks at whether a tool's drag has ended.
    RELOAD_WAIT_MS = 100

    def _queue_reload(self, delay):
        """Reload once, `delay` ms from now, however many changes ask for it meanwhile."""
        if not self._reload_pending:
            self._reload_pending = True
            QtCore.QTimer.singleShot(delay, self._reload_when_free)

    def _reload_when_free(self):
        """Reload, but not while a tool is being dragged: a drag writes the graph on every
        step, and rebuilding every card takes far longer than the step does."""
        self._reload_pending = False
        try:
            if self._graph_json() == self._written_json:
                return                  # back to what is shown
            if self._tool_drag_in_progress():
                self._queue_reload(self.RELOAD_WAIT_MS)
                return
            self.load_from_object()
        except RuntimeError as exc:
            fld_logger.debug_throttled("graph_editor:reload", f"[graph_editor] editor closed before reload: {exc}")
        except ReferenceError as exc:
            fld_logger.debug(f"[graph_editor] object deleted before reload: {exc}")

    @staticmethod
    def _tool_drag_in_progress():
        """True while a Fields tool is active and the left mouse button is held."""
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        if FldToolManager.get_instance().get_active_tool() is None:
            return False
        return bool(QtWidgets.QApplication.mouseButtons() & QtCore.Qt.LeftButton)

    def _on_object_recomputed(self):
        """The part rebuilt (a VarSet property it reads may have changed): every driven card
        box shows its resolved value. Deferred, like the other observer answers."""
        QtCore.QTimer.singleShot(0, self._refresh_driven_boxes)

    def _refresh_driven_boxes(self):
        try:
            for card in list(self.scene.nodes.values()):
                card.refresh_driven_boxes()
        except RuntimeError as exc:
            fld_logger.debug_throttled("graph_editor:refresh_driven", f"[graph_editor] editor closed before refresh: {exc}")

    def _teardown(self):
        """Stop observing and forget this editor. Safe to call more than once."""
        super()._teardown()
        if self._key is not None and _OPEN_EDITORS.get(self._key) is self:
            del _OPEN_EDITORS[self._key]
        self._key = None

    def reject(self):
        """Esc closes the editor (its dock when docked); the key stops here."""
        if self._dock is not None:
            self._dock.close()
            return
        super().reject()

    def closeEvent(self, event):
        super().closeEvent(event)
        if self._dock is not None:
            self._dock.deleteLater()
            self._dock = None


class FldMaterialGraphEditorDialog(FldFieldGraphEditorDialog):
    """The same editor on a Material's graph."""

    CATEGORY_ORDER = ("Input", "Noise", "Color", "Value")
    GRAPH_PROPERTY = "MaterialGraphJson"
    REGISTRY = MATERIAL_NODE_REGISTRY
    PROTECTED = frozenset((OUTPUT_TYPE,))

    def _recolor_domains(self):
        """A material has no SDF sockets."""

    def _delete_cards(self, cards, wires=()):
        if self._read_only:
            return
        with self.scene.batch():
            for wire in wires:
                self.scene.remove_wire(wire)
            for card in cards:
                self.scene.remove_node(card)

    def session_target(self):
        return dict(super().session_target(), editor="material")


def _editor_class(obj):
    from freecad.fields.core.graph.material_access import is_material
    return FldMaterialGraphEditorDialog if is_material(obj) else FldFieldGraphEditorDialog


def _dock_title(obj):
    return f"Graph: {getattr(obj, 'Label', '')}"


def _make_dock(main_window, dlg, obj):
    """Wrap `dlg` in a dock of `main_window`, tabbed with the Tasks panel (or a graph editor
    already open), so it takes no room from the 3D view; with neither, on the right. The dialog is embedded as a plain widget (Qt.Widget), so it keeps its
    QDialog behaviour (Esc, closeEvent) and API."""
    class _GraphDock(QtWidgets.QDockWidget):
        def closeEvent(self, event):
            inner = self.widget()
            if inner is not None and getattr(inner, "_dock", None) is self:
                inner.close()   # teardown + delete the editor
            super().closeEvent(event)
            self.deleteLater()

    dock = _GraphDock(_dock_title(obj), main_window)
    dock.setObjectName(f"Fld_GraphEditorDock_{obj.Document.Name}_{obj.Name}")
    dlg.setWindowFlags(QtCore.Qt.Widget)
    dock.setWidget(dlg)
    dlg._dock = dock
    others = [d._dock for d in _OPEN_EDITORS.values() if getattr(d, "_dock", None) is not None]
    beside = next((d for d in others + _task_docks(main_window)
                   if not d.isFloating()
                   and main_window.dockWidgetArea(d) != QtCore.Qt.NoDockWidgetArea), None)
    main_window.addDockWidget(main_window.dockWidgetArea(beside) if beside is not None
                              else QtCore.Qt.RightDockWidgetArea, dock)
    if beside is not None:
        main_window.tabifyDockWidget(beside, dock)
    return dock


def _task_docks(main_window):
    """FreeCAD's dock with the Tasks panel: its own, or the Combo View's when they share one."""
    found = (main_window.findChild(QtWidgets.QDockWidget, n) for n in ("Tasks", "Combo View"))
    return [d for d in found if d is not None and d.isVisible()]


def _selected_node_ids(obj):
    """The ids of `obj`'s nodes in the selection, in selection order; [] when none."""
    from freecad.fields.core.input.fld_tool_manager import selected_sdf_nodes
    hit = selected_sdf_nodes()
    if hit is None or not _same_object(hit[0], obj):
        return []
    return list(hit[1])


def open_field_graph_editor(obj, node_ids=None):
    """Show the graph editor for `obj`, raising the one already open for it, framed on
    `node_ids`, else on `obj`'s selected nodes (frame_nodes) when it has any. Returns it."""
    key = (obj.Document.Name, obj.Name)
    ids = list(node_ids) if node_ids else _selected_node_ids(obj)
    dlg = _OPEN_EDITORS.get(key)
    if dlg is not None:
        dock = getattr(dlg, "_dock", None)
        if dock is not None:
            dock.show()
            dock.raise_()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if ids:
            dlg.frame_nodes(ids)
        return dlg
    main_window = None
    if FreeCAD.GuiUp:
        import FreeCADGui
        main_window = FreeCADGui.getMainWindow()
    if main_window is not None:
        dlg = _editor_class(obj)(obj, parent=None, frame_ids=ids)
        dlg._key = key
        dock = _make_dock(main_window, dlg, obj)
        _OPEN_EDITORS[key] = dlg
        dock.show()
        dock.raise_()
        return dlg
    dlg = _editor_class(obj)(obj, parent=None, frame_ids=ids)
    dlg._key = key
    _OPEN_EDITORS[key] = dlg
    dlg.show()
    return dlg
