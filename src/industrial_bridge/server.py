"""MCP server: named tags, guarded writes, audit trail.

    pump-skid-sim &                       # terminal 1: simulated equipment
    industrial-bridge config/pump_skid.yaml
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .bridge import AuditError, Bridge, DeviceError, WriteRejected
from .registers import ModbusTcpBank
from .tags import ConfigError, load_config

mcp = MCPServer(
    "industrial-bridge",
    instructions=(
        "Reads and, if enabled, changes setpoints on industrial equipment through named tags. "
        "Reading is always safe. To change anything: call propose_write with a reason, show the "
        "person the proposal (current value, new value, unit), and only call confirm_write after "
        "they explicitly approve it, passing their name as approved_by. Never confirm your own "
        "proposal without a human's approval. If a write is rejected, explain the rule to the "
        "person rather than trying to work around it."
    ),
)
_bridge: Bridge | None = None


def _b() -> Bridge:
    if _bridge is None:
        raise RuntimeError("Bridge not initialised")
    return _bridge


@mcp.tool()
async def list_tags() -> dict:
    """List every tag: name, unit, description, whether it's writable, limits and interlocks."""
    return {"write_mode": _b().config.write_mode, "tags": _b().list_tags()}


@mcp.tool()
async def read_tags(names: list[str] | None = None) -> dict:
    """Read live values (with units and alarm state). Omit names to read everything."""
    try:
        return {"ok": True, "values": await _b().read(names)}
    except (KeyError, OSError, ConnectionError) as e:
        return {"ok": False, "error": str(e)}


@mcp.tool()
async def propose_write(tag: str, value: float, reason: str) -> dict:
    """Check a proposed change without applying it. Returns a proposal id that
    expires in 2 minutes. For on/off tags use exactly 1 or 0. Numbers are rounded to
    the register's resolution, and the proposal shows the value that will be written."""
    try:
        return {"ok": True, "proposal": (await _b().propose(tag, value, reason)).public(),
                "next": "Show this to the person and wait for explicit approval."}
    except WriteRejected as e:
        return {"ok": False, "rejected": True, "error": str(e)}
    except DeviceError as e:
        return {"ok": False, "device_error": True, "error": str(e)}
    except AuditError as e:
        return {"ok": False, "audit_error": True, "error": str(e)}


@mcp.tool()
async def confirm_write(proposal_id: str, approved_by: str) -> dict:
    """Apply an approved proposal. Re-checks live values, writes, reads back and verifies.
    approved_by is the name of the person who approved it."""
    try:
        return {"ok": True, "result": await _b().confirm(proposal_id, approved_by)}
    except WriteRejected as e:
        return {"ok": False, "rejected": True, "error": str(e)}
    except DeviceError as e:
        return {"ok": False, "device_error": True, "error": str(e)}
    except AuditError as e:
        return {"ok": False, "audit_error": True, "error": str(e)}


@mcp.tool()
async def get_audit(limit: int = 20) -> dict:
    """Recent proposals, rejections and writes, newest first. A damaged line in the log
    shows up as an `unreadable_row` event with its line number."""
    try:
        return {"ok": True, "events": _b().history(max(1, min(limit, 200)))}
    except (OSError, UnicodeDecodeError) as e:
        return {"ok": False, "error": f"Couldn't read the audit log ({e}). Ask someone to "
                "check the BRIDGE_AUDIT_LOG file."}


def main() -> None:
    global _bridge
    p = argparse.ArgumentParser(description="MCP bridge to Modbus equipment")
    p.add_argument("config", help="tag map YAML, e.g. config/pump_skid.yaml")
    args = p.parse_args()
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        raise SystemExit(str(e)) from None
    audit = Path(os.environ.get("BRIDGE_AUDIT_LOG", "audit.jsonl")).expanduser()
    _bridge = Bridge(cfg, ModbusTcpBank(cfg.host, cfg.port, cfg.device_id), audit)
    mcp.run()


if __name__ == "__main__":
    main()
