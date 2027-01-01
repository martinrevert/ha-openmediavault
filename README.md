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

## Why `ha-openmediavault`? (Comparison vs Original Integration)

| Capability | Original (`tomaae`) | `ha-openmediavault` (this fork) |
| :--- | :---: | :---: |
| **OpenMediaVault 5 / 6** | ✅ | ✅ (Full backwards compatibility) |
| **OpenMediaVault 7 / 8 (`Synchrony`)** | ❌ Broken login, `401`, CPU `0%`, NIC collision | ✅ Native support (`status: authenticated`, `401`, `cpuUtilization`, NIC UUID fix) |
| **Home Assistant 2025.12+** | ❌ Options `500` crash & deprecated APIs | ✅ `ConfigEntry.runtime_data`, `OptionsFlow`, `Reconfigure`, `Reauth` |
| **I/O Architecture** | Sync `requests` + executor threads + `pickle` | ✅ **100% Native Async** (`aiohttp`, `asyncio.gather`, `Store`) |
| **Auto-recovery after OMV reboot** | ❌ Requires manual Reload | ✅ **`DataUpdateCoordinator`** auto-recovers on next poll |
| **Native `UpdateEntity` (`Updates` panel)** | ❌ Only binary sensor | ✅ Native `UpdateEntity` with pending APT package list |
| **Docker Compose Control** | ❌ Read-only sensor | ✅ Native **ON/OFF `SwitchEntity`**, container **health** status, hub **summary counters**, **Start / Stop / Restart** & **Stack Pull / Up / Down** + **Image/Container Prune** buttons, plus `compose_*` services |
| **KVM Virtual Machine Control** | Services only | ✅ Native **ON/OFF `SwitchEntity`** + **Start / Stop / Restart / Snapshot** buttons per VM + `kvm_*` services |
| **Kubernetes (`openmediavault-k8s` / `k3s`)** | ❌ | ✅ Conditional dedicated `Kubernetes` device (`Deployment`, `StatefulSet`, `DaemonSet`): workload summary counters, state (`ENUM`), restarts, CPU `%`, Memory (`MiB`), **Recreate pods** button & grace-period Repairs |
| **CPU Temperature (`openmediavault-cputemp`)** | ❌ | ✅ Native `°C` temperature sensor with Long-Term Statistics |
| **Filesystem Free Space in GB** | ❌ Attribute only | ✅ Native `GB` `DATA_SIZE` sensor per filesystem |
| **Disk S.M.A.R.T. Health Alert** | ❌ | ✅ `BinarySensorDeviceClass.PROBLEM` + automatic **Repair Issue** |
| **Persistent Disk Identity (WWN / Serial)** | ❌ Breaks on `/dev/sdX` swap after reboot | ✅ Uses persistent **WWN → Serial → devicename** fallback + zero-loss `unique_id` migration |
| **Software RAID (`mdadm`) Monitoring** | ❌ | ✅ Auto-detects `MdMgmt` (OMV 7/8 `openmediavault-md`) & `RaidMgmt` (OMV 5/6): array state, operation progress `%`, problem binary sensor + **Repair Issue** |
| **Home Assistant Repairs** | ❌ | ✅ Auto-creates & clears Repairs for Reboot, Dirty Config, SMART |
| **System Control Buttons** | ❌ Hidden entity services only | ✅ Native **Reboot**, **Shutdown**, **Standby**, **Wake-on-LAN**, and **Check for updates** `ButtonEntity` controls |
| **Zero-Config LAN Discovery** | ❌ | ✅ **Zeroconf (mDNS)** auto-discovery |
| **Version-aware devices** | ❌ Only the System device shows the version | ✅ **Every** device (System, Disk, Filesystem, Services, Compose, KVM) shows `sw_version` (e.g. `8.8.3-1 (Synchrony)`) and `model` (e.g. `OpenMediaVault 8 (Synchrony)`), updated live |
| **Adaptive OMV upgrade / downgrade** | ❌ Ghost devices & entities from old versions stay forever | ✅ **Automatic orphan cleanup**: entities that no longer exist on the live OMV (e.g. `flashmemory` service, removed disks/NICs/filesystems/containers) and empty devices are pruned automatically; a version change triggers a reload |
| **User-defined rename propagation** | ❌ Renaming the entry or System device leaves old prefixes on devices, entities & Repairs | ✅ Renaming via **Integration → Rename**, **Reconfigure**, or **Devices (System) → Edit** automatically propagates to every device, `entity_id`, custom entity name, and Repair issue (preserving `unique_id`s & history) |
| **Manual Stale Device Removal** | ❌ Orphaned devices stuck forever | ✅ `async_remove_config_entry_device` (System device protected) |
| **Multi-NAS Support** | ❌ Multiple OMV servers collide on `Services` & default-hostname `System` devices | ✅ Full per-instance isolation for `Services` and duplicate-hostname `System` devices |
| **Multi-Language i18n** | 5 languages (legacy UI strings only) | ✅ **Full parity with all 28 official OpenMediaVault languages** (entities, buttons, switches, services, errors & Repairs) |
| **CI Quality Gates** | Legacy 2021 tooling | ✅ `ruff`, `mypy --strict`, `hassfest`, 100% test pass rate, >=95% coverage |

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
* **Native `UpdateEntity` with unattended install (`update.py`):** Pending OMV/Debian APT updates appear directly in **Settings → System → Updates** with version info, a list of pending packages (`Apt.enumerateUpgraded`), a direct `release_url` to OMV Update Management, and one-click unattended installation (`Apt.upgrade` + `Exec.isRunning` live progress), automatically applying upgrade-induced `configDirty` changes (`Config.applyChangesBg`) when the server was clean beforehand.
* **Docker Compose & KVM Switches (`switch.py`) and Stack Control (`button.py`):** Every Docker Compose container and KVM virtual machine gets a native **ON/OFF `SwitchEntity`** in *Controls* (for dashboards, automations, and voice assistants), alongside per-container **Start / Stop / Restart** buttons, per-VM **Start / Stop / Restart / Snapshot** buttons, and stack-level **Pull / Up / Down** (`compose.getFileList` + `compose.doCommand`) buttons.
* **Kubernetes / k3s Workload Monitoring (`openmediavault-k8s`):** Conditionally enabled only when `openmediavault-k8s` is installed and `k3s` is enabled and running (zero overhead otherwise). Exposes a dedicated `Kubernetes` device (matching `Compose`) with workload summary counters (`Total`, `Running`, `Not running`) plus per-workload sensors (`Deployment`, `StatefulSet`, `DaemonSet`; skips `Job`/`CronJob`) for state (`ENUM`: `running`, `progressing`, `degraded`, `unavailable`, `scaled_down`), restarts, CPU `%` & Memory (`MiB`) via `metrics-server`, a **Recreate pods** button (`Kubectl.delete` with DNS-1123 validation and 10s non-disconnecting timeout), and grace-period Repairs (after 5 minutes unhealthy).
* **CPU Temperature, Free GB, S.M.A.R.T. Health, and Optional Diagnostics:** Automatic CPU temperature sensor when `openmediavault-cputemp` is installed, native `GB` available-space sensor per filesystem, `BinarySensorDeviceClass.PROBLEM` S.M.A.R.T. health sensors per disk, plus optional disabled-by-default diagnostic sensors (`Load average 1/5/15m`, `Memory used/free GB`, and `Network link` connectivity).
* **Automatic & Fixable Home Assistant Repairs (`issue_registry` & `repairs.py`):** Creates and auto-clears Repairs for pending OMV reboots, unapplied config changes (`configDirty`), degraded/failed RAID arrays, and disk S.M.A.R.T. problems. Both `Config dirty` and `Reboot required` expose interactive **Fix** flows to apply changes (`Config.applyChangesBg`) or reboot (`System.reboot`) directly from Home Assistant, devices OMV marks with `monitor=false` do not raise SMART repairs, and dismissed repairs persist across integration reloads.
* **Zeroconf mDNS auto-discovery:** Automatically detects OpenMediaVault servers on your local network.
* **HDD Spindown-Friendly Storage Polling & Resource Filtering (`OptionsFlow`):** Optional `storage_scan_interval` decouples `FileSystemMgmt.enumerateFilesystems` (`blkid`) and `Smart.*` (`smartctl`) from the 60s scan interval so idle HDDs can enter standby, and optional multi-select pickers let large NAS setups choose exactly which disks, filesystems, Compose containers, KVM VMs, or Kubernetes workloads (`selected_k8s`) to expose (empty = all).
* **Enhanced S.M.A.R.T. Health & SSD Wear:** Matches SMART attributes by standardized numeric ID (`5`, `9`, `12`, `177`, `197`, `198`, `199`, `202`, `233`) for vendor-specific drives, alerts on pending/uncorrectable sectors (`197`/`198`), exposes SSD wear attributes, and skips unsupported `mmcblk`/`sr`/`bcache` devices.
* **System & KVM control buttons (`button` platform):** Native **Reboot**, **Shutdown**, **Standby**, **Wake-on-LAN** (works even while OMV is offline), and **Check for updates** (`Apt.update`) buttons on the System device, plus **Start**, **Stop**, **Restart**, and **Snapshot** `ButtonEntity` controls per KVM virtual machine.
* **Version-aware devices & adaptive upgrade/downgrade cleanup:** Every device reports live `sw_version` and `model`, orphaned entities/devices from removed hardware or older OMV versions (e.g., `flashmemory` after upgrading to OMV 7/8) are pruned automatically when connected, and renaming the integration (via **Rename**, **Reconfigure**, or the **System** device) propagates cleanly to every device, `entity_id`, and Repair issue while preserving `unique_id`s and recorder history.
* **Stale device cleanup (`async_remove_config_entry_device`):** Deleted Docker containers, KVM VMs, or disconnected disks can also be removed manually from the UI.
* **Native translations (`translation_key`):** Full entity, service, Repair issue, and `HomeAssistantError` translations across all **28 official OpenMediaVault languages** (`ar`, `bg`, `ca`, `cs`, `da`, `de`, `el`, `en`, `es`, `eu`, `fr`, `gl`, `hu`, `it`, `ja`, `ko`, `nb`, `nl`, `pl`, `pt`, `pt_BR`, `ru`, `sl`, `sv`, `sv_SE`, `tr`, `uk`, `vi`, `zh-Hans`, `zh-Hant`).
* **Reconfigure & Reauthentication flows:** Full `async_step_reconfigure` and `async_step_reauth` support with automatic `ConfigEntryAuthFailed` detection during both setup and polling.

