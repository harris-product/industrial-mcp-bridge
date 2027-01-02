# industrial-mcp-bridge

**Let an AI agent read industrial equipment freely, and change it only with a human's approval.**

Most plants already speak Modbus. This MCP server sits between an agent (Claude, or any MCP client) and that equipment. The agent works with named tags that carry units, limits and interlocks, never raw register addresses. Reading is always allowed. Changing a setpoint takes two steps: the agent proposes, a person approves, and the bridge rechecks everything against live values before it writes, reads back and logs.

> **Status:** MVP. Works end to end against the included pump skid simulator over Modbus TCP. Not yet run against real plant equipment. OPC UA is next. See [PRD](docs/PRD.md).

## The write path

```
agent ──propose_write(tag, value, reason)──► bridge checks: write mode · writable? · min/max
                                                           · step limit · interlocks (live)
      ◄── proposal (current → new, expires in 2 min) ──┘
person approves in chat
agent ──confirm_write(id, approved_by)──────► bridge re-checks live values ─► write ─► read back ─► log
```

Every proposal, rejection and write lands in an append-only audit log with the reason and the approver's name. So do device failures: if the link drops mid-write, the log still shows who approved what, and the agent is told the outcome is unknown and to read the tag before trying again. The approval is logged before the device is touched, and if the log can't be written (full disk, bad path), nothing is written to the device either.

## Tools

| Tool | Does |
|---|---|
| `list_tags` | Tags, units, descriptions, limits, interlocks, write mode |
| `read_tags(names?)` | Live values with units and alarm state |
| `propose_write(tag, value, reason)` | Checks a change without applying it |
| `confirm_write(proposal_id, approved_by)` | Applies an approved change, verified by read-back |
| `get_audit(limit)` | Recent proposals, rejections and writes |

## Safety model

| Layer | Example from `config/pump_skid.yaml` |
|---|---|
| **Checked tag map** | The bridge refuses to start on a typo'd key, duplicate address, `min` above `max` or an interlock on an unknown tag, and lists every problem at once |
| **Read-only by default** | `write_mode: read_only` disables every write; `guarded` enables the two-step path |
| **Explicit allow-list** | Only tags marked `writable: true` can change; everything else is read-only |
| **Limits** | `pump_speed_sp` must stay 0–100% |
| **Exact values** | On/off tags take only 1 or 0; numbers are rounded to the register's resolution before checks, so the proposal shows what will really be written |
| **Rate of change** | No more than a 20% speed change per write |
| **Interlocks** | The pump can't start unless `tank_level >= 10` and `motor_temp < 80`; stopping is always allowed |
| **Human in the loop** | Writes need a proposal id plus `approved_by`; proposals expire after 2 minutes and are single-use |
| **Re-check at approval** | If the tank drains while the person is deciding, the start is refused |
| **No audit, no write** | If the audit log can't be written, proposals and writes are refused and the device is left alone |
| **Crash-tolerant log** | A row torn by a crash or full disk never swallows the next one, and `get_audit` flags it as `unreadable_row` instead of failing |

This doesn't replace the plant's own safety systems (PLC logic, safety instrumented systems, hardwired trips). It's an extra layer so an agent can't become the weakest link.

## Try it

```bash
git clone https://github.com/harris-product/industrial-mcp-bridge
cd industrial-mcp-bridge
pip install -e ".[dev]"
pytest                                   # 57 tests, including Modbus TCP end to end
pump-skid-sim --port 5020                # terminal 1: simulated equipment
industrial-bridge config/pump_skid.yaml  # terminal 2: MCP server over stdio
```

Claude Desktop config:

```json
{
  "mcpServers": {
    "pump-skid": {
      "command": "industrial-bridge",
      "args": ["/path/to/industrial-mcp-bridge/config/pump_skid.yaml"]
    }
  }
}
```

Then ask: *"What's the tank level? Start the transfer pump at 20% speed."* The agent reads the tags, proposes the speed change, waits for your yes, then proposes and confirms the start.

## The simulator

A transfer pump draws from a feed tank. Speed drives outlet pressure, drains the tank and heats the motor, and inflow refills the tank. The pump has its own low-level trip at 5%. It's served by a ~40-line hand-written Modbus TCP server (function codes 3, 6 and 16), so it runs anywhere without extra dependencies.

## Repo map

| Path | What's there |
|---|---|
| `src/industrial_bridge/bridge.py` | The safety layer: propose, confirm, interlocks, audit |
| `src/industrial_bridge/tags.py` | Tag map, scaling, alarms, interlock conditions |
| `src/industrial_bridge/registers.py` | Modbus TCP client and in-memory bank |
| `src/industrial_bridge/simulator.py` | Pump skid physics and Modbus TCP server |
| `config/pump_skid.yaml` | Example tag map |
| `docs/` | PRD, decision log, deployment log |

## Licence

MIT
