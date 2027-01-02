import asyncio
from pathlib import Path

import pytest

from industrial_bridge.bridge import AuditError, Bridge, DeviceError, WriteRejected
from industrial_bridge.registers import MemoryBank
from industrial_bridge.tags import load_config

CONFIG = Path(__file__).parent.parent / "config" / "pump_skid.yaml"


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(level=60.0, running=False, speed=40, temp=40.0, mode=None):
    cfg = load_config(CONFIG)
    if mode:
        cfg = type(cfg)(cfg.host, cfg.port, cfg.device_id, mode, cfg.tags)
    bank = MemoryBank({0: round(level * 10), 1: int(running), 2: speed, 3: 250,
                       4: round(temp * 10)})
    clock = Clock()
    return Bridge(cfg, bank, clock=clock), bank, clock


def run(c):
    return asyncio.run(c)


def test_read_scales_units_and_alarms():
    b, _, _ = make(level=12.0, temp=81.0)
    v = run(b.read())
    assert v["tank_level"] == {"value": 12.0, "unit": "%", "alarm": "LOW"}
    assert v["motor_temp"]["alarm"] == "HIGH"
    assert v["outlet_pressure"]["value"] == 2.5


def test_propose_does_not_touch_device():
    b, bank, _ = make()
    p = run(b.propose("pump_speed_sp", 55, "Increase transfer rate"))
    assert (p.current, p.proposed) == (40, 55)
    assert bank.writes == []


def test_confirm_writes_and_verifies():
    b, bank, _ = make()
    p = run(b.propose("pump_speed_sp", 55, "Increase transfer rate"))
    r = run(b.confirm(p.id, "Sam (shift lead)"))
    assert r == {"tag": "pump_speed_sp", "before": 40, "after": 55, "unit": "%",
                 "verified": True}
    assert bank.writes == [(2, 55)]


@pytest.mark.parametrize(
    "tag,value,msg",
    [("tank_level", 50, "read-only"), ("pump_speed_sp", 120, "maximum"),
     ("pump_speed_sp", 80, "step limit"), ("nope", 1, "Unknown tag")],
)
def test_limits(tag, value, msg):
    b, _, _ = make()
    with pytest.raises(WriteRejected, match=msg):
        run(b.propose(tag, value, "test"))


def test_reason_required():
    b, _, _ = make()
    with pytest.raises(WriteRejected, match="reason"):
        run(b.propose("pump_speed_sp", 50, "  "))


def test_interlock_blocks_start_on_low_tank_but_allows_stop():
    b, _, _ = make(level=8.0)
    with pytest.raises(WriteRejected, match="tank_level >= 10"):
        run(b.propose("pump_running", 1, "Start transfer"))
    b, _, _ = make(level=8.0, running=True)
    assert run(b.propose("pump_running", 0, "Stop, tank low")).proposed is False


def test_read_only_mode_blocks_all_writes():
    b, _, _ = make(mode="read_only")
    with pytest.raises(WriteRejected, match="read-only"):
        run(b.propose("pump_speed_sp", 45, "test"))


def test_proposal_expires_and_is_single_use():
    b, _, clock = make()
    p = run(b.propose("pump_speed_sp", 50, "test"))
    clock.t = 121
    with pytest.raises(WriteRejected, match="expired"):
        run(b.confirm(p.id, "Sam"))
    with pytest.raises(WriteRejected, match="Unknown"):
        run(b.confirm(p.id, "Sam"))


def test_confirm_rechecks_live_values():
    """Tank drains between proposal and approval: the start is refused."""
    b, bank, _ = make(level=30.0)
    p = run(b.propose("pump_running", 1, "Start transfer"))
    bank.values[0] = 50  # 5.0%
    with pytest.raises(WriteRejected, match="Interlock"):
        run(b.confirm(p.id, "Sam"))
    assert bank.writes == []


def test_approver_required():
    b, _, _ = make()
    p = run(b.propose("pump_speed_sp", 50, "test"))
    with pytest.raises(WriteRejected, match="approved_by"):
        run(b.confirm(p.id, ""))


