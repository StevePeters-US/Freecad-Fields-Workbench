# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The material picker: a thumbnail grid that applies live, and the document's own materials.

Clicking a thumbnail gives that material to every selected shape at once, so the viewport is
the preview, and makes it the one new shapes get. One of the library puts a copy in the document
first, which can then be changed like any other. New, Edit and Remove work on Material objects
of the document. OK keeps everything as one undo step; Cancel, Esc and the window close button
all take everything back, also in a document with undo switched off.
"""
import functools
import json
from types import SimpleNamespace

from PySide import QtCore, QtGui, QtWidgets

from freecad.fields import api
from freecad.fields.core import fld_logger
from freecad.fields.core.graph import node_material
from freecad.fields.core.graph.material_access import (
    GRAPH_PROPERTY, material_object, material_preview, material_program, material_ref, materials,
    output_params, with_output)
from freecad.fields.core.graph.material_library import LIBRARY, library_graph
from freecad.fields.core.gui.material_editor import MaterialEditor
from freecad.fields.core.render import material_pictures, studio_light
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, rich_tooltip, show_question_dialog, show_warning_dialog)

translate = QtWidgets.QApplication.translate

ICON = 96

#: (group key, built-in names); the "This document" group is built from the Material objects.
BUILTIN_GROUPS = (
    ("Lighting", studio_light.LIGHTING_NAMES),
    ("Materials", studio_light.MATERIAL_NAMES),
    ("Data views", studio_light.READOUTS),
)


#: What a library entry's value begins with, until a click puts a copy in the document.
LIBRARY_PREFIX = "library:"


@functools.lru_cache(maxsize=None)
def _library_pictures():
    """[(category, [(name, thumbnail)])] of the material library."""
    look = lambda name: SimpleNamespace(**{GRAPH_PROPERTY: json.dumps(library_graph(name))})
    return [(category, [(n, _picture(look(n))) for n in group]) for category, group in LIBRARY.items()]


def _picture(obj):
    """The thumbnail of Material `obj`: its own pattern, or about its colour where the graph or
    the graphics card can't give that."""
    program, _error = material_program(obj)
    rgba = material_pictures.ball(program, ICON) if program is not None else None
    return rgba if rgba is not None else studio_light.render_material(material_preview(obj), ICON)


def _icon(rgba):
    size = rgba.shape[0]
    img = QtGui.QImage(rgba.tobytes(), size, size, size * 4, QtGui.QImage.Format_RGBA8888).copy()
    return QtGui.QIcon(QtGui.QPixmap.fromImage(img))


