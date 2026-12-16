"""Parse free-form Altium parameter strings into numbers / canonical tokens.

Altium stores electrical ratings and passive values as free-form text such as
``"16V"``, ``"600V"``, ``"0.43A"``, ``"0R33"``, ``"160uH"``, ``"4,7 uF"``. This
module turns the ones we care about into numbers and small canonical tokens so
that checks can *compare* them instead of guessing. No units other than the
electrical ones live here (geometry stays in :mod:`units`).
"""

from __future__ import annotations

import re

_NUM = r"([0-9]+(?:[.,][0-9]+)?)"


def _to_float(text: str) -> float:
    return float(text.replace(",", "."))


def _round_si(value: float) -> float:
    """Round a base-unit value to a sane number of significant digits."""
    return float(f"{value:.10g}")


def _fmt_si(value: float) -> str:
    """Format a base-unit value compactly (no float artifacts)."""
    if value == int(value):
        return str(int(value))
    return f"{value:.10g}"


def parse_voltage(text: object) -> float | None:
    """Parse a voltage rating in volts.

    Accepts ``"16V"``, ``"600V"``, ``"3.3V"``, ``"400 V"``. Returns ``None`` for
    bare numbers, power/current strings, or anything that does not clearly carry
    a voltage unit (so ``"0.5W"`` and ``"1A"`` never become volts).
    """
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    match = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?)\s*(?:V|VDC|VOLTS?)\.?", raw, re.I)
    if not match:
        return None
    try:
        return _to_float(match.group(1))
    except ValueError:
        return None


def parse_number(text: object) -> float | None:
    """Parse a bare number, tolerating a trailing unit letter (e.g. ``" 0.000"``)."""
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    match = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?)", raw)
    if not match:
        return None
    try:
        return _to_float(match.group(1))
    except ValueError:
        return None


def _normalize(text: str) -> str:
    return (
        text.upper()
        .replace("µ", "U")
        .replace("μ", "U")
        .replace(",", ".")
        .replace(" ", "")
    )


def parse_component_value(text: object) -> dict | None:
    """Parse a passive value string into ``{kind, si, tokens}``.

    ``kind`` is ``"R"`` (resistance), ``"C"`` (capacitance) or ``"L"``
    (inductance); ``si`` is the value in base units (ohm/F/H); ``tokens`` are
    canonical strings used to look the value up inside a part number. Returns
    ``None`` when the string is not a recognizable passive value (e.g. a bare
    ``"0"`` or a module name).
    """
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    flat = raw.replace(" ", "")

    # Resistance: 0R33, R33, 4R7, 220R, 10K, 4K7, 1M, 1M5, 100OHM
    m = re.fullmatch(rf"{_NUM}[Rr]{_NUM}", raw)
    if m:
        ohms = _to_float(m.group(1) + "." + m.group(2))
        return {"kind": "R", "si": _round_si(ohms), "tokens": [f"{m.group(1)}R{m.group(2)}", f"{_fmt_si(ohms)}R"]}
    m = re.fullmatch(r"[Rr]" + _NUM, raw)
    if m:
        ohms = _to_float("0." + m.group(1))
        return {"kind": "R", "si": _round_si(ohms), "tokens": [f"R{m.group(1)}", f"{_fmt_si(ohms)}R"]}
    m = re.fullmatch(rf"{_NUM}\s*(?:OHM|Ω|OHMS)", raw, re.I)
    if m:
        return {"kind": "R", "si": _round_si(_to_float(m.group(1))), "tokens": [f"{m.group(1)}OHM"]}

    m = re.fullmatch(rf"{_NUM}([KkMm])({_NUM}?)", flat)
    if m:
        mult = {"K": 1e3, "M": 1e6}[m.group(2).upper()]
        base = _to_float(m.group(1))
        tail = m.group(3)
        ohms = (base + (_to_float("0." + tail) if tail else 0.0)) * mult
        prefix = m.group(2).upper()
        tokens = [f"{m.group(1)}{prefix}{tail}", f"{_fmt_si(ohms)}R"]
        return {"kind": "R", "si": _round_si(ohms), "tokens": tokens}
    m = re.fullmatch(rf"{_NUM}[Rr]", raw)
    if m:
        return {"kind": "R", "si": _to_float(m.group(1)), "tokens": [f"{m.group(1)}R"]}

    # Capacitance / inductance: 470uF, 100nF, 1uF, 4,7uF, 160uH, 2.2pF
    m = re.fullmatch(rf"{_NUM}\s*([pnumµ]?)\s*([FfHh])", raw)
    if not m:
        return None
    magnitude = _to_float(m.group(1))
    prefix = m.group(2).lower()
    letter = m.group(3).upper()
    scale = {"": 1.0, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3}[prefix]
    si = _round_si(magnitude * scale)
    kind = "C" if letter == "F" else "L"
    compact = f"{m.group(1).replace(',', '.')}{prefix.upper()}{letter}"
    tokens = [compact, f"{_fmt_si(si)}{letter}"]
    return {"kind": kind, "si": si, "tokens": tokens}
