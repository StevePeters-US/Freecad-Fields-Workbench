# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import json
import FreeCAD
import FreeCADGui
from PySide import QtCore
from freecad.fields.core import fld_logger
from freecad.fields.core.objects import fld_object
from freecad.fields.core.graph.cage_access import (
    cage_params_from_field, node_cage_curves, write_node_cage_curves, add_cage_to_part)
from freecad.fields.core.sdf.sdf.cage import SdfCageField
from freecad.fields.core.objects.fld_curve_fill_geometry import (
    patch_specs_from_splines, is_cage_member)
from freecad.fields.commands.cmd_cage import _refuse


_WHAT_TO_SELECT = ("Select Fills, closed curves of 3 or 4 segments, or open curves "
                   "that join end to end.")


def cage_members(sel=None, skip=None):
    """(curves, fills) from the current selection: the curves a cage takes, and the Fills whose
    curves are among them, as [(SDF part, node id)]. Each Fill is usually a part of its own, so
    they may span parts, and a part picked whole counts when it holds nothing but Fills. The
    selected node `skip`, a (part, node id), is passed over: it neither raises nor counts.
    Raises:
        ValueError: when selection holds a non-Fill node, a Fill with gone curve,
            or an object that is not a curve (excluding SDF part).
    """
    from freecad.fields.core.input.fld_tool_manager import selected_nodes_by_part, selected_parts
    from freecad.fields.core.graph.fill_access import node_fill, node_fill_curve
    from freecad.fields.core.graph.modifier_access import is_graph_object

    curves = []
    fills = []

    hits = selected_nodes_by_part() + [
        (p, ids) for p in selected_parts() for ids in [_only_fills(p)] if ids]
    for sdf, node_ids in hits:
        for nid in node_ids:
            if skip is not None and sdf is skip[0] and nid == skip[1]:
                continue
            if node_fill(sdf, nid) is None:
                raise ValueError(f"selected node '{nid}' is not a Fill")
            c = node_fill_curve(sdf, nid)
            if c is None:
                raise ValueError(f"Fill node '{nid}' has no curve")
            if not any(getattr(c, "Name", None) == getattr(existing, "Name", None) for existing in curves):
                curves.append(c)
            if (sdf, nid) not in fills:
                fills.append((sdf, nid))

    selection = FreeCADGui.Selection.getSelection() if sel is None else sel
    for obj in (selection or []):
        if is_graph_object(obj):
            continue
        if not is_cage_member(obj):
            raise ValueError(f"selected object '{getattr(obj, 'Label', obj)}' is not a curve")
        if not any(getattr(obj, "Name", None) == getattr(existing, "Name", None) for existing in curves):
            curves.append(obj)

    return curves, fills


def _only_fills(part):
    """The Fill ids of `part` when every branch of it is a bare Fill, else []."""
    from freecad.fields.core.graph.branch_graph import root_branches
    from freecad.fields.core.graph.fill_access import node_fill
    ids = root_branches(json.loads(part.FieldGraphJson or "{}")) or []
    return ids if all(node_fill(part, i) is not None for i in ids) else []


def _refuse_fills(fills):
    """True, and the user is told why, when one of `fills` can't be taken out of its part."""
    from freecad.fields.core.graph.branch_graph import remove_branch
    graphs = {}
    for sdf, fid in fills:
        try:
            graphs[sdf.Name] = remove_branch(graphs.get(sdf.Name) or json.loads(sdf.FieldGraphJson), fid)
        except ValueError as e:
            _refuse(f"cannot remove Fill node '{fid}': {e}")
            return True
    return False


def _take_fills(fills, keep, delete_empty=True):
    """Remove `fills` from their parts, then, with `delete_empty`, each part other than `keep`
    that this left empty. The caller owns the transaction."""
    from freecad.fields import api
    from freecad.fields.core.graph.branch_graph import remove_branch, root_branches
    from freecad.fields.core.graph.sdf_parts import remove_part
    parts = []
    for sdf, fid in fills:
        api._write_graph(sdf, remove_branch(json.loads(sdf.FieldGraphJson), fid))
        if sdf not in parts:
            parts.append(sdf)
    for sdf in parts:
        if delete_empty and sdf is not keep and root_branches(json.loads(sdf.FieldGraphJson)) == []:
            remove_part(sdf)


def _set_visible(objects, on):
    """Set Visibility on each object that has a ViewObject."""
    for obj in objects:
        vo = getattr(obj, "ViewObject", None)
        if vo:
            vo.Visibility = on


def _hide_inputs(curves):
    """Hide the `curves` a cage reads, unless cage X-ray is on.

    With X-ray on the cage net draws through its inputs, so they are left
    visible.
    """
    from freecad.fields.core.fld_settings import get_cage_xray
    if not get_cage_xray():
        _set_visible(list(curves), False)


