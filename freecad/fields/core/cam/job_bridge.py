# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/job_bridge.py

FreeCAD 26.3 CAM Job, Stock, ToolController, and persistent Path::FeaturePython
operation builder for Fields SDF CNC toolpaths.

Unit contract:
  - User-facing parameters and ToolSpec suggestions are in `mm/min` and `rpm`.
  - FreeCAD `Path.Command` F parameters and `ToolController.HorizFeed`/`VertFeed`
    are stored in `mm/s` (`mm_per_min / 60.0`), matching FreeCAD `CAM_Post` and
    `getCycleTimeEstimate`.
"""

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.cam.tool_library import ToolSpec

# Shape ids for the specs that carry no library toolbit (the built-in defaults).
_BUILTIN_SHAPE_IDS = {"flat": "endmill", "ball": "ballend"}


def mm_min_to_path_f(feed_mm_per_min: float) -> float:
    """Convert a user feed rate in mm/min to FreeCAD Path.Command's internal mm/s."""
    return float(feed_mm_per_min) / 60.0


def export_cam_gcode(path, filepath: str) -> None:
    """Export a Path.Path (with internal F in mm/s) to metric G21 G-code (F in mm/min)."""
    commands = path.Commands if hasattr(path, "Commands") else list(path)
    lines = ["G21 ; Millimeters", "G90 ; Absolute positioning"]
    for cmd in commands:
        name = cmd.Name
        if not name:
            continue
        if name.startswith("("):
            lines.append(name)
            continue
        parts = [name]
        params = cmd.Parameters
        for key in ("X", "Y", "Z", "I", "J", "K"):
            if key in params:
                parts.append(f"{key}{float(params[key]):.4f}")
        if "F" in params:
            parts.append(f"F{float(params['F']) * 60.0:.1f}")
        lines.append(" ".join(parts))
    lines.append("M30 ; End of program")
    with open(filepath, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


class FieldsCamOpProxy:
    """App proxy for a Fields CNC operation (`Path::FeaturePython`) inside a CAM Job."""

    def __init__(self, obj):
        obj.Proxy = self
        self._ensure_properties(obj)

    def _ensure_properties(self, obj):
        props = set(getattr(obj, "PropertiesList", ()))
        if "Active" not in props:
            obj.addProperty("App::PropertyBool", "Active", "Base", "Enable operation in Job output")
            obj.Active = True
        if "Comment" not in props:
            obj.addProperty("App::PropertyString", "Comment", "Base", "Operation notes")
        if "CycleTime" not in props:
            obj.addProperty("App::PropertyString", "CycleTime", "Base", "Estimated cycle time")
        if "ToolController" not in props:
            obj.addProperty("App::PropertyLink", "ToolController", "Tool", "Active ToolController")
        if "CoolantMode" not in props:
            obj.addProperty("App::PropertyEnumeration", "CoolantMode", "Tool", "Coolant mode")
            obj.CoolantMode = ["None", "Flood", "Mist"]
            obj.CoolantMode = "None"
        if "SourceObject" not in props:
            obj.addProperty("App::PropertyLink", "SourceObject", "Fields CAM", "Target SDF object")
        if "SourceNodeId" not in props:
            obj.addProperty("App::PropertyString", "SourceNodeId", "Fields CAM", "Target branch node id")
        if "OperationKind" not in props:
            obj.addProperty("App::PropertyString", "OperationKind", "Fields CAM",
                            "cleanout | smoothing | profile")

    def execute(self, obj):
        # The stored path is the only copy, so a recompute must not clear it. The
        # post processor already skips operations whose Active is False.
        pass

    def onDocumentRestored(self, obj):
        obj.Proxy = self
        self._ensure_properties(obj)

    def dumps(self):
        return None

    def loads(self, _state):
        return None


def list_document_jobs(doc) -> list:
    """Return existing CAM Job objects in `doc`."""
    if doc is None:
        return []
    out = []
    for obj in getattr(doc, "Objects", ()):
        proxy = getattr(obj, "Proxy", None)
        if (proxy is not None and proxy.__class__.__name__ == "ObjectJob") or (
            hasattr(obj, "Operations") and hasattr(obj, "Tools") and hasattr(obj, "Stock")
        ):
            out.append(obj)
    return out


def _activate(doc) -> None:
    """FreeCAD's Job, Stock and ToolController factories build into ActiveDocument."""
    active = FreeCAD.ActiveDocument
    if active is None or active.Name != doc.Name:
        FreeCAD.setActiveDocument(doc.Name)


def ensure_cam_job(doc, stock_min: FreeCAD.Vector, stock_max: FreeCAD.Vector, job=None,
                   label="Job"):
    """Return `job` if given, else create a FreeCAD 26.3 CAM Job with box Stock `[stock_min, stock_max]`.

    `label` must start with "Job": FreeCAD's CAM commands (the simulator, the post) find jobs by that Name.

    Returns None when FreeCAD's `Path.Main.Job` module is not available (e.g. headless mock).
    """
    if job is not None:
        return job
    try:
        import Path.Main.Job as PathJob
        import Path.Main.Stock as PathStock
    except ImportError as e:
        fld_logger.debug(f"[CAM] Path.Main.Job unavailable; using standalone Path::FeaturePython: {e}")
        return None

    _activate(doc)
    # Not PathJob.Create: it reads base[0], so it cannot make a Job with no model.
    new_job = doc.addObject("Path::FeaturePython", label)
    new_job.addExtension("App::GroupExtensionPython")
    PathJob.ObjectJob(new_job, [])
    new_job.Label = label
    # FreeCAD starts a Job with a 5 mm bit of its own; this one gets the tools its operations use.
    tools = getattr(new_job, "Tools", None)
    for tc in list(getattr(tools, "Group", ()) or ()):
        tc.Proxy.onDelete(tc)       # its bit goes with it
        doc.removeObject(tc.Name)
    old_stock = getattr(new_job, "Stock", None)
    extent = FreeCAD.Vector(
        max(1.0, float(stock_max.x - stock_min.x)),
        max(1.0, float(stock_max.y - stock_min.y)),
        max(1.0, float(stock_max.z - stock_min.z)),
    )
    placement = FreeCAD.Placement(stock_min, FreeCAD.Rotation())
    new_job.Stock = PathStock.CreateBox(new_job, extent=extent, placement=placement)
    if old_stock is not None and old_stock != new_job.Stock and old_stock in doc.Objects:
        doc.removeObject(old_stock.Name)
    if FreeCAD.GuiUp:
        try:
            import Path.Main.Gui.Job as PathJobGui
            vobj = new_job.ViewObject
            if getattr(vobj, "Proxy", None) is None:
                vobj.Proxy = PathJobGui.ViewProvider(vobj)
                vobj.addExtension("Gui::ViewProviderGroupExtensionPython")
                vobj.Proxy.deleteOnReject = False
        except Exception as e:
            fld_logger.debug(f"[CAM] Could not attach Job ViewProvider: {e}")
    return new_job


def _speed(value) -> float:
    """Magnitude of a PropertySpeed value in FreeCAD's internal mm/s."""
    return float(value.Value if hasattr(value, "Value") else value)


def _attach_toolbit(doc, spec: ToolSpec):
    """Make a document ToolBit object for `spec`."""
    from Path.Tool.toolbit import ToolBit

    if spec.native_toolbit is not None:
        # A copy: attaching turns the ToolBit's own object into a document object,
        # and library bits are loaded without their shape.
        return ToolBit.from_dict(spec.native_toolbit.to_dict()).attach_to_doc(doc)

    shape_id = _BUILTIN_SHAPE_IDS.get(spec.profile.kind)
    if shape_id is None:
        raise ValueError(f"No library ToolBit for a {spec.profile.kind!r} tool: {spec.label}")
    bit_obj = ToolBit.from_shape_id(shape_id, label=spec.label).attach_to_doc(doc)
    bit_obj.ToolBitID = spec.tool_id
    bit_obj.Diameter = spec.diameter_mm
    bit_obj.CuttingEdgeHeight = spec.cutting_edge_height_mm
    bit_obj.Flutes = spec.flutes
    return bit_obj


def ensure_tool_controller(
    doc,
    job,
    spec: ToolSpec,
    horiz_feed_mm_min: float,
    vert_feed_mm_min: float,
    ramp_feed_mm_min: float,
    spindle_rpm: float,
):
    """Find or create a matching `ToolController` on `job` for `spec` (feeds converted to mm/s)."""
    if job is None:
        return None
    h_mms = mm_min_to_path_f(horiz_feed_mm_min)
    v_mms = mm_min_to_path_f(vert_feed_mm_min)
    r_mms = mm_min_to_path_f(ramp_feed_mm_min)
    rpm = float(spindle_rpm)

    existing_group = getattr(getattr(job, "Tools", None), "Group", ()) or ()
    same_tool_no = None
    used_numbers = {}
    for tc in existing_group:
        tid = getattr(getattr(tc, "Tool", None), "ToolBitID", None)
        used_numbers[int(tc.ToolNumber)] = tid
        if tid != spec.tool_id:
            continue
        same_tool_no = int(tc.ToolNumber)
        if (abs(_speed(tc.HorizFeed) - h_mms) < 1e-3
                and abs(_speed(tc.VertFeed) - v_mms) < 1e-3
                and abs(_speed(getattr(tc, "RampFeed", r_mms)) - r_mms) < 1e-3
                and abs(float(tc.SpindleSpeed) - rpm) < 0.5):
            return tc

    try:
        import Path.Tool.Controller as PathToolController
        _activate(doc)
        bit_obj = _attach_toolbit(doc, spec)
    except ImportError as e:
        fld_logger.debug(f"[CAM] Path.Tool.Controller unavailable: {e}")
        return None

    if getattr(bit_obj, "ViewObject", None):
        bit_obj.ViewObject.Visibility = False

    if same_tool_no is not None:
        tool_no = same_tool_no
    elif spec.tool_number is not None and spec.tool_number not in used_numbers:
        tool_no = int(spec.tool_number)
    else:
        tool_no = int(job.Proxy.nextToolNumber())

    tc = PathToolController.Create(f"TC: {spec.label}", tool=bit_obj, toolNumber=tool_no)
    tc.HorizFeed = h_mms
    tc.VertFeed = v_mms
    if hasattr(tc, "RampFeed"):
        tc.setExpression("RampFeed", None)
        tc.RampFeed = r_mms
    tc.SpindleSpeed = rpm
    tc.SpindleDir = spec.spindle_direction
    job.Proxy.addToolController(tc)
    return tc


def add_cam_operation(
    doc,
    label: str,
    op_kind: str,
    path,
    sdf_obj=None,
    node_id: str = "",
    job=None,
    tool_controller=None,
):
    """Create a `Path::FeaturePython` CAM operation, attach `path` and `tool_controller`,
    and register it inside `job.Operations` when `job` is present.
    """
    op = doc.addObject("Path::FeaturePython", label)
    op.Label = label
    FieldsCamOpProxy(op)
    op.OperationKind = str(op_kind)
    if sdf_obj is not None:
        op.SourceObject = sdf_obj
    op.SourceNodeId = str(node_id or "")
    if tool_controller is not None:
        op.ToolController = tool_controller
    op.Path = path
    if FreeCAD.GuiUp and getattr(op, "ViewObject", None):
        op.ViewObject.Proxy = 0  # a Python feature with no view proxy does not draw
        op.ViewObject.Visibility = True
    if job is not None:
        job.Proxy.addOperation(op)
    if tool_controller is not None:
        try:
            from Path.Op.Util import getCycleTimeEstimate
            op.CycleTime = str(getCycleTimeEstimate(op))
        except Exception as e:
            fld_logger.debug(f"[CAM] CycleTime estimate skipped: {e}")
    doc.recompute()
    return op
