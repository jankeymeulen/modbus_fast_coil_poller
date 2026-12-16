"""Binary sensor platform for Fast Modbus TCP Coil Poller.

Supports both:
- Top-level `modbus_coil_poller:` YAML discovery (v2, shared TCP socket with
  button `event` entities and optional watchdog `heartbeat`).
- Legacy `binary_sensor: - platform: modbus_coil_poller` YAML (v1, 100%
  backward compatible).
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.binary_sensor import (
    PLATFORM_SCHEMA,
    BinarySensorEntity,
)
from homeassistant.const import CONF_NAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import (
    CONF_ADDRESS,
    CONF_COILS,
    CONF_HEARTBEAT,
    CONF_HOST,
    CONF_INTERVAL_S,
    CONF_OBJECT_ID,
    CONF_PORT,
    CONF_PREFIX_SLAVE_NAME,
    CONF_SCAN_INTERVAL_MS,
    CONF_SLAVE_ID,
    CONF_SLAVES,
    CONF_TIMEOUT_S,
    CONF_UNIQUE_ID,
    DEFAULT_HEARTBEAT_INTERVAL_S,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL_MS,
    DEFAULT_SLAVE_ID,
    DEFAULT_TIMEOUT_S,
    DOMAIN,
)
from .poller import HeartbeatConfig, ModbusCoilPoller

_LOGGER = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────
# Legacy v1 platform schema (`binary_sensor: - platform: modbus_coil_poller`)
# ─────────────────────────────────────────────────────────────────────────

LEGACY_HEARTBEAT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ADDRESS): cv.positive_int,
        vol.Optional(CONF_INTERVAL_S, default=DEFAULT_HEARTBEAT_INTERVAL_S): vol.All(
            vol.Coerce(float), vol.Range(min=0.2, max=60.0)
        ),
    }
)

LEGACY_COIL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ADDRESS): cv.positive_int,
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Optional(CONF_OBJECT_ID): cv.string,
    }
)

LEGACY_SLAVE_SCHEMA = vol.Schema(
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
        vol.Optional(CONF_PREFIX_SLAVE_NAME, default=True): cv.boolean,
        vol.Optional(CONF_HEARTBEAT): LEGACY_HEARTBEAT_SCHEMA,
        vol.Required(CONF_COILS): vol.All(cv.ensure_list, [LEGACY_COIL_SCHEMA]),
    }
)

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_SLAVES): vol.All(cv.ensure_list, [LEGACY_SLAVE_SCHEMA]),
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up Modbus coil binary sensors from either v2 discovery or v1 YAML."""
    if discovery_info is not None:
        slave_key = discovery_info["slave_key"]
        sdata = hass.data[DOMAIN]["slaves"][slave_key]
        poller: ModbusCoilPoller = sdata["poller"]
        slave_cfg: dict[str, Any] = sdata["config"]
        prefix_name: bool = slave_cfg.get(CONF_PREFIX_SLAVE_NAME, False)

        sensors = [
            ModbusCoilBinarySensor(
                poller=poller,
                slave_name=slave_cfg[CONF_NAME],
                coil_name=coil_cfg[CONF_NAME],
                address=coil_cfg[CONF_ADDRESS],
                prefix_slave_name=prefix_name,
                unique_id=coil_cfg.get(CONF_UNIQUE_ID),
                object_id=coil_cfg.get(CONF_OBJECT_ID),
            )
            for coil_cfg in sdata["coils"]
        ]
        async_add_entities(sensors)
        return

    # Legacy v1 platform setup (`binary_sensor: - platform: modbus_coil_poller`)
    pollers: list[ModbusCoilPoller] = []
    all_sensors: list[ModbusCoilBinarySensor] = []

    for slave_cfg in config[CONF_SLAVES]:
        coils_cfg = slave_cfg[CONF_COILS]
        hb_raw = slave_cfg.get(CONF_HEARTBEAT)
        heartbeat = (
            HeartbeatConfig(
                address=hb_raw[CONF_ADDRESS],
                interval_s=hb_raw[CONF_INTERVAL_S],
            )
            if hb_raw is not None
            else None
        )
        poller = ModbusCoilPoller(
            host=slave_cfg[CONF_HOST],
            port=slave_cfg[CONF_PORT],
            slave_id=slave_cfg[CONF_SLAVE_ID],
            interval=slave_cfg[CONF_SCAN_INTERVAL_MS] / 1000.0,
            timeout=slave_cfg[CONF_TIMEOUT_S],
            slave_name=slave_cfg[CONF_NAME],
            addresses=[c[CONF_ADDRESS] for c in coils_cfg],
            heartbeat=heartbeat,
        )
        prefix_name = slave_cfg.get(CONF_PREFIX_SLAVE_NAME, True)
        sensors = [
            ModbusCoilBinarySensor(
                poller=poller,
                slave_name=slave_cfg[CONF_NAME],
                coil_name=coil_cfg[CONF_NAME],
                address=coil_cfg[CONF_ADDRESS],
                prefix_slave_name=prefix_name,
                unique_id=coil_cfg.get(CONF_UNIQUE_ID),
                object_id=coil_cfg.get(CONF_OBJECT_ID),
            )
            for coil_cfg in coils_cfg
        ]
        pollers.append(poller)
        all_sensors.extend(sensors)

    async_add_entities(all_sensors)

    for poller in pollers:
        await poller.async_start()

    async def _async_shutdown(*_: Any) -> None:
        for poller in pollers:
            await poller.async_stop()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_shutdown)

    _LOGGER.info(
        "%s (legacy binary_sensor): started %d poller(s), %d sensor(s)",
        DOMAIN,
        len(pollers),
        len(all_sensors),
    )