def test_audit_trail(tmp_path):
    cfg = load_config(CONFIG)
    bank = MemoryBank({0: 600, 2: 40, 4: 400})
    b = Bridge(cfg, bank, tmp_path / "audit.jsonl")
    with pytest.raises(WriteRejected):
        run(b.propose("pump_speed_sp", 99, "too big"))
    p = run(b.propose("pump_speed_sp", 50, "ok"))
    run(b.confirm(p.id, "Sam"))
    events = [e["event"] for e in b.history()]
    assert events == ["written", "approved", "proposed", "propose_rejected"]
    assert b.history(1)[0]["approved_by"] == "Sam"
    assert b.history(2)[1]["approved_by"] == "Sam"


class FlakyBank(MemoryBank):
    """MemoryBank that can be told to fail reads or writes, like a dropped Modbus link."""

    def __init__(self, values):
        super().__init__(values)
        self.fail_read = self.fail_write = False

    async def read(self, address):
        if self.fail_read:
            raise ConnectionError("Could not reach the Modbus device")
        return await super().read(address)

    async def write(self, address, value):
        if self.fail_write:
            raise TimeoutError("no response from device")
        await super().write(address, value)


def make_flaky(tmp_path):
    cfg = load_config(CONFIG)
    bank = FlakyBank({0: 600, 1: 0, 2: 40, 3: 250, 4: 400})
    return Bridge(cfg, bank, tmp_path / "audit.jsonl"), bank


def test_propose_with_device_down_is_logged(tmp_path):
    b, bank = make_flaky(tmp_path)
    bank.fail_read = True
    with pytest.raises(DeviceError, match="Nothing was proposed"):
        run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    assert b.history(1)[0]["event"] == "propose_failed"


def test_failed_write_is_audited_with_approver(tmp_path):
    b, bank = make_flaky(tmp_path)
    p = run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    bank.fail_write = True
    with pytest.raises(DeviceError, match="may or may not have reached"):
        run(b.confirm(p.id, "Sam"))
    last = b.history(1)[0]
    assert last["event"] == "write_failed"
    assert (last["approved_by"], last["requested"], last["before"]) == ("Sam", 50, 40)


def test_failed_recheck_writes_nothing(tmp_path):
    b, bank = make_flaky(tmp_path)
    p = run(b.propose("pump_speed_sp", 50, "test"))
    bank.fail_read = True
    with pytest.raises(DeviceError, match="Nothing was written"):
        run(b.confirm(p.id, "Sam"))
    assert bank.writes == []
    assert b.history(1)[0]["event"] == "confirm_failed"


def test_missing_approver_does_not_burn_the_proposal():
    b, bank, _ = make()
    p = run(b.propose("pump_speed_sp", 50, "test"))
    with pytest.raises(WriteRejected, match="approved_by"):
        run(b.confirm(p.id, " "))
    assert run(b.confirm(p.id, "Sam"))["verified"] is True
    assert bank.writes == [(2, 50)]


@pytest.mark.parametrize("value", [0.5, 2, -1, "on"])
def test_on_off_tag_takes_only_0_or_1(value):
    """bool(0.5) is True: a stray value must not start the pump."""
    b, bank, _ = make()
    with pytest.raises(WriteRejected, match="use 1 \\(on\\) or 0 \\(off\\)"):
        run(b.propose("pump_running", value, "Start transfer"))
    assert bank.writes == []
    assert b.history(1)[0]["event"] == "propose_rejected"


@pytest.mark.parametrize("value", [1, 1.0, True])
def test_on_off_tag_accepts_1_and_true(value):
    b, _, _ = make()
    assert run(b.propose("pump_running", value, "Start transfer")).proposed is True


@pytest.mark.parametrize("value,msg", [(float("nan"), "not a usable value"),
                                       (float("inf"), "not a usable value"),
                                       ("fast", "not a number"),
                                       (True, "not true/false")])
