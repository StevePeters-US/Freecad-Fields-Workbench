# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/tool_library.py

Adapter over FreeCAD 26.3's CAM Tool Library (`Path.Tool.camassets`, `Library`, `ToolBit`)
and Feeds & Speeds resolver (`Path.Tool.FeedsSpeeds`). Headless-safe: degrades cleanly
to built-in ToolSpecs when FreeCAD's CAM package is not loaded (e.g. unit-test mocks).
"""

from dataclasses import dataclass
import math
from typing import Any, List, Optional, Sequence, Tuple

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.cam.bit_profile import BitProfile

# FreeCAD's "Radius" mill is a corner-rounding cutter: its flank is concave with a flat
# tip, which BitProfile cannot describe, so it is not a supported shape.
CLEANOUT_SHAPE_TYPES = ("Endmill", "Bullnose")
SMOOTHING_SHAPE_TYPES = ("Ballend", "TaperedBallNose", "Bullnose")
PROFILE_SHAPE_TYPES = ("Endmill", "Ballend", "Bullnose", "VBit", "Chamfer")


def _mm(value, default: float = 0.0) -> float:
    """Magnitude in mm or degrees of a FreeCAD Quantity, a number, or text such as "0.25 in": a
    library bit can hold a size as text."""
    if value is None or value == "":
        return float(default)
    if isinstance(value, str):
        value = FreeCAD.Units.Quantity(value)
    raw = value.Value if hasattr(value, "Value") else value
    return float(raw)


@dataclass(frozen=True)
class ToolSpec:
    """Normalized snapshot of a CAM ToolBit ready for path generation and Feeds & Speeds."""

    tool_id: str
    label: str
    summary: str
    shape_type: str
    profile: BitProfile
    diameter_mm: float
    flutes: int = 2
    cutting_edge_height_mm: float = 0.0
    tool_material: Optional[str] = "Carbide"
    chipload_mm: float = 0.0
    spindle_direction: str = "Forward"
    presets: Tuple[dict, ...] = ()
    tool_number: Optional[int] = None
    uri: Optional[str] = None
    native_toolbit: Any = None


def profile_from_toolbit(toolbit) -> BitProfile:
    """Convert a FreeCAD 26.3 `Path.Tool.ToolBit` (or its doc object) to a `BitProfile`."""
    obj = getattr(toolbit, "obj", toolbit)
    shape_name = (
        toolbit.get_shape_name()
        if hasattr(toolbit, "get_shape_name")
        else getattr(obj, "ShapeType", "")
    )
    st = str(shape_name).strip()
    diam = _mm(getattr(obj, "Diameter", None), 0.0)
    if diam <= 0.0:
        raise ValueError(f"ToolBit '{getattr(obj, 'Label', st)}' has non-positive Diameter={diam}")
    radius = 0.5 * diam
    ceh = max(0.0, _mm(getattr(obj, "CuttingEdgeHeight", None), 0.0))

    st_low = st.lower()
    if st_low == "endmill":
        return BitProfile("flat", radius=radius, cutting_edge_height=ceh)
    if st_low == "ballend":
        return BitProfile("ball", radius=radius, cutting_edge_height=ceh)
    if st_low == "bullnose":
        rc = _mm(getattr(obj, "CornerRadius", None), 0.0)
        if rc <= 0.0:
            return BitProfile("flat", radius=radius, cutting_edge_height=ceh)
        return BitProfile("bullnose", radius=radius, cutting_edge_height=ceh,
                          corner_radius=min(rc, radius))
    if st_low in ("vbit", "chamfer"):
        # CuttingEdgeAngle is the included angle for both shapes.
        inc_deg = _mm(getattr(obj, "CuttingEdgeAngle", None), 90.0)
        tip_d = max(0.0, _mm(getattr(obj, "TipDiameter", None), 0.0))
        return BitProfile("vbit", radius=radius, cutting_edge_height=ceh,
                          half_angle_deg=0.5 * inc_deg, tip_radius=0.5 * tip_d)
    if st_low == "taperedballnose":
        # Diameter is the ball tip, TaperDiameter the top of the cone.
        inc_deg = _mm(getattr(obj, "TaperAngle", None), 10.0)
        taper_d = _mm(getattr(obj, "TaperDiameter", None), diam)
        if inc_deg <= 0.0:
            return BitProfile("ball", radius=radius, cutting_edge_height=ceh)
        return BitProfile("tapered_ball", radius=max(radius, 0.5 * taper_d),
                          cutting_edge_height=ceh,
                          half_angle_deg=0.5 * inc_deg, tip_radius=radius)
    raise ValueError(f"Unsupported ToolBit ShapeType {st!r} for 3-axis SDF surface/pocket milling")


def tool_spec_from_toolbit(toolbit, tool_number: Optional[int] = None) -> ToolSpec:
    """Extract a `ToolSpec` from a FreeCAD 26.3 `ToolBit` instance."""
    obj = getattr(toolbit, "obj", toolbit)
    profile = profile_from_toolbit(toolbit)
    shape_type = (
        toolbit.get_shape_name()
        if hasattr(toolbit, "get_shape_name")
        else str(getattr(obj, "ShapeType", ""))
    )
    diam = 2.0 * profile.radius
    flutes_raw = getattr(obj, "Flutes", 2)
    flutes = int(flutes_raw) if flutes_raw and int(flutes_raw) > 0 else 2
    mat = getattr(obj, "Material", None) or None
    chipload = max(0.0, _mm(getattr(obj, "Chipload", None), 0.0))
    spindle_dir = str(getattr(obj, "SpindleDirection", "Forward") or "Forward")
    presets: Tuple[dict, ...] = ()
    try:
        from Path.Tool.FeedsSpeeds import get_presets
        presets = tuple(get_presets(obj))
    except ImportError as e:
        fld_logger.debug(f"[CAM] Path.Tool.FeedsSpeeds unavailable when reading presets: {e}")

    tool_id = (
        toolbit.get_id()
        if hasattr(toolbit, "get_id")
        else str(getattr(obj, "ToolBitID", getattr(obj, "Label", "tool")))
    )
    uri = str(toolbit.get_uri()) if hasattr(toolbit, "get_uri") else None
    label = str(getattr(toolbit, "label", getattr(obj, "Label", shape_type)))
    summary = str(getattr(toolbit, "summary", f"{diam:.3f} mm {shape_type}"))
    return ToolSpec(
        tool_id=tool_id,
        label=label,
        summary=summary,
        shape_type=shape_type,
        profile=profile,
        diameter_mm=diam,
        flutes=flutes,
        cutting_edge_height_mm=profile.cutting_edge_height,
        tool_material=mat,
        chipload_mm=chipload,
        spindle_direction=spindle_dir,
        presets=presets,
        tool_number=tool_number,
        uri=uri,
        native_toolbit=toolbit,
    )


def default_cleanout_tool(diameter_mm: float = 6.35) -> ToolSpec:
    """Fallback 1/4-inch (6.35 mm) flat endmill when no library bit is selected."""
    ceh = round(diameter_mm * 3.0, 2)
    prof = BitProfile("flat", radius=0.5 * diameter_mm, cutting_edge_height=ceh)
    return ToolSpec(
        tool_id=f"builtin_endmill_{diameter_mm:.3f}",
        label=f"{diameter_mm:g} mm Flat Endmill",
        summary=f"{diameter_mm:.3f} mm 2-flute endmill, {ceh:.1f} mm cutting edge",
        shape_type="Endmill",
        profile=prof,
        diameter_mm=diameter_mm,
        flutes=2,
        cutting_edge_height_mm=ceh,
    )


def default_smoothing_tool(diameter_mm: float = 3.175) -> ToolSpec:
    """Fallback 1/8-inch (3.175 mm) ball endmill when no library bit is selected."""
    ceh = round(diameter_mm * 4.0, 2)
    prof = BitProfile("ball", radius=0.5 * diameter_mm, cutting_edge_height=ceh)
    return ToolSpec(
        tool_id=f"builtin_ballend_{diameter_mm:.3f}",
        label=f"{diameter_mm:g} mm Ball Endmill",
        summary=f"{diameter_mm:.3f} mm 2-flute ballend, {ceh:.1f} mm cutting edge",
        shape_type="Ballend",
        profile=prof,
        diameter_mm=diameter_mm,
        flutes=2,
        cutting_edge_height_mm=ceh,
    )


def list_cam_toolbits(
    shape_types: Optional[Sequence[str]] = None,
    asset_manager=None,
) -> List[ToolSpec]:
    """Return supported `ToolSpec`s from FreeCAD 26.3's active/local CAM Tool Library."""
    if asset_manager is None:
        try:
            from Path.Tool.camassets import cam_assets, ensure_assets_initialized
            ensure_assets_initialized(cam_assets)
            asset_manager = cam_assets
        except Exception as e:
            fld_logger.debug(f"[CAM] cam_assets unavailable, returning empty library list: {e}")
            return []

    allowed = {s.lower() for s in shape_types} if shape_types else None
    bits_with_no: List[Tuple[Any, Optional[int]]] = []
    try:
        import Path
        last_uri = Path.Preferences.getLastToolLibrary() if hasattr(Path, "Preferences") else None
        if last_uri:
            lib = asset_manager.get(last_uri, store="local", depth=1)
            for b in lib.get_bits():
                bits_with_no.append((b, lib.get_bit_no_from_bit(b)))
    except Exception as e:
        fld_logger.debug(f"[CAM] Could not load last CAM library, falling back to all bits: {e}")

    if not bits_with_no:
        try:
            for b in asset_manager.fetch(asset_type="toolbit", depth=0):
                bits_with_no.append((b, None))
        except Exception as e:
            fld_logger.warn(f"[CAM] Failed to fetch toolbits from CAM asset manager: {e}")
            return []

    specs: List[ToolSpec] = []
    for bit, tool_no in bits_with_no:
        try:
            spec = tool_spec_from_toolbit(bit, tool_number=tool_no)
        except ValueError as e:
            fld_logger.debug(f"[CAM] Skipping unsupported toolbit: {e}")
            continue
        if allowed is not None and spec.shape_type.lower() not in allowed:
            continue
        specs.append(spec)
    return specs


