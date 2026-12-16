"""Unit conversions. Altium's native authoring API uses mils internally, but the
bridge exposes everything to callers in millimetres.
"""

from __future__ import annotations

MM_PER_MIL = 0.0254
MIL_PER_MM = 1.0 / MM_PER_MIL


def mils_to_mm(value: float | None, digits: int = 5) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value) * MM_PER_MIL, digits)
    except (TypeError, ValueError):
        return None


def mm_to_mils(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value) * MIL_PER_MM
    except (TypeError, ValueError):
        return None


def point_mils_to_mm(point: tuple[float, float]) -> tuple[float, float]:
    return (point[0] * MM_PER_MIL, point[1] * MM_PER_MIL)


def point_mm_to_mils(point: tuple[float, float]) -> tuple[float, float]:
    return (point[0] * MIL_PER_MM, point[1] * MIL_PER_MM)
