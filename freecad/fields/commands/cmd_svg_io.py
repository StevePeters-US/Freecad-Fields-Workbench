# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""FreeCAD commands for 2D SVG import/export."""

from __future__ import annotations

import os

import FreeCAD
import FreeCADGui
from PySide import QtWidgets

from freecad.fields import ICONS_DIR, api
from freecad.fields.commands.cmd_curve_sdf import show_refusal
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.io import svg_io
from freecad.fields.core.workplane_layer_stack import current_frame
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip


class CmdFieldsSVGImport:
    """Import an SVG file as 2D shapes, one per layer, on the current work plane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "SVGImport.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Import SVG…"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Imports an SVG file as 2D shapes, one per layer.\n"
                "They go on the current work plane, or on XY when there is none.\n"
                "Text must be converted to paths first.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            None,
            "Import SVG",
            "",
            "SVG Files (*.svg);;All Files (*)",
        )
        if not path:
            return
        doc = FreeCAD.ActiveDocument
        frame = current_frame(doc)
        try:
            with doc_step(doc, "Import SVG"):
                shapes = api.import_svg(path, placement=None if frame is None else frame.placement(),
                                        doc=doc, recompute=False)
        except (ValueError, OSError) as exc:
            show_refusal(f"Import SVG: {exc}")
            return
        doc.recompute()
        fld_logger.info(f"[Fields_SVGImport] {len(shapes)} 2D shape(s) from {path}")
        FreeCADGui.Selection.clearSelection()
        for shape in shapes:
            FreeCADGui.Selection.addSelection(shape)


class CmdFieldsSVGExport:
    """Export selected 2D/Part shapes to an SVG file."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "SVGExport.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Export SVG…"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Exports the selected 2D shapes to an SVG file.\nSelect one or more shapes.")),
        }

    def IsActive(self):
        return (
            FreeCAD.ActiveDocument is not None
            and bool(FreeCADGui.Selection.getSelection())
        )

    def Activated(self):
        sel = FreeCADGui.Selection.getSelection()
        if not sel:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            None,
            "Export SVG",
            "",
            "SVG Files (*.svg)",
        )
        if not path:
            return
        try:
            layers = [(obj.Label, [getattr(obj, "Shape", None)]) for obj in sel]
            svg_io.export_shapes_to_svg(layers, path)
            fld_logger.info(f"[Fields_SVGExport] Exported {len(sel)} object(s) to {path}")
        except Exception:
            fld_logger.exception(f"[Fields_SVGExport] Failed to export {path}")


FreeCADGui.addCommand("Fields_SVGImport", CmdFieldsSVGImport())
FreeCADGui.addCommand("Fields_SVGExport", CmdFieldsSVGExport())
