"""User-authored assertion files for ``check`` (atopile-inspired).

An assertion file is a plain-text list of rules that are evaluated against the
*object model* (netlist, component parameters, inferred net voltages) -- not
against the text netlist. This lets you encode project-specific expectations
(``C4 must be rated for its bus voltage``) without touching Python.

Grammar (one rule per line, ``#`` starts a comment)::

    <severity>: <subject> <selector> : <field> <op> <value>

``severity`` is optional: ``error`` (default), ``warn``, ``info``.

Subjects / selectors (``*`` glob is allowed in a name):
    net  <name>     e.g.  net "+5"
    comp <des>      e.g.  comp "C*"
    all nets
    all comps

Fields:
    net   : voltage, terminal_count, is_ground, is_power_rail, sheets, auto_named
    comp  : value, part_number, comment, voltage_rating, footprint, fitted, dnp,
            net_voltage (max inferred voltage on the nets this part touches)

Operators:
    == != > >= < <=  numeric or (for strings) case-insensitive equality
    ~=               fuzzy: A's value token(s) appear in B
    matches          regex search (B is a pattern)
    is / is not      boolean (true/false/yes/no)

Values: number, ``16V``, ``true``/``false``, ``"quoted string"``, or a
reference ``@<field>`` to the same subject's field (e.g. ``@net_voltage``).

Examples::

    net "+5"     : voltage == 5
    net "AC1"    : voltage <= 375
    comp "C4"    : voltage_rating >= @net_voltage
    comp "R7"    : value ~= @part_number
    comp "R9"    : fitted == false
    comp "U1"    : footprint matches "SOT33"
    all comps    : dnp == false
"""

from __future__ import annotations

import fnmatch
import re
from typing import Any

from . import params as P

_OPS = ("==", "!=", ">=", "<=", ">", "<", "~=", "is", "matches")
_NUMERIC_OPS = {">=", "<=", ">", "<"}


class AssertSyntaxError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# design index
# --------------------------------------------------------------------------- #

def build_index(design: Any) -> dict[str, Any]:
    """Collect the facts assertions can query (netlist + components + volts)."""
    from . import analysis as analysis_mod
    from . import enrich as enrich_mod

    comps = {
        str(c.get("designator")): c
        for c in (design.to_json().get("components") or [])
        if c.get("designator")
    }

    nets: dict[str, dict[str, Any]] = {}
    pin_net: dict[tuple[str, str], str] = {}
    for net in design.to_netlist().to_json().get("nets") or []:
        name = str(net.get("name"))
        info = dict(net)
        for term in net.get("terminals") or []:
            des, pin = term.get("designator"), term.get("pin")
            if des is not None and pin is not None:
                pin_net[(str(des), str(pin))] = name
                info.setdefault("_designators", set()).add(str(des))
        nets[name] = info

    try:
        meta = enrich_mod.collect_schematic_meta(design)
    except Exception:
        meta = {}
    try:
        supply = enrich_mod.collect_supply_rules(design.load_pcbdoc(design.get_pcbdoc_paths()[0]))
    except Exception:
        supply = {}

    for name, net in nets.items():
        annotated = enrich_mod.annotate_net(net, meta, supply) if meta else net
        net.update({k: v for k, v in annotated.items() if k not in net or k in (
            "power_port_styles", "power_port_texts", "labels", "is_power_rail",
            "is_ground", "supply_rule", "has_net_label")})

    net_volts = analysis_mod.infer_net_voltages(design)

    return {
        "comps": comps,
        "nets": nets,
        "pin_net": pin_net,
        "net_volts": net_volts,
        "supply": supply,
    }


# --------------------------------------------------------------------------- #
# field access
# --------------------------------------------------------------------------- #

def _params(comp: dict[str, Any]) -> dict[str, str]:
    return {str(k): str(v) for k, v in (comp.get("parameters") or {}).items()}


