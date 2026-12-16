"""SOM/SoC pin-definition import.

The vendor pin definition is usually a CSV/XLSX with one row per connector pin
and columns for pad type, pull, assigned function, alternate functions, IO power
domain and the SoC ball. This module normalises it into a small JSON model so
checks can compare a schematic net with the pin's documented domain.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class PinoutError(ValueError):
    """Raised when a pin-definition file cannot be parsed."""


@dataclass
class PinDef:
    connector: str
    pin: str
    alt_functions: list[str] = field(default_factory=list)
    alt_raw: str = ""
    pad_type: str = ""
    io_pull: str = ""
    function: str = ""
    default_function: str = ""
    io_domain: str = ""
    rk_pin: str = ""

    def functions(self) -> list[str]:
        out = []
        for value in [self.function, *self.alt_functions]:
            value = str(value or "").strip()
            if value and value not in out:
                out.append(value)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "pin": self.pin,
            "alt_functions": list(self.alt_functions),
            "alt_raw": self.alt_raw,
            "pad_type": self.pad_type,
            "io_pull": self.io_pull,
            "function": self.function,
            "default_function": self.default_function,
            "io_domain": self.io_domain,
            "rk_pin": self.rk_pin,
        }


@dataclass
class Pinout:
    source: str = ""
    schema: str = "altium-pinout v1"
    connectors: dict[str, dict[str, PinDef]] = field(default_factory=dict)

    def pin(self, connector: str, pin: Any) -> PinDef | None:
        return self.connectors.get(str(connector), {}).get(str(pin))

    def pin_count(self, connector: str) -> int:
        pins = self.connectors.get(str(connector), {})
        numbers = [int(p) for p in pins if str(p).isdigit()]
        return max(numbers) if numbers else len(pins)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "source": self.source,
            "connectors": {
                name: {
                    "pin_count": self.pin_count(name),
                    "pins": {pin: p.to_dict() for pin, p in sorted(
                        pins.items(), key=lambda kv: _pin_key(kv[0])
                    )},
                }
                for name, pins in sorted(self.connectors.items())
            },
        }


def _pin_key(value: Any) -> tuple[int, str]:
    text = str(value)
    return (int(text) if text.isdigit() else 10**9, text)


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _split_alt(text: str) -> list[str]:
    parts = re.split(r"\s*/\s*", text)
    out: list[str] = []
    for part in parts:
        part = part.strip().strip('"')
        if part and part not in out:
            out.append(part)
    return out


def _section(row: list[str]) -> str | None:
    if len(row) < 2:
        return None
    match = re.search(r"\(J(\d+)\)", row[1])
    return "J" + match.group(1) if match else None


def load_csv(path: Path) -> Pinout:
    pinout = Pinout(source=str(path))
    current: str | None = None
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f, delimiter=";"):
            if not row:
                continue
            if row[0].strip().upper() == "PIN" and any(
                "pad type" in _clean(cell).lower() for cell in row
            ):
                current = _section(row)
                continue
            if current is None or not row[0].strip().isdigit():
                continue
            cells = list(row) + [""] * (8 - len(row))
            pin = str(int(row[0].strip()))
            alt_raw = _clean(cells[1])
            pindef = PinDef(
                connector=current,
                pin=pin,
                alt_functions=_split_alt(alt_raw),
                alt_raw=alt_raw,
                pad_type=_clean(cells[2]),
                io_pull=_clean(cells[3]),
                function=_clean(cells[4]),
                default_function=_clean(cells[5]),
                io_domain=_clean(cells[6]),
                rk_pin=_clean(cells[7]),
            )
            pinout.connectors.setdefault(current, {})[pin] = pindef
    if not pinout.connectors:
        raise PinoutError(f"no pin rows found in {path}")
    return pinout


def load_xlsx(path: Path) -> Pinout:
    try:
        import openpyxl  # type: ignore
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise PinoutError(
            "XLSX pinout requires openpyxl; export the sheet to CSV instead"
        ) from exc
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    pinout = Pinout(source=str(path))
    current: str | None = None
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if c is None else str(c) for c in row]
            if not cells:
                continue
            if cells[0].strip().upper() == "PIN" and any(
                "pad type" in _clean(c).lower() for c in cells
            ):
                current = _section(cells)
                continue
            if current is None or not cells[0].strip().isdigit():
                continue
            cells = cells + [""] * (8 - len(cells))
            pin = str(int(cells[0].strip()))
            alt_raw = _clean(cells[1])
            pinout.connectors.setdefault(current, {})[pin] = PinDef(
                connector=current,
                pin=pin,
                alt_functions=_split_alt(alt_raw),
                alt_raw=alt_raw,
                pad_type=_clean(cells[2]),
                io_pull=_clean(cells[3]),
                function=_clean(cells[4]),
                default_function=_clean(cells[5]),
                io_domain=_clean(cells[6]),
                rk_pin=_clean(cells[7]),
            )
    if not pinout.connectors:
        raise PinoutError(f"no pin rows found in {path}")
    return pinout


def load_pinout(path: str | Path) -> Pinout:
    p = Path(path)
    if not p.exists():
        raise PinoutError(f"pinout not found: {p}")
    suffix = p.suffix.lower()
    if suffix == ".json":
        return load_json(p)
    if suffix in (".csv", ".txt", ".tsv"):
        return load_csv(p)
    if suffix in (".xlsx", ".xlsm"):
        return load_xlsx(p)
    raise PinoutError(f"unsupported pinout format: {p.suffix}")


def load_json(path: Path) -> Pinout:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    pinout = Pinout(source=str(path), schema=str(data.get("schema") or "altium-pinout v1"))
    for connector, info in (data.get("connectors") or {}).items():
        pins: dict[str, PinDef] = {}
        for pin, pdata in (info.get("pins") or {}).items():
            pdata = pdata or {}
            pins[str(pin)] = PinDef(
                connector=str(connector),
                pin=str(pin),
                alt_functions=[str(x) for x in (pdata.get("alt_functions") or [])],
                alt_raw=str(pdata.get("alt_raw") or ""),
                pad_type=str(pdata.get("pad_type") or ""),
                io_pull=str(pdata.get("io_pull") or ""),
                function=str(pdata.get("function") or ""),
                default_function=str(pdata.get("default_function") or ""),
                io_domain=str(pdata.get("io_domain") or ""),
                rk_pin=str(pdata.get("rk_pin") or ""),
            )
        pinout.connectors[str(connector)] = pins
    return pinout


def save_pinout(pinout: Pinout, path: str | Path) -> None:
    Path(path).write_text(
        json.dumps(pinout.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
