# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.input.edge_picking

Pick the polyline nearest the cursor on screen (the cage reuses it). Pure:
the caller supplies world -> screen projection and, optionally, a visibility test, so this
module needs no view and tests need no FreeCAD GUI.
"""
import math

EDGE_PICK_PX = 8.0      # the handle-radius convention (tool_mixins._compute_handle_radius)


def _segment_distance(p, a, b):
    """(pixel distance, t): from screen point `p` to the segment a-b, and the parameter
    t in [0, 1] of the closest point on it (0 at `a`)."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        t = 0.0
    else:
        t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / length2))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(p[0] - cx, p[1] - cy), t


def nearest_polyline(polylines, to_screen, cursor, tol_px=EDGE_PICK_PX, visible=None):
    """The polyline nearest `cursor` on screen, within `tol_px` pixels.

    polylines: sequence of polylines, each a sequence of >= 2 world points (3-sequences or
        Vectors).
    to_screen: world point -> (x, y) pixels, or None when it can't be projected (behind a
        perspective camera); a segment with an unprojectable end is skipped.
    cursor: (x, y) in the same pixels.
    visible: world point -> bool, or None (everything visible). Any visible polyline within
        the tolerance beats every hidden one; among equals, the nearest wins, and on a tie
        the lower index.

    Returns (index, pixel distance, world point) for the winner, the world point being the
    closest point on its nearest segment (interpolated linearly in world space), or None.
    """
    best = {True: None, False: None}
    for index, poly in enumerate(polylines):
        pts = [(float(p[0]), float(p[1]), float(p[2])) for p in poly]
        scr = [to_screen(p) for p in pts]
        cand = None
        for k in range(len(pts) - 1):
            a, b = scr[k], scr[k + 1]
            if a is None or b is None:
                continue
            d, t = _segment_distance(cursor, a, b)
            if cand is None or d < cand[0]:
                pa, pb = pts[k], pts[k + 1]
                cand = (d, tuple(pa[i] + t * (pb[i] - pa[i]) for i in range(3)))
        if cand is None or cand[0] > tol_px:
            continue
        seen = True if visible is None else bool(visible(cand[1]))
        if best[seen] is None or cand[0] < best[seen][1]:
            best[seen] = (index, cand[0], cand[1])
    return best[True] if best[True] is not None else best[False]