def _comp_values(index: dict[str, Any], des: str):
    """Yield numeric voltages of the nets this component touches."""
    pin_net = index["pin_net"]
    net_volts = index["net_volts"]
    seen: set[str] = set()
    for (d, _pin), name in pin_net.items():
        if d != des or name in seen:
            continue
        seen.add(name)
        info = net_volts.get(name)
        if info and info.get("volts"):
            yield float(info["volts"])


def comp_field(index: dict[str, Any], des: str, field: str) -> tuple[Any, str]:
    """Return ``(value, kind)`` for one component field; ``(None, "missing")``."""
    comp = index["comps"].get(des)
    if comp is None:
        return None, "missing"
    p = _params(comp)
    f = field.lower()
    if f == "value":
        return comp.get("value"), "str"
    if f in ("part_number", "pn", "mfr_part_number", "manufacturer_part_number"):
        raw = p.get("Part Number") or p.get("Manufacturer Part Number")
        return (raw, "str") if raw else (None, "missing")
    if f == "comment":
        raw = p.get("Comment")
        return (raw, "str") if raw else (None, "missing")
    if f in ("voltage_rating", "voltage"):
        raw = p.get("Voltage") or p.get("Voltage Rating")
        volts = P.parse_voltage(raw)
        return (volts, "num") if volts is not None else (None, "missing")
    if f == "footprint":
        return comp.get("footprint"), "str"
    if f in ("library_ref", "libref"):
        return comp.get("library_ref"), "str"
    if f == "description":
        return comp.get("description"), "str"
    if f == "fitted":
        return (False if comp.get("fitted") is False else True), "bool"
    if f == "dnp":
        return bool(comp.get("dnp")), "bool"
    if f == "net_voltage":
        volts = list(_comp_values(index, des))
        return (max(volts), "num") if volts else (None, "missing")
    raise AssertSyntaxError(f"unknown component field {field!r}")


def net_field(index: dict[str, Any], name: str, field: str) -> tuple[Any, str]:
    net = index["nets"].get(name)
    if net is None:
        return None, "missing"
    f = field.lower()
    if f in ("voltage", "net_voltage"):
        info = index["net_volts"].get(name)
        if info and info.get("volts") is not None:
            return float(info["volts"]), "num"
        supply = index["supply"].get(name) or {}
        volts = P.parse_number(supply.get("voltage_raw"))
        return (volts, "num") if volts is not None else (None, "missing")
    if f in ("terminal_count", "pin_count"):
        return len(net.get("terminals") or []), "num"
    if f == "is_ground":
        return bool(net.get("is_ground")), "bool"
    if f == "is_power_rail":
        return bool(net.get("is_power_rail")), "bool"
    if f == "auto_named":
        return bool(net.get("auto_named")), "bool"
    if f == "sheets":
        return len(net.get("_sheets") or _sheets(net)), "num"
    if f == "has_label":
        return bool(net.get("labels")), "bool"
    raise AssertSyntaxError(f"unknown net field {field!r}")


def _sheets(net: dict[str, Any]) -> list[str]:
    out: set[str] = set()
    for term in net.get("terminals") or []:
        cid = term.get("component_id") or ""
        for part in str(cid).split(":"):
            if part.lower().endswith(".schdoc"):
                out.add(part)
    return sorted(out)


def field_value(index: dict[str, Any], kind: str, name: str, field: str) -> tuple[Any, str]:
    if kind == "comp":
        return comp_field(index, name, field)
    return net_field(index, name, field)


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #

_RULE_RE = re.compile(
    r"^(?:(?P<sev>error|warn|warning|info)\s*:\s*)?"
    r"(?P<subject>net|comp|all)\s+"
    r"(?:(?P<sel>\"[^\"]*\"|'[^']*'|\S+))?\s*:?\s*"
    r"(?P<field>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?P<op>==|!=|>=|<=|>|<|~=|is\s+not|is|matches)\s+"
    r"(?P<value>.+?)\s*$",
    re.I,
)