@dataclass(frozen=True)
class SuggestedFeedsSpeeds:
    """Resolved feeds (always in mm/min) and spindle speed (rpm) for UI and ToolController."""

    horiz_feed_mm_min: Optional[float] = None
    vert_feed_mm_min: Optional[float] = None
    spindle_rpm: Optional[float] = None
    source: str = ""
    confidence: float = 0.0
    warnings: Tuple[str, ...] = ()


def suggest_feeds_speeds(spec: ToolSpec, op_type: str, job=None) -> SuggestedFeedsSpeeds:
    """Query FreeCAD 26.3 `Path.Tool.FeedsSpeeds.resolve` for `spec` and `op_type`."""
    try:
        from Path.Tool.FeedsSpeeds import (
            MachineContext, MaterialContext, OpContext, ToolContext, resolve,
        )
    except ImportError as e:
        fld_logger.debug(f"[CAM] Path.Tool.FeedsSpeeds not importable, using preset math: {e}")
        return _suggest_from_presets(spec, op_type)

    tool_ctx = ToolContext(
        diameter=spec.diameter_mm,
        flutes=spec.flutes if spec.flutes > 0 else None,
        presets=spec.presets,
        shape_id=spec.shape_type.lower(),
        tool_material=spec.tool_material,
        chipload_default=spec.chipload_mm if spec.chipload_mm > 0 else None,
    )
    mat_ctx = MaterialContext()
    mach_ctx = None
    if job is not None:
        try:
            from Path.Tool.Gui.FeedsSpeedsDialog import (
                adapt_machine_from_job, adapt_material_from_job,
            )
            mat_ctx = adapt_material_from_job(job)
            mach_ctx = adapt_machine_from_job(job)
        except Exception as e:
            fld_logger.debug(f"[CAM] Job material/machine adapter unavailable: {e}")
    res = resolve(tool_ctx, mat_ctx, OpContext(op_type=op_type), machine=mach_ctx)
    return SuggestedFeedsSpeeds(
        horiz_feed_mm_min=res.horiz_feed,
        vert_feed_mm_min=res.vert_feed,
        spindle_rpm=res.spindle_speed,
        source=res.source,
        confidence=res.confidence,
        warnings=tuple(res.warnings),
    )