class MaterialDialog(QtWidgets.QDialog):
    def __init__(self, doc, nodes, parent=None):
        super().__init__(parent)
        self.setWindowTitle(translate("MaterialDialog", "Materials"))
        self.setObjectName("materialDialog")
        self.setMinimumWidth(460)
        self.resize(480, 640)

        self._doc = doc
        self._nodes = list(nodes)
        self._finished = False
        self._selected = None
        self._lists = []
        # What Cancel puts back by hand when undo is off, where aborting restores nothing.
        self._parts = {sdf.Name: (sdf, sdf.FieldGraphJson) for sdf, _nid in self._nodes}
        self._made = []
        self._edited = {}        # object name -> (graph text, label) before its first edit
        self._current = node_material.stored_current_material()

        doc.openTransaction("Change material")      # one for the whole interaction

        outer = QtWidgets.QVBoxLayout(self)
        self._hint = QtWidgets.QLabel(
            "" if self._nodes else translate("MaterialDialog", "New shapes will use this material."))
        self._hint.setWordWrap(True)
        self._hint.setVisible(not self._nodes)
        outer.addWidget(self._hint)

        scroll = QtWidgets.QScrollArea()
        scroll.setObjectName("materialScroll")
        scroll.setWidgetResizable(True)
        body = QtWidgets.QWidget()
        self._body = QtWidgets.QVBoxLayout(body)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self._doc_group_widgets = []
        self._build_groups()

        row = QtWidgets.QHBoxLayout()
        self._new_btn = self._button("materialNew", translate("MaterialDialog", "New…"), self._new, QT_TRANSLATE_NOOP(
            "MaterialDialog",
            "Makes a new material in this document, starting from the selected one.\n"
            "Data views can't be the starting point."))
        self._edit_btn = self._button("materialEdit", translate("MaterialDialog", "Edit…"), self._edit, QT_TRANSLATE_NOOP(
            "MaterialDialog",
            "Changes the selected material's name, color, metallic and roughness.\n"
            "Every shape that uses it changes. Built-in materials can't be edited: use New."))
        self._remove_btn = self._button("materialRemove", translate("MaterialDialog", "Remove"), self._remove, QT_TRANSLATE_NOOP(
            "MaterialDialog",
            "Deletes the selected material from this document.\n"
            "Shapes that use it turn grey. Not available while undo is off."))
        self._graph_btn = self._button("materialGraph", translate("MaterialDialog", "Edit Graph"), self._open_graph, QT_TRANSLATE_NOOP(
            "MaterialDialog",
            "Keeps the changes made here, closes this window and opens the selected material's node graph.\n"
            "There you add pictures, noise and bumps, and place them on the shape.\n"
            "Built-in materials have no graph: use New first."))
        for b in (self._new_btn, self._edit_btn, self._graph_btn, self._remove_btn):
            row.addWidget(b)
        row.addStretch()
        outer.addLayout(row)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        self._select_value(self._shown_material())

    # ---- building -----------------------------------------------------------

    @staticmethod
    def _button(name, text, slot, tip):
        b = QtWidgets.QPushButton(text)
        b.setObjectName(name)
        b.setToolTip(rich_tooltip("MaterialDialog", tip))
        b.clicked.connect(lambda *_: slot())
        return b

    def _add_group(self, layout, key, title, entries):
        """`entries`: [(shown name, `material` param value, icon)]."""
        header = QtWidgets.QLabel("<b>%s</b>" % title)
        lst = QtWidgets.QListWidget()
        lst.setObjectName("materialGroup_" + key)
        lst.setViewMode(QtWidgets.QListView.IconMode)
        lst.setIconSize(QtCore.QSize(ICON, ICON))
        lst.setResizeMode(QtWidgets.QListView.Adjust)
        lst.setMovement(QtWidgets.QListView.Static)
        lst.setWrapping(True)
        lst.setSpacing(4)
        lst.setUniformItemSizes(True)
        lst.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        lst.itemClicked.connect(self._on_clicked)
        for label, value, icon in entries:
            item = QtWidgets.QListWidgetItem(icon, label)
            item.setData(QtCore.Qt.UserRole, value)
            item.setToolTip(label)
            lst.addItem(item)
        self._lists.append(lst)
        layout.addWidget(header)
        layout.addWidget(lst)
        return header, lst

    def _build_groups(self):
        titles = {"Lighting": translate("MaterialDialog", "Lighting"),
                  "Materials": translate("MaterialDialog", "Materials"),
                  "Data views": translate("MaterialDialog", "Data views")}
        self._doc_box = QtWidgets.QVBoxLayout()
        self._body.addLayout(self._doc_box)
        for key, names in BUILTIN_GROUPS:
            self._add_group(self._body, key, titles[key],
                            [(n, n, _icon(studio_light.render(n, ICON))) for n in names])
        for category, pictures in _library_pictures():
            self._add_group(self._body, "Library " + category,
                            translate("MaterialDialog", "Library: %s") % translate("MaterialDialog", category),
                            [(n, LIBRARY_PREFIX + n, _icon(rgba)) for n, rgba in pictures])
        self._body.addStretch()
        self._rebuild_document_group()

    def _rebuild_document_group(self):
        for w in self._doc_group_widgets:
            if w in self._lists:
                self._lists.remove(w)
            self._doc_box.removeWidget(w)
            w.setParent(None)
            w.deleteLater()
        self._doc_group_widgets = []
        own = materials(self._doc)
        if own:
            self._doc_group_widgets = list(self._add_group(
                self._doc_box, "This document", translate("MaterialDialog", "This document"),
                [(o.Label, material_ref(o), _icon(_picture(o)))
                 for o in own]))
        self._fit_lists()

    def _fit_lists(self):
        """Size every group to the rows Qt actually laid out, so none is clipped and
        none scrolls inside the outer scroll area."""
        for lst in self._lists:
            lst.doItemsLayout()
            n = lst.count()
            if not n:
                continue
            bottom = max(lst.visualItemRect(lst.item(i)).bottom() for i in range(n))
            lst.setFixedHeight(bottom + 14)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_lists()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_lists()
        QtCore.QTimer.singleShot(0, self._fit_lists)    # again once the layout has settled

    # ---- selection and live preview -----------------------------------------

    def _shown_material(self):
        """The material the first selected shape has, else the one new shapes get."""
        from freecad.fields.core.graph.modifier_access import _graph_of
        for sdf, nid in self._nodes:
            graph = _graph_of(sdf) or {}
            node = next((n for n in graph.get("nodes", ()) if n.get("id") == nid), None)
            if node is not None:
                return node_material.node_appearance(graph, node).name
        return node_material.current_material(self._doc)

    def _on_clicked(self, item):
        value = item.data(QtCore.Qt.UserRole)
        if value.startswith(LIBRARY_PREFIX):        # the shapes get a copy of the document's own
            had = {o.Name for o in materials(self._doc)}
            made = api.add_library_material(value[len(LIBRARY_PREFIX):], doc=self._doc)
            if made.Name not in had:
                self._made.append(made.Name)
                self._rebuild_document_group()
            value = material_ref(made)
        self._select_value(value)
        self._apply(value)

    def _apply(self, value):
        by_part = {}
        for sdf, nid in self._nodes:
            by_part.setdefault(sdf.Name, (sdf, []))[1].append(nid)
        for sdf, nids in by_part.values():
            api.set_material(sdf, nids, value, recompute=False)
        node_material.set_current_material(value, self._doc)

    def _select_value(self, value):
        self._selected = None
        for lst in self._lists:
            lst.clearSelection()
            for i in range(lst.count()):
                if lst.item(i).data(QtCore.Qt.UserRole) == value:
                    lst.setCurrentItem(lst.item(i))
                    self._selected = value
        own = material_object(self._doc, self._selected) is not None
        self._new_btn.setEnabled(own or self._selected in studio_light.MATERIALS)
        self._edit_btn.setEnabled(own)
        self._graph_btn.setEnabled(own)
        self._remove_btn.setEnabled(own and getattr(self._doc, "UndoMode", 0) != 0)

    # ---- the document's materials -------------------------------------------

    def _ask(self, obj, name):
        """MaterialEditor's values (name, color, metallic, roughness) starting from Material
        object `obj`, or from the selected built-in when `obj` is None. None when cancelled."""
        if obj is not None:
            params, wired = output_params(obj)
            start = material_preview(obj)
            color, metallic, roughness = tuple(params["color"][:3]), params["metallic"], params["roughness"]
        else:
            start, wired = studio_light.MATERIALS[self._selected], frozenset()
            color, metallic, roughness = studio_light.base_color_srgb(start), start.metallic, start.roughness
        editor = MaterialEditor(name, start, color, metallic, roughness, wired, parent=self,
                                picture=functools.partial(self._edited_picture, obj) if obj is not None else None)
        return editor.values() if editor.exec_() == QtWidgets.QDialog.Accepted else None

    @staticmethod
    def _edited_picture(obj, color, metallic, roughness, size):
        """Material `obj` as it would look with these on its Material Output, or None."""
        try:
            graph = with_output(json.loads(getattr(obj, GRAPH_PROPERTY)), color=color, metallic=metallic,
                                roughness=roughness)
        except ValueError:
            return None
        program, _error = material_program(SimpleNamespace(
            **{GRAPH_PROPERTY: json.dumps(graph), "Document": obj.Document}))
        return material_pictures.ball(program, size, keep=False) if program is not None else None

    def _new(self):
        obj = material_object(self._doc, self._selected)
        if obj is None and self._selected not in studio_light.MATERIALS:
            return
        values = self._ask(obj, obj.Label if obj is not None else self._selected.capitalize())
        if values is None:
            return
        name, color, metallic, roughness = values
        start = ({"graph": json.loads(getattr(obj, GRAPH_PROPERTY))} if obj is not None
                 else {"preset": self._selected})
        made = self._try(lambda: api.add_material(name or "Material", color=color, metallic=metallic,
                                                  roughness=roughness, doc=self._doc, **start))
        if made is None:
            return
        self._made.append(made.Name)
        self._rebuild_document_group()
        self._select_value(material_ref(made))
        self._apply(material_ref(made))

    def _edit(self):
        obj = material_object(self._doc, self._selected)
        if obj is None:
            return
        values = self._ask(obj, obj.Label)
        if values is None:
            return
        name, color, metallic, roughness = values
        self._edited.setdefault(obj.Name, (getattr(obj, GRAPH_PROPERTY), obj.Label))
        self._try(lambda: api.edit_material(obj, color=color, metallic=metallic, roughness=roughness, label=name))
        self._rebuild_document_group()
        self._select_value(material_ref(obj))

    def _open_graph(self):
        """OK, then the selected material's graph editor."""
        obj = material_object(self._doc, self._selected)
        if obj is None:
            return
        self.accept()
        from freecad.fields.core.gui.node_editor.field_graph_editor import open_field_graph_editor
        open_field_graph_editor(obj)

    def _try(self, action):
        """`action()`, or None after telling the user why it can't be done."""
        try:
            return action()
        except ValueError as e:
            show_warning_dialog(self, translate("MaterialDialog", "Materials"), str(e))
            return None

    def _remove(self):
        obj = material_object(self._doc, self._selected)
        if obj is None or getattr(self._doc, "UndoMode", 0) == 0:
            return
        if not show_question_dialog(
                self, translate("MaterialDialog", "Remove material"),
                translate("MaterialDialog", "Remove this material? Shapes that use it turn grey.")):
            return
        self._doc.removeObject(obj.Name)
        self._rebuild_document_group()
        self._select_value(None)

    # ---- finishing ----------------------------------------------------------

    def accept(self):
        self._finish(commit=True)
        super().accept()

    def reject(self):
        """Cancel, Esc and the close button all arrive here."""
        self._finish(commit=False)
        super().reject()

    def _finish(self, commit):
        """Close the transaction; on Cancel, also put back what aborting it did not."""
        if self._finished:
            return
        self._finished = True
        if commit:
            self._doc.commitTransaction()
        else:
            self._doc.abortTransaction()
            node_material.store_current_material(self._current)
            for name, (text, label) in self._edited.items():
                obj = self._doc.getObject(name)
                if obj is not None and name not in self._made:
                    if getattr(obj, GRAPH_PROPERTY) != text:
                        setattr(obj, GRAPH_PROPERTY, text)
                    if obj.Label != label:
                        obj.Label = label
            for sdf, text in self._parts.values():
                if sdf.FieldGraphJson != text:
                    sdf.FieldGraphJson = text
            for name in self._made:
                if self._doc.getObject(name) is not None:
                    self._doc.removeObject(name)
        try:
            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
            FldSceneVoxelRenderer.get_instance().refresh_appearance()
        except Exception as e:
            fld_logger.warn(f"MaterialDialog: renderer refresh failed: {e}")
