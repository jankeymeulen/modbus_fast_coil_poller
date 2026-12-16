"""Pure-Python button gesture state machine and Modbus coil range batching.

Kept free of Home Assistant / pymodbus dependencies so all timing and
edge-case logic can be unit-tested deterministically.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum

from .const import (
    DEFAULT_HOLD_THRESHOLD_MS,
    DEFAULT_MAX_COIL_GAP,
    DEFAULT_MULTI_CLICK,
    DEFAULT_MULTI_CLICK_WINDOW_MS,
    EVENT_DOUBLE,
    EVENT_HOLD_RELEASE,
    EVENT_HOLD_START,
    EVENT_SINGLE,
    EVENT_TRIPLE,
    MAX_MODBUS_COILS_PER_READ,
)


def compute_coil_ranges(
    addresses: Iterable[int],
    *,
    max_gap: int = DEFAULT_MAX_COIL_GAP,
    max_count: int = MAX_MODBUS_COILS_PER_READ,
) -> list[tuple[int, int]]:
    """Group sorted coil addresses into batched (start_address, count) ranges.

    Avoids huge sparse reads (and respects Modbus FC01's 2000-coil max) when
    unrelated address regions (e.g. VM coils 80..103 and marker coils 8256+)
    are configured on the same slave.
    """
    unique_sorted = sorted(set(addresses))
    if not unique_sorted:
        return []

    ranges: list[tuple[int, int]] = []
    start = unique_sorted[0]
    end = start

    for addr in unique_sorted[1:]:
        gap = addr - end - 1
        span = addr - start + 1
        if gap > max_gap or span > max_count:
            ranges.append((start, end - start + 1))
            start = addr
            end = addr
        else:
            end = addr

    ranges.append((start, end - start + 1))
    return ranges


@dataclass(frozen=True)
class ButtonConfig:
    """Gesture detection timing parameters for a pushbutton."""

    multi_click: bool = DEFAULT_MULTI_CLICK
    hold_threshold_ms: int = DEFAULT_HOLD_THRESHOLD_MS
    multi_click_window_ms: int = DEFAULT_MULTI_CLICK_WINDOW_MS
    max_clicks: int = 3


class _ButtonState(Enum):
    IDLE = "idle"
    PRESSED = "pressed"
    HELD = "held"
    WAIT_MULTI = "wait_multi"


class ButtonStateMachine:
    """Detects single, double, triple, hold_start, and hold_release gestures.

    Designed for raw pushbutton coils (including PLC pulse-stretched coils
    such as Siemens LOGO! 100 ms Off-Delay) polled at ~20-100 Hz.

    Key behaviours:
    - Initial sample (first read on boot/reconnect) only establishes the
      baseline; a coil already HIGH at startup does NOT fire a ghost event.
    - When `multi_click=False`, `single` fires immediately on release (0 ms
      added latency), while `hold_start` / `hold_release` remain active.
    - When `multi_click=True`, `triple` (reaching `max_clicks`) fires
      immediately on the 3rd release without waiting for another window.
    - If availability drops while in `HELD`, `hold_release` is emitted
      immediately so dimming loops cannot get stuck.
    """

    def __init__(
        self,
        config: ButtonConfig,
        on_event: Callable[[str], None],
        *,
        schedule_later: Callable[[float, Callable[[], None]], asyncio.TimerHandle]
        | None = None,
    ) -> None:
        self._cfg = config
        self._on_event = on_event
        self._schedule_later = schedule_later

        self._state: _ButtonState = _ButtonState.IDLE
        self._last_value: bool | None = None
        self._click_count: int = 0
        self._hold_handle: asyncio.TimerHandle | None = None
        self._multi_handle: asyncio.TimerHandle | None = None

    @property
    def state(self) -> str:
        """Current internal state name (useful for debugging/tests)."""
        return self._state.value

    def _schedule(self, delay_s: float, cb: Callable[[], None]) -> asyncio.TimerHandle:
        if self._schedule_later is not None:
            return self._schedule_later(delay_s, cb)
        loop = asyncio.get_running_loop()
        return loop.call_later(delay_s, cb)

    def _cancel_hold_timer(self) -> None:
        if self._hold_handle is not None:
            self._hold_handle.cancel()
            self._hold_handle = None

    def _cancel_multi_timer(self) -> None:
        if self._multi_handle is not None:
            self._multi_handle.cancel()
            self._multi_handle = None

    def cancel_timers(self) -> None:
        """Cancel all pending timers (call on entity removal / shutdown)."""
        self._cancel_hold_timer()
        self._cancel_multi_timer()

    def _emit(self, event_type: str) -> None:
        self._on_event(event_type)

    def _on_hold_timeout(self) -> None:
        self._hold_handle = None
        if self._state == _ButtonState.PRESSED:
            self._state = _ButtonState.HELD
            self._click_count = 0
            self._emit(EVENT_HOLD_START)

    def _on_multi_timeout(self) -> None:
        self._multi_handle = None
        if self._state == _ButtonState.WAIT_MULTI:
            clicks = self._click_count
            self._click_count = 0
            self._state = _ButtonState.IDLE
            if clicks == 1:
                self._emit(EVENT_SINGLE)
            elif clicks == 2:
                self._emit(EVENT_DOUBLE)
            elif clicks >= 3:
                self._emit(EVENT_TRIPLE)

    def handle_sample(self, value: bool | None, available: bool) -> None:
        """Process a new coil reading from the poller."""
        if not available or value is None:
            self._cancel_hold_timer()
            self._cancel_multi_timer()
            if self._state == _ButtonState.HELD:
                self._state = _ButtonState.IDLE
                self._click_count = 0
                self._last_value = None
                self._emit(EVENT_HOLD_RELEASE)
            else:
                self._state = _ButtonState.IDLE
                self._click_count = 0
                self._last_value = None
            return

        # First valid reading establishes baseline without triggering an edge.
        if self._last_value is None:
            self._last_value = value
            return

        if value == self._last_value:
            return

        self._last_value = value

        if value:
            # Rising edge (False -> True): button pressed
            self._cancel_multi_timer()
            self._state = _ButtonState.PRESSED
            self._cancel_hold_timer()
            self._hold_handle = self._schedule(
                self._cfg.hold_threshold_ms / 1000.0,
                self._on_hold_timeout,
            )
        else:
            # Falling edge (True -> False): button released
            self._cancel_hold_timer()
            if self._state == _ButtonState.HELD:
                self._state = _ButtonState.IDLE
                self._click_count = 0
                self._emit(EVENT_HOLD_RELEASE)
            elif self._state == _ButtonState.PRESSED:
                if not self._cfg.multi_click:
                    self._state = _ButtonState.IDLE
                    self._click_count = 0
                    self._emit(EVENT_SINGLE)
                else:
                    self._click_count += 1
                    if self._click_count >= self._cfg.max_clicks:
                        self._state = _ButtonState.IDLE
                        self._click_count = 0
                        self._emit(EVENT_TRIPLE)
                    else:
                        self._state = _ButtonState.WAIT_MULTI
                        self._cancel_multi_timer()
                        self._multi_handle = self._schedule(
                            self._cfg.multi_click_window_ms / 1000.0,
                            self._on_multi_timeout,
                        )
            else:
                # Falling edge from IDLE (e.g. coil started HIGH on boot and just went LOW)
                self._state = _ButtonState.IDLE
                self._click_count = 0