def parse_rule(line: str, lineno: int) -> dict[str, Any]:
    m = _RULE_RE.match(line.strip())
    if not m:
        raise AssertSyntaxError(f"line {lineno}: cannot parse rule: {line.strip()!r}")
    subject = m.group("subject").lower()
    sel = m.group("sel")
    if sel:
        sel = sel.strip()
        if len(sel) >= 2 and sel[0] in "\"'" and sel[-1] == sel[0]:
            sel = sel[1:-1]
    sev = (m.group("sev") or "error").lower()
    if sev == "warning":
        sev = "warn"
    op = " ".join(m.group("op").lower().split())

    # Resolve subject -> (kind, selector).
    if subject == "comp":
        kind, selector = "comp", sel or "*"
    elif subject == "net":
        kind, selector = "net", sel or "*"
    else:  # "all"
        word = (sel or "*").lower()
        if word in ("comps", "components", "comp", "part", "parts"):
            kind, selector = "comp", "*"
        elif word in ("nets", "net", "signals"):
            kind, selector = "net", "*"
        else:
            kind, selector = "net", sel or "*"

    return {
        "line": lineno,
        "raw": line.strip(),
        "severity": sev,
        "subject": "comp" if kind == "comp" else "net",
        "kind": kind,
        "selector": selector,
        "field": m.group("field"),
        "op": op,
        "value": m.group("value").strip(),
    }


def parse_file(text: str) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        rules.append(parse_rule(stripped, i))
    return rules


# --------------------------------------------------------------------------- #
# evaluation
# --------------------------------------------------------------------------- #

def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if value is None:
        return None
    volts = P.parse_voltage(value)
    if volts is not None:
        return volts
    return P.parse_number(value)


def _parse_rhs(token: str, index: dict[str, Any], rule: dict[str, Any], subject: str) -> tuple[Any, str]:
    if token.startswith("@"):
        return field_value(index, rule["kind"], subject, token[1:])
    if token.lower() in ("true", "yes"):
        return True, "bool"
    if token.lower() in ("false", "no"):
        return False, "bool"
    if len(token) >= 2 and token[0] in "\"'" and token[-1] == token[0]:
        return token[1:-1], "str"
    volts = P.parse_voltage(token)
    if volts is not None:
        return volts, "num"
    num = P.parse_number(token)
    if num is not None:
        return num, "num"
    return token, "str"


def _norm(text: Any) -> str:
    return str(text).upper().replace(" ", "").replace("µ", "U")


def _fuzzy_contains(a: Any, b: Any) -> bool:
    """True when A's value token(s) appear inside B (e.g. value ~= part number)."""
    if a is None or b is None:
        return False
    parsed = P.parse_component_value(a)
    tokens = parsed["tokens"] if parsed else [str(a)]
    haystack = _norm(b)
    return any(_norm(t) and _norm(t) in haystack for t in tokens)


def _compare(op: str, left: Any, lkind: str, right: Any, rkind: str) -> tuple[bool | None, str]:
    if lkind == "missing":
        return None, "field missing"
    if op in ("is", "is not"):
        lb = left if isinstance(left, bool) else None
        if lb is None:
            return None, f"not a boolean ({left!r})"
        rb = right if isinstance(right, bool) else None
        expected = rb if rb is not None else str(right).lower() in ("true", "yes")
        ok = (lb == expected) if op == "is" else (lb != expected)
        return ok, ""
    if op == "matches":
        return bool(re.search(str(right), str(left or ""))), ""
    if op == "~=":
        return _fuzzy_contains(left, right), ""
    if op in _NUMERIC_OPS or (op in ("==", "!=") and (lkind == "num" and rkind == "num")):
        lf, rf = _to_float(left), _to_float(right)
        if lf is None or rf is None:
            return None, f"non-numeric comparison ({left!r} {op} {right!r})"
        if op == ">=":
            ok = lf >= rf
        elif op == "<=":
            ok = lf <= rf
        elif op == ">":
            ok = lf > rf
        elif op == "<":
            ok = lf < rf
        elif op == "==":
            ok = abs(lf - rf) <= 1e-9 * max(1.0, abs(lf), abs(rf))
        else:
            ok = abs(lf - rf) > 1e-9 * max(1.0, abs(lf), abs(rf))
        return ok, ""
    if op in ("==", "!="):
        if isinstance(left, bool) or isinstance(right, bool):
            ok = bool(left) == bool(right)
        else:
            ok = _norm(left) == _norm(right)
        return ok if op == "==" else (not ok), ""
    return None, f"unsupported operator {op!r}"


