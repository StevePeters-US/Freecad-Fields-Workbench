# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""commands/cmd_sdf_import.py

Convert an arbitrary FreeCAD CSG or B-Rep shape to an SDF part.
"""
import FreeCAD
import FreeCADGui
from PySide import QtCore
from freecad.fields.core import fld_logger
from freecad.fields.core.fld_experimental import experimental_command


class CommandFldConvertShapeToSdf:
    """Convert a Part / PartDesign / CSG shape into a Fields SDF object."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap': 'Fields_ConvertShapeToSdf',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Convert B-Rep / CSG to SDF'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Converts each selected Part, PartDesign or boolean shape into its own SDF object.\nSelect one or more shapes.")),
        }

    def IsActive(self):
        if FreeCAD.ActiveDocument is None:
            return False
        sel = FreeCADGui.Selection.getSelection()
        if not sel:
            return False
        return any(hasattr(obj, 'Shape') or hasattr(obj, 'Base') or hasattr(obj, 'Shapes') for obj in sel)

    def Activated(self):
        sel = FreeCADGui.Selection.getSelection()
        if not sel:
            fld_logger.error('Convert to SDF: Please select at least one Part or CSG object.')
            return
        doc = FreeCAD.ActiveDocument
        if not doc:
            return

        def action():
            try:
                import_shapes(doc, sel)
            except Exception as e:
                fld_logger.error(f'Convert to SDF failed: {e}')

        QtCore.QTimer.singleShot(0, action)


def import_shapes(doc, objs):
    """Import each of `objs` into `doc` as an SDF part of its own, in one
    "Convert Shape to SDF" undo step, and hide each source that converted. A shape that cannot be converted is logged and skipped.
    When none converts, the step is aborted and nothing changes. Returns [(part, import node id)],
    in `objs` order.
    """
    from freecad.fields import api
    added = []
    doc.openTransaction('Convert Shape to SDF')
    try:
        for obj in objs:
            label = getattr(obj, 'Label', obj.Name)
            try:
                sdf, iid = api.convert_shape_to_sdf(obj, doc=doc, recompute=False)
            except ValueError as e:
                fld_logger.warn(f"Convert to SDF: skipped '{label}': {e}")
                continue
            added.append((sdf, iid))
            if getattr(obj, 'ViewObject', None) is not None:
                obj.ViewObject.Visibility = False
    except Exception:
        doc.abortTransaction()
        raise
    if not added:
        doc.abortTransaction()
        return []
    doc.commitTransaction()
    doc.recompute([sdf for sdf, _iid in added])
    from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
    for sdf, _iid in added:
        apply_shaded_display_mode(sdf)
    fld_logger.info(f'Convert to SDF: imported {len(added)} shape(s).')
    return added


FreeCADGui.addCommand('Fields_ConvertShapeToSdf', experimental_command('Fields_ConvertShapeToSdf', CommandFldConvertShapeToSdf()))

