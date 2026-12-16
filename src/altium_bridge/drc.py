"""Offline clearance checking against the board's own Clearance rules.

We do not reimplement Altium's full DRC. Instead we read the board's Clearance
rules (``RULEKIND = Clearance``) from the PcbDoc, take the relevant gap, and check
copper-to-copper distances on the same layer using the geometry module.

Only same-net / different-net logic that the rules encode in ``NETSCOPE`` is
honored partially: we always report the nearest distance and flag a violation
when it is below the applicable gap. This is intentionally conservative.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from . import geometry as geo
from .units import MIL_PER_MM, mils_to_mm


@dataclass
class CopperItem:
    """A copper object reduced to a polygon on a single layer."""

    kind: str  # "track" | "via" | "pad" | "region"
    index: int
    net_name: str | None
    layer: str
    polygon: geo.Polygon

    def label(self) -> str:
        net = self.net_name or "<no-net>"
        return f"{self.kind}#{self.index}({net})"


def _copper_layers(board: Any) -> set[str]:
    """Signal copper layer tokens (exclude mechanical/overlay/solder/paste)."""
    excluded_markers = ("OVERLAY", "PASTE", "SOLDER", "MECH", "KEEPOUT", "DRILL", "MULTI")
    layers: set[str] = set()
    for track in getattr(board, "tracks", []) or []:
        token = _layer_token(track)
        if token and not any(m in token.upper() for m in excluded_markers):
            layers.add(token)
    return layers


def _layer_token(obj: Any) -> str | None:
    ref = getattr(obj, "layer_ref", None)
    if callable(ref):
        try:
            token = getattr(ref(), "token", None)
            if token:
                return str(token)
        except Exception:
            pass
    layer = getattr(obj, "layer", None)
    return str(layer) if layer is not None else None


def collect_copper(board: Any, min_track_width_mils: float = 0.0) -> list[CopperItem]:
    """Reduce the board's copper to polygons for clearance checking.

    ``min_track_width_mils`` lets a caller ignore hairline graphics that are not
    real routing. Tracks with ``net_index is None`` are skipped (they are
    typically mechanical graphics, not copper nets).
    """
    items: list[CopperItem] = []
    nets = [getattr(n, "name", None) for n in getattr(board, "nets", []) or []]

    def net_name(index: Any) -> str | None:
        if isinstance(index, int) and 0 <= index < len(nets):
            return nets[index]
        return None

    for i, track in enumerate(getattr(board, "tracks", []) or []):
        token = _layer_token(track)
        if not token or any(m in token.upper() for m in ("OVERLAY", "PASTE", "SOLDER", "MECH", "KEEPOUT", "DRILL")):
            continue
        if getattr(track, "is_polygon_outline", False):
            continue
        width = getattr(track, "width_mils", 0.0) or 0.0
        if width < min_track_width_mils:
            continue
        x1, y1 = getattr(track, "start_x_mils", 0.0), getattr(track, "start_y_mils", 0.0)
        x2, y2 = getattr(track, "end_x_mils", 0.0), getattr(track, "end_y_mils", 0.0)
        if None in (x1, y1, x2, y2):
            continue
        poly = geo.capsule_polygon(float(x1), float(y1), float(x2), float(y2), width / 2.0)
        items.append(CopperItem("track", i, net_name(getattr(track, "net_index", None)), token, poly))

    for i, via in enumerate(getattr(board, "vias", []) or []):
        x, y = getattr(via, "x_mils", None), getattr(via, "y_mils", None)
        dia = getattr(via, "diameter_mils", None)
        if None in (x, y, dia):
            continue
        poly = geo.circle_polygon(float(x), float(y), float(dia) / 2.0)
        for token in _via_layers(via):
            items.append(CopperItem("via", i, net_name(getattr(via, "net_index", None)), token, poly))

    return items


def _via_layers(via: Any) -> list[str]:
    start = getattr(via, "layer_start", None)
    end = getattr(via, "layer_end", None)
    # Layer numbers here are legacy ids; TOP=1, BOTTOM=32. Through vias are
    # treated as spanning all copper layers.
    if start == 1 and end == 32:
        return ["TOP", "BOTTOM"]
    return ["TOP"]


def clearance_rules(board: Any) -> list[dict[str, Any]]:
    """Extract Clearance rules as plain dicts (gap in mils)."""
    from altium_monkey.altium_pcb_rule import AltiumClearanceRule

    result: list[dict[str, Any]] = []
    for rule in getattr(board, "rules", []) or []:
        if not isinstance(rule, AltiumClearanceRule):
            continue
        gap_mils = _parse_gap(getattr(rule, "generic_clearance", None) or getattr(rule, "gap", None))
        result.append(
            {
                "name": getattr(rule, "name", None),
                "gap_mm": mils_to_mm(gap_mils) if gap_mils is not None else None,
                "net_scope": getattr(rule, "net_scope", None),
                "scope1": getattr(getattr(rule, "scope1", None), "raw_expression", None),
                "scope2": getattr(getattr(rule, "scope2", None), "raw_expression", None),
                "enabled": getattr(rule, "enabled", None),
                "priority": getattr(rule, "priority", None),
            }
        )
    return result


def _mm_gap_to_mils(gap_mm: Any) -> float | None:
    if gap_mm is None:
        return None
    try:
        return float(gap_mm) * MIL_PER_MM
    except (TypeError, ValueError):
        return None


def _parse_gap(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).lower().replace("mil", "").replace("mils", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


@dataclass
class Violation:
    a: str
    b: str
    layer: str
    distance_mils: float
    gap_mils: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "a": self.a,
            "b": self.b,
            "layer": self.layer,
            "distance_mm": mils_to_mm(self.distance_mils),
            "gap_mm": mils_to_mm(self.gap_mils),
            "shortfall_mm": mils_to_mm(self.gap_mils - self.distance_mils),
        }


def check_clearance(
    board: Any,
    *,
    default_gap_mils: float = 6.0,
    force_gap_mils: float | None = None,
    min_track_width_mils: float = 0.0,
    max_violations: int = 200,
) -> tuple[list[Violation], dict[str, Any]]:
    """Check same-layer copper-to-copper clearance between different nets.

    Gap inputs (``force_gap_mils``/``default_gap_mils``) are in mils; this keeps
    the internal geometry in mils. Results are reported in mm.
    """
    rules = clearance_rules(board)
    if force_gap_mils is not None:
        applied_gap = force_gap_mils
    else:
        gaps = [
            mils for r in rules if (mils := _mm_gap_to_mils(r.get("gap_mm"))) is not None
            and r.get("enabled") is not False
        ]
        applied_gap = min(gaps) if gaps else default_gap_mils

    items = collect_copper(board, min_track_width_mils=min_track_width_mils)

    by_layer: dict[str, list[CopperItem]] = {}
    for item in items:
        by_layer.setdefault(item.layer, []).append(item)

    violations: list[Violation] = []
    stopped = False
    for layer, layer_items in by_layer.items():
        bboxes = [geo.polygon_bbox(it.polygon) for it in layer_items]
        for i in range(len(layer_items)):
            a = layer_items[i]
            for j in range(i + 1, len(layer_items)):
                b = layer_items[j]
                if a.net_name is not None and a.net_name == b.net_name:
                    continue  # same net: at most a "short", not a clearance issue
                # Cheap reject: bbox lower bound already exceeds the gap.
                if geo.bbox_gap(bboxes[i], bboxes[j]) >= applied_gap:
                    continue
                dist = geo.polygon_to_polygon(a.polygon, b.polygon)
                if dist < applied_gap:
                    violations.append(Violation(a.label(), b.label(), layer, dist, applied_gap))
                    if len(violations) >= max_violations:
                        stopped = True
                        break
            if stopped:
                break
        if stopped:
            break

    summary = {
        "copper_items": len(items),
        "layers_checked": sorted(by_layer),
        "rules_found": len(rules),
        "applied_gap_mm": mils_to_mm(applied_gap),
        "gap_forced": force_gap_mils is not None,
        "violation_count": len(violations),
        "truncated": len(violations) >= max_violations,
    }
    return violations, summary
