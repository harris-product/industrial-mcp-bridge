# Decision log

Newest first.

---

### 006 · Refuse to start on a questionable tag map
**Decision:** `load_config` validates the whole tag map (unknown keys, address range, duplicate addresses, type, `min` > `max`, non-positive `scale`/`max_step`, limits on bool tags, interlocks on unknown tags) and raises one error listing every problem.
**Why:** The tag map is the safety boundary. A typo like `max_stp` or two tags on one register shouldn't quietly change what the agent can do, and an engineer onboarding an asset should fix everything in one pass rather than one crash at a time.

### 005 · Hand-written Modbus server for the simulator
**Decision:** The simulator uses a ~40-line Modbus TCP server instead of pymodbus's server.
**Why:** pymodbus's server and datastore APIs are mid-rewrite (several breaking changes across 3.x). The client side is stable, so the bridge still uses pymodbus to talk to real devices. Owning the tiny server keeps the demo working.

### 004 · Re-check everything at approval time
**Decision:** `confirm_write` re-reads live values and re-runs limits and interlocks before writing.
**Why:** A person might take a minute to approve. In that time the tank can drain or the motor heat up. Approving a stale proposal is the classic way "safe" automation causes incidents.

### 003 · Stopping is always allowed
**Decision:** Interlocks only apply when switching something on.
**Why:** An interlock that stops an operator (or agent) from stopping a pump makes things less safe. Standard practice in machine safety.

### 002 · Step limits on setpoints
**Decision:** Setpoints can carry `max_step`, the most they may change in one write.
**Why:** Big jumps cause pressure surges and trips. It also forces the agent to stage large changes, giving the human several chances to stop.

### 001 · Two-step writes with a named approver
**Decision:** Writes are propose then confirm, with `approved_by` required and recorded.
**Options considered:** read-only only (safe but low value); agent writes directly with limits (fast but no accountability); per-write approval (chosen).
**Why:** It's how operators already work with permits and change control. The bridge, not the agent, describes the change, so the approver sees the real numbers.
