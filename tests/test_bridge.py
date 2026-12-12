import asyncio
from pathlib import Path

import pytest

from industrial_bridge.bridge import Bridge, WriteRejected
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
    assert events == ["written", "proposed", "propose_rejected"]
    assert b.history(1)[0]["approved_by"] == "Sam"
