# ha-openmediavault â€” OpenMediaVault Integration for Home Assistant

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

## Why `ha-openmediavault`? (Comparison vs Original Integration)

| Capability | Original (`tomaae`) | `ha-openmediavault` (this fork) |
| :--- | :---: | :---: |
| **OpenMediaVault 5 / 6** | âœ… | âœ… (Full backwards compatibility) |
| **OpenMediaVault 7 / 8 (`Synchrony`)** | âŒ Broken login, `401`, CPU `0%`, NIC collision | âœ… Native support (`status: authenticated`, `401`, `cpuUtilization`, NIC UUID fix) |
| **Home Assistant 2025.12+** | âŒ Options `500` crash & deprecated APIs | âœ… `ConfigEntry.runtime_data`, `OptionsFlow`, `Reconfigure`, `Reauth` |
| **I/O Architecture** | Sync `requests` + executor threads + `pickle` | âœ… **100% Native Async** (`aiohttp`, `asyncio.gather`, `Store`) |
| **Auto-recovery after OMV reboot** | âŒ Requires manual Reload | âœ… **`DataUpdateCoordinator`** auto-recovers on next poll |
| **Native `UpdateEntity` (`Updates` panel)** | âŒ Only binary sensor | âœ… Native `UpdateEntity` with pending APT package list |
| **Docker Compose Control** | âŒ Read-only sensor | âœ… **`compose_start` / `compose_stop` / `compose_restart`** actions |
| **CPU Temperature (`openmediavault-cputemp`)** | âŒ | âœ… Native `Â°C` temperature sensor with Long-Term Statistics |
| **Filesystem Free Space in GB** | âŒ Attribute only | âœ… Native `GB` `DATA_SIZE` sensor per filesystem |
| **Disk S.M.A.R.T. Health Alert** | âŒ | âœ… `BinarySensorDeviceClass.PROBLEM` + automatic **Repair Issue** |
| **Home Assistant Repairs** | âŒ | âœ… Auto-creates & clears Repairs for Reboot, Dirty Config, SMART |
| **System Control Buttons** | âŒ Hidden entity services only | âœ… Native **Reboot** & **Shutdown** `ButtonEntity` controls |
| **Zero-Config LAN Discovery** | âŒ | âœ… **Zeroconf (mDNS)** auto-discovery |
| **Stale Device Cleanup** | âŒ Orphaned devices stuck forever | âœ… `async_remove_config_entry_device` |
| **CI Quality Gates** | Legacy 2021 tooling | âœ… `ruff`, `mypy`, `hassfest`, 100% test pass rate, >=85% coverage |

---

## What Changed in This Fork

### OpenMediaVault 8 (`Synchrony`) Compatibility (with OMV 5/6/7 Backwards Compatibility)
* **Dual login response format:** Supports both `"status": "authenticated"` (OMV 8+) and `"authenticated": true` (OMV 5/6/7).
* **CPU load on OMV 7/8:** Reads `"cpuUtilization"` on OMV 7/8 while preserving `"cpuUsage"` on OMV 5/6.
* **Unmanaged NIC UUID collision & real byte rates:** Prevents unmanaged OMV 8 interfaces sharing placeholder UUID `fa4b1c66-ef79-11e5-87a0-0002b3a176b4` from overwriting active NICs (e.g., `wlan0` overwriting `end0`), filters out Docker `virtual` (`veth*`) interfaces, and computes real `rx_bytes`/`tx_bytes` throughput.
* **HTTP `401` & RPC `5001`/`5002` session renewal:** Automatically re-authenticates and retries cleanly across all OMV versions.
* **Resilient RPC handling:** A single failing RPC call (e.g., `Smart.getAttributes` returning HTTP `500` on USB drives without SMART passthrough) no longer drops the entire connection or marks all other sensors/containers `unavailable`.
* **Safe async cookie storage:** Replaced unsafe `pickle` serialization with Home Assistant's atomic async `Store` under `.storage/`, persisting only `X-OPENMEDIAVAULT-LOGIN-*` cookies (never stale `X-OPENMEDIAVAULT-SESSIONID`).