class ModbusCoilBinarySensor(BinarySensorEntity):
    """Represents a single Modbus coil as a Home Assistant binary sensor."""

    _attr_should_poll = False

    def __init__(
        self,
        *,
        poller: ModbusCoilPoller,
        slave_name: str,
        coil_name: str,
        address: int,
        prefix_slave_name: bool = True,
        unique_id: str | None = None,
        object_id: str | None = None,
    ) -> None:
        self._poller = poller
        self._slave_name = slave_name
        self._coil_name = coil_name
        self._address = address
        self._prefix_slave_name = prefix_slave_name
        self._object_id = object_id

        self._is_on: bool | None = None
        self._available = True

        safe_host = poller.host.replace(".", "_")
        self._attr_unique_id = (
            unique_id or f"{DOMAIN}_{safe_host}_{poller.slave_id}_{address}"
        )

    @property
    def name(self) -> str:
        """Display name shown in the HA UI."""
        if self._prefix_slave_name:
            return f"{self._slave_name} {self._coil_name}"
        return self._coil_name

    @property
    def suggested_object_id(self) -> str | None:
        """Optional English snake_case object_id for initial HA entity_id."""
        return self._object_id

    @property
    def is_on(self) -> bool | None:
        """Return True if the coil is energised (high)."""
        return self._is_on

    @property
    def available(self) -> bool:
        """Return True if the Modbus connection is healthy."""
        return self._available

    @property
    def address(self) -> int:
        """The Modbus coil address."""
        return self._address

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Diagnostic attributes for this coil."""
        return {
            "modbus_host": self._poller.host,
            "modbus_slave_id": self._poller.slave_id,
            "modbus_coil_address": self._address,
        }

    async def async_added_to_hass(self) -> None:
        """Subscribe to updates from the shared ModbusCoilPoller."""
        self._poller.register_listener(self._address, self.update_from_poller)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe when the entity is removed."""
        self._poller.unregister_listener(self._address, self.update_from_poller)

    @callback
    def update_from_poller(self, value: bool | None, available: bool) -> None:
        """Push state update to HA only when value or availability changes."""
        changed = False

        if available != self._available:
            self._available = available
            changed = True

        if value != self._is_on:
            self._is_on = value
            changed = True

        if changed and self.hass is not None:
            self.async_write_ha_state()
