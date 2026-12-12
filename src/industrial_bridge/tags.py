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


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text())
    mode = raw.get("write_mode", "read_only")
    if mode not in ("read_only", "guarded"):
        raise ValueError("write_mode must be read_only or guarded")
    tags: dict[str, Tag] = {}
    for name, t in raw["tags"].items():
        t = dict(t)
        reqs = tuple(Condition.parse(c) for c in t.pop("requires", []))
        tags[name] = Tag(name=name, requires=reqs, **t)
    for tag in tags.values():
        for c in tag.requires:
            if c.tag not in tags:
                raise ValueError(f"{tag.name} interlock refers to unknown tag {c.tag!r}")
    dev = raw.get("device", {})
    return Config(dev.get("host", "127.0.0.1"), int(dev.get("port", 502)),
                  int(dev.get("device_id", 1)), mode, tags)
