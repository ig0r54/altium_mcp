"""Serialize altium_monkey objects into LLM-friendly JSON payloads.

All geometric values are emitted in **millimetres** (keys suffixed ``_mm``).
This module is deliberately tolerant: altium_monkey's object model is a mix of
dataclasses, slots classes, and thin wrappers over raw records. We read via
``getattr`` with fallbacks and never mutate the source objects.
"""

from __future__ import annotations

from typing import Any, Iterable

from .units import mils_to_mm

RAW_MILS_DIVISOR = 10000.0
"""Altium stores internal units as 1/10000 mil. Raw values divide by this."""


def raw_to_mils(value: Any) -> float | None:
    """Convert an internal-unit integer to mils. Pass through floats."""
    if value is None:
        return None
    try:
        return round(float(value) / RAW_MILS_DIVISOR, 4)
    except (TypeError, ValueError):
        return None


def _layer_token(obj: Any) -> str | None:
    """Best-effort human layer name for PCB objects."""
    layer_ref = getattr(obj, "layer_ref", None)
    if callable(layer_ref):
        try:
            ref = layer_ref()
            token = getattr(ref, "token", None)
            if token:
                return str(token)
        except Exception:
            pass
    layer = getattr(obj, "layer", None)
    if layer is None:
        return None
    return str(layer)


