"""The safety layer between an agent and the equipment.

Reads are free. Writes are two-step: the agent proposes a change, the
bridge checks it (write mode, writable tag, limits, rate of change,
interlocks) and returns a proposal. Nothing touches the device until
`confirm` is called with that proposal's id, which the agent should only
do after a person has approved it. Every write is read back and every
step is logged.
"""

from __future__ import annotations

import json
import math
import secrets
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .registers import RegisterBank
from .tags import Config, Tag

PROPOSAL_TTL_S = 120


class WriteRejected(RuntimeError):
    pass


class DeviceError(RuntimeError):
    """The device couldn't be reached or refused a request. Always logged to the audit trail."""


class AuditError(RuntimeError):
    """The audit log couldn't be written. No audit, no write: the device is left alone."""


_DEVICE_ERRORS = (OSError, ConnectionError, TimeoutError)


@dataclass
class Proposal:
    id: str
    tag: str
    current: float | bool
    proposed: float | bool
    unit: str
    reason: str
    expires_at: float

    def public(self) -> dict:
        d = asdict(self)
        d["expires_in_s"] = max(0, round(self.expires_at - time.monotonic()))
        del d["expires_at"]
        return d


class Bridge:
    def __init__(self, config: Config, bank: RegisterBank, audit_path: Path | None = None,
                 clock=time.monotonic) -> None:
        self.config, self.bank, self.clock = config, bank, clock
        self.audit_path = audit_path
        self._audit_mem: list[dict] = []
        self._proposals: dict[str, Proposal] = {}

    # ---- reads -------------------------------------------------------------

    def list_tags(self) -> list[dict]:
        return [t.describe() for t in self.config.tags.values()]

    async def read(self, names: list[str] | None = None) -> dict[str, dict]:
        out = {}
        for name in names or list(self.config.tags):
            tag = self._tag(name)
            value = tag.decode(await self.bank.read(tag.address))
            out[name] = {"value": value, "unit": tag.unit, "alarm": tag.alarm(value)}
        return out

    # ---- writes ------------------------------------------------------------

    async def propose(self, name: str, value: float | bool, reason: str) -> Proposal:
        try:
            if not reason or not reason.strip():
                raise WriteRejected("A reason is required for every write.")
            if self.config.write_mode != "guarded":
                raise WriteRejected("Bridge is read-only. Writes are disabled in config.")
            tag = self._tag(name)
            if not tag.writable:
                raise WriteRejected(f"{name} is read-only.")
            value = self._normalise(tag, value)
            current = tag.decode(await self.bank.read(tag.address))
            self._check_limits(tag, current, value)
            await self._check_interlocks(tag, value)
            tag.encode(value)  # register-range check
        except (WriteRejected, ValueError, KeyError) as e:
            self._log("propose_rejected", tag=name, value=value, reason=reason, error=str(e))
            raise WriteRejected(str(e)) from e
        except _DEVICE_ERRORS as e:
            self._log("propose_failed", tag=name, value=value, reason=reason, error=str(e))
            raise DeviceError(
                f"Couldn't read live values from the device ({e}). Nothing was proposed or "
                "written. Check the connection and propose again."
            ) from e

        p = Proposal(secrets.token_hex(4), name, current, value, tag.unit, reason.strip(),
                     self.clock() + PROPOSAL_TTL_S)
        self._log("proposed", **p.public())  # an unlogged proposal is never stored
        self._proposals[p.id] = p
        return p

    async def confirm(self, proposal_id: str, approved_by: str) -> dict:
        # Check the approver before consuming the proposal, so a missing name
        # doesn't burn an otherwise valid approval.
        if not approved_by or not approved_by.strip():
            raise WriteRejected("approved_by must name the person who approved this change.")
        p = self._proposals.pop(proposal_id, None)
        if p is None:
            raise WriteRejected("Unknown or already-used proposal id.")
        if self.clock() > p.expires_at:
            self._log("confirm_rejected", id=proposal_id, error="expired")
            raise WriteRejected(
                "Proposal expired. Propose again so it's checked against live values."
            )
        approved_by = approved_by.strip()

        tag = self._tag(p.tag)
        # Re-check against live values: the plant may have moved since the proposal.
        try:
            current = tag.decode(await self.bank.read(tag.address))
            self._check_limits(tag, current, p.proposed)
            await self._check_interlocks(tag, p.proposed)
        except WriteRejected as e:
            self._log("confirm_rejected", id=proposal_id, error=str(e))
            raise
        except _DEVICE_ERRORS as e:
            self._log("confirm_failed", id=p.id, tag=p.tag, requested=p.proposed,
                      approved_by=approved_by, stage="recheck", error=str(e))
            raise DeviceError(
                f"Couldn't re-check live values ({e}). Nothing was written. "
                "Propose again once the device is reachable."
            ) from e

        # Record the approval before touching the device. If the log can't be
        # written, nothing is: a change with no trail breaks "who changed what",
        # and the row still stands if the process dies mid-write.
        self._log("approved", id=p.id, tag=p.tag, before=current, requested=p.proposed,
                  approved_by=approved_by, reason=p.reason)
        try:
            await self.bank.write(tag.address, tag.encode(p.proposed))
        except _DEVICE_ERRORS as e:
            # A Modbus write can time out after the device has applied it, so
            # the outcome is unknown, not "not written".
            self._log("write_failed", id=p.id, tag=p.tag, before=current,
                      requested=p.proposed, approved_by=approved_by, reason=p.reason,
                      error=str(e))
            raise DeviceError(
                f"Write to {p.tag} failed ({e}). It may or may not have reached the device. "
                f"Read {p.tag} with read_tags before proposing anything else."
            ) from e
        try:
            readback = tag.decode(await self.bank.read(tag.address))
        except _DEVICE_ERRORS as e:
            note = self._log_after_write(
                id=p.id, tag=p.tag, before=current, after=None, requested=p.proposed,
                verified=False, approved_by=approved_by, reason=p.reason,
                error=f"read-back failed: {e}")
            raise DeviceError(
                f"Wrote {p.tag} but couldn't read it back ({e}), so the change is unverified. "
                f"Read {p.tag} with read_tags to confirm." + (f" {note}" if note else "")
            ) from e
        if tag.type == "bool":
            ok = readback == p.proposed
        else:
            ok = abs(readback - p.proposed) < tag.scale
        note = self._log_after_write(id=p.id, tag=p.tag, before=current, after=readback,
                                     requested=p.proposed, verified=ok,
                                     approved_by=approved_by, reason=p.reason)
        result = {"tag": p.tag, "before": current, "after": readback, "unit": tag.unit,
                  "verified": ok}
        if note:
            result["audit_warning"] = note
        return result

    # ---- audit -------------------------------------------------------------

    def history(self, limit: int = 20) -> list[dict]:
        """Recent audit rows, newest first.

        A row that can't be parsed (e.g. a line torn by a crash or full disk
        mid-append) is returned as an `unreadable_row` entry with its line number,
        rather than failing the whole read or being silently dropped.
        """
        if self.audit_path is None:
            rows = self._audit_mem
        elif self.audit_path.exists():
            rows = []
            for n, line in enumerate(self.audit_path.read_text().splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    row = None
                if not isinstance(row, dict):
                    row = {"event": "unreadable_row", "line": n, "raw": line[:200]}
                rows.append(row)
        else:
            rows = []
        return rows[-limit:][::-1]

    # ---- internals ---------------------------------------------------------

    def _tag(self, name: str) -> Tag:
        try:
            return self.config.tags[name]
        except KeyError:
            raise KeyError(f"Unknown tag {name!r}") from None

    @staticmethod
    def _normalise(tag: Tag, value) -> float | bool:
        """Turn the agent's value into exactly what would be written, or refuse it.

        On/off tags take only 0 or 1: `bool(0.5)` is True, and a stray 0.5 must
        not start a pump. Numeric values must be finite and are rounded to the
        register's resolution, so the proposal (and the approver) sees the value
        that will actually reach the device, not one it can't hold.
        """
        if tag.type == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)) and value in (0, 1):
                return bool(value)
            raise WriteRejected(f"{tag.name} is on/off: use 1 (on) or 0 (off), not {value!r}.")
        if isinstance(value, bool):
            raise WriteRejected(f"{tag.name} takes a number in {tag.unit or 'its units'}, "
                                "not true/false.")
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise WriteRejected(f"{tag.name}: {value!r} is not a number.") from None
        if not math.isfinite(value):
            raise WriteRejected(f"{tag.name}: {value} is not a usable value.")
        return round(round(value / tag.scale) * tag.scale, 6)

    @staticmethod
    def _check_limits(tag: Tag, current, value) -> None:
        if tag.type == "bool":
            return
        if tag.min is not None and value < tag.min:
            raise WriteRejected(f"{tag.name}: {value:g} is below the minimum {tag.min:g}")
        if tag.max is not None and value > tag.max:
            raise WriteRejected(f"{tag.name}: {value:g} is above the maximum {tag.max:g}")
        if tag.max_step is not None and abs(value - current) > tag.max_step:
            raise WriteRejected(
                f"{tag.name}: change of {abs(value - current):g}{tag.unit} exceeds the "
                f"{tag.max_step:g}{tag.unit} step limit. Change it in smaller steps."
            )

    async def _check_interlocks(self, tag: Tag, value) -> None:
        if tag.type == "bool" and not value:
            return  # stopping is always allowed
        live = await self.read([c.tag for c in tag.requires])
        failed = [str(c) for c in tag.requires if not c.holds(float(live[c.tag]["value"]))]
        if failed:
            raise WriteRejected(f"Interlock: {tag.name} requires {', '.join(failed)}")

    def _log(self, event: str, **data) -> None:
        row = {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
               "event": event, **data}
        try:
            self._append(row)
        except OSError as e:
            raise AuditError(
                f"Couldn't write the audit log ({e}). Nothing was written to the device. "
                "Ask someone to fix the log (disk space, permissions, BRIDGE_AUDIT_LOG path), "
                "then propose again."
            ) from e

    def _log_after_write(self, **data) -> str | None:
        """Log the outcome of a write that has already happened.

        The device has changed, so a logging failure here must not hide that from
        the agent. The `approved` row is already in the log; return a warning instead.
        """
        try:
            self._log("written", **data)
        except AuditError as e:
            return (f"The change was applied but its outcome couldn't be logged ({e.__cause__}). "
                    "The approval is in the audit log; tell the person the log needs fixing.")
        return None

    def _append(self, row: dict) -> None:
        if self.audit_path is None:
            self._audit_mem.append(row)
            return
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, default=str) + "\n"
        with self.audit_path.open("ab") as f:
            # If a previous append was cut short (crash, full disk), the file
            # ends mid-row. Start on a fresh line so this row isn't glued onto
            # the torn one and lost with it.
            if f.tell() > 0:
                with self.audit_path.open("rb") as r:
                    r.seek(-1, 2)
                    if r.read(1) != b"\n":
                        line = "\n" + line
            f.write(line.encode())
