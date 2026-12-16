"""Unit tests for button_logic (coil range batching & ButtonStateMachine)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

# Load package modules directly from repository root without needing HA installed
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


const = _load_mod("const")
button_logic = _load_mod("button_logic")

ButtonConfig = button_logic.ButtonConfig
ButtonStateMachine = button_logic.ButtonStateMachine
compute_coil_ranges = button_logic.compute_coil_ranges


class FakeTimerHandle:
    def __init__(self, fire_at: float, cb) -> None:
        self.fire_at = fire_at
        self.cb = cb
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeScheduler:
    """Deterministic virtual-clock timer scheduler for exact ms testing."""

    def __init__(self) -> None:
        self.now: float = 0.0
        self.handles: list[FakeTimerHandle] = []

    def schedule_later(self, delay_s: float, cb) -> FakeTimerHandle:
        h = FakeTimerHandle(self.now + delay_s, cb)
        self.handles.append(h)
        return h

    def advance_ms(self, ms: float) -> None:
        target = self.now + ms / 1000.0
        while True:
            due = [
                h for h in self.handles if not h.cancelled and h.fire_at <= target + 1e-9
            ]
            if not due:
                break
            due.sort(key=lambda h: h.fire_at)
            nxt = due[0]
            self.handles.remove(nxt)
            self.now = nxt.fire_at
            nxt.cb()
        self.now = target


# ── compute_coil_ranges tests ────────────────────────────────────────────


def test_compute_coil_ranges_empty():
    assert compute_coil_ranges([]) == []


def test_compute_coil_ranges_contiguous_logo1_buttons():
    addrs = list(range(80, 104))  # V10.0..V12.7
    assert compute_coil_ranges(addrs) == [(80, 24)]


def test_compute_coil_ranges_merges_small_gap_and_splits_large_gap():
    # 80..103 plus small gap to 120, plus far marker coil 8256
    addrs = [8256, 103, 80, 81, 120, 80]
    assert compute_coil_ranges(addrs) == [(80, 41), (8256, 1)]


def test_compute_coil_ranges_respects_max_count():
    addrs = list(range(0, 2500, 10))
    ranges = compute_coil_ranges(addrs, max_gap=64, max_count=1968)
    assert len(ranges) == 2
    assert all(count <= 1968 for _, count in ranges)


# ── ButtonStateMachine tests ─────────────────────────────────────────────


def _make_sm(
    *,
    multi_click: bool = True,
    hold_ms: int = 450,
    window_ms: int = 250,
):
    sched = FakeScheduler()
    events: list[str] = []
    sm = ButtonStateMachine(
        ButtonConfig(
            multi_click=multi_click,
            hold_threshold_ms=hold_ms,
            multi_click_window_ms=window_ms,
        ),
        on_event=events.append,
        schedule_later=sched.schedule_later,
    )
    return sm, sched, events


def test_startup_baseline_high_does_not_fire_ghost_event():
    sm, sched, events = _make_sm(multi_click=True)
    # Coil already HIGH at HA boot -> baseline only
    sm.handle_sample(True, True)
    sched.advance_ms(600)
    assert events == []
    # Releasing after boot-high does NOT fire single
    sm.handle_sample(False, True)
    sched.advance_ms(400)
    assert events == []
    # Next normal press works cleanly
    sm.handle_sample(True, True)
    sched.advance_ms(150)
    sm.handle_sample(False, True)
    sched.advance_ms(260)
    assert events == ["single"]


def test_simple_mode_instant_single_zero_delay():
    sm, sched, events = _make_sm(multi_click=False, hold_ms=450)
    sm.handle_sample(False, True)  # baseline

    sm.handle_sample(True, True)
    sched.advance_ms(150)
    assert events == []
    sm.handle_sample(False, True)
    # Must fire IMMEDIATELY on release without advancing clock!
    assert events == ["single"]


def test_simple_mode_hold_start_and_release():
    sm, sched, events = _make_sm(multi_click=False, hold_ms=450)
    sm.handle_sample(False, True)

    sm.handle_sample(True, True)
    sched.advance_ms(440)
    assert events == []
    sched.advance_ms(20)
    assert events == ["hold_start"]
    sched.advance_ms(1000)
    assert events == ["hold_start"]
    sm.handle_sample(False, True)
    assert events == ["hold_start", "hold_release"]


def test_multi_click_single_double_triple():
    sm, sched, events = _make_sm(multi_click=True, hold_ms=450, window_ms=250)
    sm.handle_sample(False, True)

    # Single click
    sm.handle_sample(True, True)
    sched.advance_ms(150)
    sm.handle_sample(False, True)
    sched.advance_ms(200)
    assert events == []  # still inside 250ms window
    sched.advance_ms(60)
    assert events == ["single"]

    # Double click
    sm.handle_sample(True, True)
    sched.advance_ms(120)
    sm.handle_sample(False, True)
    sched.advance_ms(100)
    sm.handle_sample(True, True)
    sched.advance_ms(120)
    sm.handle_sample(False, True)
    assert events == ["single"]  # waiting for possible 3rd click
    sched.advance_ms(260)
    assert events == ["single", "double"]

    # Triple click -> fires IMMEDIATELY on 3rd release (no extra 250ms delay)
    for _ in range(3):
        sm.handle_sample(True, True)
        sched.advance_ms(100)
        sm.handle_sample(False, True)
        sched.advance_ms(80)
    assert events == ["single", "double", "triple"]


def test_click_then_hold_emits_hold_not_double():
    sm, sched, events = _make_sm(multi_click=True, hold_ms=450, window_ms=250)
    sm.handle_sample(False, True)

    # Click 1
    sm.handle_sample(True, True)
    sched.advance_ms(120)
    sm.handle_sample(False, True)
    sched.advance_ms(100)

    # Press 2 held past threshold
    sm.handle_sample(True, True)
    sched.advance_ms(460)
    assert events == ["hold_start"]

    # Release emits hold_release and resets click count
    sm.handle_sample(False, True)
    sched.advance_ms(400)
    assert events == ["hold_start", "hold_release"]


def test_disconnect_mid_hold_emits_safety_hold_release():
    sm, sched, events = _make_sm(multi_click=True, hold_ms=450, window_ms=250)
    sm.handle_sample(False, True)

    sm.handle_sample(True, True)
    sched.advance_ms(500)
    assert events == ["hold_start"]

    # Connection drops while holding -> MUST emit hold_release immediately!
    sm.handle_sample(None, False)
    assert events == ["hold_start", "hold_release"]
    assert sm.state == "idle"

    # Reconnecting with coil False does not fire spurious events
    sm.handle_sample(False, True)
    sched.advance_ms(500)
    assert events == ["hold_start", "hold_release"]


def test_disconnect_mid_press_cancels_timers_silently():
    sm, sched, events = _make_sm(multi_click=True, hold_ms=450, window_ms=250)
    sm.handle_sample(False, True)

    sm.handle_sample(True, True)
    sched.advance_ms(200)
    sm.handle_sample(None, False)
    sched.advance_ms(1000)
    assert events == []


def test_cancel_timers_stops_pending_multi_click():
    sm, sched, events = _make_sm(multi_click=True, hold_ms=450, window_ms=250)
    sm.handle_sample(False, True)

    sm.handle_sample(True, True)
    sched.advance_ms(100)
    sm.handle_sample(False, True)
    sm.cancel_timers()
    sched.advance_ms(1000)
    assert events == []