def _parse_mils_str(value: Any) -> float | None:
    """Parse values like ``'5531.746mil'`` or bare numbers into mils."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 4)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("mil", "").replace("mils", "").strip()
    try:
        return round(float(text), 4)
    except ValueError:
        return None


def _parse_rotation(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(str(value).strip()), 4)
    except (TypeError, ValueError):
        return None


def _mm(value: Any) -> float | None:
    """Coerce a mils value (number or ``'x mil'`` string) to mm."""
    return mils_to_mm(_parse_mils_str(value))


def serialize_component(component: Any) -> dict[str, Any]:
    """Project-level or PCB component summary (positions in mm)."""
    x_mils = getattr(component, "x_mils", None)
    if x_mils is None:
        x_mils = getattr(component, "x", None)
    y_mils = getattr(component, "y_mils", None)
    if y_mils is None:
        y_mils = getattr(component, "y", None)
    return {
        "designator": getattr(component, "designator", None),
        "value": getattr(component, "value", None),
        "footprint": getattr(component, "footprint", None),
        "library_ref": getattr(component, "library_ref", None),
        "description": getattr(component, "description", None),
        "layer": getattr(component, "layer", None),
        "x_mm": _mm(x_mils),
        "y_mm": _mm(y_mils),
        "rotation": _parse_rotation(getattr(component, "rotation", None)),
        "parameters": dict(getattr(component, "parameters", {}) or {}),
    }


def _sheet_from_component_id(component_id: Any) -> str | None:
    """Extract the source sheet filename from a compiled component id.

    Component ids look like
    ``physical:0:logical:0:OT-DRIVER.SchDoc:component:XXXX``.
    """
    if not component_id:
        return None
    parts = str(component_id).split(":")
    for part in parts:
        if part.lower().endswith((".schdoc",)):
            return part
    return None


def serialize_terminal(terminal: Any) -> dict[str, Any]:
    """A netlist terminal (one pin occurrence)."""
    if isinstance(terminal, dict):
        component_id = terminal.get("component_id")
        return {
            "designator": terminal.get("designator"),
            "pin": terminal.get("pin"),
            "pin_name": terminal.get("pin_name"),
            "pin_type": terminal.get("pin_type"),
            "component_id": component_id,
            "sheet": terminal.get("sheet") or _sheet_from_component_id(component_id),
        }
    component_id = getattr(terminal, "component_id", None)
    return {
        "designator": getattr(terminal, "designator", None),
        "pin": getattr(terminal, "pin", None),
        "pin_name": getattr(terminal, "pin_name", None),
        "pin_type": getattr(terminal, "pin_type", None),
        "component_id": component_id,
        "sheet": _sheet_from_component_id(component_id),
    }


def serialize_net(net: Any) -> dict[str, Any]:
    """A schematic netlist net with its terminals grouped by designator."""
    terminals = [serialize_terminal(t) for t in (getattr(net, "terminals", None) or [])]
    return {
        "name": getattr(net, "name", None),
        "auto_named": getattr(net, "auto_named", None),
        "terminal_count": len(terminals),
        "pins_by_designator": _group_pins(terminals),
        "terminals": terminals,
    }


def serialize_pcb_track(track: Any) -> dict[str, Any]:
    return {
        "layer": _layer_token(track),
        "net_index": getattr(track, "net_index", None),
        "start_mm": [
            mils_to_mm(getattr(track, "start_x_mils", None)),
            mils_to_mm(getattr(track, "start_y_mils", None)),
        ],
        "end_mm": [
            mils_to_mm(getattr(track, "end_x_mils", None)),
            mils_to_mm(getattr(track, "end_y_mils", None)),
        ],
        "width_mm": mils_to_mm(getattr(track, "width_mils", None)),
        "is_keepout": getattr(track, "is_keepout", None),
        "is_polygon_outline": getattr(track, "is_polygon_outline", None),
    }


def serialize_pcb_pad(pad: Any) -> dict[str, Any]:
    height_mils = getattr(pad, "height_mils", None)
    if height_mils is None:
        height_mils = raw_to_mils(getattr(pad, "height", None))
    return {
        "designator": getattr(pad, "designator", None),
        "component_index": getattr(pad, "component_index", None),
        "net_index": getattr(pad, "net_index", None),
        "layer": _layer_token(pad),
        "x_mm": mils_to_mm(getattr(pad, "x_mils", None)),
        "y_mm": mils_to_mm(getattr(pad, "y_mils", None)),
        "width_mm": mils_to_mm(getattr(pad, "width_mils", None)),
        "height_mm": mils_to_mm(height_mils),
        "hole_size_mm": mils_to_mm(getattr(pad, "hole_size_mils", None)),
        "is_smt": getattr(pad, "is_smt", None),
    }


def serialize_pcb_via(via: Any) -> dict[str, Any]:
    return {
        "x_mm": mils_to_mm(getattr(via, "x_mils", None)),
        "y_mm": mils_to_mm(getattr(via, "y_mils", None)),
        "diameter_mm": mils_to_mm(getattr(via, "diameter_mils", None)),
        "hole_size_mm": mils_to_mm(getattr(via, "hole_size_mils", None)),
        "net_index": getattr(via, "net_index", None),
        "layer_start": getattr(via, "layer_start", None),
        "layer_end": getattr(via, "layer_end", None),
    }


def serialize_pcb_region(region: Any) -> dict[str, Any]:
    vertices = getattr(region, "outline_vertices", None) or []
    outline: list[list[float | None]] = []
    for vertex in vertices:
        outline.append(
            [
                mils_to_mm(getattr(vertex, "x_mils", None)),
                mils_to_mm(getattr(vertex, "y_mils", None)),
            ]
        )
    return {
        "kind": getattr(region, "kind", None),
        "layer": _layer_token(region),
        "net_index": getattr(region, "net_index", None),
        "vertex_count": len(outline),
        "is_polygon_outline": getattr(region, "is_polygon_outline", None),
        "is_board_cutout": getattr(region, "is_board_cutout", None),
        "is_keepout": getattr(region, "is_keepout", None),
        "outline_mm": outline,
    }


def serialize_pcb_net(net: Any, index: int | None = None) -> dict[str, Any]:
    return {
        "name": getattr(net, "name", None),
        "index": index if index is not None else getattr(net, "index", None),
    }


def _limit(items: Iterable[Any], limit: int | None) -> list[Any]:
    result = list(items)
    if limit is not None and limit >= 0:
        return result[:limit]
    return result


def _group_pins(terminals: list[dict[str, Any]]) -> dict[str, list[str]]:
    by_designator: dict[str, list[str]] = {}
    for term in terminals:
        des = term.get("designator")
        pin = term.get("pin")
        if des is None:
            continue
        by_designator.setdefault(str(des), []).append(str(pin))
    return by_designator


def serialize_net_dict(net: dict[str, Any]) -> dict[str, Any]:
    """Summarize a net from the netlist JSON contract (``nets`` entries).

    Any enrichment keys added by :mod:`altium_bridge.enrich` (power-port styles,
    labels, supply-rule info) are passed through unchanged.
    """
    terminals = [serialize_terminal(t) for t in (net.get("terminals") or [])]
    sheets = sorted({t["sheet"] for t in terminals if t.get("sheet")})
    out: dict[str, Any] = {
        "name": net.get("name"),
        "auto_named": net.get("auto_named"),
        "terminal_count": len(terminals),
        "pins_by_designator": _group_pins(terminals),
        "sheet_count": len(sheets),
        "sheets": sheets,
        "is_cross_sheet": len(sheets) > 1,
        "terminals": terminals,
    }
    for key in (
        "power_port_styles",
        "power_port_texts",
        "labels",
        "is_power_rail",
        "is_ground",
        "supply_rule",
        "has_net_label",
        "nominal_v",
        "min_v",
        "max_v",
        "voltage_basis",
        "voltage_confidence",
        "voltage_evidence",
        "domain",
        "net_flags",
        "source",
        "loads",
    ):
        if key in net:
            out[key] = net[key]
    return out
