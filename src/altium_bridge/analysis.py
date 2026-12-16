"""Higher-level design checks built on top of the raw read commands.

These checks are intentionally *evidence-based*: every finding carries the
objects and parameter strings it was derived from, so an LLM (or a human) can
audit it. Nothing here mutates the design.

Checks implemented:
    check_nominals      value <-> Comment <-> Part Number consistency, DNP,
                        unresolved ``=Formula`` placeholders.
    check_voltage       voltage ratings of parts vs. the voltage of the net they
                        sit on (from supply rules, rail names, or an AC-DC part).
    check_unconnected   fitted parts with no netlist connection, and unconnected
                        power-type pins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import params as P

# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #

_GND_NAMES = {"GND", "AGND", "DGND", "GNDA", "GNDD", "VSS", "EARTH", "PE"}


def _pin_net_map(design: Any) -> dict[tuple[str, str], str]:
    """Map ``(designator, pin) -> net name`` from the compiled netlist."""
    out: dict[tuple[str, str], str] = {}
    for net in design.to_netlist().to_json().get("nets") or []:
        for term in net.get("terminals") or []:
            des = term.get("designator")
            pin = term.get("pin")
            if des is None or pin is None:
                continue
            out[(str(des), str(pin))] = net.get("name")
    return out


def _components(design: Any) -> list[dict[str, Any]]:
    return design.to_json().get("components") or []


def _ac_dc_max_vac(component: dict[str, Any]) -> float | None:
    """Extract the top of an ``...VAC`` range from a part description.

    Handles the AC-DC converter case, e.g. BP2525's
    ``"90-265VAC to 3.3V / 5V Non isolated"`` -> ``265.0``.
    """
    text = " ".join(
        str(v) for v in (component.get("parameters") or {}).values()
    ) + " " + str(component.get("description") or "")
    matches = re.findall(r"(\d+(?:[.,]\d+)?)\s*VAC", text, re.I)
    if not matches:
        return None
    return max(float(m.replace(",", ".")) for m in matches)


# --------------------------------------------------------------------------- #
# check: nominals
# --------------------------------------------------------------------------- #

@dataclass
class Finding:
    severity: str  # "error" | "warning" | "info"
    check: str
    designator: str | None
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "severity": self.severity,
            "check": self.check,
            "designator": self.designator,
            "message": self.message,
        }
        if self.evidence:
            out["evidence"] = self.evidence
        return out


def _pn_match(value_tokens: list[str], part_numbers: list[str]) -> bool:
    haystack = " ".join(part_numbers).upper().replace(" ", "")
    for token in value_tokens:
        needle = token.upper().replace(" ", "").replace("µ", "U")
        if needle and needle in haystack:
            return True
    return False


def check_nominals(design: Any) -> list[Finding]:
    findings: list[Finding] = []
    for comp in _components(design):
        des = comp.get("designator")
        p = {str(k): str(v) for k, v in (comp.get("parameters") or {}).items()}

        if comp.get("dnp") or comp.get("fitted") is False:
            findings.append(
                Finding(
                    "info",
                    "dnp",
                    des,
                    f"{des} is DNP (not fitted) in the current variant",
                    {"value": comp.get("value")},
                )
            )

        for key in ("Comment", "Value", "Part Number", "Manufacturer Part Number"):
            raw = p.get(key)
            if not raw or not raw.strip().startswith("="):
                continue
            # Formula parameters are normal in Altium; only Comment/Value affect
            # the human-visible BOM, so flag those louder than derived fields.
            severity = "warning" if key in ("Comment", "Value") else "info"
            findings.append(
                Finding(
                    severity,
                    "placeholder",
                    des,
                    f"{des}: parameter {key!r} is an unresolved formula {raw!r}",
                    {"parameter": key, "raw": raw},
                )
            )

        value = comp.get("value")
        parsed = P.parse_component_value(value)
        if not parsed:
            continue

        pns = [p[k] for k in ("Part Number", "Manufacturer Part Number") if p.get(k)]
        if pns and not _pn_match(parsed["tokens"], pns):
            findings.append(
                Finding(
                    "warning",
                    "value_pn_mismatch",
                    des,
                    f"{des}: value {value!r} does not appear in part number(s) {pns}",
                    {
                        "value": value,
                        "value_tokens": parsed["tokens"],
                        "part_numbers": pns,
                    },
                )
            )

        comment = p.get("Comment")
        parsed_comment = P.parse_component_value(comment) if comment else None
        if parsed_comment and parsed_comment["kind"] == parsed["kind"]:
            a, b = parsed["si"], parsed_comment["si"]
            if a and b and abs(a - b) / max(a, b) > 0.01:
                findings.append(
                    Finding(
                        "warning",
                        "value_comment_mismatch",
                        des,
                        f"{des}: value {value!r} != Comment {comment!r}",
                        {"value": value, "comment": comment},
                    )
                )

        pvalue = p.get("Value")
        parsed_pvalue = P.parse_component_value(pvalue) if pvalue else None
        if parsed_pvalue and parsed_pvalue["kind"] == parsed["kind"]:
            a, b = parsed["si"], parsed_pvalue["si"]
            if a and b and abs(a - b) / max(a, b) > 0.01:
                findings.append(
                    Finding(
                        "warning",
                        "value_param_mismatch",
                        des,
                        f"{des}: component value {value!r} != parameter 'Value' {pvalue!r}",
                        {"value": value, "parameter_value": pvalue},
                    )
                )
    return findings


# --------------------------------------------------------------------------- #
# check: voltage ratings vs net voltage
# --------------------------------------------------------------------------- #

_RAIL_PREFIXES = ("VCC", "VDD", "VBAT", "VUSB", "VBUS", "VIN", "V")


def _rail_voltage_from_name(name: str) -> float | None:
    """Infer a nominal voltage from a conventional rail name.

    Handles ``3V3``, ``+5``, ``5V``, ``+12``, ``VBUS5``, ``VCC3V3``, ``1V8``.
    Returns ``0.0`` for ground-ish names and ``None`` for anything that does not
    look like a rail (``AC1``, ``OT_N``, ``NetC4_1``).
    """
    flat = str(name).upper().replace(" ", "").strip()
    if not flat:
        return None
    if flat in _GND_NAMES or flat.startswith(("GND", "VSS", "AGND", "DGND")):
        return 0.0
    # 3V3 / 3V3D / 1V8 -- digit, V, digit  ->  3.3 / 1.8
    m = re.search(r"(\d+)V(\d+)", flat)
    if m:
        return float(m.group(1) + "." + m.group(2))
    body = flat.lstrip("+-")
    for prefix in _RAIL_PREFIXES:
        if body.startswith(prefix) and any(ch.isdigit() for ch in body):
            body = body[len(prefix):]
            break
    m = re.fullmatch(r"(\d+(?:\.\d+)?)V?", body)
    if m:
        value = float(m.group(1))
        if 0.0 < value <= 100.0:
            return value
    return None


def infer_net_voltages(design: Any) -> dict[str, dict[str, Any]]:
    """Best-effort per-net voltage with the evidence used to derive it.

    Sources, in priority order: board ``SupplyNets`` rules (when they carry a
    non-zero voltage), a rail name table, then the rectified DC bus of an AC-DC
    converter (``VAC`` rating x 1.414 for the net on its ``DRAIN`` pin).
    """
    board = None
    try:
        paths = design.get_pcbdoc_paths()
        if paths:
            board = design.load_pcbdoc(paths[0])
    except Exception:  # pragma: no cover - board optional for this check
        board = None

    result: dict[str, dict[str, Any]] = {}

    if board is not None:
        for rule in getattr(board, "rules", []) or []:
            if type(rule).__name__ != "AltiumSupplyNetsRule":
                continue
            m = re.search(r"InNet\('([^']+)'\)", str(getattr(rule, "scope1_expression", "")))
            volts = P.parse_number(getattr(rule, "voltage", None))
            if m and volts:
                result.setdefault(m.group(1), {"volts": volts, "basis": "supply_rule"})

    design_json = design.to_json()
    for comp in design_json.get("components") or []:
        max_vac = _ac_dc_max_vac(comp)
        if max_vac is None:
            continue
        dc_bus = round(max_vac * 1.414, 1)
        # find the net on this part's DRAIN pin
        for net in design.to_netlist().to_json().get("nets") or []:
            for term in net.get("terminals") or []:
                if term.get("designator") == comp.get("designator") and str(
                    term.get("pin_name", "")
                ).upper() == "DRAIN":
                    result.setdefault(
                        net["name"],
                        {
                            "volts": dc_bus,
                            "basis": "acdc_drain",
                            "source": f"{comp.get('designator')} ({comp.get('value')}) max {max_vac}VAC -> {dc_bus} VDC",
                        },
                    )

    for net in design.to_netlist().to_json().get("nets") or []:
        name = net.get("name")
        if name in result:
            continue
        volts = _rail_voltage_from_name(str(name))
        if volts is not None:
            result[name] = {"volts": volts, "basis": "name"}
    return result


def check_voltage(design: Any) -> list[Finding]:
    findings: list[Finding] = []
    pin_net = _pin_net_map(design)
    voltages = infer_net_voltages(design)

    for comp in _components(design):
        des = comp.get("designator")
        p = {str(k): str(v) for k, v in (comp.get("parameters") or {}).items()}
        rating = P.parse_voltage(p.get("Voltage"))
        if rating is None:
            continue
        nets = sorted(
            {pin_net[(des, str(i))] for i in range(1, 65) if (des, str(i)) in pin_net}
        )
        for net in nets:
            info = voltages.get(net)
            if not info or info["volts"] <= 0:
                continue
            if rating < info["volts"]:
                findings.append(
                    Finding(
                        "error",
                        "voltage_rating",
                        des,
                        (
                            f"{des} ({comp.get('value')}) rated {p.get('Voltage')} on net {net!r} "
                            f"which is ~{info['volts']}V"
                        ),
                        {
                            "rating_v": rating,
                            "rating_raw": p.get("Voltage"),
                            "net": net,
                            "net_volts": info["volts"],
                            "net_volts_basis": info["basis"],
                            "net_volts_source": info.get("source"),
                            "part_number": p.get("Part Number"),
                        },
                    )
                )
    return findings


# --------------------------------------------------------------------------- #
# check: unconnected
# --------------------------------------------------------------------------- #

def check_unconnected(design: Any) -> list[Finding]:
    findings: list[Finding] = []
    netlist = design.to_netlist().to_json()
    connected = {
        str(t.get("designator"))
        for net in netlist.get("nets") or []
        for t in net.get("terminals") or []
        if t.get("designator")
    }

    for comp in _components(design):
        des = comp.get("designator")
        if comp.get("fitted") is False or comp.get("dnp"):
            continue
        if des not in connected:
            findings.append(
                Finding(
                    "error",
                    "unconnected_component",
                    des,
                    f"{des} ({comp.get('value')}) is fitted but has no netlist connections",
                    {
                        "value": comp.get("value"),
                        "footprint": comp.get("footprint"),
                        "part_number": (comp.get("parameters") or {}).get("Part Number"),
                    },
                )
            )

    power_pins: list[dict[str, Any]] = []
    for doc in getattr(design, "schdocs", []) or []:
        try:
            pins = doc.get_all_pins()
        except Exception:  # pragma: no cover
            continue
        for pin in pins:
            elec = str(getattr(pin, "electrical", ""))
            if "POWER" not in elec.upper():
                continue
            key = (str(pin.component_designator), str(pin.designator))
            if key not in _pin_net_map(design):
                power_pins.append(
                    {
                        "designator": pin.component_designator,
                        "pin": pin.designator,
                        "pin_name": pin.name,
                        "electrical": elec,
                    }
                )
    if power_pins:
        findings.append(
            Finding(
                "info",
                "unconnected_power_pin",
                None,
                f"{len(power_pins)} power-type pin(s) are not connected to any net",
                {"pins": power_pins},
            )
        )
    return findings


# --------------------------------------------------------------------------- #
# runner
# --------------------------------------------------------------------------- #

CHECKS = {
    "nominals": check_nominals,
    "voltage": check_voltage,
    "unconnected": check_unconnected,
}


def run_checks(design: Any, only: list[str] | None = None) -> dict[str, Any]:
    selected = only or list(CHECKS)
    findings: list[Finding] = []
    for name in selected:
        fn = CHECKS.get(name)
        if fn is None:
            findings.append(Finding("info", "unknown_check", None, f"no such check: {name}"))
            continue
        findings.extend(fn(design))

    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (order.get(f.severity, 3), str(f.designator or ""), f.check))
    counts = {
        sev: sum(1 for f in findings if f.severity == sev)
        for sev in ("error", "warning", "info")
    }
    return {
        "checks": selected,
        "counts": counts,
        "findings": [f.to_dict() for f in findings],
    }
