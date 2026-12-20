"""Register access: an in-memory bank for tests and a Modbus TCP client for real devices."""

from __future__ import annotations

from typing import Protocol


class RegisterBank(Protocol):
    async def read(self, address: int) -> int: ...
    async def write(self, address: int, value: int) -> None: ...


class MemoryBank:
    def __init__(self, values: dict[int, int] | None = None) -> None:
        self.values = dict(values or {})
        self.writes: list[tuple[int, int]] = []

    async def read(self, address: int) -> int:
        return self.values.get(address, 0)

    async def write(self, address: int, value: int) -> None:
        self.writes.append((address, value))
        self.values[address] = value


class ModbusTcpBank:
    """Holding registers over Modbus TCP via pymodbus.

    pymodbus raises its own ModbusException on timeouts and dropped
    connections; those are re-raised as OSError so callers only have to
    handle one kind of device failure.
    """

    def __init__(self, host: str, port: int = 502, device_id: int = 1) -> None:
        from pymodbus.client import AsyncModbusTcpClient

        self.client = AsyncModbusTcpClient(host, port=port, timeout=3)
        self.device_id = device_id

    async def _ensure(self) -> None:
        if not self.client.connected and not await self.client.connect():
            raise ConnectionError("Could not reach the Modbus device")

    async def read(self, address: int) -> int:
        from pymodbus.exceptions import ModbusException

        await self._ensure()
        try:
            rr = await self.client.read_holding_registers(address, count=1,
                                                          device_id=self.device_id)
        except ModbusException as e:
            raise OSError(f"Modbus read of register {address} failed: {e}") from e
        if rr.isError():
            raise OSError(f"Modbus read of register {address} failed: {rr}")
        return rr.registers[0]

    async def write(self, address: int, value: int) -> None:
        from pymodbus.exceptions import ModbusException

        await self._ensure()
        try:
            rr = await self.client.write_register(address, value, device_id=self.device_id)
        except ModbusException as e:
            raise OSError(f"Modbus write to register {address} failed: {e}") from e
        if rr.isError():
            raise OSError(f"Modbus write to register {address} failed: {rr}")
