# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/mesh/export_budget.py

How much memory a mesh export's octree build will need, before it runs.
Constants measured on a sphere (SdfSphereField r=50, 1 to 0.25 mm).
"""
import math
import os

from freecad.fields.core import fld_logger

# Kept leaves x h^2 / surface area, measured on a sphere (the kept shell is a little
# thicker than one cell).
LEAF_SHELL_FACTOR = 1.74
# Peak tracemalloc bytes per kept leaf during build: 52 MB / 54,632 at 1 mm,
# 821 MB / 872,576 at 0.25 mm.
PEAK_BYTES_PER_LEAF = 950
# Above this the export asks first.
WARN_BYTES = 4 * 1024 ** 3


def estimate_export(field, cell_size):
    """(leaves, peak_bytes) for meshing `field` at `cell_size` mm, or (None, None) when the
    field's box is not finite or the cell size is not positive.

    The surface area is the bounding box's, which over-estimates (about 1.9x on a sphere):
    the guard errs towards asking."""
    if not cell_size or cell_size <= 0:
        return None, None
    mn, mx = field.bounding_box()
    spans = [float(mx[i]) - float(mn[i]) for i in range(3)]
    if not all(math.isfinite(s) and s >= 0 for s in spans):
        return None, None
    dx, dy, dz = spans
    area = 2.0 * (dx * dy + dy * dz + dz * dx)
    leaves = LEAF_SHELL_FACTOR * area / (cell_size * cell_size)
    return int(leaves), int(leaves * PEAK_BYTES_PER_LEAF)


def physical_memory_bytes():
    """Installed RAM in bytes, or None when it can't be read."""
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError) as e:
        fld_logger.debug(f"export_budget: sysconf can't read the RAM ({e}); trying Windows")
    try:
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullTotalPhys)
    except Exception as e:
        fld_logger.debug(f"export_budget: installed RAM unknown ({e}); the export never refuses")
    return None


def export_verdict(peak_bytes, ram_bytes):
    """"refuse" above the installed RAM, "warn" above WARN_BYTES, else "ok".
    An unknown estimate is "ok"; unknown RAM never refuses."""
    if peak_bytes is None:
        return "ok"
    if ram_bytes is not None and peak_bytes > ram_bytes:
        return "refuse"
    if peak_bytes > WARN_BYTES:
        return "warn"
    return "ok"


def format_bytes(n):
    """'5.1 GB' at or above 1 GB, else '340 MB'."""
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    return f"{n / 1024 ** 2:.0f} MB"


def default_cell_size(field):
    """A coarse default cell size: 1/50 of the field's longest side, in [0.01, 10] mm, 2 decimals.
    1.0 when the box is unknown or not finite."""
    try:
        mn, mx = field.bounding_box()
        longest = max(float(mx[i]) - float(mn[i]) for i in range(3))
    except Exception:
        return 1.0
    if not math.isfinite(longest) or longest <= 0:
        return 1.0
    return round(min(10.0, max(0.01, longest / 50.0)), 2)
