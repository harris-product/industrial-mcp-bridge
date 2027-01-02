# Decision log

Newest first.

---

### 010 · A torn audit line never takes the next row with it
**Decision:** Before appending, the bridge checks whether the log ends mid-row and, if so, starts the new row on a fresh line. `get_audit` returns any line it can't parse as an `unreadable_row` event with its line number and the first 200 characters, and a log it can't read at all comes back as an error rather than an exception.
**Why:** 009 makes the bridge refuse writes when the log fails, but a crash or full disk can still leave half a row with no newline. The next append was glued onto it, so the very `approved` row that 009 relies on became unparseable, and one bad line made `get_audit` raise for the whole log. Flagging damaged lines, rather than skipping them, keeps a gap in the trail visible to whoever reviews it.

### 009 · No audit, no write
**Decision:** `confirm_write` logs an `approved` row (approver, before, requested, reason) before writing to the device. If any audit row can't be written, the bridge refuses with an `audit_error` and leaves the device alone; a proposal that couldn't be logged is never stored, so it can't be confirmed. If the write has already happened and only its `written` row fails, the result is still returned, with an `audit_warning`.
**Why:** The audit log was the one part of the write path with no failure handling. A full disk could crash `confirm_write` after the device had changed, so the agent saw an error for a change that went through, and nothing recorded who approved it. Logging the approval first also means a crash mid-write still leaves the approver on record. Hiding a change that did apply would be worse than an incomplete log, hence the warning rather than an error after the write.

### 008 · Propose the value the device will actually get
**Decision:** `propose_write` accepts only 0 or 1 (or true/false) for on/off tags, rejects NaN, infinity and non-numbers, and rounds numeric values to the register's resolution before limits, step limits and interlocks are checked. The proposal carries the rounded value.
**Why:** `bool(0.5)` is True, so a stray value could start a pump. And a register with 1% resolution can't hold 55.4%: showing the approver 55.4 and writing 55 breaks the promise that the bridge, not the agent, tells the person the real numbers. Checking limits on the rounded value also stops 100.6 slipping past a 100 maximum and being written as 101.

### 007 · A failed write is "unknown", not "not written"
**Decision:** Device errors on the write path are logged (`propose_failed`, `confirm_failed`, `write_failed`) with the approver and requested value, and returned to the agent as a distinct `device_error`. A failed write tells the agent the change may or may not have applied and to read the tag before proposing again. pymodbus exceptions are converted to `OSError` at the client so nothing slips past as an unhandled error.
**Why:** A Modbus write can time out after the device has already applied it. Treating that as "nothing happened" invites a blind retry, and an approved change with no audit row breaks the "who changed what" promise exactly when it matters most.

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
