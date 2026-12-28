# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/gouge_check.py

Vectorized, BitProfile-aware gouge verification over Path.Path / Path.Command sequences.
Path Z coordinates are always tool-TIP heights.
"""

import math
import numpy as np
import FreeCAD
from freecad.fields.core import fld_logger
from freecad.fields.core.sdf.sdf_constants import DEFAULT_MODEL_TOLERANCE_MM
from freecad.fields.core.cam.bit_profile import BitProfile, expanded_profile
from freecad.fields.core.cam.heightmap import make_clearance


_BATCH = 20000       # path samples checked between two progress calls


def detect_gouges_profile(
    field,
    path,
    profile: BitProfile,
    stock_to_leave: float = 0.0,
    sample_spacing: float = 0.5,
    tolerance: float = DEFAULT_MODEL_TOLERANCE_MM,
    disc_spacing: float = 0.25,
    progress=None,
):
    """Verify no command or interpolated segment of `path` violates `profile` + `stock_to_leave`.

    Returns list[dict] with keys {"index", "command", "point", "depth"}, at most one
    worst-gouge entry per offending command. Logs warnings via `fld_logger.warn`. None when
    `progress(done, total)` returned False.
    """
    commands = path.Commands if hasattr(path, "Commands") else list(path)
    if not commands:
        return []

    eff_profile, z_shift = expanded_profile(profile, stock_to_leave)
    clear = make_clearance(field, eff_profile, disc_spacing=disc_spacing)
    lip = max(float(field.lipschitz()), 1.0)
    # Field threshold equivalent to `tolerance` mm of penetration (conservative when lip >= 1):
    thresh = -(float(tolerance) + 1e-4)

    samples_xyz = []
    sample_cmd_idx = []
    cmd_strings = {}

    curr_x, curr_y, curr_z = 0.0, 0.0, 0.0
    has_pos = False

    for idx, cmd in enumerate(commands):
        name = cmd.Name
        params = cmd.Parameters
        if not name or name.startswith("("):
            continue
        next_x = float(params.get("X", curr_x))
        next_y = float(params.get("Y", curr_y))
        next_z = float(params.get("Z", curr_z))
        cmd_strings[idx] = f"{name} " + " ".join(f"{k}{v}" for k, v in params.items())

        if not has_pos:
            curr_x, curr_y, curr_z = next_x, next_y, next_z
            has_pos = True
            if name in ("G0", "G1", "G2", "G3"):
                samples_xyz.append((curr_x, curr_y, curr_z - z_shift))
                sample_cmd_idx.append(idx)
            continue

        if name in ("G0", "G1"):
            dx, dy, dz = next_x - curr_x, next_y - curr_y, next_z - curr_z
            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            if dist > 1e-6:
                n_s = max(2, int(math.ceil(dist / sample_spacing)) + 1)
                t = np.linspace(0.0, 1.0, n_s)
                for tv in t:
                    samples_xyz.append((curr_x + dx * tv, curr_y + dy * tv, curr_z + dz * tv - z_shift))
                    sample_cmd_idx.append(idx)
            else:
                samples_xyz.append((next_x, next_y, next_z - z_shift))
                sample_cmd_idx.append(idx)
        elif name in ("G2", "G3"):
            I = float(params.get("I", 0.0))
            J = float(params.get("J", 0.0))
            cx, cy = curr_x + I, curr_y + J
            r_avg = 0.5 * (math.hypot(curr_x - cx, curr_y - cy) + math.hypot(next_x - cx, next_y - cy))
            th0 = math.atan2(curr_y - cy, curr_x - cx)
            th1 = math.atan2(next_y - cy, next_x - cx)
            dth = th1 - th0
            if name == "G3" and dth <= 0.0:
                dth += 2.0 * math.pi
            elif name == "G2" and dth >= 0.0:
                dth -= 2.0 * math.pi
            arc_len = math.hypot(r_avg * abs(dth), next_z - curr_z)
            n_s = max(2, int(math.ceil(arc_len / sample_spacing)) + 1) if arc_len > 1e-6 else 1
            for tv in np.linspace(0.0, 1.0, n_s):
                ang = th0 + dth * tv
                zv = curr_z + (next_z - curr_z) * tv - z_shift
                samples_xyz.append((cx + r_avg * math.cos(ang), cy + r_avg * math.sin(ang), zv))
                sample_cmd_idx.append(idx)

        curr_x, curr_y, curr_z = next_x, next_y, next_z

    if not samples_xyz:
        return []

    arr = np.asarray(samples_xyz, dtype=np.float64)
    c_vals = np.empty(len(arr))
    for s in range(0, len(arr), _BATCH):
        part = arr[s:s + _BATCH]
        c_vals[s:s + _BATCH] = clear(part[:, 0], part[:, 1], part[:, 2]) / lip
        if progress is not None and progress(min(s + _BATCH, len(arr)), len(arr)) is False:
            return None
    gouges = []
    cmd_arr = np.asarray(sample_cmd_idx, dtype=np.int64)
    bad_indices = np.flatnonzero(c_vals < thresh)
    seen_cmds = {}
    for bi in bad_indices:
        cidx = int(cmd_arr[bi])
        depth = float(-c_vals[bi])
        if cidx not in seen_cmds or depth > seen_cmds[cidx][0]:
            pt = FreeCAD.Vector(float(arr[bi, 0]), float(arr[bi, 1]), float(arr[bi, 2] + z_shift))
            seen_cmds[cidx] = (depth, pt)

    for cidx in sorted(seen_cmds):
        depth, pt = seen_cmds[cidx]
        g = {"index": cidx, "command": cmd_strings[cidx], "point": pt, "depth": depth}
        gouges.append(g)
        fld_logger.warn(
            f"CAM Gouge Warning: Command {cidx} ({g['command']}) gouges by {depth:.4f} mm "
            f"at Vector({pt.x:.2f}, {pt.y:.2f}, {pt.z:.2f})"
        )
    return gouges
