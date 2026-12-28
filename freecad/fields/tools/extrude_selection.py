# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Which Extrude the selection asks for (the selection decides)."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ExtrudePick:
    """What Fields_Extrude builds. mode is "linear" or "sweep"."""
    mode: str
    profile_curve: object = None   # extruded straight (linear), or swept as a "Curve" profile
    path_curve: object = None      # the sweep path
    section: tuple = None          # (SDF part, node id) swept as a "Section" profile


def classify_extrude_selection(objects, section):
    """The ExtrudePick for the selected `objects` (selection order) and the selected SDF node
    `section` ((part, node id) or None). A "curve" is a curve object or a 2D shape; a shape
    with several loops can only be extruded straight:

    - one closed curve, no section: straight (linear) extrude of it;
    - one open curve, no section: sweep along it with the panel's rectangle or circle;
    - one curve and a section: sweep the section along the curve;
    - two curves, no section: sweep the closed one along the other; when exactly one is open
      it is the path; when both are closed the first selected is the profile.

    Raises:
        ValueError: with the message to show, for any other selection.
    """
    from freecad.fields.core.graph.curve_access import is_curve_source, source_loops
    curves = [o for o in objects if is_curve_source(o)]
    if not curves:
        raise ValueError("Extrude: select a closed curve to extrude, "
                         "or a path curve with a profile.")
    if len(curves) > 2:
        raise ValueError("Extrude: select at most two curves: a profile and a path.")
    loops = [source_loops(c) for c in curves]
    closed = [all_closed for _, all_closed in loops]
    several = any(count > 1 for count, _ in loops)
    if len(curves) == 1:
        if section is None and closed[0]:
            return ExtrudePick("linear", profile_curve=curves[0])
        if several:
            if section is None:
                raise ValueError("Extrude: every loop of the shape must be closed. For text, "
                                 "use an outline (TrueType) font.")
            raise ValueError("Extrude: a sweep needs a shape with one loop.")
        if section is not None:
            return ExtrudePick("sweep", path_curve=curves[0], section=section)
        return ExtrudePick("sweep", path_curve=curves[0])
    if several:
        raise ValueError("Extrude: a sweep needs a shape with one loop.")
    if section is not None:
        raise ValueError("Extrude: select a profile curve or a shape to sweep, not both.")
    if not any(closed):
        raise ValueError("Extrude: the profile curve must be closed.")
    if closed[1] and not closed[0]:
        return ExtrudePick("sweep", profile_curve=curves[1], path_curve=curves[0])
    return ExtrudePick("sweep", profile_curve=curves[0], path_curve=curves[1])
