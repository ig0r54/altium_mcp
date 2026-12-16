"""Net voltage/domain metadata for schematic review.

The raw netlist knows electrical connectivity, but not what a net is *for*.
This module adds a small, evidence-based annotation:

    net -> nominal voltage, voltage domain, source and load terminals, flags.

Voltage is never guessed silently: every non-null value carries ``basis`` and
``confidence``, and an unknown rail stays ``unknown``.  The external review
config is the highest-priority source because it can describe SOM-internal
rails and selectable VCCIO domains that are invisible on the carrier board.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from .analysis import _GND_NAMES, _ac_dc_max_vac, _rail_voltage_from_name
from .config import ReviewConfig, RailInfo, _as_float
from .pinout import Pinout

_RAIL_RE = re.compile(
    r"^[+-]?(?:VCC|VDD|VBAT|VUSB|VBUS|VIN|VOUT|V|[0-9])[A-Z0-9_+\-.]*$",
    re.I,
)

_SOURCE_PIN_NAMES = {
    "OUT", "OUT1", "OUT2", "VOUT", "VO", "PH", "SW", "LX", "DRAIN",
    "VOUTA", "VOUTB",
}
_LOAD_PIN_NAMES = {
    "IN", "VIN", "VCC", "VCC1", "VCC2", "VDD", "VDD1", "VDD2", "VDDIO",
    "VDDQ", "VDDA", "VDDD", "AVDD", "DVDD", "VCCA", "VCCB", "VCCIO",
    "IOVDD", "VBAT", "VBUS", "VUSB", "VIN1", "VIN2",
}
_CONTROL_PIN_NAMES = {"EN", "ENABLE", "CTRL", "SEL", "SLEEP", "NRST", "PERST", "PERSTN"}
_PASSIVE_PREFIXES = {"R", "C", "L", "TP", "D", "VD", "Q", "VT"}


def _norm(text: Any) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(text or "").upper())


def _prefix(comp: dict[str, Any]) -> str:
    value = (comp.get("classification") or {}).get("prefix")
    if value:
        return str(value).upper()
    match = re.match(r"[A-Za-z]+", str(comp.get("designator") or ""))
    return match.group(0).upper() if match else ""


def _is_passive(comp: dict[str, Any]) -> bool:
    return _prefix(comp) in _PASSIVE_PREFIXES


def _is_som_connector(designator: str, config: ReviewConfig | None) -> bool:
    if config and designator in config.connectors():
        return True
    return designator.upper() in {"J1", "J2", "J3", "J4"}


def _som_connector_name(designator: str, config: ReviewConfig | None) -> str:
    if config:
        return config.connectors().get(designator, designator)
    return designator


def _safe_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _rail_domain(volts: float | None, name: str, som_domain: str | None = None) -> str:
    if som_domain:
        text = str(som_domain).strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?\s*V", text, re.I):
            value = _safe_float(text.rstrip("Vv "))
            if value is not None:
                return f"io_{str(value).replace('.', 'v')}"
        return "io_" + re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    upper = str(name or "").upper()
    if any(token in upper for token in ("VDDA", "VREF", "AVDD", "VCCA", "VEE")):
        return "analog"
    if volts is not None:
        if volts <= 0.1:
            return "ground"
        if volts >= 40.0:
            return "ac"
        if volts >= 4.5:
            return "power_5v"
        if volts >= 3.0:
            return "io_3v3"
        if volts >= 1.6:
            return "io_1v8"
        if volts >= 0.8:
            return "core_1v0"
    return "unknown"


@dataclass
class NetMeta:
    name: str
    nominal_v: float | None = None
    min_v: float | None = None
    max_v: float | None = None
    voltage_basis: str = "unknown"
    voltage_confidence: str = "unknown"
    domain: str = "unknown"
    is_power_rail: bool = False
    is_ground: bool = False
    source: list[dict[str, Any]] = field(default_factory=list)
    loads: list[dict[str, Any]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    som_domains: list[str] = field(default_factory=list)
    control_net: bool = False

    def add_source(self, designator: str, pin: str, role: str, **extra: Any) -> None:
        item = {"designator": designator, "pin": str(pin), "role": role}
        item.update({k: v for k, v in extra.items() if v is not None})
        if item not in self.source:
            self.source.append(item)

    def add_load(self, designator: str, pin: str, role: str, **extra: Any) -> None:
        item = {"designator": designator, "pin": str(pin), "role": role}
        item.update({k: v for k, v in extra.items() if v is not None})
        if item not in self.loads:
            self.loads.append(item)

    def add_flag(self, flag: str) -> None:
        if flag and flag not in self.flags:
            self.flags.append(flag)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "nominal_v": self.nominal_v,
            "min_v": self.min_v,
            "max_v": self.max_v,
            "voltage_basis": self.voltage_basis,
            "voltage_confidence": self.voltage_confidence,
            "domain": self.domain,
            "is_power_rail": self.is_power_rail,
            "is_ground": self.is_ground,
            "source": list(self.source),
            "loads": list(self.loads),
            "flags": list(self.flags),
            "som_domains": list(self.som_domains),
            "evidence": list(self.evidence),
        }


def _component_index(components: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(c.get("designator")): c for c in components if c.get("designator")}


def _pin_net_map(netlist: dict[str, Any]) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for net in netlist.get("nets") or []:
        name = str(net.get("name"))
        for term in net.get("terminals") or []:
            des, pin = term.get("designator"), term.get("pin")
            if des is not None and pin is not None:
                out[(str(des), str(pin))] = name
    return out


def _lookup_rail(config: ReviewConfig | None, name: str) -> RailInfo | None:
    if not config:
        return None
    wanted = name.strip().lower()
    for key, info in config.rails.items():
        if key.strip().lower() == wanted:
            return info
    return None


def _domain_voltage(config: ReviewConfig | None, domain: str) -> tuple[float | None, RailInfo | None]:
    rail = _lookup_rail(config, domain)
    if rail and rail.volts is not None:
        return rail.volts, rail
    value = _as_float(domain)
    return value, rail


def _is_ground_name(name: str) -> bool:
    upper = str(name).upper().strip()
    return upper in _GND_NAMES or upper.startswith(("GND", "VSS", "AGND", "DGND"))


def _net_looks_like_rail(name: str, volts: float | None, net: dict[str, Any] | None = None) -> bool:
    if net and net.get("is_power_rail"):
        return True
    upper = str(name).upper()
    return bool(_RAIL_RE.match(upper)) or _is_ground_name(upper)


def _match_source_config(meta: NetMeta, rail: RailInfo | None) -> None:
    if not rail or not rail.source:
        return
    raw = str(rail.source)
    match = re.search(r"([A-Za-z]+\d+)\.([A-Za-z0-9]+)", raw)
    if match:
        des = match.group(1)
        if not any(item.get("designator") == des for item in meta.source):
            meta.add_source(des, match.group(2), "config", note=rail.source)
        return
    match = re.fullmatch(r"([A-Za-z]+\d+)", raw.strip())
    if match and not any(item.get("designator") == match.group(1) for item in meta.source):
        meta.add_source(match.group(1), "?", "config", note=rail.source)


def _buck_sources(
    components: dict[str, dict[str, Any]],
    pin_net: dict[tuple[str, str], str],
    pin_names: dict[tuple[str, str], str],
) -> dict[str, dict[str, Any]]:
    """Find rails fed through an inductor from a switching-regulator pin."""
    out: dict[str, dict[str, Any]] = {}
    for des, comp in components.items():
        if _prefix(comp) != "L" and "IND" not in str(comp.get("library_ref") or "").upper():
            continue
        pins = sorted(
            {pin for (term_des, pin) in pin_net if term_des == des},
            key=lambda p: (len(str(p)), str(p)),
        )
        if len(pins) < 2:
            continue
        pin_a, pin_b = pins[0], pins[1]
        net_a = pin_net.get((des, pin_a))
        net_b = pin_net.get((des, pin_b))
        if not net_a or not net_b:
            continue
        for switch_net, rail_net in ((net_b, net_a), (net_a, net_b)):
            for (term_des, term_pin), term_net in pin_net.items():
                if term_net != switch_net or term_des == des:
                    continue
                pin_name = pin_names.get((term_des, term_pin), "").upper()
                if pin_name not in {"SW", "PH", "LX"}:
                    continue
                out.setdefault(
                    rail_net,
                    {
                        "designator": term_des,
                        "via": des,
                        "pin": str(term_pin),
                        "source": f"{term_des} via {des}",
                    },
                )
    return out


def build_net_metadata(
    design: Any,
    config: ReviewConfig | None = None,
    pinout: Pinout | None = None,
    *,
    netlist: dict[str, Any] | None = None,
    components: list[dict[str, Any]] | None = None,
) -> dict[str, NetMeta]:
    """Return ``net name -> NetMeta`` for every net in the design."""
    raw = netlist if netlist is not None else design.to_netlist().to_json()
    comps = components if components is not None else (design.to_json().get("components") or [])
    comp_by_des = _component_index(comps)
    pin_net = _pin_net_map(raw)

    pin_names: dict[tuple[str, str], str] = {}
    terminals_by_net: dict[str, list[dict[str, Any]]] = {}
    for net in raw.get("nets") or []:
        name = str(net.get("name"))
        terminals = list(net.get("terminals") or [])
        terminals_by_net[name] = terminals
        for term in terminals:
            des, pin = term.get("designator"), term.get("pin")
            if des is not None and pin is not None:
                pin_names[(str(des), str(pin))] = str(term.get("pin_name") or "").strip()

    bucks = _buck_sources(comp_by_des, pin_net, pin_names)
    acdc = _acdc_bus(comp_by_des, terminals_by_net)

    result: dict[str, NetMeta] = {}
    for net in raw.get("nets") or []:
        name = str(net.get("name"))
        terminals = terminals_by_net.get(name, [])
        meta = NetMeta(name=name)
        meta.is_ground = bool(net.get("is_ground")) or _is_ground_name(name)

        cfg_rail = _lookup_rail(config, name)
        volts: float | None = None
        basis = "unknown"
        confidence = "unknown"
        evidence: list[str] = []

        if cfg_rail is not None and cfg_rail.volts is not None:
            volts = cfg_rail.volts
            basis = cfg_rail.basis or "config"
            confidence = cfg_rail.confidence or "high"
            evidence.append("config rail map")
        supply = net.get("supply_rule") or {}
        supply_v = _safe_float(supply.get("voltage")) if isinstance(supply, dict) else None
        if volts is None and supply_v is not None and supply_v > 0:
            volts = supply_v
            basis = "supply_rule"
            confidence = "high"
            evidence.append("PCB SupplyNets rule")

        som_domains: list[str] = []
        som_values: list[float] = []
        som_rails: list[RailInfo] = []
        if pinout is not None:
            for term in terminals:
                des = str(term.get("designator"))
                if not _is_som_connector(des, config):
                    continue
                pin = str(term.get("pin"))
                pdef = pinout.pin(_som_connector_name(des, config), pin)
                if pdef is None or not pdef.io_domain:
                    continue
                som_domains.append(pdef.io_domain)
                value, rail = _domain_voltage(config, pdef.io_domain)
                if value is not None:
                    som_values.append(value)
                    if rail is not None:
                        som_rails.append(rail)
        meta.som_domains = sorted(set(som_domains))
        som_rail = som_rails[0] if som_rails else None
        if volts is None and som_values:
            unique = sorted({round(v, 3) for v in som_values})
            if len(unique) == 1:
                volts = unique[0]
                basis = "som_pinout"
                confidence = "high" if som_rails else "medium"
                evidence.append("SOM pinout IO power domain: " + ", ".join(meta.som_domains))
            else:
                basis = "som_mixed"
                confidence = "low"
                evidence.append("SOM pins use different IO domains: " + ", ".join(meta.som_domains))

        if volts is None:
            by_name = _rail_voltage_from_name(name)
            if by_name is not None and by_name > 0:
                volts = by_name
                basis = "rail_name"
                confidence = "medium"
                evidence.append("rail name")
            elif by_name == 0.0:
                meta.is_ground = True

        if volts is None and name in acdc:
            volts = float(acdc[name]["volts"])
            basis = "acdc_drain"
            confidence = "medium"
            evidence.append(str(acdc[name]["source"]))

        meta.nominal_v = _safe_float(volts)
        meta.voltage_basis = basis
        meta.voltage_confidence = confidence
        if cfg_rail is not None or som_rail is not None:
            source_rail = cfg_rail or som_rail
            meta.min_v = source_rail.min_volts if source_rail.min_volts is not None else meta.nominal_v
            meta.max_v = source_rail.max_volts if source_rail.max_volts is not None else meta.nominal_v
            if source_rail.domain:
                meta.domain = source_rail.domain
        if meta.min_v is None:
            meta.min_v = meta.nominal_v
        if meta.max_v is None:
            meta.max_v = meta.nominal_v
        if cfg_rail and cfg_rail.flags:
            for flag in cfg_rail.flags:
                meta.add_flag(flag)
        if cfg_rail and (
            (cfg_rail.min_volts is not None and cfg_rail.max_volts is not None
             and cfg_rail.min_volts != cfg_rail.max_volts)
            or "selectable" in (cfg_rail.flags or [])
        ):
            meta.add_flag("selectable")
        if meta.som_domains:
            meta.add_flag("som_pin")
        if basis.startswith("som"):
            meta.add_flag("som_internal")
        if meta.is_ground:
            meta.domain = "ground"
            meta.add_flag("ground")
        elif meta.domain == "unknown":
            primary_domain = meta.som_domains[0] if meta.som_domains else None
            meta.domain = _rail_domain(meta.nominal_v, name, primary_domain)

        meta.is_power_rail = bool(net.get("is_power_rail")) or _net_looks_like_rail(
            name, meta.nominal_v, net
        )
        if meta.is_ground:
            meta.is_power_rail = False

        for term in terminals:
            des = str(term.get("designator"))
            pin = str(term.get("pin"))
            comp = comp_by_des.get(des) or {}
            pin_name = pin_names.get((des, pin), "").upper()
            role_prefix = _prefix(comp)
            if pin_name in _SOURCE_PIN_NAMES and not _is_passive(comp):
                meta.add_source(des, pin, "regulator_output", pin_name=pin_name)
            elif (
                _is_som_connector(des, config)
                and meta.is_power_rail
                and pin_name.startswith(("VCC", "+", "3V3", "1V8", "5V", "VDD"))
                and not pin_name.endswith(("_CTRL", "_SEL", "_EN"))
            ):
                pdef = None
                if pinout is not None:
                    pdef = pinout.pin(_som_connector_name(des, config), pin)
                if pdef is None or str(pdef.pad_type).upper() != "I":
                    meta.add_source(des, pin, "som_output", pin_name=pin_name)

            if pin_name in _LOAD_PIN_NAMES and role_prefix not in _PASSIVE_PREFIXES:
                meta.add_load(des, pin, "power_input", pin_name=pin_name)
            elif (
                role_prefix.startswith("J")
                and not _is_som_connector(des, config)
                and meta.is_power_rail
                and pin_name not in {"GND", "VSS"}
            ):
                meta.add_load(des, pin, "connector", pin_name=pin_name)
            if pin_name in _CONTROL_PIN_NAMES:
                meta.control_net = True

        if name in bucks:
            info = bucks[name]
            meta.add_source(str(info["designator"]), str(info["pin"]), "regulator_output", via=info["via"])
            evidence.append(str(info["source"]))
        if cfg_rail is not None:
            _match_source_config(meta, cfg_rail)

        if meta.source and not meta.loads and meta.is_power_rail:
            meta.add_flag("no_load")
        if meta.loads and not meta.source and meta.is_power_rail:
            meta.add_flag("no_source")
        meta.evidence = evidence
        result[name] = meta

    # Ferrite beads / filter inductors: propagate a source from the supplying
    # side to the filtered rail so that a bead between two 3.3 V rails does not
    # look like a source-less island.
    for des, comp in comp_by_des.items():
        if _prefix(comp) != "L" and "IND" not in str(comp.get("library_ref") or "").upper():
            continue
        pins = sorted({pin for (term_des, pin) in pin_net if term_des == des})
        if len(pins) < 2:
            continue
        net_a = pin_net.get((des, pins[0]))
        net_b = pin_net.get((des, pins[1]))
        if not net_a or not net_b or net_a == net_b:
            continue
        a, b = result.get(net_a), result.get(net_b)
        if not a or not b:
            continue
        for src, dst, pin in ((a, b, pins[1]), (b, a, pins[0])):
            if src.source and not dst.source and dst.is_power_rail:
                dst.add_source(des, pin, "filter", from_net=src.name)
                if "no_source" in dst.flags:
                    dst.flags.remove("no_source")
    return result


def _acdc_bus(
    components: dict[str, dict[str, Any]],
    terminals_by_net: dict[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for des, comp in components.items():
        max_vac = _ac_dc_max_vac(comp)
        if max_vac is None:
            continue
        dc_bus = round(max_vac * 1.414, 1)
        for net_name, terminals in terminals_by_net.items():
            for term in terminals:
                if str(term.get("designator")) != des:
                    continue
                if str(term.get("pin_name") or "").upper() == "DRAIN":
                    out.setdefault(
                        net_name,
                        {
                            "volts": dc_bus,
                            "source": (
                                f"{des} ({comp.get('value')}) max {max_vac}VAC -> {dc_bus}VDC"
                            ),
                        },
                    )
    return out


def annotate_net_dict(net: dict[str, Any], meta: NetMeta) -> dict[str, Any]:
    """Attach the public review fields to a serialized net dict."""
    out = dict(net)
    out["nominal_v"] = meta.nominal_v
    out["voltage_basis"] = meta.voltage_basis
    out["voltage_confidence"] = meta.voltage_confidence
    out["domain"] = meta.domain
    out["net_flags"] = list(meta.flags)
    out["source"] = list(meta.source)
    out["loads"] = list(meta.loads)
    if meta.evidence:
        out["voltage_evidence"] = "; ".join(meta.evidence)
    if meta.min_v is not None:
        out["min_v"] = meta.min_v
    if meta.max_v is not None:
        out["max_v"] = meta.max_v
    return out


def normalize_net_name(name: str) -> str:
    """Normalise rail spelling for island/typo detection.

    ``3V3_XCO1`` and ``3V3_XCO_1`` both become ``3v3xco1``.
    """
    text = str(name or "").upper()
    text = text.replace("+", "").replace("-", "_")
    text = re.sub(r"\bVCC(?=[0-9])", "", text)
    text = re.sub(r"\bVDD(?=[0-9])", "", text)
    text = re.sub(r"([0-9])V([0-9])", r"\1.\2V", text)
    return re.sub(r"[^A-Z0-9.]+", "", text).lower()


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return 1.0 - edit_distance(a, b) / max(len(a), len(b))