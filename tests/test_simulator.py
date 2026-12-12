import asyncio
import socket

from industrial_bridge.registers import ModbusTcpBank
from industrial_bridge.simulator import PumpSkid, serve


def test_plant_physics():
    s = PumpSkid(level_pct=50, running=True, speed_sp=100)
    for _ in range(30):
        s.step()
    assert s.level_pct < 50
    assert s.pressure_bar > 5
    assert s.motor_temp_c > 30


def test_low_level_trip():
    s = PumpSkid(level_pct=4, running=True, speed_sp=50)
    s.step()
    assert s.running is False


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_end_to_end_over_modbus_tcp():
    port = _free_port()

    async def scenario():
        server = asyncio.create_task(serve(port, tick_s=0.05))
        await asyncio.sleep(0.5)
        bank = ModbusTcpBank("127.0.0.1", port)
        try:
            assert 590 <= await bank.read(0) <= 620  # tank_level ~60.0%
            await bank.write(2, 70)
            await bank.write(1, 1)
            await asyncio.sleep(0.5)
            assert await bank.read(2) == 70
            assert await bank.read(3) > 0  # pressure building
        finally:
            bank.client.close()
            server.cancel()

    asyncio.run(scenario())


def test_illegal_address_returns_modbus_exception():
    from industrial_bridge.simulator import ModbusTcpServer

    srv = ModbusTcpServer([0] * 4)
    assert srv.handle(bytes([3, 0, 3, 0, 5])) == bytes([0x83, 2])
    assert srv.handle(bytes([0x2B])) == bytes([0xAB, 1])
