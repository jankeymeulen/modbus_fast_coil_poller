"""Unit tests for ModbusCoilPoller (batched reads, heartbeat, reconnects, shutdown)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import sys
import types

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "modbus_coil_poller"
if PKG_NAME not in sys.modules:
    pkg = types.ModuleType(PKG_NAME)
    pkg.__path__ = [str(REPO_ROOT)]
    sys.modules[PKG_NAME] = pkg


def _load_mod(name: str):
    full = f"{PKG_NAME}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, REPO_ROOT / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


_load_mod("const")
_load_mod("button_logic")
poller_mod = _load_mod("poller")

HeartbeatConfig = poller_mod.HeartbeatConfig
ModbusCoilPoller = poller_mod.ModbusCoilPoller


@dataclass
class FakeResponse:
    bits: list[bool]
    error: bool = False

    def isError(self) -> bool:
        return self.error


class FakeModbusClient:
    def __init__(self, coils: dict[int, bool] | None = None) -> None:
        self.connected = False
        self.coils: dict[int, bool] = dict(coils or {})
        self.read_calls: list[tuple[int, int, int]] = []
        self.write_calls: list[tuple[int, bool, int]] = []
        self.fail_reads = False
        self.fail_writes = False
        self.closed = False

    async def connect(self) -> bool:
        self.connected = True
        return True

    def close(self) -> None:
        self.connected = False
        self.closed = True

    async def read_coils(self, *, address: int, count: int, device_id: int):
        self.read_calls.append((address, count, device_id))
        if self.fail_reads:
            return FakeResponse(bits=[], error=True)
        bits = [self.coils.get(address + i, False) for i in range(count)]
        return FakeResponse(bits=bits)

    async def write_coil(self, *, address: int, value: bool, device_id: int):
        self.write_calls.append((address, value, device_id))
        if self.fail_writes:
            return FakeResponse(bits=[], error=True)
        self.coils[address] = value
        return FakeResponse(bits=[value])


def test_batched_reads_across_disjoint_ranges_and_listener_replay():
    async def _run():
        client = FakeModbusClient({80: True, 103: False, 8256: True})
        poller = ModbusCoilPoller(
            host="192.168.1.100",
            port=510,
            slave_id=1,
            interval=0.05,
            timeout=0.5,
            slave_name="LOGO! 1",
            addresses=[80, 103, 8256],
            client_factory=lambda h, p, t: client,
        )
        assert poller.poll_ranges == [(80, 24), (8256, 1)]

        early_events: list[tuple[bool | None, bool]] = []
        poller.register_listener(80, lambda v, a: early_events.append((v, a)))

        await poller.poll_once()
        assert client.read_calls == [(80, 24, 1), (8256, 1, 1)]
        assert early_events == [(True, True)]

        # Late-attaching listener receives immediate cached baseline replay
        late_events: list[tuple[bool | None, bool]] = []
        poller.register_listener(8256, lambda v, a: late_events.append((v, a)))
        assert late_events == [(True, True)]

        # Unregistering stops future callbacks
        poller.unregister_listener(80, early_events.append)  # no-op for non-matching fn
        client.coils[80] = False
        await poller.poll_once()
        assert early_events == [(True, True), (False, True)]

    asyncio.run(_run())


def test_heartbeat_toggles_on_connect_interval_and_reconnect():
    async def _run():
        now = [100.0]
        client = FakeModbusClient({80: False})
        poller = ModbusCoilPoller(
            host="192.168.1.100",
            port=510,
            slave_id=1,
            interval=0.05,
            timeout=0.5,
            slave_name="LOGO! 1",
            addresses=[80],
            heartbeat=HeartbeatConfig(address=0, interval_s=1.0),
            client_factory=lambda h, p, t: client,
            clock=lambda: now[0],
        )

        # First poll connects and writes initial heartbeat (True)
        await poller.poll_once()
        assert client.write_calls == [(0, True, 1)]

        # 0.5s later -> no heartbeat write yet
        now[0] += 0.5
        await poller.poll_once()
        assert len(client.write_calls) == 1

        # 0.55s later (1.05s total) -> toggles to False
        now[0] += 0.55
        await poller.poll_once()
        assert client.write_calls == [(0, True, 1), (0, False, 1)]

        # Simulate disconnect + immediate reconnect -> forces toggle to True right away
        client.connected = False
        now[0] += 0.1
        await poller.poll_once()
        assert client.write_calls == [(0, True, 1), (0, False, 1), (0, True, 1)]

    asyncio.run(_run())


def test_heartbeat_only_slave_starts_and_stops_cleanly():
    async def _run():
        now = [0.0]
        client = FakeModbusClient()
        poller = ModbusCoilPoller(
            host="192.168.1.101",
            port=510,
            slave_id=1,
            interval=0.02,
            timeout=0.5,
            slave_name="LOGO! 2",
            addresses=[],
            heartbeat=HeartbeatConfig(address=0, interval_s=0.05),
            client_factory=lambda h, p, t: client,
            clock=lambda: now[0],
        )
        await poller.async_start()
        await asyncio.sleep(0.03)
        now[0] += 0.1
        await asyncio.sleep(0.04)
        await poller.async_stop()

        assert client.closed is True
        assert len(client.write_calls) >= 2
        assert client.write_calls[0][1] is True
        assert client.write_calls[1][1] is False
        assert client.read_calls == []

    asyncio.run(_run())


def test_three_consecutive_errors_mark_unavailable_and_recover():
    async def _run():
        client = FakeModbusClient({80: True})
        poller = ModbusCoilPoller(
            host="192.168.1.100",
            port=510,
            slave_id=1,
            interval=0.01,
            timeout=0.2,
            slave_name="LOGO! 1",
            addresses=[80],
            client_factory=lambda h, p, t: client,
        )
        received: list[tuple[bool | None, bool]] = []
        poller.register_listener(80, lambda v, a: received.append((v, a)))

        await poller.async_start()
        await asyncio.sleep(0.025)
        assert (True, True) in received

        # Trigger failures -> after 3 errors entity becomes unavailable
        client.fail_reads = True
        await asyncio.sleep(0.25)
        assert (None, False) in received

        # Recover -> entity becomes available again
        client.fail_reads = False
        await asyncio.sleep(0.25)
        assert received[-1] == (True, True)

        await poller.async_stop()

    asyncio.run(_run())