def add_to_cage(sdf, cage_id, curves, fills=()):
    """Safely adds member curves and removes the consumed `fills`, [(part, node id)], in one
    transaction."""
    doc = getattr(sdf, "Document", None)
    if not doc:
        return

    def action():
        if _refuse_fills(fills):
            return
        try:
            doc.openTransaction("Add to Cage")
            current = node_cage_curves(sdf, cage_id)
            current_names = {getattr(c, "Name", None) for c in current}
            new_curves = [c for c in curves if getattr(c, "Name", None) not in current_names]
            all_curves = list(current) + new_curves
            write_node_cage_curves(sdf, cage_id, all_curves)

            _take_fills(fills, keep=sdf)
            _hide_inputs(new_curves)
            doc.commitTransaction()
            doc.recompute()
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Add to Cage failed: {e}")

    QtCore.QTimer.singleShot(0, action)


def remove_from_cage(sdf, cage_id, curves):
    """Safely removes member curves from an existing cage node."""
    doc = getattr(sdf, "Document", None)
    if not doc:
        return

    def action():
        current = node_cage_curves(sdf, cage_id)
        gone_names = {getattr(c, "Name", None) for c in curves}
        remaining = [c for c in current if getattr(c, "Name", None) not in gone_names]
        if not remaining:
            _refuse("cannot remove every curve: a Cage needs at least one")
            return
        try:
            doc.openTransaction("Remove from Cage")
            write_node_cage_curves(sdf, cage_id, remaining)
            _set_visible(curves, True)
            doc.commitTransaction()
            doc.recompute()
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Remove from Cage failed: {e}")

    QtCore.QTimer.singleShot(0, action)


class CommandFldCageFromSurfaces:
    """Command to build a cage from selected surface patches and curve loops."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap': 'SDF_Cage', # Reuse the cage icon
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Cage from Surfaces'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Builds an editable cage from the selected Fills and curves.\nSelect Fills, closed curves (3 or 4 segments) or open curves that join end to end.\nA Fill's tension is not carried: each face is a Coons patch of the boundary.")),
        }

    def IsActive(self):
        if FreeCAD.ActiveDocument is None:
            return False
        try:
            return len(cage_members()[0]) >= 1
        except Exception:
            return False

    def Activated(self):
        try:
            curves, fills = cage_members()
        except ValueError as e:
            _refuse(f"Cage from Surfaces: {e}. Select only Fills and curves.",
                    "Cage from Surfaces")
            return
        if not curves:
            return

        target = fills[0][0] if fills else None   # the first Fill's part becomes the cage's

        def action():
            doc = FreeCAD.activeDocument()
            if not doc:
                return

            from freecad.fields.core.graph.curve_access import curve_spline
            if _refuse_fills(fills):      # before anything is written
                return

            try:
                # 1. Build initial field from the curves
                patch_specs = patch_specs_from_splines([curve_spline(c) for c in curves])
                if not patch_specs:
                    _refuse("Cage from Surfaces: no face could be made. " + _WHAT_TO_SELECT,
                            "Cage from Surfaces")
                    return

                # Build welded cage field
                cage = SdfCageField.from_patches(patch_specs, sign_mode="winding")
            except Exception as e:
                _refuse(f"Cage from Surfaces: {e}. " + _WHAT_TO_SELECT, "Cage from Surfaces")
                return

            transaction_open = False
            # Cancel in the editor this opens undoes back to here: the cage, the new part when
            # there was none, and the consumed Fills (None when the document keeps no undo).
            from freecad.fields.tools.fld_base import undo_base_of, restore_without_undo
            undo_base = undo_base_of(doc)
            touched = []
            for p, _fid in fills:
                if p not in touched:
                    touched.append(p)
            restore_graph = [restore_without_undo(doc, p) for p in (touched or [None])]
            shown = [c for c in curves if getattr(c, "ViewObject", None) and c.ViewObject.Visibility]

            def restore():
                for put_back in restore_graph:
                    put_back()
                _set_visible(shown, True)

            try:
                doc.openTransaction("Cage from Surfaces")
                transaction_open = True

                params = cage_params_from_field(cage)
                params["sign_mode"] = "winding"
                target_sdf, cid = add_cage_to_part(doc, params, curves, part=target)

                # With no undo a deleted part could not come back on Cancel: it stays, empty.
                _take_fills(fills, keep=target_sdf, delete_empty=undo_base is not None)

                _hide_inputs(curves)
                doc.commitTransaction()
                transaction_open = False

                target_sdf.Document.recompute([target_sdf])
                from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
                apply_shaded_display_mode(target_sdf)

                FreeCADGui.Selection.clearSelection()
                FreeCADGui.Selection.addSelection(doc.Name, target_sdf.Name, cid)

                def start_edit():
                    from freecad.fields.tools.cage_tool import CageEditTool
                    tool = CageEditTool()
                    tool._undo_fallback = restore if undo_base is None else None
                    tool.edit_object(target_sdf, node_id=cid, select_node=cid,
                                     undo_base=undo_base)

                QtCore.QTimer.singleShot(0, start_edit)

            except Exception as e:
                if transaction_open:
                    doc.abortTransaction()
                fld_logger.error(f"Assemble Solid error: {e}")

        QtCore.QTimer.singleShot(0, action)


FreeCADGui.addCommand('Fields_CageFromSurfaces', CommandFldCageFromSurfaces())
