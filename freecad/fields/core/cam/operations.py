# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/operations.py

One CNC operation from a field: its starting values, its toolpath, its gouge check, and its
objects in the document (Job, tool controller, operation). The CNC panel and `freecad.fields.api`
both work through here. Depths are world Z in mm, feeds mm/min.
"""

import FreeCAD

from freecad.fields.core.cam import tool_library as tl
from freecad.fields.core.cam.bit_profile import BitProfile

#: kind -> (operation label, shape types its tool may have, FreeCAD's feeds-and-speeds op type)
KINDS = {
    "cleanout": ("Cleanout", tl.CLEANOUT_SHAPE_TYPES, "pocket"),
    "smoothing": ("Smoothing", tl.SMOOTHING_SHAPE_TYPES, "surface_finish"),
    "profile": ("Profile", tl.PROFILE_SHAPE_TYPES, "profile"),
    "flowline": ("Flowline", tl.SMOOTHING_SHAPE_TYPES, "surface_finish"),
}


def part_box(field):
    """(min corner, max corner) the material really reaches. Not `field.bounding_box()`: that one may
    be padded for the renderer (a sphere's by 0.5 mm), and the bit would cut below the part."""
    from freecad.fields.core.sdf.sdf_measure import measure
    box = measure(field).bbox
    return box if box is not None else field.bounding_box()


def heights_of(box) -> dict:
    """Starting depths from the `part_box`: its top, its bottom, and the two travel heights."""
    lo, hi = box
    return {"start_depth": float(hi.z), "final_depth": float(lo.z),
            "safe_z": float(hi.z) + 3.0, "clearance_z": float(hi.z) + 10.0}


def stock_box(box, params):
    """(min corner, max corner) of the stock: the `part_box` in X and Y grown by `stock_margin`,
    from `final_depth` up to `start_depth`."""
    lo, hi = box
    m = float(params.get("stock_margin", 0.0))
    return (FreeCAD.Vector(lo.x - m, lo.y - m, float(params["final_depth"])),
            FreeCAD.Vector(hi.x + m, hi.y + m, float(params["start_depth"])))


def default_tool(kind) -> tl.ToolSpec:
    """The first tool of the CAM library that suits `kind`, else a built-in one. A tool of the
    preferred shape (flat for cleanout, ball for the finishing kinds) wins over the others."""
    preferred = KINDS[kind][1][0]
    for shapes in ((preferred,), KINDS[kind][1]):
        bits = tl.list_cam_toolbits(shapes)
        if bits:
            return bits[0]
    return tl.default_cleanout_tool() if preferred == "Endmill" else tl.default_smoothing_tool()


def tool_params(kind, spec, scallop_height=0.02) -> dict:
    """The step values a tool starts with: 45% of the diameter across and half of it down for
    cleanout; the step-over that leaves `scallop_height` for smoothing."""
    from freecad.fields.core.cam.smoothing import SmoothingParams
    d = spec.diameter_mm
    down = 0.5 * d
    if spec.cutting_edge_height_mm > 0.0:
        down = min(down, spec.cutting_edge_height_mm)
    if kind == "cleanout":
        return {"step_over": 0.45 * d, "step_down": down, "stock_to_leave": 0.5}
    if kind == "smoothing":
        over = SmoothingParams(0.0, -1.0, scallop_height=scallop_height).resolved_step_over(spec.profile)
        return {"step_over": over, "stock_to_leave": 0.0}
    return {"step_over": 1.0, "step_down": down, "stock_to_leave": 0.0}


def make_path(kind, field, box, spec, params, progress=None):
    """The `Path.Path` of one operation, or None when `progress(done, total)` returned False.
    `box` is the field's `part_box`.

    `params` needs `start_depth`, `final_depth`, `clearance_z`, `feed_rate`, `plunge_feed`,
    `step_over` and, but for smoothing, `step_down`; the rest has defaults.

    Raises:
        ValueError: an unknown `kind`, or values the operation refuses.
    """
    p = params
    lo, hi = stock_box(box, p)
    bounds = (lo.x, lo.y, hi.x, hi.y)
    common = dict(z_top=float(p["start_depth"]), z_floor=float(p["final_depth"]),
                  clearance_z=float(p["clearance_z"]), feed_rate=float(p["feed_rate"]),
                  plunge_feed=float(p["plunge_feed"]))
    if "tolerance" in p:
        common["tolerance"] = float(p["tolerance"])
    if kind == "cleanout":
        from freecad.fields.core.cam.cleanout import CleanoutParams, cleanout_path
        return cleanout_path(field, spec.profile, CleanoutParams(
            step_over=float(p["step_over"]), step_down=float(p["step_down"]),
            stock_to_leave=float(p.get("stock_to_leave", 0.5)),
            pattern=p.get("pattern", "offset"), cut_direction=p.get("cut_direction", "climb"),
            ramp_angle_deg=float(p.get("ramp_angle", 3.0)),
            ramp_feed=0.5 * (float(p["feed_rate"]) + float(p["plunge_feed"])),
            stock_bounds=bounds, **common), progress=progress)
    if kind == "smoothing":
        from freecad.fields.core.cam.smoothing import SmoothingParams, smoothing_path
        if common["z_floor"] >= common["z_top"]:
            raise ValueError("Final Depth must be below Start Depth")
        return smoothing_path(field, spec.profile, SmoothingParams(
            step_over=float(p["step_over"]), scallop_height=float(p.get("scallop_height", 0.02)),
            raster_angle_deg=float(p.get("raster_angle", 0.0)), cut_mode=p.get("cut_mode", "zigzag"),
            boundary_mode=p.get("boundary", "silhouette"),
            stock_to_leave=float(p.get("stock_to_leave", 0.0)),
            cross_pass=bool(p.get("cross_pass", True)), bounds=bounds, **common), progress=progress)
    if kind in ("profile", "flowline"):
        from freecad.fields.core.sdf.sdf_cam import build_cam_path, flowline_paths
        build = build_cam_path if kind == "profile" else flowline_paths
        return build(field, {**p, "tool_radius": spec.profile.radius})
    raise ValueError(f"unknown CNC operation {kind!r}; expected one of {tuple(KINDS)}")


def gouges(kind, field, path, spec, params, progress=None):
    """Where `path` cuts into the part: the entries of the gouge checker for `kind`; [] is clean, None
    when `progress` cancelled it."""
    tolerance = float(params.get("tolerance", 0.1))
    if kind in ("cleanout", "smoothing"):
        from freecad.fields.core.cam.gouge_check import detect_gouges_profile
        return detect_gouges_profile(field, path, spec.profile, tolerance=tolerance, progress=progress,
                                     stock_to_leave=float(params.get("stock_to_leave", 0.0)))
    from freecad.fields.core.sdf.sdf_cam import detect_gouges
    return detect_gouges(field, path, spec.profile.radius, tolerance=tolerance)


def add_to_document(doc, kind, box, path, spec, params, sdf=None, node_id="", job=None):
    """(Job or None, operation): put `path` into `job`, or into a new CAM Job with box stock, with a
    tool controller for `spec`, as one "Generate CNC <Kind>" undo step (joining an open one)."""
    from freecad.fields.core.cam import job_bridge as jb
    from freecad.fields.core.graph.modifier_access import _open_unless_active

    label = KINDS[kind][0]
    owns = _open_unless_active(doc, f"Generate CNC {label}")
    try:
        feed, plunge = float(params["feed_rate"]), float(params["plunge_feed"])
        lo, hi = stock_box(box, params)
        job = jb.ensure_cam_job(doc, lo, hi, job=job)
        tc = jb.ensure_tool_controller(doc, job, spec, feed, plunge, 0.5 * (feed + plunge),
                                       float(params.get("spindle_rpm", 0.0)))
        op = jb.add_cam_operation(doc, label, kind, path, sdf_obj=sdf, node_id=node_id or "",
                                  job=job, tool_controller=tc)
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    return job, op


def as_tool_spec(tool, kind, tool_diameter=None) -> tl.ToolSpec:
    """`tool` as a ToolSpec: one already, a `BitProfile`, a FreeCAD ToolBit, or None for a
    built-in tool of `tool_diameter` mm (its usual size when None)."""
    if isinstance(tool, tl.ToolSpec):
        return tool
    if isinstance(tool, BitProfile):
        shape = {"flat": "Endmill", "ball": "Ballend", "bullnose": "Bullnose", "vbit": "VBit",
                 "tapered_ball": "TaperedBallNose"}[tool.kind]
        d = 2.0 * tool.radius
        return tl.ToolSpec(tool_id=f"{tool.kind}_{d:.3f}", label=f"{d:g} mm {shape}", summary="",
                           shape_type=shape, profile=tool, diameter_mm=d,
                           cutting_edge_height_mm=tool.cutting_edge_height)
    if tool is not None:
        return tl.tool_spec_from_toolbit(tool)
    make = tl.default_cleanout_tool if kind == "cleanout" else tl.default_smoothing_tool
    return make() if tool_diameter is None else make(float(tool_diameter))


def run(kind, field, spec, params) -> tuple:
    """(path, part box, full params): `make_path` with every value `params` leaves out filled in: depths from
    the part, steps from the tool, feeds from FreeCAD's suggestion or 600 / 150 mm/min."""
    fs = tl.suggest_feeds_speeds(spec, KINDS[kind][2])
    box = part_box(field)
    full = {"feed_rate": fs.horiz_feed_mm_min or 600.0, "plunge_feed": fs.vert_feed_mm_min or 150.0,
            "spindle_rpm": fs.spindle_rpm or 0.0, **heights_of(box),
            **tool_params(kind, spec, params.get("scallop_height", 0.02)), **params}
    return make_path(kind, field, box, spec, full), box, full