### Home Assistant Gold / Platinum Features & Modernization
* **100% Native Async I/O (`aiohttp` + `Store` + `asyncio.gather`):** Zero synchronous `requests` calls or executor thread-pool blocking; independent RPC queries run in parallel.
* **Automatic recovery after OMV reboots or downtime (no manual reload needed):** In the original integration, rebooting or temporarily stopping OpenMediaVault frequently left entities stuck as `unavailable`, forcing you to manually **Reload** the integration. With **`DataUpdateCoordinator` + `CoordinatorEntity`** (`PARALLEL_UPDATES = 0`), entities cleanly go `unavailable` while OMV is down and **automatically reconnect and restore all sensors, disks, services, and Docker Compose containers** on the very next poll once OMV comes back online.
* **Native `UpdateEntity` (`update.py`):** Pending OMV/Debian APT updates appear directly in **Settings â†’ System â†’ Updates** with version info and a list of pending packages (`Apt.enumerateUpgraded`).
* **Docker Compose container control (`OMVComposeSensor`):** Control any container via `openmediavault.compose_start`, `openmediavault.compose_stop`, and `openmediavault.compose_restart` (ideal for auto-restarting exited containers in automations!).
* **CPU Temperature, Free GB, and S.M.A.R.T. Health:** Automatic CPU temperature sensor when `openmediavault-cputemp` is installed, native `GB` available-space sensor per filesystem, and `BinarySensorDeviceClass.PROBLEM` S.M.A.R.T. health sensors per disk.
* **Automatic Home Assistant Repairs (`issue_registry`):** Creates and auto-clears Repairs for pending OMV reboots, unapplied config changes (`configDirty`), and disk S.M.A.R.T. problems.
* **Zeroconf mDNS auto-discovery:** Automatically detects OpenMediaVault servers on your local network.
* **System control buttons (`button` platform):** Native **Reboot** and **Shutdown** `ButtonEntity` controls on the System device.
* **Stale device cleanup (`async_remove_config_entry_device`):** Deleted Docker containers, KVM VMs, or disconnected disks can be removed cleanly from the UI.
* **Native translations (`translation_key`):** Full entity, service, Repair issue, and `HomeAssistantError` translations in English and Spanish (alongside Dutch, Portuguese BR, and Swedish).
* **Reconfigure & Reauthentication flows:** Full `async_step_reconfigure` and `async_step_reauth` support with automatic `ConfigEntryAuthFailed` detection during both setup and polling.

---

## Features
* **System sensors:** CPU load (with 1/5/15m load averages), Memory usage, Uptime, Update available, Reboot pending, Config dirty.
* **Filesystem usage sensors** & **Disk + S.M.A.R.T. sensors**.
* **Docker Compose (`openmediavault-compose`)** container state sensors.
* **KVM** virtual machine state sensors & control actions (`start`, `stop`, `restart`, `snapshot`).
* **Service** running status binary sensors & **Network** TX/RX rate sensors.
* **System actions & buttons:** Native Reboot and Shutdown buttons on the System device, plus Reboot/Shutdown services.
* **Diagnostics** with automatic credential redaction.

---

## Installation via HACS (Custom Repository)

1. Open **HACS** in Home Assistant.
2. Click the **â‹®** menu (top right) â†’ **Custom repositories**.
3. Add repository URL: `https://github.com/martinrevert/ha-openmediavault`
4. Select category **Integration** and click **Add**.
5. Search for **OpenMediaVault** in HACS, download it, and restart Home Assistant.

> **Upgrading from `tomaae/homeassistant-openmediavault`?**
> Entity `unique_id`s are preserved so your existing dashboards, automations, and recorder history continue working seamlessly.

---

## Setup

Go to **Settings â†’ Devices & services â†’ Add integration â†’ OpenMediaVault**:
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

* **Original project:** `@tomaae` â€” [`tomaae/homeassistant-openmediavault`](https://github.com/tomaae/homeassistant-openmediavault)
* **Fork maintainer & modifications (OMV 8 / HA 2025.12+):** Martin Revert ([`@martinrevert`](https://github.com/martinrevert))
