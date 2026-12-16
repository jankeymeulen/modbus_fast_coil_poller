"""Fast Modbus TCP Coil Poller integration for Home Assistant.

Supports two YAML configuration modes:
1. Top-level `modbus_coil_poller:` (v2 — recommended):
   Opens a single persistent TCP connection per slave supporting batched
   `binary_sensor` coils, native `event` pushbutton entities (single, double,
   triple, hold_start, hold_release), and an optional watchdog `heartbeat`
   coil writer on the same socket.
2. Legacy `binary_sensor: - platform: modbus_coil_poller` (v1):
   100% backward compatible for existing binary-sensor-only setups.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv, discovery
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_ADDRESS,
    CONF_BUTTONS,
    CONF_COILS,
    CONF_HEARTBEAT,
    CONF_HOLD_THRESHOLD_MS,
    CONF_HOST,
    CONF_INTERVAL_S,
    CONF_MULTI_CLICK,
    CONF_MULTI_CLICK_WINDOW_MS,
    CONF_NAME,
    CONF_OBJECT_ID,
    CONF_PORT,
    CONF_PREFIX_SLAVE_NAME,
    CONF_SCAN_INTERVAL_MS,
    CONF_SLAVE_ID,
    CONF_SLAVES,
    CONF_TIMEOUT_S,
    CONF_UNIQUE_ID,
    DEFAULT_HEARTBEAT_INTERVAL_S,
    DEFAULT_HOLD_THRESHOLD_MS,
    DEFAULT_MULTI_CLICK,
    DEFAULT_MULTI_CLICK_WINDOW_MS,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL_MS,
    DEFAULT_SLAVE_ID,
    DEFAULT_TIMEOUT_S,
    DOMAIN,
)
from .poller import HeartbeatConfig, ModbusCoilPoller

_LOGGER = logging.getLogger(__name__)


def _validate_slave_has_target(slave_cfg: dict[str, Any]) -> dict[str, Any]:
    """Ensure each slave configures at least one of coils, buttons, or heartbeat."""
    if (
        not slave_cfg.get(CONF_COILS)
        and not slave_cfg.get(CONF_BUTTONS)
        and not slave_cfg.get(CONF_HEARTBEAT)
    ):
        raise vol.Invalid(
            f"Slave '{slave_cfg.get(CONF_NAME)}' must configure at least one of "
            "'coils', 'buttons', or 'heartbeat'"
        )
    return slave_cfg


HEARTBEAT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ADDRESS): cv.positive_int,
        vol.Optional(CONF_INTERVAL_S, default=DEFAULT_HEARTBEAT_INTERVAL_S): vol.All(
            vol.Coerce(float), vol.Range(min=0.2, max=60.0)
        ),
    }
)

COIL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ADDRESS): cv.positive_int,
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Optional(CONF_OBJECT_ID): cv.string,
    }
)

BUTTON_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ADDRESS): cv.positive_int,
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Optional(CONF_OBJECT_ID): cv.string,
        vol.Optional(CONF_MULTI_CLICK): cv.boolean,
        vol.Optional(CONF_HOLD_THRESHOLD_MS): vol.All(
            vol.Coerce(int), vol.Range(min=100, max=5000)
        ),
        vol.Optional(CONF_MULTI_CLICK_WINDOW_MS): vol.All(
            vol.Coerce(int), vol.Range(min=50, max=2000)
        ),
    }
)

SLAVE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(CONF_NAME): cv.string,
            vol.Required(CONF_HOST): cv.string,
            vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
            vol.Optional(CONF_SLAVE_ID, default=DEFAULT_SLAVE_ID): cv.positive_int,
            vol.Optional(
                CONF_SCAN_INTERVAL_MS, default=DEFAULT_SCAN_INTERVAL_MS
            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=60000)),
            vol.Optional(CONF_TIMEOUT_S, default=DEFAULT_TIMEOUT_S): vol.All(
                vol.Coerce(float), vol.Range(min=0.05, max=30.0)
            ),
            vol.Optional(CONF_PREFIX_SLAVE_NAME, default=False): cv.boolean,
            vol.Optional(CONF_MULTI_CLICK, default=DEFAULT_MULTI_CLICK): cv.boolean,
            vol.Optional(
                CONF_HOLD_THRESHOLD_MS, default=DEFAULT_HOLD_THRESHOLD_MS
            ): vol.All(vol.Coerce(int), vol.Range(min=100, max=5000)),
            vol.Optional(
                CONF_MULTI_CLICK_WINDOW_MS, default=DEFAULT_MULTI_CLICK_WINDOW_MS
            ): vol.All(vol.Coerce(int), vol.Range(min=50, max=2000)),
            vol.Optional(CONF_HEARTBEAT): HEARTBEAT_SCHEMA,
            vol.Optional(CONF_COILS, default=[]): vol.All(cv.ensure_list, [COIL_SCHEMA]),
            vol.Optional(CONF_BUTTONS, default=[]): vol.All(
                cv.ensure_list, [BUTTON_SCHEMA]
            ),
        }
    ),
    _validate_slave_has_target,
)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required(CONF_SLAVES): vol.All(cv.ensure_list, [SLAVE_SCHEMA]),
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Fast Modbus TCP Coil Poller integration from top-level YAML."""
    domain_cfg = config.get(DOMAIN)
    if not domain_cfg:
        # Allow legacy `binary_sensor: - platform: modbus_coil_poller` to run untouched.
        return True

    slaves_data: dict[str, dict[str, Any]] = {}
    pollers: list[ModbusCoilPoller] = []

    for idx, slave_cfg in enumerate(domain_cfg[CONF_SLAVES]):
        slave_key = f"slave_{idx}"
        coils_cfg: list[dict[str, Any]] = slave_cfg[CONF_COILS]
        buttons_cfg: list[dict[str, Any]] = slave_cfg[CONF_BUTTONS]

        hb_cfg_raw = slave_cfg.get(CONF_HEARTBEAT)
        heartbeat = (
            HeartbeatConfig(
                address=hb_cfg_raw[CONF_ADDRESS],
                interval_s=hb_cfg_raw[CONF_INTERVAL_S],
            )
            if hb_cfg_raw is not None
            else None
        )

        addresses = [c[CONF_ADDRESS] for c in coils_cfg] + [
            b[CONF_ADDRESS] for b in buttons_cfg
        ]

        poller = ModbusCoilPoller(
            host=slave_cfg[CONF_HOST],
            port=slave_cfg[CONF_PORT],
            slave_id=slave_cfg[CONF_SLAVE_ID],
            interval=slave_cfg[CONF_SCAN_INTERVAL_MS] / 1000.0,
            timeout=slave_cfg[CONF_TIMEOUT_S],
            slave_name=slave_cfg[CONF_NAME],
            addresses=addresses,
            heartbeat=heartbeat,
        )
        pollers.append(poller)

        slaves_data[slave_key] = {
            "poller": poller,
            "config": slave_cfg,
            "coils": coils_cfg,
            "buttons": buttons_cfg,
        }

    hass.data.setdefault(DOMAIN, {})["slaves"] = slaves_data

    # Start pollers immediately so heartbeat toggles as soon as HA boots;
    # entities attaching afterward receive an immediate cached baseline replay.
    for poller in pollers:
        await poller.async_start()

    # Forward platforms for slaves that define coils and/or buttons
    for slave_key, sdata in slaves_data.items():
        if sdata["coils"]:
            hass.async_create_task(
                discovery.async_load_platform(
                    hass,
                    Platform.BINARY_SENSOR,
                    DOMAIN,
                    {"slave_key": slave_key},
                    config,
                )
            )
        if sdata["buttons"]:
            hass.async_create_task(
                discovery.async_load_platform(
                    hass,
                    Platform.EVENT,
                    DOMAIN,
                    {"slave_key": slave_key},
                    config,
                )
            )

    async def _async_shutdown(_event: Event) -> None:
        for poller in pollers:
            await poller.async_stop()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_shutdown)

    _LOGGER.info(
        "%s: started %d slave poller(s) (%d coil sensor(s), %d button event(s))",
        DOMAIN,
        len(pollers),
        sum(len(s["coils"]) for s in slaves_data.values()),
        sum(len(s["buttons"]) for s in slaves_data.values()),
    )
    return True