def test_numeric_tag_rejects_non_numbers(value, msg):
    b, _, _ = make()
    with pytest.raises(WriteRejected, match=msg):
        run(b.propose("pump_speed_sp", value, "test"))


def test_proposal_shows_the_value_the_register_can_hold():
    """pump_speed_sp has whole-percent resolution: the approver sees 55, not 55.4."""
    b, bank, _ = make()
    p = run(b.propose("pump_speed_sp", 55.4, "Increase transfer rate"))
    assert p.proposed == 55
    run(b.confirm(p.id, "Sam"))
    assert bank.writes == [(2, 55)]


def test_limits_apply_to_the_rounded_value():
    """100.6 rounds to 101 on a whole-percent register, which is above the maximum."""
    b, _, _ = make(speed=90)
    with pytest.raises(WriteRejected, match="maximum"):
        run(b.propose("pump_speed_sp", 100.6, "test"))
    assert run(b.propose("pump_speed_sp", 100.4, "test")).proposed == 100


def break_audit_log(path: Path) -> None:
    """Make further appends fail with an OSError, like a full disk or a bad mount."""
    path.unlink(missing_ok=True)
    path.mkdir()


def test_no_audit_no_write(tmp_path):
    b, bank = make_flaky(tmp_path)
    p = run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    break_audit_log(tmp_path / "audit.jsonl")
    with pytest.raises(AuditError, match="Nothing was written to the device"):
        run(b.confirm(p.id, "Sam"))
    assert bank.writes == []


def test_unlogged_proposal_cannot_be_confirmed(tmp_path):
    b, bank = make_flaky(tmp_path)
    break_audit_log(tmp_path / "audit.jsonl")
    with pytest.raises(AuditError, match="audit log"):
        run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    assert b._proposals == {}


def test_approval_is_logged_before_the_device_is_touched(tmp_path):
    """If the bridge dies mid-write, the trail still shows who approved what."""
    b, bank = make_flaky(tmp_path)
    p = run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    seen = []

    async def write(address, value):
        seen.append(b.history(1)[0])
        raise TimeoutError("no response from device")

    bank.write = write
    with pytest.raises(DeviceError):
        run(b.confirm(p.id, "Sam"))
    assert seen[0]["event"] == "approved"
    assert (seen[0]["approved_by"], seen[0]["requested"]) == ("Sam", 50)


def test_applied_write_is_reported_even_if_its_outcome_cant_be_logged(tmp_path):
    b, bank = make_flaky(tmp_path)
    p = run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    append = b._append

    def append_failing_on_written(row):
        if row["event"] == "written":
            raise OSError(28, "No space left on device")
        append(row)

    b._append = append_failing_on_written
    r = run(b.confirm(p.id, "Sam"))
    assert (r["after"], r["verified"]) == (50, True)
    assert "couldn't be logged" in r["audit_warning"]
    assert b.history(1)[0]["event"] == "approved"


def test_row_after_a_torn_line_is_not_lost(tmp_path):
    """A crash mid-append leaves a half row with no newline. The next row must
    start on its own line, or the approval it records is unreadable too."""
    b, bank = make_flaky(tmp_path)
    log = tmp_path / "audit.jsonl"
    log.write_text('{"at": "2027-01-01T03:00:00+00:00", "event": "appro')
    p = run(b.propose("pump_speed_sp", 50, "Increase transfer rate"))
    run(b.confirm(p.id, "Sam"))
    rows = b.history()
    assert [r["event"] for r in rows] == ["written", "approved", "proposed", "unreadable_row"]
    assert rows[1]["approved_by"] == "Sam"
    assert rows[3]["line"] == 1 and rows[3]["raw"].startswith('{"at"')


def test_history_survives_a_damaged_log(tmp_path):
    b, bank = make_flaky(tmp_path)
    log = tmp_path / "audit.jsonl"
    log.write_text('{"event": "proposed"}\nnot json\n[1, 2]\n\n{"event": "written"}\n')
    assert [(r["event"], r.get("line")) for r in b.history()] == [
        ("written", None), ("unreadable_row", 3), ("unreadable_row", 2), ("proposed", None)]
