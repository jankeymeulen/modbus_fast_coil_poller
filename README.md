# Fast Modbus TCP Coil Poller

A custom [Home Assistant](https://www.home-assistant.io/) integration that polls Modbus TCP coils at high frequency (10–100 Hz) and exposes:

- **Pushbutton `event` entities** (`single`, `double`, `triple`, `hold_start`, `hold_release`) with per-button multi-click & hold timing
- **Fast `binary_sensor` entities** for general-purpose coils
- **Built-in watchdog `heartbeat` coil writer** toggling on the same persistent TCP socket (ideal for PLC local-fallback watchdogs such as Siemens LOGO! 8)

---

## Features

- **High-frequency polling** — configurable from `10 ms` (100 Hz) to `60 s` per slave (recommended `50 ms` / 20 Hz for pushbuttons)
- **Gap-aware batched coil reads** — contiguous coil addresses are read in a single FC01 `read_coils()` request; large gaps (> 64 coils) or spans exceeding Modbus limits automatically split into clean chunks
- **Native HA `event` pushbuttons (`buttons:`)** — detects `single`, `double`, `triple`, `hold_start`, and `hold_release`
  - Set `multi_click: false` on buttons that only need instant single-press + hold (0 ms multi-click delay)
  - Startup/reconnect baseline sync prevents ghost triggers on boot
  - Connection loss mid-hold automatically emits `hold_release` so dimming loops never get stuck
- **Built-in PLC watchdog heartbeat (`heartbeat:`)** — toggles a configured coil (e.g. `V0.0` / coil `0`) on the **same open TCP socket** every `interval_s` (and immediately on connect/reconnect); stops cleanly on `homeassistant_stop`
- **Clean entity naming** — optional `unique_id`, `object_id` (English `snake_case` `entity_id` with any friendly `name`), and `prefix_slave_name`
- **100% v1 backward compatible** — existing `binary_sensor: - platform: modbus_coil_poller` configs continue to work unchanged

---

## Installation

1. Copy the repository contents into `<ha-config>/custom_components/modbus_coil_poller/`:

   ```text
   <ha-config>/
   └── custom_components/
       └── modbus_coil_poller/
           ├── __init__.py
           ├── binary_sensor.py
           ├── button_logic.py
           ├── const.py
           ├── event.py
           ├── manifest.json
           └── poller.py
   ```

2. Restart Home Assistant (`pymodbus>=3.5.0` is installed automatically).

---

## Configuration (v2 — Recommended)

Configure under the top-level `modbus_coil_poller:` key so `heartbeat:`, `buttons:`, and `coils:` share one persistent TCP connection per slave:

```yaml
modbus_coil_poller:
  slaves:
    - name: "LOGO! 1"
      host: 192.168.1.100
      port: 510
      slave_id: 1
      scan_interval_ms: 50          # 20 Hz
      timeout_s: 0.5
      multi_click: true             # default for buttons on this slave
      hold_threshold_ms: 450        # default hold threshold (ms)
      multi_click_window_ms: 250    # default multi-click window (ms)
      heartbeat:
        address: 0                  # e.g. Siemens LOGO! V0.0 (Coil 0)
        interval_s: 1.0             # toggle every 1.0 s
      buttons:
        - address: 80               # V10.0
          name: "Leefruimte Toilet Schakelaar"
          object_id: living_room_toilet_switch
          unique_id: logo1_i1
        - address: 87               # V10.7
          name: "Toilet Gelijkvloers Schakelaar"
          object_id: ground_floor_toilet_switch
          unique_id: logo1_i8
          multi_click: false        # instant single press (0 ms wait) + hold
      coils:                        # optional binary_sensor entities
        - address: 8256             # M1 (HA_ALIVE)
          name: "LOGO! 1 HA Actief"
          object_id: logo1_ha_alive
          unique_id: logo1_ha_alive
```

### Slave options

| Key | Required | Default | Description |
|---|---|---|---|
| `name` | ✅ | — | Slave name (used in logs and optional name prefixing) |
| `host` | ✅ | — | IP address or hostname |
| `port` | ❌ | `502` | TCP port |
| `slave_id` | ❌ | `1` | Modbus unit/device ID |
| `scan_interval_ms` | ❌ | `100` | Poll interval in ms (`10`–`60000`) |
| `timeout_s` | ❌ | `0.5` | Per-request timeout in seconds (`0.05`–`30.0`) |
| `prefix_slave_name` | ❌ | `false` | Prepend slave `name` to entity names (`true` in legacy v1 mode) |
| `multi_click` | ❌ | `true` | Default multi-click mode for buttons on this slave |
| `hold_threshold_ms` | ❌ | `450` | Default hold duration in ms (`100`–`5000`) |
| `multi_click_window_ms` | ❌ | `250` | Default multi-click window in ms (`50`–`2000`) |
| `heartbeat` | ❌ | — | Optional watchdog coil writer (`address`, `interval_s`) |
| `buttons` | ❌ | `[]` | List of pushbutton `event` entities |
| `coils` | ❌ | `[]` | List of `binary_sensor` entities |

At least one of `coils`, `buttons`, or `heartbeat` must be configured per slave.

### Button options (`buttons:`)

| Key | Required | Default | Description |
|---|---|---|---|
| `address` | ✅ | — | Modbus coil address (0-based) |
| `name` | ✅ | — | Friendly display name |
| `object_id` | ❌ | from `name` | Initial `entity_id` slug (`event.<object_id>`) |
| `unique_id` | ❌ | auto | Stable unique ID (defaults to `modbus_coil_poller_<host>_<slave>_button_<addr>`) |
| `multi_click` | ❌ | slave default | `true`: `single/double/triple/hold_start/hold_release`; `false`: instant `single/hold_start/hold_release` |
| `hold_threshold_ms` | ❌ | slave default | Override hold duration (ms) for this button |
| `multi_click_window_ms` | ❌ | slave default | Override multi-click window (ms) for this button |

---

## Legacy Configuration (v1)

Existing `binary_sensor:` platform configs continue to work without modification:

```yaml
binary_sensor:
  - platform: modbus_coil_poller
    slaves:
      - name: "PLC 1"
        host: 192.168.1.10
        port: 502
        coils:
          - address: 0
            name: "Emergency Stop"
```

---

## Running Tests

```bash
pytest
```