---

## Features
* **System sensors:** CPU load (with 1/5/15m load averages), Memory usage, Uptime, System updates (`UpdateEntity`), Reboot pending, Config dirty.
* **Filesystem usage sensors** & **Disk + S.M.A.R.T. sensors**.
* **Docker Compose (`openmediavault-compose`)** container state sensors.
* **KVM** virtual machine state sensors & control actions (`start`, `stop`, `restart`, `snapshot`).
* **Software RAID (`mdadm`)** array state, active operation progress (`%`), member device attributes, and degraded/failed array alerts & Repairs (auto-detected via `openmediavault-md` on OMV 7/8 and `RaidMgmt` on OMV 5/6).
* **Service** running status binary sensors & **Network** TX/RX rate sensors.
* **System actions & buttons:** Native Reboot and Shutdown buttons on the System device, plus Reboot/Shutdown services.
* **Diagnostics** with automatic credential redaction.

---

## Installation via HACS

1. Open **HACS** in Home Assistant.
2. Search for **OpenMediaVault** (`martinrevert/ha-openmediavault`) and click **Download**.
3. Restart Home Assistant.
4. Go to **Settings → Devices & services → + Add integration** and search for **OpenMediaVault**.

> [!IMPORTANT]
> **Upgrading from `tomaae/homeassistant-openmediavault`?**
> Both integrations use the same `custom_components/openmediavault` folder. First **remove the original integration in HACS**, then download **OpenMediaVault** (`martinrevert/ha-openmediavault`) from HACS and restart Home Assistant. Entity `unique_id`s are preserved so your existing dashboards, automations, and recorder history continue working seamlessly.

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
