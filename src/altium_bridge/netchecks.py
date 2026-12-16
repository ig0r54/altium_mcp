"""Net-aware schematic checks built on :mod:`altium_bridge.netmeta`.

These checks answer questions that plain connectivity cannot:

* two almost identically named rails where one has a source and the other has
  loads (a split net / typo island);
* a SOM pin whose documented IO domain is lower than the supply of the
  receiver it drives;
* a DNP resistor that would back-feed a higher rail into a 1.8 V control pin;
* a SOM pin whose schematic net name disagrees with the pin definition;
* a connector whose symbol pin count does not match its pin definition.

All checks are read-only and report ``unknown`` instead of inventing a voltage.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from . import params as P
from .config import ReviewConfig
from .findings import Finding
from .netmeta import (
    NetMeta,
    _domain_voltage,
    _lookup_rail,
    _prefix,
    build_net_metadata,
    normalize_net_name,
    similarity,
)
from .pinout import Pinout


@dataclass
class ReviewContext:
    design: Any
    netlist: dict[str, Any]
    components: list[dict[str, Any]]
    metadata: dict[str, NetMeta]
    config: ReviewConfig | None
    pinout: Pinout | None
    pin_net: dict[tuple[str, str], str]
    comp_by_des: dict[str, dict[str, Any]]
    pin_names: dict[tuple[str, str], str]
    net_by_name: dict[str, dict[str, Any]]

    def net_meta(self, name: str) -> NetMeta | None:
        return self.metadata.get(name)

    def comp(self, designator: str) -> dict[str, Any] | None:
        return self.comp_by_des.get(designator)

    def connectors(self) -> dict[str, str]:
        if self.config and self.config.connectors():
            return self.config.connectors()
        if self.pinout:
            return {name: name for name in self.pinout.connectors}
        return {"J1": "J1", "J2": "J2", "J3": "J3", "J4": "J4"}


def _pin_net_map(netlist: dict[str, Any]) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for net in netlist.get("nets") or []:
        name = str(net.get("name"))
        for term in net.get("terminals") or []:
            des, pin = term.get("designator"), term.get("pin")
            if des is not None and pin is not None:
                out[(str(des), str(pin))] = name
    return out


def _is_passive(comp: dict[str, Any]) -> bool:
    return _prefix(comp) in {"R", "C", "L", "TP", "D", "VD", "Q", "VT"}


def _series_ohms(comp: dict[str, Any]) -> float | None:
    parsed = P.parse_component_value(comp.get("value"))
    if not parsed or parsed.get("kind") != "R":
        return None
    return float(parsed.get("si") or 0.0)


def _related_nets(ctx: ReviewContext, net_name: str, max_depth: int = 2) -> set[str]:
    """Nets reachable through low-value series resistors (signal trace-through)."""
    seen = {net_name}
    frontier = {net_name}
    for _ in range(max_depth):
        nxt: set[str] = set()
        for name in frontier:
            for term in ctx.net_by_name.get(name, {}).get("terminals") or []:
                des = str(term.get("designator"))
                comp = ctx.comp(des) or {}
                if _prefix(comp) != "R":
                    continue
                ohms = _series_ohms(comp)
                if ohms is None or ohms > 1000.0:
                    continue
                pin = str(term.get("pin"))
                for (other_des, other_pin), other_net in ctx.pin_net.items():
                    if other_des != des or other_pin == pin or other_net in seen:
                        continue
                    other_meta = ctx.net_meta(other_net)
                    if other_meta and other_meta.is_ground:
                        continue
                    nxt.add(other_net)
        if not nxt:
            break
        seen.update(nxt)
        frontier = nxt
    return seen


def _component_power_rails(ctx: ReviewContext, designator: str) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for (des, pin), net_name in ctx.pin_net.items():
        if des != designator:
            continue
        pin_name = ctx.pin_names.get((des, pin), "").upper()
        if pin_name not in {
            "VCC", "VCC1", "VCC2", "VDD", "VDD1", "VDD2", "VDDIO", "VDDQ",
            "VDDA", "AVDD", "DVDD", "VCCA", "VCCB", "VCCIO", "IOVDD", "VIN",
        }:
            continue
        meta = ctx.net_meta(net_name)
        out[net_name] = None if meta is None else meta.nominal_v
    return out


_IO_SUPPLY_TOKENS = ("VCCIO", "VDDIO", "IOVDD", "DVDD_RG", "VCCQ", "VIO", "VREF_IO")
_LEVEL_A = ("VCCA", "VL", "VCCL", "VCC1")
_LEVEL_B = ("VCCB", "VH", "VCCH", "VCC2")


def _select_supply(rails: dict[str, float | None], tokens: tuple[str, ...]) -> dict[str, float | None]:
    chosen = {
        name: value for name, value in rails.items()
        if any(token in name.upper() for token in tokens)
    }
    return chosen or rails


def _receiver_rails(ctx: ReviewContext, net_name: str) -> dict[str, dict[str, Any]]:
    related = _related_nets(ctx, net_name)
    out: dict[str, dict[str, Any]] = {}
    for name in related:
        for term in ctx.net_by_name.get(name, {}).get("terminals") or []:
            des = str(term.get("designator"))
            comp = ctx.comp(des) or {}
            if not comp or _is_passive(comp):
                continue
            rails = _component_power_rails(ctx, des)
            if not rails:
                continue
            chosen = rails
            side = None
            if _is_level_shifter(comp):
                pin_name = ctx.pin_names.get((des, str(term.get("pin"))), "").upper()
                if pin_name.startswith("A"):
                    chosen = _select_supply(rails, _LEVEL_A)
                    side = "A"
                elif pin_name.startswith("B"):
                    chosen = _select_supply(rails, _LEVEL_B)
                    side = "B"
            else:
                chosen = _select_supply(rails, _IO_SUPPLY_TOKENS)
            values = [v for v in chosen.values() if v is not None]
            out[des] = {
                "supply_nets": chosen,
                "max_v": max(values) if values else None,
                "value": comp.get("value"),
                "net": name,
                "side": side,
            }
    return out


def _is_level_shifter(comp: dict[str, Any]) -> bool:
    text = " ".join(
        str(v) for v in (
            comp.get("value"),
            comp.get("library_ref"),
            comp.get("description"),
        ) if v
    ).upper()
    return any(
        token in text
        for token in (
            "RS0102", "TXB01", "TXC01", "TXS01", "SN74LVC1T45", "SN74AVC",
            "SN74AXC", "74LVC1T45", "74AVC", "LSF01", "NXB", "NTB",
        )
    )


def _is_control_net(ctx: ReviewContext, net_name: str) -> bool:
    meta = ctx.net_meta(net_name)
    if meta and meta.control_net:
        return True
    upper = net_name.upper()
    return any(token in upper for token in ("EN", "CTRL", "SEL", "PERST", "RESET"))


def _norm_connector_name(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())


def build_context(
    design: Any,
    config: ReviewConfig | None = None,
    pinout: Pinout | None = None,
    *,
    netlist: dict[str, Any] | None = None,
    components: list[dict[str, Any]] | None = None,
) -> ReviewContext:
    raw = netlist if netlist is not None else design.to_netlist().to_json()
    comps = components if components is not None else (design.to_json().get("components") or [])
    metadata = build_net_metadata(
        design, config, pinout, netlist=raw, components=comps
    )
    pin_names: dict[tuple[str, str], str] = {}
    net_by_name: dict[str, dict[str, Any]] = {}
    for net in raw.get("nets") or []:
        name = str(net.get("name"))
        net_by_name[name] = net
        for term in net.get("terminals") or []:
            des, pin = term.get("designator"), term.get("pin")
            if des is not None and pin is not None:
                pin_names[(str(des), str(pin))] = str(term.get("pin_name") or "")
    return ReviewContext(
        design=design,
        netlist=raw,
        components=comps,
        metadata=metadata,
        config=config,
        pinout=pinout,
        pin_net=_pin_net_map(raw),
        comp_by_des={str(c.get("designator")): c for c in comps if c.get("designator")},
        pin_names=pin_names,
        net_by_name=net_by_name,
    )


# --------------------------------------------------------------------------- #
# VOLT-02 / NET-06: rail islands and near-duplicate names
# --------------------------------------------------------------------------- #

def _rail_summary(meta: NetMeta) -> dict[str, Any]:
    return {
        "net": meta.name,
        "nominal_v": meta.nominal_v,
        "source": meta.source,
        "loads": meta.loads,
        "flags": meta.flags,
    }


def check_rail_islands(ctx: ReviewContext) -> list[Finding]:
    findings: list[Finding] = []
    rails = [m for m in ctx.metadata.values() if m.is_power_rail and not m.is_ground]
    groups: dict[str, list[NetMeta]] = {}
    for meta in rails:
        groups.setdefault(normalize_net_name(meta.name), []).append(meta)

    reported: set[tuple[str, str]] = set()
    for norm, items in groups.items():
        if len(items) < 2:
            continue
        exact = {m.name for m in items}
        sources = [m for m in items if m.source and not m.loads]
        loads = [m for m in items if m.loads and not m.source]
        if sources and loads:
            for src in sources:
                for load in loads:
                    if src.name == load.name:
                        continue
                    key = tuple(sorted((src.name, load.name)))
                    if key in reported:
                        continue
                    reported.add(key)
                    findings.append(
                        Finding(
                            "error",
                            "rail_island_pair",
                            None,
                            (
                                f"Rails {src.name!r} and {load.name!r} normalise to the same "
                                f"name ({norm!r}) but are split: one has only a source, "
                                "the other only loads"
                            ),
                            {
                                "rule_id": "VOLT-02",
                                "normalized": norm,
                                "source_side": _rail_summary(src),
                                "load_side": _rail_summary(load),
                            },
                        )
                    )
        elif len(items) >= 2:
            findings.append(
                Finding(
                    "warning",
                    "rail_name_collision",
                    None,
                    f"Nets {sorted(exact)!r} normalise to the same rail name {norm!r}",
                    {
                        "rule_id": "VOLT-02",
                        "nets": [_rail_summary(m) for m in items],
                    },
                )
            )

    # Fuzzy near-duplicates: only power rails, and only if the source/load
    # pattern suggests a real split (otherwise report info, not an error).
    names = sorted({m.name for m in rails})
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            na, nb = normalize_net_name(a), normalize_net_name(b)
            if na == nb:
                continue
            sim = similarity(na, nb)
            if sim < 0.88:
                continue
            ma, mb = ctx.metadata[a], ctx.metadata[b]
            source_a = bool(ma.source) and not ma.loads
            source_b = bool(mb.source) and not mb.loads
            load_a = bool(ma.loads) and not ma.source
            load_b = bool(mb.loads) and not mb.source
            if (source_a and load_b) or (source_b and load_a):
                src, load = (ma, mb) if source_a else (mb, ma)
                key = tuple(sorted((a, b)))
                if key in reported:
                    continue
                reported.add(key)
                findings.append(
                    Finding(
                        "error",
                        "rail_island_pair",
                        None,
                        (
                            f"Near-duplicate rails {a!r} and {b!r}: {src.name!r} has a source "
                            f"but no loads, {load.name!r} has loads but no source"
                        ),
                        {
                            "rule_id": "NET-06",
                            "similarity": round(sim, 3),
                            "source_side": _rail_summary(src),
                            "load_side": _rail_summary(load),
                        },
                    )
                )
            elif sim >= 0.95:
                findings.append(
                    Finding(
                        "info",
                        "rail_name_near_duplicate",
                        None,
                        f"Similar rail names: {a!r} and {b!r} (similarity {sim:.2f})",
                        {"rule_id": "NET-06", "nets": [a, b], "similarity": round(sim, 3)},
                    )
                )
    return findings


# --------------------------------------------------------------------------- #
# DOM-01 / DOM-03: SOM pin domain vs receiver supply
# --------------------------------------------------------------------------- #

def check_voltage_domains(ctx: ReviewContext) -> list[Finding]:
    findings: list[Finding] = []
    if ctx.pinout is None:
        return [
            Finding(
                "info",
                "pinout_missing",
                None,
                "voltage_domains check skipped: no SOM pinout supplied (--pinout)",
                {"rule_id": "DOM-01"},
            )
        ]
    connectors = ctx.connectors()
    reported: set[tuple[str, str, str]] = set()
    for des, connector in connectors.items():
        comp = ctx.comp(des)
        if not comp:
            continue
        for (term_des, pin), net_name in ctx.pin_net.items():
            if term_des != des:
                continue
            pdef = ctx.pinout.pin(connector, pin)
            if pdef is None or not pdef.io_domain:
                continue
            meta = ctx.net_meta(net_name)
            if meta is None or meta.is_ground:
                continue
            rail = _lookup_rail(ctx.config, pdef.io_domain)
            domain_v, _ = _domain_voltage(ctx.config, pdef.io_domain)
            if domain_v is None:
                continue
            receivers = {
                k: v
                for k, v in _receiver_rails(ctx, net_name).items()
                if k != des and (v.get("max_v") or 0.0) > 0
            }
            if not receivers:
                continue
            shifter = [
                k for k, v in receivers.items()
                if _is_level_shifter(ctx.comp(k) or {})
            ]
            for rec_des, info in receivers.items():
                max_v = float(info.get("max_v") or 0.0)
                min_v = rail.min_volts if rail and rail.min_volts is not None else domain_v
                max_domain = rail.max_volts if rail and rail.max_volts is not None else domain_v
                selectable = bool(rail and min_v is not None and max_domain is not None and min_v != max_domain)
                if shifter and rec_des in shifter:
                    continue
                key = (des, pin, rec_des)
                if key in reported:
                    continue
                reported.add(key)
                if selectable and max_v > float(min_v) + 0.3:
                    findings.append(
                        Finding(
                            "warning",
                            "domain_select_risk",
                            des,
                            (
                                f"{des}.{pin} ({pdef.function or pdef.alt_raw}) is on selectable "
                                f"domain {pdef.io_domain} ({min_v}..{max_domain} V), but "
                                f"{rec_des} is supplied from {max_v:g} V"
                            ),
                            {
                                "rule_id": "DOM-01/DOM-03",
                                "net": net_name,
                                "pin_name": pdef.function or pdef.alt_raw,
                                "io_domain": pdef.io_domain,
                                "domain_min_v": min_v,
                                "domain_max_v": max_domain,
                                "receiver": rec_des,
                                "receiver_supply": info.get("supply_nets"),
                                "receiver_max_v": max_v,
                                "status": "verify",
                                "evidence": "no level shifter found on the traced signal path",
                            },
                        )
                    )
                elif not selectable and max_v > float(domain_v) + 0.3:
                    findings.append(
                        Finding(
                            "error",
                            "domain_mismatch",
                            des,
                            (
                                f"{des}.{pin} ({pdef.function or pdef.alt_raw}) is in "
                                f"{pdef.io_domain} ({domain_v:g} V), but {rec_des} is "
                                f"supplied from {max_v:g} V"
                            ),
                            {
                                "rule_id": "DOM-01",
                                "net": net_name,
                                "pin_name": pdef.function or pdef.alt_raw,
                                "io_domain": pdef.io_domain,
                                "domain_v": domain_v,
                                "receiver": rec_des,
                                "receiver_supply": info.get("supply_nets"),
                                "receiver_max_v": max_v,
                            },
                        )
                    )
                elif float(domain_v) > max_v + 0.3 and max_v > 0:
                    findings.append(
                        Finding(
                            "warning",
                            "domain_overvoltage_risk",
                            des,
                            (
                                f"{des}.{pin} drives {rec_des} whose supply is {max_v:g} V, "
                                f"but the pin domain is {domain_v:g} V"
                            ),
                            {
                                "rule_id": "DOM-01",
                                "net": net_name,
                                "io_domain": pdef.io_domain,
                                "domain_v": domain_v,
                                "receiver": rec_des,
                                "receiver_max_v": max_v,
                                "status": "verify",
                            },
                        )
                    )
    return findings


def check_vccio_select(ctx: ReviewContext) -> list[Finding]:
    findings: list[Finding] = []
    if ctx.pinout is None:
        return []
    connectors = ctx.connectors()
    for des, connector in connectors.items():
        if not ctx.comp(des):
            continue
        for (term_des, pin), net_name in ctx.pin_net.items():
            if term_des != des:
                continue
            pdef = ctx.pinout.pin(connector, pin)
            if pdef is None:
                continue
            text = " ".join((pdef.function, pdef.default_function, pdef.alt_raw)).upper()
            if not any(token in text for token in ("VCCIO", "SELECT", "_CTL", "_SEL")):
                continue
            if "CTRL" not in text and "SEL" not in text:
                continue
            terminals = (ctx.net_by_name.get(net_name) or {}).get("terminals") or []
            drivers = [
                t for t in terminals
                if not _is_passive(ctx.comp(str(t.get("designator"))) or {})
                and str(t.get("designator")) != des
            ]
            findings.append(
                Finding(
                    "info" if drivers else "warning",
                    "vccio_select",
                    des,
                    (
                        f"{des}.{pin} {pdef.function or pdef.alt_raw} on net {net_name!r} "
                        f"is a VCCIO select input; documented default: "
                        f"{pdef.default_function or 'n/a'}"
                    ),
                    {
                        "rule_id": "DOM-03",
                        "net": net_name,
                        "function": pdef.function,
                        "default_function": pdef.default_function,
                        "io_domain": pdef.io_domain,
                        "drivers": [
                            {"designator": t.get("designator"), "pin": t.get("pin")}
                            for t in drivers
                        ],
                        "status": "verify",
                        "note": "floating/NC select pins must be checked against the SOM manual",
                    },
                )
            )
    return findings


# --------------------------------------------------------------------------- #
# DNP-01: DNP resistor back-feeding a higher rail
# --------------------------------------------------------------------------- #

def check_dnp_backfeed(ctx: ReviewContext) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[str] = set()
    for comp in ctx.components:
        des = str(comp.get("designator"))
        if not (comp.get("dnp") or comp.get("fitted") is False):
            continue
        if _prefix(comp) not in {"R", "L"}:
            continue
        pins = sorted({pin for (term_des, pin) in ctx.pin_net if term_des == des})
        if len(pins) < 2:
            continue
        net_a = ctx.pin_net.get((des, pins[0]))
        net_b = ctx.pin_net.get((des, pins[1]))
        if not net_a or not net_b or net_a == net_b:
            continue
        for low_net, high_net in ((net_a, net_b), (net_b, net_a)):
            high = ctx.net_meta(high_net)
            low = ctx.net_meta(low_net)
            high_v = high.nominal_v if high else None
            low_v = low.nominal_v if low else None
            high_known = high_v is not None and high_v >= 3.2
            low_known = low_v is not None and high_v is not None and high_v > low_v + 0.8
            control = _is_control_net(ctx, low_net)
            if not (high_known and (low_known or control)):
                continue
            key = f"{des}:{low_net}:{high_net}"
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                Finding(
                    "warning",
                    "dnp_backfeed",
                    des,
                    (
                        f"{des} is DNP and bridges {high_net!r} ({high_v:g} V) to "
                        f"{low_net!r}" + (f" ({low_v:g} V)" if low_v is not None else "")
                        + "; fitting it would back-feed the control/IO net"
                    ),
                    {
                        "rule_id": "DNP-01",
                        "dnp": True,
                        "high_net": high_net,
                        "high_v": high_v,
                        "low_net": low_net,
                        "low_v": low_v,
                        "low_is_control": control,
                        "status": "confirmed",
                        "note": "must stay DNP",
                    },
                )
            )
    return findings


# --------------------------------------------------------------------------- #
# CONN-07 / CONN-08: pin function and connector identity
# --------------------------------------------------------------------------- #

_FUNCTION_TOKENS = (
    "PERST", "CLKREQ", "WAKEN", "CAN", "SDMMC", "SATA", "PCIE", "USB",
    "SPI", "UART", "I2S", "PWM", "GPIO", "SCL", "SDA",
)


def check_connector_identity(ctx: ReviewContext) -> list[Finding]:
    findings: list[Finding] = []
    if ctx.pinout is None:
        return []
    connectors = ctx.connectors()
    sheets: dict[str, str] = {}
    for des, connector in connectors.items():
        comp = ctx.comp(des)
        if not comp:
            continue
        expected = ctx.pinout.pin_count(connector)
        actual = (comp.get("classification") or {}).get("pin_count")
        if expected and actual and int(expected) != int(actual):
            findings.append(
                Finding(
                    "error",
                    "connector_identity_mismatch",
                    des,
                    (
                        f"{des} symbol has {actual} pins, but {connector} pin definition "
                        f"has {expected} pins"
                    ),
                    {
                        "rule_id": "CONN-08",
                        "designator": des,
                        "pinout_connector": connector,
                        "symbol_pin_count": actual,
                        "pinout_pin_count": expected,
                        "library_ref": comp.get("library_ref"),
                        "sheet": (comp.get("hierarchy") or {}).get("sheet"),
                    },
                )
            )
        sheet = (comp.get("hierarchy") or {}).get("sheet")
        if sheet:
            sheets[des] = str(sheet)
    if len(set(sheets.values())) > 1:
        findings.append(
            Finding(
                "warning",
                "connector_identity_mismatch",
                None,
                "SOM connectors are drawn on different schematic sheets: "
                + ", ".join(f"{k}={v}" for k, v in sorted(sheets.items())),
                {"rule_id": "CONN-08", "sheets": sheets},
            )
        )
    return findings


def check_pin_function(ctx: ReviewContext) -> list[Finding]:
    findings: list[Finding] = []
    if ctx.pinout is None:
        return []
    connectors = ctx.connectors()
    for des, connector in connectors.items():
        if not ctx.comp(des):
            continue
        for (term_des, pin), net_name in ctx.pin_net.items():
            if term_des != des:
                continue
            pdef = ctx.pinout.pin(connector, pin)
            if pdef is None:
                continue
            meta = ctx.net_meta(net_name)
            if meta and (meta.is_ground or meta.is_power_rail):
                continue
            upper = net_name.upper()
            missing = [tok for tok in _FUNCTION_TOKENS if tok in upper and tok not in pdef.alt_raw.upper() and tok not in pdef.function.upper()]
            if not missing:
                continue
            findings.append(
                Finding(
                    "warning",
                    "function_mismatch",
                    des,
                    (
                        f"{des}.{pin} net {net_name!r} implies {', '.join(missing)}, but "
                        f"pin definition has {pdef.function or pdef.alt_raw!r}"
                    ),
                    {
                        "rule_id": "CONN-07",
                        "pin": pin,
                        "net": net_name,
                        "missing_tokens": missing,
                        "pin_function": pdef.function,
                        "alt_functions": pdef.alt_functions,
                        "io_domain": pdef.io_domain,
                        "status": "verify",
                    },
                )
            )
    return findings


# --------------------------------------------------------------------------- #
# runner
# --------------------------------------------------------------------------- #

NET_CHECKS = {
    "rail_islands": check_rail_islands,
    "voltage_domains": check_voltage_domains,
    "vccio_select": check_vccio_select,
    "dnp_backfeed": check_dnp_backfeed,
    "connector_identity": check_connector_identity,
    "pin_function": check_pin_function,
}

_PINOUT_REQUIRED = {"voltage_domains", "vccio_select", "connector_identity", "pin_function"}


def run_net_checks(
    design: Any,
    config: ReviewConfig | None = None,
    pinout: Pinout | None = None,
    only: list[str] | None = None,
    *,
    netlist: dict[str, Any] | None = None,
    components: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    selected = only or [
        name for name in NET_CHECKS
        if pinout is not None or name not in _PINOUT_REQUIRED
    ]
    ctx = build_context(
        design, config, pinout, netlist=netlist, components=components
    )
    findings: list[Finding] = []
    for name in selected:
        fn = NET_CHECKS.get(name)
        if fn is None:
            findings.append(
                Finding("info", "unknown_net_check", None, f"no such net check: {name}")
            )
            continue
        findings.extend(fn(ctx))
    return {
        "checks": selected,
        "findings": findings,
        "context": ctx,
    }