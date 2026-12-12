"""A small pump skid you can run anywhere, served over Modbus TCP.

A transfer pump draws from a feed tank. Speed drives outlet pressure,
drains the tank and heats the motor. Inflow refills the tank. It's
deliberately simple: enough physics for the interlocks and alarms to
matter.

    pump-skid-sim --port 5020
"""

from __future__ import annotations

import argparse
import asyncio
import struct
from dataclasses import dataclass


@dataclass
class PumpSkid:
    level_pct: float = 60.0
    running: bool = False
    speed_sp: float = 0.0
    pressure_bar: float = 0.0
    motor_temp_c: float = 25.0
    inflow_pct_s: float = 0.15

    def step(self, dt: float = 1.0) -> None:
        if self.running and self.level_pct < 5:
            self.running = False  # the pump's own low-level trip
        speed = self.speed_sp / 100 if self.running else 0.0
        level = self.level_pct + (self.inflow_pct_s - 0.5 * speed) * dt
        self.level_pct = min(100.0, max(0.0, level))
        self.pressure_bar += (5.5 * speed - self.pressure_bar) * min(1.0, 0.5 * dt)
        target_temp = 25 + 60 * speed**2
        self.motor_temp_c += (target_temp - self.motor_temp_c) * min(1.0, 0.02 * dt)

    # Register image, matching config/pump_skid.yaml
    def to_registers(self) -> list[int]:
        return [round(self.level_pct * 10), int(self.running), round(self.speed_sp),
                round(self.pressure_bar * 100), round(self.motor_temp_c * 10)]

    def apply_writes(self, regs: list[int]) -> None:
        self.running = bool(regs[1])
        self.speed_sp = float(regs[2])


class ModbusTcpServer:
    """Minimal Modbus TCP slave for holding registers (function codes 3, 6 and 16).

    Hand-rolled rather than using a library server so the simulator has no
    moving dependencies: about 40 lines of protocol, easy to read.
    """

    def __init__(self, registers: list[int]) -> None:
        self.registers = registers

    def handle(self, pdu: bytes) -> bytes:
        fc = pdu[0]
        try:
            if fc == 3:
                addr, count = struct.unpack(">HH", pdu[1:5])
                regs = self._slice(addr, count)
                return struct.pack(">BB", 3, 2 * count) + struct.pack(f">{count}H", *regs)
            if fc == 6:
                addr, value = struct.unpack(">HH", pdu[1:5])
                self._slice(addr, 1)
                self.registers[addr] = value
                return pdu[:5]
            if fc == 16:
                addr, count = struct.unpack(">HH", pdu[1:5])
                self._slice(addr, count)
                values = struct.unpack(f">{count}H", pdu[6 : 6 + 2 * count])
                self.registers[addr : addr + count] = values
                return pdu[:5]
            return bytes([fc | 0x80, 1])  # illegal function
        except IndexError:
            return bytes([fc | 0x80, 2])  # illegal data address

    def _slice(self, addr: int, count: int) -> list[int]:
        if count < 1 or addr + count > len(self.registers):
            raise IndexError
        return self.registers[addr : addr + count]

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                header = await reader.readexactly(7)
                tid, pid, length, unit = struct.unpack(">HHHB", header)
                pdu = await reader.readexactly(length - 1)
                resp = self.handle(pdu)
                writer.write(struct.pack(">HHHB", tid, pid, len(resp) + 1, unit) + resp)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()


async def serve(port: int, tick_s: float = 1.0) -> None:
    skid = PumpSkid()
    registers = [0] * 16
    registers[:5] = skid.to_registers()
    modbus = ModbusTcpServer(registers)
    server = await asyncio.start_server(modbus.client, "127.0.0.1", port)
    async with server:
        while True:
            await asyncio.sleep(tick_s)
            skid.apply_writes(registers[:5])
            skid.step(tick_s)
            registers[:5] = skid.to_registers()


def main() -> None:
    p = argparse.ArgumentParser(description="Simulated pump skid on Modbus TCP")
    p.add_argument("--port", type=int, default=5020)
    args = p.parse_args()
    print(f"Pump skid simulator on 127.0.0.1:{args.port}")
    asyncio.run(serve(args.port))


if __name__ == "__main__":
    main()
