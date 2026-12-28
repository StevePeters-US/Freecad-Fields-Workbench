# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/npz_io.py

Crash-safe `.npz` writes. Sidecar grids and user brushes are the only copy of the user's
work, so a write goes to a temp file in the same directory and replaces the target in one
`os.replace`: a crash, a full disk or an exception mid-write leaves the old file whole.
"""
import os
import numpy as np

#: Most voxels per side of a stored grid. A file that declares more is not read.
MAX_GRID_SIDE = 512


def _declared(npz, name):
    """(shape, dtype) an array in an open `.npz` declares, without reading the array."""
    with npz.zip.open(name + ".npy") as f:
        version = np.lib.format.read_magic(f)
        read = {(1, 0): np.lib.format.read_array_header_1_0,
                (2, 0): np.lib.format.read_array_header_2_0}.get(version)
        if read is None:
            raise ValueError(f"{name}: unknown array version {version}")
        shape, _fortran, dtype = read(f)
    return shape, dtype


def read_grid(npz):
    """(data as float32, resolution) of a voxel grid in an open `.npz`; ValueError when the data
    isn't the size its resolution says. The file may come from anyone: the declared sizes are
    checked before the data is read, as the graphics card reads as many voxels as declared."""
    if _declared(npz, "resolution")[0] != (3,):
        raise ValueError("resolution is not three numbers")
    resolution = tuple(int(r) for r in npz["resolution"])
    if not all(2 <= r <= MAX_GRID_SIDE for r in resolution):
        raise ValueError(f"resolution {resolution} is not within 2..{MAX_GRID_SIDE}")
    shape, dtype = _declared(npz, "data")
    if shape != resolution or dtype.kind not in "fiu":
        raise ValueError(f"data is {dtype} {shape}, not numbers of the resolution {resolution}")
    return npz["data"].astype(np.float32), resolution


def read_size(npz):
    """The (x, y, z) size of a voxel grid in an open `.npz`; ValueError unless each is a
    positive number."""
    if _declared(npz, "size")[0] != (3,):
        raise ValueError("size is not three numbers")
    size = tuple(float(s) for s in npz["size"])
    if not all(np.isfinite(s) and s > 0 for s in size):
        raise ValueError(f"size {size} is not positive")
    return size


def atomic_savez(path, **arrays):
    """Write `arrays` compressed to `path`, replacing it atomically.

    The temp file is `path + ".tmp"` in the same directory (os.replace is only atomic
    within one filesystem). It is written through a file object so numpy does not
    append a second `.npz` suffix. On any exception the temp file is removed and the
    exception re-raised; `path` is untouched.
    """
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            np.savez_compressed(f, **arrays)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
