"""Unit tests for Home Assistant entity classes (binary_sensor.py & event.py).

Uses lightweight Home Assistant stubs so entity behaviour can be tested
without installing full Home Assistant core.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
import types

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "modbus_coil_poller"


def _install_ha_stubs() -> None:
    """Register minimal homeassistant & voluptuous stubs for unit tests."""
    if "homeassistant" in sys.modules:
        return

    # Minimal voluptuous stub
    vol = types.ModuleType("voluptuous")

    class _Marker:
        def __init__(self, key, default=None):
            self.key = key
            self.default = default

    class _Schema:
        def __init__(self, schema, extra=None):
            self.schema = schema

        def extend(self, extra_schema):
            return _Schema({**self.schema, **extra_schema})

        def __call__(self, data):
            return data

    vol.Schema = _Schema
    vol.Required = _Marker
    vol.Optional = _Marker
    vol.All = lambda *args: args
    vol.Coerce = lambda t: t
    vol.Range = lambda **kw: kw
    vol.Invalid = ValueError
    vol.ALLOW_EXTRA = "allow_extra"
    sys.modules["voluptuous"] = vol

    # Minimal homeassistant stubs
    ha = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.CONF_NAME = "name"
    ha_const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"
    ha_const.Platform = types.SimpleNamespace(
        BINARY_SENSOR="binary_sensor", EVENT="event"
    )

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_core.Event = object
    ha_core.callback = lambda fn: fn

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
    ha_cv.positive_int = int
    ha_cv.string = str
    ha_cv.port = int
    ha_cv.boolean = bool
    ha_cv.ensure_list = list
    ha_disc = types.ModuleType("homeassistant.helpers.discovery")
    ha_disc.async_load_platform = lambda *a, **k: None
    ha_ep = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_ep.AddEntitiesCallback = object
    ha_typing = types.ModuleType("homeassistant.helpers.typing")
    ha_typing.ConfigType = dict
    ha_typing.DiscoveryInfoType = dict

    class _BaseEntity:
        hass = object()  # non-None dummy hass
        _attr_unique_id = None

        def __init__(self) -> None:
            self.state_writes: list[dict] = []

        @property
        def unique_id(self):
            return self._attr_unique_id

        async def async_added_to_hass(self) -> None:
            pass

        async def async_will_remove_from_hass(self) -> None:
            pass

        def async_write_ha_state(self) -> None:
            self.state_writes.append(
                {
                    "available": self.available,
                    "is_on": getattr(self, "is_on", None),
                    "last_event": getattr(self, "_last_event", None),
                }
            )

    class _BinarySensorEntity(_BaseEntity):
        pass

    class _EventEntity(_BaseEntity):
        _attr_event_types = []

        @property
        def event_types(self):
            return self._attr_event_types

        def _trigger_event(self, event_type: str, event_attributes=None) -> None:
            self._last_event = (event_type, event_attributes, self.available)

    ha_comp = types.ModuleType("homeassistant.components")
    ha_bs = types.ModuleType("homeassistant.components.binary_sensor")
    ha_bs.BinarySensorEntity = _BinarySensorEntity
    ha_bs.PLATFORM_SCHEMA = _Schema({})

    ha_ev = types.ModuleType("homeassistant.components.event")
    ha_ev.EventEntity = _EventEntity
    ha_ev.EventDeviceClass = types.SimpleNamespace(BUTTON="button")

    for name, mod in [
        ("homeassistant", ha),
        ("homeassistant.const", ha_const),
        ("homeassistant.core", ha_core),
        ("homeassistant.helpers", ha_helpers),
        ("homeassistant.helpers.config_validation", ha_cv),
        ("homeassistant.helpers.discovery", ha_disc),
        ("homeassistant.helpers.entity_platform", ha_ep),
        ("homeassistant.helpers.typing", ha_typing),
        ("homeassistant.components", ha_comp),
        ("homeassistant.components.binary_sensor", ha_bs),
        ("homeassistant.components.event", ha_ev),
    ]:
        sys.modules[name] = mod


_install_ha_stubs()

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
button_logic = _load_mod("button_logic")
poller_mod = _load_mod("poller")
bs_mod = _load_mod("binary_sensor")
ev_mod = _load_mod("event")


def _dummy_poller() -> poller_mod.ModbusCoilPoller:
    return poller_mod.ModbusCoilPoller(
        host="192.168.1.100",
        port=510,
        slave_id=1,
        interval=0.05,
        timeout=0.5,
        slave_name="LOGO! 1",
        addresses=[80, 8256],
    )


def test_binary_sensor_change_only_and_naming():
    async def _run():
        poller = _dummy_poller()

        # Legacy mode (prefix_slave_name=True, auto unique_id)
        s_legacy = bs_mod.ModbusCoilBinarySensor(
            poller=poller,
            slave_name="Logo1",
            coil_name="m_11",
            address=8266,
            prefix_slave_name=True,
        )
        s_legacy.state_writes = []
        assert s_legacy.name == "Logo1 m_11"
        assert s_legacy.unique_id == "modbus_coil_poller_192_168_1_100_1_8266"
        assert s_legacy.suggested_object_id is None

        # v2 mode (prefix_slave_name=False, custom unique_id & object_id)
        s_v2 = bs_mod.ModbusCoilBinarySensor(
            poller=poller,
            slave_name="LOGO! 1",
            coil_name="LOGO! 1 HA Actief",
            address=8256,
            prefix_slave_name=False,
            unique_id="logo1_ha_alive",
            object_id="logo1_ha_alive",
        )
        s_v2.state_writes = []
        assert s_v2.name == "LOGO! 1 HA Actief"
        assert s_v2.unique_id == "logo1_ha_alive"
        assert s_v2.suggested_object_id == "logo1_ha_alive"

        await s_v2.async_added_to_hass()
        poller._dispatch(8256, True, True)
        poller._dispatch(8256, True, True)  # unchanged -> no extra write!
        poller._dispatch(8256, False, True)
        assert len(s_v2.state_writes) == 2
        assert s_v2.state_writes[0]["is_on"] is True
        assert s_v2.state_writes[1]["is_on"] is False

        await s_v2.async_will_remove_from_hass()

    asyncio.run(_run())


def test_button_event_entity_emits_hold_release_before_unavailable():
    async def _run():
        poller = _dummy_poller()
        btn = ev_mod.ModbusCoilButtonEvent(
            poller=poller,
            slave_name="LOGO! 1",
            button_name="Leefruimte Toilet Schakelaar",
            address=80,
            button_config=button_logic.ButtonConfig(
                multi_click=True,
                hold_threshold_ms=30,
                multi_click_window_ms=40,
            ),
            prefix_slave_name=False,
            unique_id="logo1_i1",
            object_id="living_room_toilet_switch",
        )
        btn.state_writes = []
        assert btn.name == "Leefruimte Toilet Schakelaar"
        assert btn.suggested_object_id == "living_room_toilet_switch"
        assert btn.unique_id == "logo1_i1"
        assert btn.event_types == [
            "single",
            "double",
            "triple",
            "hold_start",
            "hold_release",
        ]

        await btn.async_added_to_hass()
        # Baseline False
        poller._dispatch(80, False, True)
        # Press and hold > 30ms
        poller._dispatch(80, True, True)
        await asyncio.sleep(0.05)
        assert btn.state_writes[-1]["last_event"][0] == "hold_start"
        assert btn.state_writes[-1]["available"] is True

        # Connection drops mid-hold -> hold_release MUST fire while available=True,
        # followed by entity transitioning to available=False!
        poller._dispatch(80, None, False)
        assert len(btn.state_writes) >= 3
        release_write = btn.state_writes[-2]
        unavail_write = btn.state_writes[-1]
        assert release_write["last_event"][0] == "hold_release"
        assert release_write["available"] is True
        assert unavail_write["available"] is False

        await btn.async_will_remove_from_hass()

    asyncio.run(_run())


def test_init_validation_and_empty_config():
    init_mod = _load_mod("__init__")

    # Rejects slave with no coils, buttons, or heartbeat
    try:
        init_mod._validate_slave_has_target({"name": "empty", "coils": [], "buttons": []})
        assert False, "Expected ValueError for empty slave"
    except ValueError:
        pass

    # Accepts heartbeat-only slave
    ok = init_mod._validate_slave_has_target(
        {"name": "hb_only", "coils": [], "buttons": [], "heartbeat": {"address": 0}}
    )
    assert ok["name"] == "hb_only"

    # async_setup returns True immediately when top-level key is absent (legacy mode)
    async def _run():
        assert await init_mod.async_setup(object(), {}) is True

    asyncio.run(_run())
