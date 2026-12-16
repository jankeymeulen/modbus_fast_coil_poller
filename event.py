"""Event platform for Fast Modbus TCP Coil Poller pushbuttons.

Exposes raw momentary pushbutton coils as native Home Assistant `event`
entities (`EventDeviceClass.BUTTON`) supporting:
- `single`
- `double`      (when `multi_click: true`)
- `triple`      (when `multi_click: true`)
- `hold_start`
- `hold_release`
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .button_logic import ButtonConfig, ButtonStateMachine
from .const import (
    BUTTON_EVENT_TYPES_MULTI,
    BUTTON_EVENT_TYPES_SIMPLE,
    CONF_ADDRESS,
    CONF_HOLD_THRESHOLD_MS,
    CONF_MULTI_CLICK,
    CONF_MULTI_CLICK_WINDOW_MS,
    CONF_NAME,
    CONF_OBJECT_ID,
    CONF_PREFIX_SLAVE_NAME,
    CONF_UNIQUE_ID,
    DEFAULT_HOLD_THRESHOLD_MS,
    DEFAULT_MULTI_CLICK,
    DEFAULT_MULTI_CLICK_WINDOW_MS,
    DOMAIN,
)
from .poller import ModbusCoilPoller

_LOGGER = logging.getLogger(__name__)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up Modbus pushbutton event entities via top-level YAML discovery."""
    if discovery_info is None:
        return

    slave_key = discovery_info["slave_key"]
    sdata = hass.data[DOMAIN]["slaves"][slave_key]
    poller: ModbusCoilPoller = sdata["poller"]
    slave_cfg: dict[str, Any] = sdata["config"]

    prefix_name: bool = slave_cfg.get(CONF_PREFIX_SLAVE_NAME, False)
    default_multi: bool = slave_cfg.get(CONF_MULTI_CLICK, DEFAULT_MULTI_CLICK)
    default_hold_ms: int = slave_cfg.get(
        CONF_HOLD_THRESHOLD_MS, DEFAULT_HOLD_THRESHOLD_MS
    )
    default_window_ms: int = slave_cfg.get(
        CONF_MULTI_CLICK_WINDOW_MS, DEFAULT_MULTI_CLICK_WINDOW_MS
    )

    entities: list[ModbusCoilButtonEvent] = []
    for btn_cfg in sdata["buttons"]:
        button_config = ButtonConfig(
            multi_click=btn_cfg.get(CONF_MULTI_CLICK, default_multi),
            hold_threshold_ms=btn_cfg.get(CONF_HOLD_THRESHOLD_MS, default_hold_ms),
            multi_click_window_ms=btn_cfg.get(
                CONF_MULTI_CLICK_WINDOW_MS, default_window_ms
            ),
        )
        entities.append(
            ModbusCoilButtonEvent(
                poller=poller,
                slave_name=slave_cfg[CONF_NAME],
                button_name=btn_cfg[CONF_NAME],
                address=btn_cfg[CONF_ADDRESS],
                button_config=button_config,
                prefix_slave_name=prefix_name,
                unique_id=btn_cfg.get(CONF_UNIQUE_ID),
                object_id=btn_cfg.get(CONF_OBJECT_ID),
            )
        )

    async_add_entities(entities)


class ModbusCoilButtonEvent(EventEntity):
    """Represents a raw Modbus pushbutton coil as a HA EventEntity."""

    _attr_device_class = EventDeviceClass.BUTTON
    _attr_should_poll = False

    def __init__(
        self,
        *,
        poller: ModbusCoilPoller,
        slave_name: str,
        button_name: str,
        address: int,
        button_config: ButtonConfig,
        prefix_slave_name: bool = False,
        unique_id: str | None = None,
        object_id: str | None = None,
    ) -> None:
        self._poller = poller
        self._slave_name = slave_name
        self._button_name = button_name
        self._address = address
        self._button_config = button_config
        self._prefix_slave_name = prefix_slave_name
        self._object_id = object_id
        self._available = True

        self._attr_event_types = (
            list(BUTTON_EVENT_TYPES_MULTI)
            if button_config.multi_click
            else list(BUTTON_EVENT_TYPES_SIMPLE)
        )

        safe_host = poller.host.replace(".", "_")
        self._attr_unique_id = (
            unique_id or f"{DOMAIN}_{safe_host}_{poller.slave_id}_button_{address}"
        )

        self._state_machine = ButtonStateMachine(
            config=button_config,
            on_event=self._handle_gesture_event,
        )

    @property
    def name(self) -> str:
        """Display name shown in the HA UI."""
        if self._prefix_slave_name:
            return f"{self._slave_name} {self._button_name}"
        return self._button_name

    @property
    def suggested_object_id(self) -> str | None:
        """Optional English snake_case object_id for initial HA entity_id."""
        return self._object_id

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
        """Diagnostic attributes for this pushbutton."""
        return {
            "modbus_host": self._poller.host,
            "modbus_slave_id": self._poller.slave_id,
            "modbus_coil_address": self._address,
            "multi_click": self._button_config.multi_click,
            "hold_threshold_ms": self._button_config.hold_threshold_ms,
            "multi_click_window_ms": self._button_config.multi_click_window_ms,
        }

    async def async_added_to_hass(self) -> None:
        """Subscribe to coil updates from the shared ModbusCoilPoller."""
        await super().async_added_to_hass()
        self._poller.register_listener(self._address, self._handle_coil_update)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe and cancel pending gesture timers."""
        self._poller.unregister_listener(self._address, self._handle_coil_update)
        self._state_machine.cancel_timers()
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coil_update(self, value: bool | None, available: bool) -> None:
        """Forward coil sample to the gesture state machine."""
        avail_changed = available != self._available
        if available:
            # Recover availability before feeding baseline sample
            self._available = True
            self._state_machine.handle_sample(value, available)
        else:
            # Emit any safety hold_release while entity is still available,
            # then transition entity to unavailable.
            self._state_machine.handle_sample(value, available)
            self._available = False

        if avail_changed and self.hass is not None:
            self.async_write_ha_state()

    @callback
    def _handle_gesture_event(self, event_type: str) -> None:
        """Emit a Home Assistant event entity trigger."""
        _LOGGER.debug(
            "%s (coil %d): firing event '%s'",
            self.name,
            self._address,
            event_type,
        )
        self._trigger_event(
            event_type,
            {
                "modbus_host": self._poller.host,
                "modbus_coil_address": self._address,
            },
        )
        if self.hass is not None:
            self.async_write_ha_state()
