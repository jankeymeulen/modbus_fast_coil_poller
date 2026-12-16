"""Constants for the Fast Modbus TCP Coil Poller integration."""

DOMAIN = "modbus_coil_poller"

# ── Configuration keys (used in YAML) ────────────────────────────────────
CONF_SLAVES = "slaves"
CONF_HOST = "host"
CONF_PORT = "port"
CONF_SLAVE_ID = "slave_id"
CONF_SCAN_INTERVAL_MS = "scan_interval_ms"
CONF_TIMEOUT_S = "timeout_s"
CONF_PREFIX_SLAVE_NAME = "prefix_slave_name"

CONF_COILS = "coils"
CONF_BUTTONS = "buttons"
CONF_HEARTBEAT = "heartbeat"

CONF_ADDRESS = "address"
CONF_NAME = "name"
CONF_UNIQUE_ID = "unique_id"
CONF_OBJECT_ID = "object_id"

CONF_INTERVAL_S = "interval_s"
CONF_MULTI_CLICK = "multi_click"
CONF_HOLD_THRESHOLD_MS = "hold_threshold_ms"
CONF_MULTI_CLICK_WINDOW_MS = "multi_click_window_ms"

# ── Button event types ───────────────────────────────────────────────────
EVENT_SINGLE = "single"
EVENT_DOUBLE = "double"
EVENT_TRIPLE = "triple"
EVENT_HOLD_START = "hold_start"
EVENT_HOLD_RELEASE = "hold_release"

BUTTON_EVENT_TYPES_MULTI = [
    EVENT_SINGLE,
    EVENT_DOUBLE,
    EVENT_TRIPLE,
    EVENT_HOLD_START,
    EVENT_HOLD_RELEASE,
]

BUTTON_EVENT_TYPES_SIMPLE = [
    EVENT_SINGLE,
    EVENT_HOLD_START,
    EVENT_HOLD_RELEASE,
]

# ── Default values ───────────────────────────────────────────────────────
DEFAULT_PORT = 502
DEFAULT_SLAVE_ID = 1
DEFAULT_SCAN_INTERVAL_MS = 100  # 10 Hz
DEFAULT_TIMEOUT_S = 0.5
DEFAULT_HEARTBEAT_INTERVAL_S = 1.0
DEFAULT_MULTI_CLICK = True
DEFAULT_HOLD_THRESHOLD_MS = 450
DEFAULT_MULTI_CLICK_WINDOW_MS = 250
DEFAULT_MAX_COIL_GAP = 64
MAX_MODBUS_COILS_PER_READ = 1968  # Modbus TCP spec max is 2000 (use safe multiple of 16)
