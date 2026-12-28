# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-CPU CAM kernel: cutter profiles, height maps, drop, gouge checking."""

from freecad.fields.core.cam.bit_profile import (
    BIT_KINDS,
    BitProfile,
    expanded_profile,
    scallop_to_stepover,
    stepover_to_scallop,
)

__all__ = [
    "BIT_KINDS",
    "BitProfile",
    "expanded_profile",
    "scallop_to_stepover",
    "stepover_to_scallop",
]
