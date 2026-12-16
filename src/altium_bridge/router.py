"""Apply a JSON route spec to a PcbDoc (the base for the AI routing loop).

A route spec is intentionally simple and LLM-friendly:

```json
{
  "tracks": [
    {"start_mm": [x, y], "end_mm": [x, y], "width_mm": 0.25,
     "layer": "Top Layer", "net": "GND"}
  ],
  "vias": [
    {"position_mm": [x, y], "diameter_mm": 0.6, "hole_size_mm": 0.3,
     "net": "GND", "layer_start": "Top Layer", "layer_end": "Bottom Layer"}
  ],
  "regions": [
    {"outline_points_mm": [[x, y], ...], "layer": "Top Layer", "net": "GND",
     "kind": "copper"}
  ]
}
```

All coordinates and sizes are in **millimetres**. Internally they are converted
to mils for the altium_monkey authoring API.

The router validates each entry, applies it via the AltiumPcbDoc authoring API,
and returns a report of what was added. It does not run copper pour.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .units import mm_to_mils, point_mm_to_mils


@dataclass
class RouteReport:
    added_tracks: int = 0
    added_vias: int = 0
    added_regions: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added_tracks": self.added_tracks,
            "added_vias": self.added_vias,
            "added_regions": self.added_regions,
            "errors": self.errors,
        }


_KIND_MAP = {
    "copper": 0,  # PcbRegionKind.COPPER
    "board_cutout": 0,
}


def _as_point(value: Any, where: str, errors: list[str]) -> tuple[float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        errors.append(f"{where}: expected [x, y], got {value!r}")
        return None
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError):
        errors.append(f"{where}: non-numeric coordinates {value!r}")
        return None


def apply_route(board: Any, spec: dict[str, Any], units: str = "mm") -> RouteReport:
    """Apply a route ``spec`` to ``board`` and return a report.

    ``spec`` coordinates/sizes are in millimetres; ``units`` must be ``"mm"``.
    """
    from altium_monkey.altium_pcb_enums import PcbRegionKind

    report = RouteReport()

    for idx, entry in enumerate(spec.get("tracks") or []):
        where = f"tracks[{idx}]"
        start = _as_point(entry.get("start_mm"), f"{where}.start_mm", report.errors)
        end = _as_point(entry.get("end_mm"), f"{where}.end_mm", report.errors)
        if start is None or end is None:
            continue
        try:
            board.add_track(
                point_mm_to_mils(start),
                point_mm_to_mils(end),
                width_mils=mm_to_mils(float(entry.get("width_mm", 0.25))),
                layer=entry.get("layer", "Top Layer"),
                net=entry.get("net"),
            )
            report.added_tracks += 1
        except Exception as exc:  # noqa: BLE001
            report.errors.append(f"{where}: {type(exc).__name__}: {exc}")

    for idx, entry in enumerate(spec.get("vias") or []):
        where = f"vias[{idx}]"
        pos = _as_point(entry.get("position_mm"), f"{where}.position_mm", report.errors)
        if pos is None:
            continue
        try:
            board.add_via(
                position_mils=point_mm_to_mils(pos),
                diameter_mils=mm_to_mils(float(entry.get("diameter_mm", 0.6))),
                hole_size_mils=mm_to_mils(float(entry.get("hole_size_mm", 0.3))),
                layer_start=entry.get("layer_start", "Top Layer"),
                layer_end=entry.get("layer_end", "Bottom Layer"),
                net=entry.get("net"),
            )
            report.added_vias += 1
        except Exception as exc:  # noqa: BLE001
            report.errors.append(f"{where}: {type(exc).__name__}: {exc}")

    for idx, entry in enumerate(spec.get("regions") or []):
        where = f"regions[{idx}]"
        raw_points = entry.get("outline_points_mm") or []
        points: list[tuple[float, float]] = []
        for pidx, raw in enumerate(raw_points):
            pt = _as_point(raw, f"{where}.outline_points_mm[{pidx}]", report.errors)
            if pt is not None:
                points.append(point_mm_to_mils(pt))
        if len(points) < 3:
            report.errors.append(f"{where}: need >=3 valid outline points, got {len(points)}")
            continue
        raw_kind = entry.get("kind", "copper")
        kind = raw_kind
        if isinstance(raw_kind, str):
            kind = _KIND_MAP.get(raw_kind.lower())
            if kind is None:
                try:
                    kind = PcbRegionKind[raw_kind.upper()]
                except KeyError:
                    report.errors.append(f"{where}: unknown kind {raw_kind!r}; using copper")
                    kind = PcbRegionKind.COPPER
        try:
            board.add_region(
                outline_points_mils=points,
                layer=entry.get("layer", "Top Layer"),
                kind=kind,
                net=entry.get("net"),
                is_board_cutout=bool(entry.get("is_board_cutout", False)),
                is_keepout=bool(entry.get("is_keepout", False)),
            )
            report.added_regions += 1
        except Exception as exc:  # noqa: BLE001
            report.errors.append(f"{where}: {type(exc).__name__}: {exc}")

    return report