def _suggest_from_presets(spec: ToolSpec, op_type: str) -> SuggestedFeedsSpeeds:
    """Headless stand-in for FreeCAD's `ToolPresetProvider` with no stock material."""
    best_preset = None
    best_score = 0.0
    for p in spec.presets:
        # A preset tied to a material cannot match when there is none.
        if p.get("material_hint") is not None:
            continue
        op_hint = p.get("op_type_hint")
        if op_hint is not None and op_hint != op_type:
            continue
        score = 0.15 + (0.40 if op_hint == op_type else 0.15)
        if score > best_score:
            best_score = score
            best_preset = p
    if best_preset is None:
        return SuggestedFeedsSpeeds()

    vc = best_preset.get("surface_speed")
    cl = best_preset.get("chipload")
    rpm = horiz = vert = None
    if vc is not None and spec.diameter_mm > 0:
        rpm = (float(vc) * 1000.0) / (math.pi * spec.diameter_mm)
    if rpm is not None and cl is not None:
        horiz = rpm * max(1, spec.flutes) * float(cl)
        vert = horiz * float(best_preset.get("vert_feed_ratio", 0.33))
    return SuggestedFeedsSpeeds(
        horiz_feed_mm_min=horiz,
        vert_feed_mm_min=vert,
        spindle_rpm=rpm,
        source=f"preset:tool/any/{best_preset.get('op_type_hint') or 'any'}",
        confidence=best_score,
    )
