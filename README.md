# ha-openmediavault — OpenMediaVault Integration for Home Assistant

[![GitHub release](https://img.shields.io/github/v/release/martinrevert/ha-openmediavault?style=flat-square)](https://github.com/martinrevert/ha-openmediavault/releases)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=flat-square)](https://hacs.xyz/)
[![CI](https://img.shields.io/github/actions/workflow/status/martinrevert/ha-openmediavault/ci.yml?style=flat-square)](https://github.com/martinrevert/ha-openmediavault/actions)

![OpenMediaVault Logo](docs/assets/images/ui/header.png)

> **Origin & Compatibility**
>
> This repository is a maintained fork of [`tomaae/homeassistant-openmediavault`](https://github.com/tomaae/homeassistant-openmediavault) (originally built for OpenMediaVault 5/6).
> All original credit belongs to **@tomaae** and its contributors.
>
> While this fork (`ha-openmediavault`) was created to add full **OpenMediaVault 8 (Synchrony)** support, fix breaking **Home Assistant 2025.12+** deprecations, and modernize the codebase toward the **Home Assistant Gold Quality Scale**, **full backwards compatibility with OpenMediaVault 5, 6, and 7 is preserved** (both legacy and OMV 8+ authentication and session-renewal flows are supported).

---

## What Changed in This Fork

### OpenMediaVault 8 (`Synchrony`) Compatibility
* **New OMV 8 login response format:** OMV 8 changed `Session.login` to return `"status": "authenticated"` (to support 2FA) instead of `"authenticated": true`. The client now supports both OMV 5/6/7 and OMV 8+.
* **HTTP `401` session renewal:** OMV 8 returns HTTP `401` when a session expires instead of HTTP `200` with RPC code `5001`. The client now automatically re-authenticates and retries cleanly without deadlocking.
* **Resilient RPC handling:** A single failing RPC call (e.g., `Smart.getAttributes` returning HTTP `500` on USB drives without SMART passthrough) no longer drops the entire connection or marks all other sensors/containers `unavailable`.
* **Safe JSON cookie storage:** Replaced unsafe `pickle` serialization on `.omv_cookies.json` with standard JSON, gracefully ignoring legacy binary cookie files.

### Home Assistant 2025.12+ & Quality Scale Modernization
* **Fixed Options Flow crash (`500 Internal Server Error`):** Removed the deprecated `self.config_entry = config_entry` assignment in `OMVOptionsFlowHandler`.
* **Reconfigure & Reauthentication flows:** Added `async_step_reconfigure` and `async_step_reauth` / `async_step_reauth_confirm` with `ConfigEntryAuthFailed` support and password/number UI selectors.
* **`ConfigEntry.runtime_data`:** Migrated from legacy `hass.data[DOMAIN]` to typed `OMVConfigEntry = ConfigEntry[OMVControllerData]`.
* **Fixed timer & session leaks on unload:** `async_reset()` now properly unsubscribes `async_track_time_interval` callbacks and closes the HTTP session.
* **Removed deprecated APIs:** Replaced `pytz`/`datetime.utcfromtimestamp`, deprecated `DeviceInfo`/`EntityCategory` imports, `CONN_CLASS_LOCAL_POLL`, and non-frozen dataclasses (`@dataclass(frozen=True, kw_only=True)`).
* **Long-Term Statistics:** Added `SensorStateClass.MEASUREMENT` to CPU load, Memory usage, and Filesystem usage sensors.
* **HTTP timeouts & null safety:** Added explicit `15s` request timeouts and null-safe guards across all controller/KVM/Compose RPC queries.
* **Translations:** Added Spanish (`es`) translations alongside English, Dutch, Portuguese (BR), and Swedish.

---

## Features
* **System sensors:** CPU load (with 1/5/15m load averages), Memory usage, Uptime, Update available, Reboot pending, Config dirty.
* **Filesystem usage sensors** & **Disk + S.M.A.R.T. sensors**.
* **Docker Compose (`openmediavault-compose`)** container state sensors.
* **KVM** virtual machine state sensors & control actions (`start`, `stop`, `restart`, `snapshot`).
* **Service** running status binary sensors & **Network** TX/RX rate sensors.
* **System actions:** Reboot and Shutdown services.
* **Diagnostics** with automatic credential redaction.

---

## Installation via HACS (Custom Repository)

1. Open **HACS** in Home Assistant.
2. Click the **⋮** menu (top right) → **Custom repositories**.
3. Add repository URL: `https://github.com/martinrevert/ha-openmediavault`
4. Select category **Integration** and click **Add**.
5. Search for **OpenMediaVault** in HACS, download it, and restart Home Assistant.

> **Upgrading from `tomaae/homeassistant-openmediavault`?**
> Entity `unique_id`s are preserved so your existing dashboards, automations, and recorder history continue working seamlessly.

---

## Setup

Go to **Settings → Devices & services → Add integration → OpenMediaVault**:
* **Name:** Friendly name for this NAS (e.g., `OMV`).
* **Host:** Hostname or IP address (include port if non-default, e.g., `192.168.1.10:90`).
* **Username / Password:** OpenMediaVault Web UI administrator account (e.g., `admin`).
* **Use SSL / Verify SSL certificate:** Enable if your OMV Web UI uses HTTPS.

---

## Enabling Debug Logging

```yaml
logger:
  default: info
  logs:
    custom_components.openmediavault: debug
```

---

## License & Authors

Licensed under the **Apache License 2.0** (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).

* **Original project:** `@tomaae` — [`tomaae/homeassistant-openmediavault`](https://github.com/tomaae/homeassistant-openmediavault)
* **Fork maintainer & modifications (OMV 8 / HA 2025.12+):** Martin Revert ([`@martinrevert`](https://github.com/martinrevert))
