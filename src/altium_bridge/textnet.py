"""Canonical *text* netlist + semantic diff.

Why this exists: reading the JSON netlist is great for machines, but it is
verbose (every terminal is an object) and it mixes structure with metadata in a
way that makes "what actually changed?" hard to see. This module renders the
same data as a compact, human- and LLM-readable text document and can diff two
such documents *semantically* (by net membership, not by line offset).

The format is intentionally close to what SKiDL/atopile-style tools emit
(``net name: pin pin pin``) while staying a *pure projection* of the Altium
files -- it is not an authoring source of truth.
"""

from __future__ import annotations

import re
from typing import Any

FORMAT_VERSION = "altium-textnet v1"

_DNP_MARK = "!"


def _sheet_short(name: Any) -> str:
    if not name:
        return "?"
    text = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    for suffix in (".SchDoc", ".schdoc"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text


def _net_attrs(net: dict[str, Any]) -> list[str]:
    attrs: list[str] = []
    volts = net.get("nominal_v")
    supply = net.get("supply_rule") or {}
    if isinstance(supply, dict):
        if volts is None:
            volts = supply.get("voltage")
        if supply.get("supply_net"):
            attrs.append(f"supply={supply['supply_net']}")
    if net.get("is_ground"):
        attrs.append("GND")
    elif net.get("is_power_rail"):
        attrs.append("rail")
    if volts:
        attrs.append(f"V={volts}")
    if net.get("voltage_basis"):
        attrs.append(f"vsrc={net.get('voltage_basis')}")
    if net.get("domain") and net.get("domain") != "unknown":
        attrs.append(f"domain={net.get('domain')}")
    if net.get("auto_named"):
        attrs.append("auto")
    if net.get("is_cross_sheet"):
        attrs.append(f"sheets={net.get('sheet_count')}")
    elif net.get("sheets"):
        attrs.append(f"sheet={_sheet_short((net.get('sheets') or ['?'])[0])}")
    labels = net.get("labels") or []
    if labels:
        attrs.append("label=" + "|".join(labels))
    return attrs


def _pin_ids(net: dict[str, Any]) -> list[str]:
    pins = net.get("pins_by_designator") or {}
    out: list[str] = []
    for des in sorted(pins, key=lambda d: (len(d), d)):
        for pin in sorted((pins[des] or []), key=lambda p: (len(str(p)), str(p))):
            out.append(f"{des}.{pin}")
    return out


def render_text(payload: dict[str, Any], components: list[dict[str, Any]] | None = None,
                title: str | None = None) -> str:
    """Render a netlist payload (from ``cmd_netlist``) as a text document."""
    lines: list[str] = []
    name = title or "netlist"
    net_count = payload.get("net_count", len(payload.get("nets") or []))
    sheets = payload.get("sheets") or []
    lines.append(f"# {FORMAT_VERSION}")
    lines.append(f"# source: {name}")
    if sheets:
        names = [s.get("filename") if isinstance(s, dict) else s for s in sheets]
        lines.append("# sheets: " + ", ".join(_sheet_short(s) for s in names))
    lines.append(f"# nets: {net_count}")
    if components is not None:
        lines.append(f"# components: {len(components)}")
        lines.append("")
        lines.append("components:")
        for comp in sorted(components, key=lambda c: _deskey(str(c.get('designator')))):
            des = str(comp.get("designator"))
            bits = [des]
            mark = _DNP_MARK if (comp.get("dnp") or comp.get("fitted") is False) else ""
            value = comp.get("value")
            if value:
                bits.append(str(value))
            fp = comp.get("footprint")
            if fp:
                bits.append(f"({fp})")
            if mark:
                bits.append(mark)
            lines.append("  " + " ".join(bits))

    lines.append("")
    lines.append("nets:")
    for net in payload.get("nets") or []:
        attrs = _net_attrs(net)
        pins = _pin_ids(net)
        head = str(net.get("name"))
        if attrs:
            head += " [" + ", ".join(attrs) + "]"
        lines.append(f"  {head}: " + " ".join(pins))
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# semantic diff
# --------------------------------------------------------------------------- #

def _net_signature(net: dict[str, Any]) -> frozenset[str]:
    return frozenset(_pin_ids(net))


def diff_netlists(
    a: dict[str, Any],
    b: dict[str, Any],
    a_components: list[dict[str, Any]] | None = None,
    b_components: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare two netlist payloads by connectivity, not by text lines.

    Returns added/removed nets, nets whose pin membership changed, plus
    component-level add/remove/value changes (when components are supplied).
    """
    a_map = {str(n.get("name")): n for n in a.get("nets") or []}
    b_map = {str(n.get("name")): n for n in b.get("nets") or []}
    a_sigs = {k: _net_signature(v) for k, v in a_map.items()}
    b_sigs = {k: _net_signature(v) for k, v in b_map.items()}

    added = sorted(set(b_map) - set(a_map))
    removed = sorted(set(a_map) - set(b_map))
    changed: list[dict[str, Any]] = []
    for name in sorted(set(a_map) & set(b_map)):
        sa, sb = a_sigs[name], b_sigs[name]
        if sa == sb:
            continue
        changed.append(
            {
                "net": name,
                "added_pins": sorted(sb - sa),
                "removed_pins": sorted(sa - sb),
                "before": sorted(sa),
                "after": sorted(sb),
            }
        )

    result: dict[str, Any] = {
        "nets_added": added,
        "nets_removed": removed,
        "nets_changed": changed,
        "counts": {
            "nets_added": len(added),
            "nets_removed": len(removed),
            "nets_changed": len(changed),
        },
    }

    if a_components is not None and b_components is not None:
        a_c = {str(c.get("designator")): c for c in a_components}
        b_c = {str(c.get("designator")): c for c in b_components}
        comp_added = sorted(set(b_c) - set(a_c), key=_deskey)
        comp_removed = sorted(set(a_c) - set(b_c), key=_deskey)
        value_changes: list[dict[str, Any]] = []
        for des in sorted(set(a_c) & set(b_c), key=_deskey):
            av, bv = a_c[des].get("value"), b_c[des].get("value")
            if str(av) != str(bv):
                value_changes.append({"designator": des, "before": av, "after": bv})
        result["components_added"] = comp_added
        result["components_removed"] = comp_removed
        result["components_value_changed"] = value_changes
        result["counts"].update(
            {
                "components_added": len(comp_added),
                "components_removed": len(comp_removed),
                "components_value_changed": len(value_changes),
            }
        )
    return result


def _deskey(des: str) -> tuple[str, int, str]:
    """Sort designators by letter group then numeric suffix (R2 < R10)."""
    m = re.match(r"([A-Za-z]+)(\d*)", str(des))
    if not m:
        return ("~", 0, str(des))
    prefix, num = m.group(1), m.group(2)
    return (prefix, int(num) if num else 0, str(des))


def is_empty_diff(diff: dict[str, Any]) -> bool:
    return all(v == 0 for v in (diff.get("counts") or {}).values())