def _select(index: dict[str, Any], kind: str, pattern: str) -> list[str]:
    table = index["comps"] if kind == "comp" else index["nets"]
    names = list(table.keys())
    if "*" in pattern or "?" in pattern:
        return sorted(n for n in names if fnmatch.fnmatchcase(n, pattern))
    if pattern in table:
        return [pattern]
    return []


def run_rule(index: dict[str, Any], rule: dict[str, Any]) -> list[dict[str, Any]]:
    """Evaluate one rule; return a finding per matched subject."""
    from .analysis import Finding

    kind = rule["kind"]
    field = rule["field"]
    op = rule["op"]
    subjects = _select(index, kind, rule["selector"])
    if not subjects:
        return [
            Finding(
                "warn",
                "assert",
                rule["selector"],
                f"assert: no {kind} matches {rule['selector']!r}",
                {"assert": rule["raw"], "line": rule["line"]},
            ).to_dict()
        ]

    findings: list[Finding] = []
    skipped: list[str] = []
    for subject in subjects:
        left, lkind = field_value(index, kind, subject, field)
        right, rkind = _parse_rhs(rule["value"], index, rule, subject)
        ok, why = _compare(op, left, lkind, right, rkind)
        if ok is None:
            # Field not present on this subject (e.g. a part without a voltage
            # rating): the rule simply does not apply. Aggregate these instead of
            # emitting one finding per part, so real failures stay visible.
            skipped.append(f"{subject} ({why})")
            continue
        if ok:
            continue
        findings.append(
            Finding(
                rule["severity"],
                "assert",
                subject,
                f"assert failed: {subject} {field} {op} {rule['value']} "
                f"(actual {field}={left!r})",
                {
                    "assert": rule["raw"],
                    "line": rule["line"],
                    "field": field,
                    "op": op,
                    "expected": rule["value"],
                    "actual": left,
                },
            )
        )
    if skipped:
        shown = skipped[:8]
        more = "" if len(skipped) <= 8 else f" (+{len(skipped) - 8} more)"
        findings.append(
            Finding(
                "info",
                "assert_skipped",
                None,
                f"rule not applicable to {len(skipped)} subject(s): "
                f"{field} {op} {rule['value']} - " + ", ".join(shown) + more,
                {"assert": rule["raw"], "line": rule["line"], "subjects": skipped},
            )
        )
    return [f.to_dict() for f in findings]


def run_assert_files(design: Any, files: list[str]) -> list[dict[str, Any]]:
    """Parse + evaluate assertion files against a loaded design."""
    from pathlib import Path

    index = build_index(design)
    out: list[dict[str, Any]] = []
    for path in files:
        text = Path(path).read_text(encoding="utf-8")
        try:
            rules = parse_file(text)
        except AssertSyntaxError as exc:
            out.append(
                {
                    "severity": "error",
                    "check": "assert_syntax",
                    "designator": None,
                    "message": f"{path}: {exc}",
                    "evidence": {"file": str(path)},
                }
            )
            continue
        for rule in rules:
            out.extend(run_rule(index, rule))
    return out
