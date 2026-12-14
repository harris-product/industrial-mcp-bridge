"""Tag map: the only view of the equipment an agent ever gets.

Raw Modbus addresses stay in config. Agents work with named tags that
carry units, limits and interlocks, so they can't write to an address
nobody meant to expose.
"""

from __future__ import annotations

import operator
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt,
        "==": operator.eq, "!=": operator.ne}
_COND = re.compile(r"^\s*([a-z_][a-z0-9_]*)\s*(>=|<=|==|!=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass(frozen=True)
class Condition:
    tag: str
    op: str
    value: float

    @classmethod
    def parse(cls, text: str) -> Condition:
        m = _COND.match(text)
        if not m:
            raise ValueError(f"Bad interlock condition {text!r}; use e.g. 'tank_level >= 10'")
        return cls(m.group(1), m.group(2), float(m.group(3)))

    def holds(self, actual: float) -> bool:
        return _OPS[self.op](actual, self.value)

    def __str__(self) -> str:
        return f"{self.tag} {self.op} {self.value:g}"


@dataclass(frozen=True)
class Tag:
    name: str
    address: int
    type: str = "uint16"  # uint16 | int16 | bool
    scale: float = 1.0
    unit: str = ""
    description: str = ""
    writable: bool = False
    min: float | None = None
    max: float | None = None
    max_step: float | None = None
    alarm_low: float | None = None
    alarm_high: float | None = None
    requires: tuple[Condition, ...] = field(default_factory=tuple)

    def decode(self, raw: int) -> float | bool:
        if self.type == "bool":
            return bool(raw)
        if self.type == "int16" and raw >= 0x8000:
            raw -= 0x10000
        return round(raw * self.scale, 6)

    def encode(self, value: float | bool) -> int:
        if self.type == "bool":
            return 1 if value else 0
        raw = round(float(value) / self.scale)
        lo, hi = (-0x8000, 0x7FFF) if self.type == "int16" else (0, 0xFFFF)
        if not lo <= raw <= hi:
            raise ValueError(f"{self.name}: {value} is outside the register range")
        return raw & 0xFFFF

    def alarm(self, value: float | bool) -> str | None:
        if isinstance(value, bool):
            return None
        if self.alarm_high is not None and value >= self.alarm_high:
            return "HIGH"
        if self.alarm_low is not None and value <= self.alarm_low:
            return "LOW"
        return None

    def describe(self) -> dict:
        d = {"name": self.name, "unit": self.unit, "description": self.description,
             "type": self.type, "writable": self.writable}
        for k in ("min", "max", "max_step", "alarm_low", "alarm_high"):
            if getattr(self, k) is not None:
                d[k] = getattr(self, k)
        if self.requires:
            d["requires"] = [str(c) for c in self.requires]
        return d


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    device_id: int
    write_mode: str  # read_only | guarded
    tags: dict[str, Tag]


_TYPES = ("uint16", "int16", "bool")
_TAG_KEYS = {"address", "type", "scale", "unit", "description", "writable", "min", "max",
             "max_step", "alarm_low", "alarm_high", "requires"}
_NUMERIC_ONLY = ("min", "max", "max_step", "alarm_low", "alarm_high")


class ConfigError(ValueError):
    """The tag map has problems. Lists every problem found, not just the first."""

    def __init__(self, path: str | Path, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(f"{path}: {len(problems)} problem(s) in tag map:\n"
                         + "\n".join(f"  - {p}" for p in problems))


def _check_tag(name: str, t: dict, problems: list[str]) -> None:
    unknown = sorted(set(t) - _TAG_KEYS)
    if unknown:
        problems.append(f"{name}: unknown key(s) {', '.join(map(repr, unknown))}. "
                        f"Allowed: {', '.join(sorted(_TAG_KEYS))}")
    addr = t.get("address")
    if isinstance(addr, bool) or not isinstance(addr, int):
        problems.append(f"{name}: 'address' is required and must be an integer")
    elif not 0 <= addr <= 0xFFFF:
        problems.append(f"{name}: address {addr} is outside the Modbus range 0-65535")
    kind = t.get("type", "uint16")
    if kind not in _TYPES:
        problems.append(f"{name}: type {kind!r} is not one of {', '.join(_TYPES)}")
    for k in ("scale", *_NUMERIC_ONLY):
        v = t.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
            problems.append(f"{name}: {k} must be a number, got {v!r}")
            return
    if kind == "bool":
        ignored = [k for k in (*_NUMERIC_ONLY, "scale") if t.get(k) is not None]
        if ignored:
            problems.append(f"{name}: {', '.join(ignored)} would be ignored on a bool tag; "
                            "remove them")
    if t.get("scale") is not None and t["scale"] <= 0:
        problems.append(f"{name}: scale must be greater than 0")
    if t.get("min") is not None and t.get("max") is not None and t["min"] > t["max"]:
        problems.append(f"{name}: min {t['min']:g} is greater than max {t['max']:g}")
    if t.get("max_step") is not None and t["max_step"] <= 0:
        problems.append(f"{name}: max_step must be greater than 0")
    if not isinstance(t.get("requires", []), list):
        problems.append(f"{name}: requires must be a list of conditions")


def load_config(path: str | Path) -> Config:
    """Load and validate a tag map. Raises ConfigError listing every problem found."""
    raw = yaml.safe_load(Path(path).read_text()) or {}
    problems: list[str] = []
    mode = raw.get("write_mode", "read_only")
    if mode not in ("read_only", "guarded"):
        problems.append("write_mode must be read_only or guarded")
    raw_tags = raw.get("tags")
    if not isinstance(raw_tags, dict) or not raw_tags:
        problems.append("'tags' must be a non-empty mapping of tag name to settings")
        raise ConfigError(path, problems)

    tags: dict[str, Tag] = {}
    for name, t in raw_tags.items():
        if not isinstance(t, dict):
            problems.append(f"{name}: settings must be a mapping")
            continue
        n_before = len(problems)
        _check_tag(name, t, problems)
        reqs = []
        for c in t.get("requires", []) if isinstance(t.get("requires", []), list) else []:
            try:
                reqs.append(Condition.parse(str(c)))
            except ValueError as e:
                problems.append(f"{name}: {e}")
        if len(problems) == n_before:
            t = {k: v for k, v in t.items() if k != "requires"}
            tags[name] = Tag(name=name, requires=tuple(reqs), **t)

    by_address: dict[int, str] = {}
    for tag in tags.values():
        if tag.address in by_address:
            problems.append(f"{tag.name}: address {tag.address} is already used by "
                            f"{by_address[tag.address]}")
        by_address.setdefault(tag.address, tag.name)
        for c in tag.requires:
            if c.tag not in raw_tags:
                problems.append(f"{tag.name}: interlock refers to unknown tag {c.tag!r}")
            elif c.tag in tags and tags[c.tag].type == "bool" and c.value not in (0, 1):
                problems.append(f"{tag.name}: interlock {c} compares a bool tag; use 0 or 1")
    if problems:
        raise ConfigError(path, problems)

    dev = raw.get("device", {})
    return Config(dev.get("host", "127.0.0.1"), int(dev.get("port", 502)),
                  int(dev.get("device_id", 1)), mode, tags)
