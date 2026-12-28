# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Fields user preferences / parameter storage accessors.

Split out of core/objects/fld_object.py. Centralizes all ParamGet
calls under `User parameter:BaseApp/Preferences/fields` (fld_prefs.PREFS_PATH).
"""
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.core.fld_prefs import PREFS_PATH

_PARAM_PATH = PREFS_PATH


def get_show_wireframe():
    """Return whether to show wireframe for NURBS objects."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("ShowWireframe", False)

def set_show_wireframe(show):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("ShowWireframe", bool(show))

def get_line_width():
    """Return the line width for Fields objects."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("LineWidth", 3.0)

def set_line_width(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("LineWidth", float(val))

def get_point_size():
    """Return the point size for Fields objects."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("PointSize", 6.0)

def set_point_size(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("PointSize", float(val))

def get_picking_radius():
    """Return the picking radius in mm."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("PickingRadius", 5.0)

def set_picking_radius(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("PickingRadius", float(val))

def get_max_bounds():
    """Return the maximum field bounds in mm."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("MaxBounds", 10000.0)

def set_max_bounds(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("MaxBounds", float(val))

def get_perf_profiler_enabled():
    """Return whether the performance profiler is enabled."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("EnablePerfProfiler", False)

def set_perf_profiler_enabled(val):
    try: # ParamGet might fail in some contexts
        FreeCAD.ParamGet(_PARAM_PATH).SetBool("EnablePerfProfiler", bool(val))
    except Exception as e:
        fld_logger.debug(f"set_perf_profiler_enabled failed: {e}")

def get_experimental_enabled():
    """Return whether experimental commands are offered (default False).

    Read live by fld_experimental.is_hidden; toolbars and icons only follow it
    after a restart.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("ExperimentalFeatures", False)

def set_experimental_enabled(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("ExperimentalFeatures", bool(val))

def get_render_debug_mode():
    """Return whether render debug mode is enabled."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("RenderDebugMode", False)


def get_near_clip_distance():
    """Return the near clip distance override in mm (0 = auto)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("NearClipDistance", 0.0)

def set_near_clip_distance(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("NearClipDistance", float(val))

def get_ray_march_cell_size():
    """Return the SDF baking cell size for GPU ray march renderer in mm (default 2.0)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("RayMarchCellSize", 2.0)

def set_ray_march_cell_size(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("RayMarchCellSize", float(val))

def get_model_tolerance():
    """Return the project accuracy target in mm (default 0.1).

    This is the global "how close is close enough" number: the maximum surface
    deviation the slicer and the CAM toolpath generator are allowed to leave
    behind. It seeds the Tolerance field of the SDF Slice and SDF CAM panels,
    which may still be overridden per run.

    Cost is superlinear -- halving it multiplies the control points a contour
    needs (and the refinement iterations that find them), so it is the single
    knob that decides how long a slice takes.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("ModelTolerance", 0.1)

def set_model_tolerance(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("ModelTolerance", float(val))

def get_slice_preview_planes():
    """How many planes the Slice tool's preview draws, at most (default 20).

    Only the preview is capped: Slice Now always traces every plane. Each preview
    plane is a translucent grid, so a long stack crowds the view. Edited from the
    Slice panel's Preview spin box, which writes it back.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SlicePreviewPlanes", 20)

def set_slice_preview_planes(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SlicePreviewPlanes", max(1, int(val)))

def get_voxel_grid_resolution():
    """Return the voxels across each part's shortest side (default 256).

    Each part gets its own voxel size from this and its own extent
    (`field_volumes.part_voxels`); the distance between parts does not change it. Memory grows with surface area, capped by get_voxel_memory_mb().
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("VoxelGridResolution", 256)

def set_voxel_grid_resolution(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("VoxelGridResolution", int(val))

def get_voxel_memory_mb():
    """Return the GPU memory the scene volume may use, in MB (default 4096).

    When the bricks near the surfaces would need more, the voxel grows until they fit,
    and the log says so.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("VoxelMemoryMB", 4096)

def set_voxel_memory_mb(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("VoxelMemoryMB", int(val))

def get_voxel_band_voxels():
    """Return the narrow-band half-width in voxels (default 8).

    Distances are clamped to +/- band and empty space is cleared to +band. Raising
    this lets rays take longer steps in empty space; lowering it below 2 makes the
    trilinear gradient unusable for normals.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("VoxelBandVoxels", 8)

def set_voxel_band_voxels(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("VoxelBandVoxels", int(val))

def get_normal_tap_voxels():
    """Return the spacing of the scene bake's normal taps, in scene voxels (default 0.1).

    This is NOT the voxel size. Each baked normal is a tetrahedron finite difference of
    the field, taken this far from the voxel centre. The GPU's trilinear filter weights
    are 8-bit, so taps much closer than ~0.05 voxel differ by only a few weight steps: the
    normal quantises and smooth surfaces show contour banding. Wider taps average that
    out and also blur every feature smaller than a few voxels: measured on a 2 mm pocket
    in a 400 mm plate, 2.0 turned it into a smudge and 0.1 kept
    it crisp, so 2.0 was tried and reverted. A deformed part's banding needs a narrower fix.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("NormalTapVoxels", 0.1)

def set_normal_tap_voxels(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("NormalTapVoxels", float(val))

def get_show_cage_curves():
    """Return whether to draw curves representing the edges of the patches for cage objects."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("ShowCageCurves", True)

def set_show_cage_curves(show):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("ShowCageCurves", bool(show))

def get_cage_xray():
    """Return whether the cage edit overlay draws through the SDF surface (x-ray)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("CageXRay", True)

def set_cage_xray(on):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("CageXRay", bool(on))


def get_max_sdf_render_size():
    """Return the maximum SDF bounding box dimension in mm for rendering (default 2000)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("MaxSdfRenderSize", 2000.0)

def set_max_sdf_render_size(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("MaxSdfRenderSize", float(val))

def get_heightmap_resolution():
    """Return the heightmap baking resolution (default 256)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("HeightmapResolution", 256)

def set_heightmap_resolution(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("HeightmapResolution", int(val))

def apply_near_clip_override():
    """Apply near clip distance override to the active camera, if set."""
    dist = get_near_clip_distance()
    if dist <= 0.0:
        return  # auto mode
    try:
        view = FreeCADGui.ActiveDocument.ActiveView
        if view:
            cam = view.getCameraNode()
            if cam:
                cam.nearDistance.setValue(dist)
    except Exception as e:
        fld_logger.debug(f"apply_near_clip_override failed: {e}")

def get_interactive_throttle_interval():
    """Return the interactive remeshing/update throttle interval in seconds."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("InteractiveThrottleInterval", 0.025)

def set_interactive_throttle_interval(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("InteractiveThrottleInterval", float(val))

def get_drag_tick_rate():
    """Return the drag tick rate in Hz (default 30)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("DragTickRate", 30)

def set_drag_tick_rate(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("DragTickRate", int(val))

MENU_STYLE_LIST = 0
MENU_STYLE_RADIAL = 1

def get_menu_style():
    """How Fields menus open on a right-click: MENU_STYLE_RADIAL (default) or MENU_STYLE_LIST.

    Any stored value other than MENU_STYLE_LIST or MENU_STYLE_RADIAL reads as
    MENU_STYLE_RADIAL (context_menu rule 1).
    """
    val = FreeCAD.ParamGet(_PARAM_PATH).GetInt("MenuStyle", MENU_STYLE_RADIAL)
    return val if val in (MENU_STYLE_LIST, MENU_STYLE_RADIAL) else MENU_STYLE_RADIAL

def set_menu_style(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("MenuStyle", int(val))

PIE_RADIUS_DEFAULT = 105   # px from a pie's centre to each button's inner edge
PIE_RADIUS_MIN = 60
PIE_RADIUS_MAX = 300

def get_pie_radius():
    """The radial pie's radius in px: centre to each button's inner edge. A stored value
    outside PIE_RADIUS_MIN..PIE_RADIUS_MAX reads as the nearest limit."""
    val = FreeCAD.ParamGet(_PARAM_PATH).GetInt("PieRadius", PIE_RADIUS_DEFAULT)
    return min(max(val, PIE_RADIUS_MIN), PIE_RADIUS_MAX)

def set_pie_radius(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("PieRadius", int(val))

RECORDINGS_KEEP_DEFAULT = 20

def get_recordings_keep():
    """How many session recordings to keep; at least 1."""
    return max(1, FreeCAD.ParamGet(_PARAM_PATH).GetInt("RecordingsKeep", RECORDINGS_KEEP_DEFAULT))

def set_recordings_keep(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("RecordingsKeep", max(1, int(val)))

def get_sdf_selection_outline_size():
    """Return the selection outline border size in pixels (default 2, 0 to disable)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SdfSelectionOutlineSize", 2)

def set_sdf_selection_outline_size(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SdfSelectionOutlineSize", int(val))

def get_hatch_size():
    """Crosshatch period in screen pixels for subtractive SDFs (0 disables it)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("HatchSize", 8)

def set_hatch_size(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("HatchSize", int(val))

def get_hatch_color():
    """Crosshatch line colour (r, g, b in 0-1).

    Defaults to field_appearance.DEFAULT_HATCH_COLOR -- the blue that used to be
    the subtractive body colour.
    """
    p = FreeCAD.ParamGet(_PARAM_PATH)
    return (p.GetFloat("HatchColorR", 0.3),
            p.GetFloat("HatchColorG", 0.5),
            p.GetFloat("HatchColorB", 1.0))

def set_hatch_color(rgb):
    p = FreeCAD.ParamGet(_PARAM_PATH)
    p.SetFloat("HatchColorR", float(rgb[0]))
    p.SetFloat("HatchColorG", float(rgb[1]))
    p.SetFloat("HatchColorB", float(rgb[2]))

def get_hatch_strength():
    """How far to mix the hatch colour over the body colour (0-1, 1 = opaque lines)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("HatchStrength", 1.0)

def set_hatch_strength(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("HatchStrength", max(0.0, min(1.0, float(val))))

def get_ghost_cutters():
    """Draw a Boolean's cutter as a see-through, clickable ghost where its node asks. Off: no ghost
    is drawn, and no second volume is allocated."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("GhostCutters", True)

def set_ghost_cutters(on):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("GhostCutters", bool(on))

#: Skies of the lit view, linear light: zenith, horizon, ground, soft key light, sun.
RENDER_SKIES = {
    # Each about as bright: a face turned to the sun and the sky shows the color it was given.
    "Studio": ((0.30, 0.32, 0.35), (0.56, 0.56, 0.56), (0.15, 0.14, 0.13), (2.2, 2.1, 2.0), (1.55, 1.5, 1.4)),
    "Daylight": ((0.12, 0.22, 0.45), (0.45, 0.52, 0.60), (0.11, 0.10, 0.08), (1.0, 0.95, 0.85), (2.3, 2.1, 1.85)),
    "Evening": ((0.07, 0.09, 0.19), (0.52, 0.29, 0.17), (0.05, 0.04, 0.04), (1.6, 0.9, 0.45), (2.9, 1.6, 0.7)),
}
#: The lit view's settings: name -> default. Angles in degrees.
RENDER_VIEW_DEFAULTS = {"LitView": False, "RenderSky": "Studio", "RenderSunAngle": 255.0,
                        "RenderSunHeight": 48.0, "RenderSunStrength": 1.0, "RenderSunSoftness": 4.0,
                        "RenderExposure": 1.0, "RenderFloor": True, "RenderSamples": 64}


def get_render_view(name):
    """The lit view's setting `name` (a key of RENDER_VIEW_DEFAULTS)."""
    default = RENDER_VIEW_DEFAULTS[name]
    p = FreeCAD.ParamGet(_PARAM_PATH)
    if isinstance(default, bool):
        return p.GetBool(name, default)
    if isinstance(default, int):
        return p.GetInt(name, default)
    if isinstance(default, float):
        return p.GetFloat(name, default)
    value = p.GetString(name, default)
    return value if value in RENDER_SKIES else default


def set_render_view(name, value):
    default = RENDER_VIEW_DEFAULTS[name]
    p = FreeCAD.ParamGet(_PARAM_PATH)
    if isinstance(default, bool):
        p.SetBool(name, bool(value))
    elif isinstance(default, int):
        p.SetInt(name, int(value))
    elif isinstance(default, float):
        p.SetFloat(name, float(value))
    elif value in RENDER_SKIES:
        p.SetString(name, value)
    else:
        raise ValueError(f"unknown sky {value!r}; expected one of {tuple(RENDER_SKIES)}")


# Overall rendering quality presets.
#   interactive_scale: viewport downscale factor during navigation/drag (1 = native res)
#   interactive_steps: ray march u_max_steps during navigation/drag
#   quality_steps:     ray march u_max_steps for the final quality frame
# `interactive_voxel_scale` divides the scene volume resolution while a drag is
# in progress, the same way `interactive_scale` divides the screen resolution.
# It is a separate number because the two cost curves differ: the screen scale
# is quadratic, the volume scale is CUBIC, so a factor of 2 here is 8x the bake.
# See fld_scene_voxel_renderer's Pass 1 -- an edit that grows the scene bbox
# remaps the volume and forces a full bake on every tick, so the drag pays this
# in full every frame while the idle view never pays it at all.
RENDER_QUALITY_PRESETS = {
    0: {"name": "Draft",    "interactive_scale": 4, "interactive_voxel_scale": 4, "interactive_steps": 48,  "quality_steps": 256},
    1: {"name": "Balanced", "interactive_scale": 2, "interactive_voxel_scale": 2, "interactive_steps": 96,  "quality_steps": 512},
    2: {"name": "High",     "interactive_scale": 2, "interactive_voxel_scale": 2, "interactive_steps": 256, "quality_steps": 768},
    3: {"name": "Ultra",    "interactive_scale": 1, "interactive_voxel_scale": 1, "interactive_steps": 256, "quality_steps": 1024},
}

def get_render_quality():
    """Return the overall rendering quality preset index (0=Draft, 1=Balanced, 2=High, 3=Ultra)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("RenderQuality", 1)

def set_render_quality(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("RenderQuality", int(val))

def get_render_quality_preset():
    """Return the active quality preset dict (falls back to Balanced for unknown indices)."""
    return RENDER_QUALITY_PRESETS.get(get_render_quality(), RENDER_QUALITY_PRESETS[1])

def get_interactive_resolution_scaling():
    """Return the interactive resolution downscaling factor derived from the quality preset."""
    return get_render_quality_preset()["interactive_scale"]

def get_interactive_voxel_scaling():
    """Return the scene-volume resolution divisor to use during a drag.

    Presets written before this key existed still work: they fall back to 1,
    which is the previous behaviour (bake at full resolution while dragging).
    """
    return get_render_quality_preset().get("interactive_voxel_scale", 1)

def get_cage_patch_type():
    """Return the cage patch type (0=Bilinear Coons, 1=Bicubic Coons, 2=Gregory-Coons)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("CagePatchType", 0)

def set_cage_patch_type(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("CagePatchType", int(val))

def get_simplify_cage_drag():
    """Return whether to simplify the cage model during interactive drag (default True)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("SimplifyCageDrag", True)

def set_simplify_cage_drag(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("SimplifyCageDrag", bool(val))

def get_sdf_warp_resolution():
    """Deform-cage warp volume resolution (points along the longest axis, default 32).

    The warp is smooth and low-frequency, so this needs far less resolution than a
    surface SDF would. Bake cost is cubic: 16≈4k pts, 32≈33k, 64≈262k.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SdfWarpResolution", 32)

def set_sdf_warp_resolution(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SdfWarpResolution", int(val))

def get_gpu_field_eval():
    """Return whether GPU field evaluation (compute shader batching) is enabled."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("GpuFieldEval", True)

def set_gpu_field_eval(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("GpuFieldEval", bool(val))


# kind -> (parameter, default). 0 turns that snap off.
_SNAP_STEPS = {
    "grid":  ("SnapGridStep", 1.0),     # mm
    "angle": ("SnapAngleStep", 15.0),   # degrees
    "scale": ("SnapScaleStep", 0.1),    # factor increment
}


def get_snap_step(kind):
    """The snap increment for `kind` ("grid", "angle" or "scale"). 0 means that snap is off."""
    name, default = _SNAP_STEPS[kind]
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat(name, default)


def set_snap_step(kind, val):
    """Set the `kind` increment, clamped at 0. A non-zero value is also remembered as
    the last one, which `get_last_snap_step` returns when the snap is turned back on."""
    name, _default = _SNAP_STEPS[kind]
    val = max(0.0, float(val))
    grp = FreeCAD.ParamGet(_PARAM_PATH)
    grp.SetFloat(name, val)
    if val > 0:
        grp.SetFloat("Last" + name, val)


def get_last_snap_step(kind):
    """The last non-zero `kind` increment; the default if none was ever set."""
    name, default = _SNAP_STEPS[kind]
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("Last" + name, default)


def get_snap_grid_step():
    """Translation quantum in mm. 0 disables grid snap."""
    return get_snap_step("grid")

def set_snap_grid_step(val):
    set_snap_step("grid", val)

def get_snap_angle_step():
    """Rotation quantum in degrees. 0 disables angle snap."""
    return get_snap_step("angle")

def set_snap_angle_step(val):
    set_snap_step("angle", val)

def get_snap_vertex_enabled():
    """Whether drags snap to nearby control points and primitive origins."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("SnapVertex", True)

def set_snap_vertex_enabled(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("SnapVertex", bool(val))

def get_snap_pixel_radius():
    """How close in screen pixels a candidate must be to win a vertex snap."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("SnapPixelRadius", 12.0)

def set_snap_pixel_radius(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("SnapPixelRadius", float(val))


def get_snap_guide_enabled():
    """Whether the axis line / plane grid is drawn during a snapped drag."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetBool("SnapGuideEnabled", True)


def set_snap_guide_enabled(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetBool("SnapGuideEnabled", bool(val))


def get_snap_guide_line_color():
    """Axis guide line colour (r, g, b in 0-1)."""
    p = FreeCAD.ParamGet(_PARAM_PATH)
    return (p.GetFloat("SnapGuideLineR", 0.55),
            p.GetFloat("SnapGuideLineG", 0.75),
            p.GetFloat("SnapGuideLineB", 1.00))


def set_snap_guide_line_color(rgb):
    p = FreeCAD.ParamGet(_PARAM_PATH)
    p.SetFloat("SnapGuideLineR", float(rgb[0]))
    p.SetFloat("SnapGuideLineG", float(rgb[1]))
    p.SetFloat("SnapGuideLineB", float(rgb[2]))


def get_snap_guide_line_width():
    """Axis guide line width in pixels."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("SnapGuideLineWidth", 1.5)


def set_snap_guide_line_width(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("SnapGuideLineWidth", max(0.5, float(val)))


def get_snap_detent_color():
    """Detent dot colour (r, g, b in 0-1)."""
    p = FreeCAD.ParamGet(_PARAM_PATH)
    return (p.GetFloat("SnapDetentR", 1.0),
            p.GetFloat("SnapDetentG", 1.0),
            p.GetFloat("SnapDetentB", 1.0))


def set_snap_detent_color(rgb):
    p = FreeCAD.ParamGet(_PARAM_PATH)
    p.SetFloat("SnapDetentR", float(rgb[0]))
    p.SetFloat("SnapDetentG", float(rgb[1]))
    p.SetFloat("SnapDetentB", float(rgb[2]))


def get_snap_detent_size():
    """Detent dot diameter in screen pixels. 0 hides the dots, keeping the line."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SnapDetentSize", 5)


def set_snap_detent_size(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SnapDetentSize", max(0, int(val)))


def get_snap_detent_interval():
    """Grid steps between guide detents. 10 draws a dot every tenth snap position.

    Detents are landmarks for reading distance, not the snap positions themselves --
    snapping still quantizes to every step. 1 means a dot per step, which is
    hard to read; it stays reachable but is not the default.
    """
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SnapDetentInterval", 10)


def set_snap_detent_interval(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SnapDetentInterval", max(1, min(1000, int(val))))


def get_snap_grid_color():
    """Plane guide grid colour (r, g, b in 0-1)."""
    p = FreeCAD.ParamGet(_PARAM_PATH)
    return (p.GetFloat("SnapGridR", 0.45),
            p.GetFloat("SnapGridG", 0.45),
            p.GetFloat("SnapGridB", 0.50))


def set_snap_grid_color(rgb):
    p = FreeCAD.ParamGet(_PARAM_PATH)
    p.SetFloat("SnapGridR", float(rgb[0]))
    p.SetFloat("SnapGridG", float(rgb[1]))
    p.SetFloat("SnapGridB", float(rgb[2]))


def get_snap_grid_line_width():
    """Plane guide grid line width in pixels."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("SnapGridLineWidth", 1.0)


def set_snap_grid_line_width(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("SnapGridLineWidth", max(0.5, float(val)))


def get_snap_guide_extent_px():
    """How far the axis guide reaches from the anchor, in screen pixels, each way."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SnapGuideExtentPx", 600)


def set_snap_guide_extent_px(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SnapGuideExtentPx", max(50, int(val)))


def get_snap_grid_extent_steps():
    """Half-width of the plane grid, in grid steps. Caps the line count at 2N+1 per axis."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SnapGridExtentSteps", 20)


def set_snap_grid_extent_steps(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SnapGridExtentSteps", max(1, min(200, int(val))))


def get_snap_marker_size_px():
    """FldSnapIndicator cross arm length in screen pixels (was a fixed 8 mm)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetInt("SnapMarkerSizePx", 10)


def set_snap_marker_size_px(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetInt("SnapMarkerSizePx", max(2, int(val)))



def get_curvature_scale():
    """Curvature magnitude (1/mm) that saturates the colours of the curvature view."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("CurvatureScale", 0.1)

def set_curvature_scale(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("CurvatureScale", float(val))


# ---------------------------------------------------------------------------
# 2D Design preferences
# ---------------------------------------------------------------------------

def get_user_library_dir():
    """Return the user 2D shape library directory override (empty = default)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetString("UserLibraryDir", "")

def set_user_library_dir(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetString("UserLibraryDir", str(val))

def get_svg_stroke_width_mm():
    """Return the default SVG export stroke width in mm (default 0.2)."""
    return FreeCAD.ParamGet(_PARAM_PATH).GetFloat("SvgStrokeWidthMm", 0.2)

def set_svg_stroke_width_mm(val):
    FreeCAD.ParamGet(_PARAM_PATH).SetFloat("SvgStrokeWidthMm", float(val))


PREF_PICK_TOLERANCE_PX = "PickTolerancePx"
DEFAULT_PICK_TOLERANCE_PX = 16
MIN_PICK_TOLERANCE_PX = 4
MAX_PICK_TOLERANCE_PX = 48


def pick_tolerance_px() -> int:
    """Return the 3D/2D pick tolerance in screen pixels (clamped 4..48, default 16)."""
    val = FreeCAD.ParamGet(_PARAM_PATH).GetInt(PREF_PICK_TOLERANCE_PX, DEFAULT_PICK_TOLERANCE_PX)
    return max(MIN_PICK_TOLERANCE_PX, min(MAX_PICK_TOLERANCE_PX, int(val)))


def set_pick_tolerance_px(px: int) -> int:
    """Set the 3D/2D pick tolerance in screen pixels (clamped 4..48) and return it."""
    clamped = max(MIN_PICK_TOLERANCE_PX, min(MAX_PICK_TOLERANCE_PX, int(px)))
    FreeCAD.ParamGet(_PARAM_PATH).SetInt(PREF_PICK_TOLERANCE_PX, clamped)
    return clamped
