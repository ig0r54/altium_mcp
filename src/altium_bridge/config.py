"""Review configuration: rail map, SOM pinout and budget hints.

A review config is intentionally small and human-editable. It supplies the
facts that cannot be inferred from the schematic alone (SOM-internal rails,
selectable VCCIO domains, regulator current limits) and tells the checks which
pin definition belongs to the project.

Supported formats: JSON, TOML and YAML (YAML requires ``PyYAML``; JSON/TOML are
always available). Paths inside the file are resolved relative to the config.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    """Raised when a review config cannot be read or normalised."""


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", ".")
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(?:V|v)?", text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


@dataclass
class RailInfo:
    """One rail/domain override from the config."""

    name: str
    volts: float | None = None
    min_volts: float | None = None
    max_volts: float | None = None
    domain: str | None = None
    basis: str = "config"
    confidence: str = "high"
    source: str | None = None
    max_ma: float | None = None
    control_pin: str | None = None
    flags: list[str] = field(default_factory=list)
    note: str | None = None

    @classmethod
    def from_dict(cls, name: str, data: Any) -> "RailInfo":
        if data is None:
            return cls(name=name)
        if isinstance(data, (int, float, str)):
            return cls(name=name, volts=_as_float(data))
        if not isinstance(data, dict):
            raise ConfigError(f"rail {name!r}: expected number or mapping")
        volts = _as_float(data.get("volts", data.get("voltage", data.get("nominal_v"))))
        min_v = _as_float(data.get("min_volts", data.get("min_v")))
        max_v = _as_float(data.get("max_volts", data.get("max_v")))
        if volts is not None:
            min_v = volts if min_v is None else min_v
            max_v = volts if max_v is None else max_v
        flags = data.get("flags") or []
        if isinstance(flags, str):
            flags = [flags]
        return cls(
            name=name,
            volts=volts,
            min_volts=min_v,
            max_volts=max_v,
            domain=data.get("domain"),
            basis=str(data.get("basis") or "config"),
            confidence=str(data.get("confidence") or "high"),
            source=data.get("source"),
            max_ma=_as_float(data.get("max_ma", data.get("max_current_ma"))),
            control_pin=data.get("control_pin"),
            flags=[str(f) for f in flags],
            note=data.get("note"),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "volts": self.volts,
            "basis": self.basis,
            "confidence": self.confidence,
        }
        if self.min_volts is not None:
            out["min_volts"] = self.min_volts
        if self.max_volts is not None:
            out["max_volts"] = self.max_volts
        if self.domain:
            out["domain"] = self.domain
        if self.source:
            out["source"] = self.source
        if self.max_ma is not None:
            out["max_ma"] = self.max_ma
        if self.control_pin:
            out["control_pin"] = self.control_pin
        if self.flags:
            out["flags"] = list(self.flags)
        if self.note:
            out["note"] = self.note
        return out


@dataclass
class ReviewConfig:
    path: str | None = None
    rails: dict[str, RailInfo] = field(default_factory=dict)
    som: dict[str, Any] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    checks: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def rail(self, name: str) -> RailInfo | None:
        return self.rails.get(name)

    def pinout_path(self) -> str | None:
        value = self.som.get("pinout")
        if not value:
            return None
        path = Path(str(value))
        if not path.is_absolute() and self.path:
            path = Path(self.path).parent / path
        return str(path)

    def connectors(self) -> dict[str, str]:
        value = self.som.get("connectors") or {}
        if not isinstance(value, dict):
            return {}
        return {str(k): str(v) for k, v in value.items()}


def _read_raw(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    elif suffix == ".toml":
        import tomllib

        with open(path, "rb") as f:
            data = tomllib.load(f)
    elif suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise ConfigError(
                "YAML config requires PyYAML; use .json/.toml or install PyYAML"
            ) from exc
        with open(path, encoding="utf-8-sig") as f:
            data = yaml.safe_load(f) or {}
    else:
        raise ConfigError(f"unsupported config format: {path.suffix}")
    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")
    return data


def load_config(path: str | Path | None) -> ReviewConfig:
    """Load and normalise a review config. ``None`` returns an empty config."""
    if not path:
        return ReviewConfig()
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"config not found: {p}")
    raw = _read_raw(p)
    config = ReviewConfig(path=str(p.resolve()), raw=raw)

    rails: dict[str, Any] = {}
    som = raw.get("som") if isinstance(raw.get("som"), dict) else {}
    for value in (raw.get("rails"), som.get("rails")):
        if isinstance(value, dict):
            rails.update(value)
    for name, data in rails.items():
        config.rails[str(name)] = RailInfo.from_dict(str(name), data)

    config.som = dict(som)
    config.budget = raw.get("budget") if isinstance(raw.get("budget"), dict) else {}
    config.checks = raw.get("checks") if isinstance(raw.get("checks"), dict) else {}
    return config


def empty_config() -> ReviewConfig:
    return ReviewConfig()
