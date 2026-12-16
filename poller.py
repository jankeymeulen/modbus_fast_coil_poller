"""High-frequency Modbus TCP coil poller with optional watchdog heartbeat."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import time
from typing import Any

from .button_logic import compute_coil_ranges

_LOGGER = logging.getLogger(__name__)

CoilListener = Callable[[bool | None, bool], None]


@dataclass(frozen=True)
class HeartbeatConfig:
    """Watchdog heartbeat writer settings for a Modbus slave."""

    address: int
    interval_s: float = 1.0


def _default_client_factory(host: str, port: int, timeout: float) -> Any:
    """Create a pymodbus AsyncModbusTcpClient lazily."""
    from pymodbus.client import AsyncModbusTcpClient
    from pymodbus.framer import FramerType

    return AsyncModbusTcpClient(
        host=host,
        port=port,
        timeout=timeout,
        framer=FramerType.SOCKET,
    )


class ModbusCoilPoller:
    """Manages a single Modbus TCP connection for one slave.

    Responsibilities:
    - Polls all configured coil addresses (for binary_sensor and/or event
      button entities) using gap-aware batched `read_coils()` calls.
    - Optionally toggles a heartbeat coil (`write_coil()`) on the SAME open
      TCP socket every `heartbeat.interval_s` seconds (and immediately on
      connect/reconnect), stopping cleanly when Home Assistant shuts down.
    - Distributes `(value, available)` updates to registered listeners and
      replays the latest cached state to listeners that attach after startup.
    """

    def __init__(
        self,
        *,
        host: str,
        port: int,
        slave_id: int,
        interval: float,
        timeout: float,
        slave_name: str,
        addresses: list[int] | None = None,
        heartbeat: HeartbeatConfig | None = None,
        client_factory: Callable[[str, int, float], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._host = host
        self._port = port
        self._slave_id = slave_id
        self._interval = interval
        self._timeout = timeout
        self._slave_name = slave_name
        self._heartbeat = heartbeat
        self._client_factory = client_factory or _default_client_factory
        self._clock = clock

        self._client: Any | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False

        # Registered listeners per coil address
        self._listeners: dict[int, list[CoilListener]] = {}
        # Latest cached (value, available) per address for late-attaching entities
        self._cache: dict[int, tuple[bool | None, bool]] = {}
        self._available: bool = True

        # Addresses known at init time; rebuilt dynamically if listeners attach later
        self._configured_addresses: set[int] = set(addresses or ())
        self._ranges: list[tuple[int, int]] = compute_coil_ranges(
            self._configured_addresses
        )

        # Heartbeat state
        self._heartbeat_value: bool = False
        self._last_heartbeat_at: float | None = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def slave_id(self) -> int:
        return self._slave_id

    @property
    def slave_name(self) -> str:
        return self._slave_name

    @property
    def poll_ranges(self) -> list[tuple[int, int]]:
        return list(self._ranges)

    def _rebuild_ranges(self) -> None:
        all_addrs = self._configured_addresses | set(self._listeners.keys())
        self._ranges = compute_coil_ranges(all_addrs)

    def register_listener(self, address: int, listener: CoilListener) -> None:
        """Subscribe a callback to receive `(value, available)` updates for `address`."""
        listeners = self._listeners.setdefault(address, [])
        if listener not in listeners:
            listeners.append(listener)
        if address not in self._configured_addresses:
            self._configured_addresses.add(address)
            self._rebuild_ranges()

        # Immediately replay cached reading if we already polled before entity attached
        if address in self._cache:
            val, avail = self._cache[address]
            listener(val, avail)
        elif not self._available:
            listener(None, False)

    def unregister_listener(self, address: int, listener: CoilListener) -> None:
        """Unsubscribe a callback for `address`."""
        listeners = self._listeners.get(address)
        if listeners and listener in listeners:
            listeners.remove(listener)
            if not listeners:
                self._listeners.pop(address, None)

    def _dispatch(self, address: int, value: bool | None, available: bool) -> None:
        self._cache[address] = (value, available)
        for listener in list(self._listeners.get(address, ())):
            listener(value, available)

    def _mark_all_unavailable(self) -> None:
        self._available = False
        for address in list(self._configured_addresses | set(self._listeners.keys())):
            self._dispatch(address, None, False)

    async def async_start(self) -> None:
        """Connect to the Modbus slave and launch the background polling task."""
        if self._running:
            return

        self._client = self._client_factory(self._host, self._port, self._timeout)
        try:
            connected = await self._client.connect()
        except Exception:  # noqa: BLE001
            connected = False

        if not connected:
            _LOGGER.error(
                "%s: failed to connect to %s:%s — will retry in poll loop",
                self._slave_name,
                self._host,
                self._port,
            )

        self._running = True
        self._task = asyncio.ensure_future(self._poll_loop())
        _LOGGER.debug(
            "%s: started poller (%d range(s), interval %.0f ms, heartbeat=%s)",
            self._slave_name,
            len(self._ranges),
            self._interval * 1000,
            (
                f"coil {self._heartbeat.address} @ {self._heartbeat.interval_s}s"
                if self._heartbeat
                else "disabled"
            ),
        )

    async def async_stop(self) -> None:
        """Stop the polling/heartbeat loop and close the TCP connection."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        if self._client is not None:
            self._client.close()
            self._client = None

        _LOGGER.debug("%s: poller stopped", self._slave_name)

    async def _maybe_write_heartbeat(self, *, force: bool = False) -> None:
        """Toggle the configured heartbeat coil if due (or forced on connect)."""
        if self._heartbeat is None or self._client is None:
            return

        now = self._clock()
        if (
            not force
            and self._last_heartbeat_at is not None
            and (now - self._last_heartbeat_at) < self._heartbeat.interval_s
        ):
            return

        next_val = not self._heartbeat_value
        response = await asyncio.wait_for(
            self._client.write_coil(
                address=self._heartbeat.address,
                value=next_val,
                device_id=self._slave_id,
            ),
            timeout=self._timeout,
        )
        if response.isError():
            raise RuntimeError(f"Modbus heartbeat write error: {response}")

        self._heartbeat_value = next_val
        self._last_heartbeat_at = now

    async def poll_once(self) -> None:
        """Execute a single poll + optional heartbeat cycle (also handy in tests)."""
        just_reconnected = False
        if self._client is None or not self._client.connected:
            self._client = self._client_factory(self._host, self._port, self._timeout)
            connected = await self._client.connect()
            if not connected:
                raise ConnectionError(f"Cannot connect to {self._host}:{self._port}")
            _LOGGER.info("%s: reconnected", self._slave_name)
            just_reconnected = True

        # Write heartbeat first on initial connect/reconnect or when interval elapses
        await self._maybe_write_heartbeat(
            force=just_reconnected or self._last_heartbeat_at is None
        )

        # Read all configured coil ranges (batched FC01)
        for start_addr, count in list(self._ranges):
            response = await asyncio.wait_for(
                self._client.read_coils(
                    address=start_addr,
                    count=count,
                    device_id=self._slave_id,
                ),
                timeout=self._timeout,
            )
            if response.isError():
                raise RuntimeError(f"Modbus error response: {response}")

            end_addr = start_addr + count - 1
            for addr in list(self._configured_addresses | set(self._listeners.keys())):
                if start_addr <= addr <= end_addr:
                    bit_index = addr - start_addr
                    self._dispatch(addr, bool(response.bits[bit_index]), True)

        self._available = True

    async def _poll_loop(self) -> None:
        """High-frequency poll & heartbeat loop with exponential error backoff."""
        consecutive_errors = 0
        max_backoff = 5.0

        while self._running:
            try:
                await self.poll_once()
                consecutive_errors = 0
            except asyncio.CancelledError:
                raise
            except Exception:
                consecutive_errors += 1
                backoff = min(self._interval * (2**consecutive_errors), max_backoff)
                _LOGGER.warning(
                    "%s: poll error (#%d), next retry in %.1f s",
                    self._slave_name,
                    consecutive_errors,
                    backoff,
                    exc_info=True,
                )
                if consecutive_errors >= 3:
                    self._mark_all_unavailable()
                await asyncio.sleep(backoff)
                continue

            # If a slave has ONLY heartbeat (no coils/buttons), sleep up to heartbeat interval
            sleep_s = self._interval
            if not self._ranges and self._heartbeat is not None:
                sleep_s = min(self._interval, self._heartbeat.interval_s)
            await asyncio.sleep(sleep_s)
