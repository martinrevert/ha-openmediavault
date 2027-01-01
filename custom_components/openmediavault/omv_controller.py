"""OpenMediaVault DataUpdateCoordinator."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
import logging
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .apiparser import parse_api
from .const import (
    CONF_SCAN_INTERVAL,
    CONF_SELECTED_COMPOSE,
    CONF_SELECTED_DISKS,
    CONF_SELECTED_FILESYSTEMS,
    CONF_SELECTED_K8S,
    CONF_SELECTED_KVM,
    CONF_SMART_DISABLE,
    CONF_STORAGE_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMART_DISABLE,
    DEFAULT_STORAGE_SCAN_INTERVAL,
    DOMAIN,
)
from .k8s import (
    build_k8s_workloads,
    is_valid_dns1123,
    parse_node_allocatable_cpu_millicores,
    parse_pod_metrics,
)
from .omv_api import OMVTimeoutError, OpenMediaVaultAPI

_LOGGER = logging.getLogger(__name__)

HWINFO_REFRESH_INTERVAL = 3600
BG_TASK_POLL_INTERVAL = 3.0
BG_TASK_TIMEOUT = 900.0
BG_TASK_MAX_CONSECUTIVE_ERRORS = 20
K8S_REPAIR_GRACE_SECONDS = 300.0
K8S_DELETE_TIMEOUT = 10.0

# Standardized SMART numeric ID -> canonical attribute name fallback (e.g. vendor SSD names)
SMART_ID_FALLBACK: dict[int, str] = {
    5: "Reallocated_Sector_Ct",
    9: "Power_On_Hours",
    12: "Power_Cycle_Count",
    177: "Wear_Leveling_Count",
    197: "Current_Pending_Sector",
    198: "Offline_Uncorrectable",
    199: "UDMA_CRC_Error_Count",
    202: "Percent_Lifetime_Remain",
    233: "Media_Wearout_Indicator",
}

SMART_UNSUPPORTED_PREFIXES = ("mmcblk", "sr", "bcache")


def _sanitize_background_path(bg_filename: str) -> str:
    """Validate OMV background task filename against path traversal."""
    if not isinstance(bg_filename, str) or not bg_filename.strip():
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="update_failed",
        )
    parts = bg_filename.replace("\\", "/").split("/")
    if ".." in parts:
        _LOGGER.warning("Rejected unsafe background task path: %s", bg_filename)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="update_failed",
        )
    return bg_filename


def _parse_compose_health(status_text: str) -> str:
    """Extract Docker container health state from its status string."""
    lower = status_text.lower()
    if "(healthy)" in lower:
        return "healthy"
    if "(unhealthy)" in lower:
        return "unhealthy"
    if "(health: starting)" in lower or "(starting)" in lower:
        return "starting"
    return "none"


def _slugify(text: str) -> str:
    """Convert an instance name into a Home Assistant entity_id prefix."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _parse_raid_detail(detail_text: str) -> dict[str, Any]:
    """Parse mdadm -D style output from OMV MdMgmt/RaidMgmt.getDetail."""
    parsed: dict[str, Any] = {
        "active_devices": 0,
        "working_devices": 0,
        "failed_devices": 0,
        "spare_devices": 0,
        "layout": "unknown",
        "chunk_size": "unknown",
        "consistency_policy": "unknown",
        "delta_devices": "unknown",
        "progress": 100,
    }
    if not detail_text:
        return parsed

    int_fields = {
        "Active Devices": "active_devices",
        "Working Devices": "working_devices",
        "Failed Devices": "failed_devices",
        "Spare Devices": "spare_devices",
    }
    str_fields = {
        "Layout": "layout",
        "Chunk Size": "chunk_size",
        "Consistency Policy": "consistency_policy",
        "Delta Devices": "delta_devices",
    }
    progress_keys = (
        "Reshape Status",
        "Rebuild Status",
        "Resync Status",
        "Recovery Status",
        "Check Status",
    )
    for line in detail_text.splitlines():
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if key in int_fields:
            try:
                parsed[int_fields[key]] = int(val)
            except ValueError:
                pass
        elif key in str_fields and val:
            parsed[str_fields[key]] = val
        elif key in progress_keys:
            match = re.search(r"(\d+)\s*%", val)
            if match:
                parsed["progress"] = int(match.group(1))
    return parsed


def _disk_stable_id(entry: dict[str, Any]) -> str:
    """Return a persistent physical disk identifier (WWN -> serial -> devicename).

    Linux /dev/sdX letters can swap across reboots; WWN and hardware serial
    keep Home Assistant unique_ids and Long-Term Statistics bound to the same
    physical drive.
    """
    wwn = str(entry.get("wwn") or "").strip().lower()
    if wwn and wwn not in ("unknown", "none", "0x0000000000000000"):
        return re.sub(r"[^a-z0-9_-]+", "_", wwn).strip("_")
    serial = str(entry.get("serialnumber") or "").strip().lower()
    if serial and serial not in ("unknown", "none"):
        return re.sub(r"[^a-z0-9_-]+", "_", serial).strip("_")
    return str(entry.get("devicename") or "unknown")


def utc_from_timestamp(timestamp: float) -> datetime:
    """Return a UTC time from a timestamp."""
    return datetime.fromtimestamp(timestamp, tz=UTC)


# ---------------------------
#   OMVControllerData
# ---------------------------
class OMVControllerData(DataUpdateCoordinator[dict[str, Any]]):
    """DataUpdateCoordinator for OpenMediaVault."""

    config_entry: ConfigEntry[Any]

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry[Any]) -> None:
        """Initialize the OpenMediaVault coordinator."""
        self.instance_name: str = config_entry.title or config_entry.data[CONF_NAME]
        self.name = self.instance_name
        self.active_unique_ids: set[str] = set()
        self.device_names: dict[tuple[str, str], str] = {}
        self.previous_device_names: set[str] = set()
        self.system_device_id: str | None = None
        self.system_identifier: str | None = None
        self._known_version: str | None = None
        self._partial_failure: bool = False
        self.host = config_entry.data[CONF_HOST]
        scan_interval = config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.name}",
            config_entry=config_entry,
            update_interval=timedelta(seconds=scan_interval),
        )

        self.data: dict[str, Any] = {
            "hwinfo": {},
            "plugin": {},
            "disk": {},
            "fs": {},
            "service": {},
            "network": {},
            "kvm": {},
            "compose": {},
            "compose_stack": {},
            "compose_summary": {},
            "k8s": {},
            "k8s_summary": {},
            "raid": {},
            "apt": [],
        }

        self.api = OpenMediaVaultAPI(
            hass,
            config_entry.data[CONF_HOST],
            config_entry.data[CONF_USERNAME],
            config_entry.data[CONF_PASSWORD],
            config_entry.data[CONF_SSL],
            config_entry.data[CONF_VERIFY_SSL],
        )
        self.full_inventory: dict[str, dict[str, Any]] = {
            "disk": {},
            "fs": {},
            "compose": {},
            "kvm": {},
            "k8s": {},
        }
        self._k8s_node_cpu_millicores: float = 0.0
        self._k8s_unhealthy_since: dict[str, float] = {}
        self._last_hwinfo_refresh: float | None = None
        self._last_storage_refresh: float | None = None
        self.wol_mac: str | None = None

    @property
    def option_scan_interval(self) -> timedelta:
        """Config entry option scan interval."""
        scan_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        return timedelta(seconds=scan_interval)

    @property
    def option_smart_disable(self) -> bool:
        """Config entry option smart disable."""
        return bool(
            self.config_entry.options.get(CONF_SMART_DISABLE, DEFAULT_SMART_DISABLE)
        )

    @property
    def option_storage_scan_interval(self) -> int:
        """Config entry option storage/SMART scan interval in seconds (0 = normal)."""
        return int(
            self.config_entry.options.get(
                CONF_STORAGE_SCAN_INTERVAL, DEFAULT_STORAGE_SCAN_INTERVAL
            )
        )

    def _option_selected(self, key: str) -> set[str]:
        """Return configured resource allowlist for an option key (empty = all)."""
        raw = self.config_entry.options.get(key)
        if not isinstance(raw, list):
            return set()
        return {str(item) for item in raw if isinstance(item, str) and item}

    async def async_reset(self) -> bool:
        """Close the underlying API session without discarding repair state."""
        # Keep existing issues in the registry across reloads so Home Assistant
        # preserves user dismissals; resolved conditions are cleaned up by
        # _sync_repairs() and entry removal by async_remove_entry().
        await self.api.async_close()
        return True

    def _sync_repairs(self) -> None:
        """Create or clear Home Assistant Repair Issues based on OMV health."""
        entry_id = self.config_entry.entry_id
        hwinfo = self.data.get("hwinfo", {})

        reboot_id = f"{entry_id}_reboot_required"
        if hwinfo.get("rebootRequired"):
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                reboot_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="reboot_required",
                translation_placeholders={"name": self.instance_name},
                data={"entry_id": entry_id, "name": self.instance_name},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, reboot_id)

        dirty_id = f"{entry_id}_config_dirty"
        if hwinfo.get("configDirty"):
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                dirty_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="config_dirty",
                translation_placeholders={"name": self.instance_name},
                data={"entry_id": entry_id, "name": self.instance_name},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, dirty_id)

        for uid, disk in self.data.get("disk", {}).items():
            smart_id = f"{entry_id}_smart_{uid}"
            devname = str(disk.get("devicename", ""))
            if devname and devname != uid:
                ir.async_delete_issue(self.hass, DOMAIN, f"{entry_id}_smart_{devname}")
            if disk.get("smart_problem"):
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    smart_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key="disk_smart_problem",
                    translation_placeholders={
                        "name": self.instance_name,
                        "disk": str(disk.get("devicename", uid)),
                    },
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, smart_id)

        for uid, raid in self.data.get("raid", {}).items():
            raid_id = f"{entry_id}_raid_{uid}"
            if raid.get("raid_problem"):
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    raid_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key="raid_problem",
                    translation_placeholders={
                        "name": self.instance_name,
                        "raid": str(raid.get("devicename", uid)),
                    },
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, raid_id)

        for uid in self.data.get("fs", {}):
            ir.async_delete_issue(self.hass, DOMAIN, f"{entry_id}_fs_readonly_{uid}")

        self._sync_k8s_repairs(entry_id)

    def _sync_k8s_repairs(self, entry_id: str) -> None:
        """Raise a Repair only after a workload stays unhealthy past the grace period."""
        now = monotonic()
        workloads: dict[str, Any] = self.data.get("k8s", {})
        for uid in list(self._k8s_unhealthy_since):
            if uid not in workloads:
                self._k8s_unhealthy_since.pop(uid, None)
                ir.async_delete_issue(self.hass, DOMAIN, f"{entry_id}_k8s_{uid}")
        for uid, wl in workloads.items():
            issue_id = f"{entry_id}_k8s_{uid}"
            if wl.get("state") in ("unavailable", "degraded"):
                since = self._k8s_unhealthy_since.setdefault(uid, now)
                if (now - since) >= K8S_REPAIR_GRACE_SECONDS:
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        issue_id,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="k8s_workload_problem",
                        translation_placeholders={
                            "name": self.instance_name,
                            "workload": str(wl.get("display_name", uid)),
                            "state": str(wl.get("state")),
                        },
                    )
            else:
                self._k8s_unhealthy_since.pop(uid, None)
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def connected(self) -> bool:
        """Return connected state."""
        return self.api.connected()

    async def async_wait_bg_task(
        self, bg_filename: str, timeout: float = BG_TASK_TIMEOUT
    ) -> None:
        """Wait for an OpenMediaVault background RPC process to finish."""
        safe_filename = _sanitize_background_path(bg_filename)
        deadline = monotonic() + timeout
        consecutive_errors = 0
        while monotonic() < deadline:
            await asyncio.sleep(BG_TASK_POLL_INTERVAL)
            status = await self.api.async_query(
                "Exec", "isRunning", {"filename": safe_filename}
            )
            if isinstance(status, dict):
                consecutive_errors = 0
                if not status.get("running", False):
                    return
            else:
                last_err = str(getattr(self.api, "last_error_body", "") or "")
                if "Failed to execute command" in last_err:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="command_failed",
                    )
                consecutive_errors += 1
                if consecutive_errors >= BG_TASK_MAX_CONSECUTIVE_ERRORS:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="update_failed",
                    )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="update_failed",
        )

    async def async_apply_config_changes(self) -> None:
        """Apply pending OpenMediaVault configuration changes via Config.applyChangesBg."""
        if not self.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        apply_bg = await self.api.async_query(
            "Config",
            "applyChangesBg",
            {"modules": [], "force": False},
        )
        if not isinstance(apply_bg, str) or not apply_bg:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            )
        try:
            await self.async_wait_bg_task(apply_bg)
        except HomeAssistantError as err:
            if getattr(err, "translation_key", None) == "command_failed":
                raise
            # Applying config changes often restarts nginx/omv-engined, which
            # can drop the background status handle right as it completes.
            hwinfo = await self.api.async_query("System", "getInformation")
            if isinstance(hwinfo, dict) and not hwinfo.get("configDirty"):
                return
            raise

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch latest data from OpenMediaVault asynchronously with auto-reconnect."""
        if not self.api.connected():
            connected = await self.api.async_connect()
            if not connected:
                if self.api.error == "wrong_login":
                    raise ConfigEntryAuthFailed("Invalid OpenMediaVault credentials")
                raise UpdateFailed(
                    f"Unable to connect to OpenMediaVault at {self.host} ({self.api.error})"
                )

        now = monotonic()
        self._partial_failure = False
        need_hwinfo_refresh = (
            self.api.has_reconnected()
            or not self.data["plugin"]
            or self._last_hwinfo_refresh is None
            or (now - self._last_hwinfo_refresh) >= HWINFO_REFRESH_INTERVAL
        )

        if need_hwinfo_refresh:
            await self.async_get_hwinfo()
            if self.api.connected():
                await asyncio.gather(
                    self.async_get_plugin(),
                    self.async_get_disk(),
                )
            if self.api.connected() and not self._partial_failure:
                self._last_hwinfo_refresh = now
        else:
            await self.async_get_hwinfo()

        if self.api.connected():
            storage_interval = self.option_storage_scan_interval
            need_storage_refresh = (
                storage_interval <= 0
                or self._last_storage_refresh is None
                or not self.data["fs"]
                or (now - self._last_storage_refresh) >= storage_interval
            )
            tasks = [
                self.async_get_network(),
                self.async_get_service(),
            ]
            if need_storage_refresh:
                tasks.append(self.async_get_fs())
                if not self.option_smart_disable:
                    tasks.append(self.async_get_smart())
            if (
                "openmediavault-kvm" in self.data["plugin"]
                and self.data["plugin"]["openmediavault-kvm"]["installed"]
            ):
                tasks.append(self.async_get_kvm())
            if (
                "openmediavault-compose" in self.data["plugin"]
                and self.data["plugin"]["openmediavault-compose"]["installed"]
            ):
                tasks.append(self.async_get_compose())
                tasks.append(self.async_get_compose_stacks())
            if (
                "openmediavault-cputemp" in self.data["plugin"]
                and self.data["plugin"]["openmediavault-cputemp"]["installed"]
            ):
                tasks.append(self.async_get_cputemp())
            if self._raid_rpc_service() is not None:
                tasks.append(self.async_get_raid())
            if self.data["hwinfo"].get("pkgUpdatesAvailable"):
                tasks.append(self.async_get_apt())
            else:
                self.data["apt"] = []

            await asyncio.gather(*tasks)
            if need_storage_refresh and self.api.connected() and not self._partial_failure:
                self._last_storage_refresh = now

            if self.api.connected():
                if self._k8s_enabled():
                    if need_hwinfo_refresh or self._k8s_node_cpu_millicores <= 0:
                        await self.async_get_k8s_node_cpu()
                    await self.async_get_k8s()
                else:
                    self.data["k8s"] = {}
                    self.data["k8s_summary"] = {}
                    self.full_inventory["k8s"] = {}

        if not self.api.connected():
            if self.api.error == "wrong_login":
                raise ConfigEntryAuthFailed("Invalid OpenMediaVault credentials")
            raise UpdateFailed(f"Lost connection to OpenMediaVault at {self.host}")

        self._sync_repairs()
        self._check_version_change()
        return self.data

    # ---------------------------
    #   OMV version identification
    # ---------------------------
    @property
    def system_device_key(self) -> str:
        """Return unique identifier for this instance's System device."""
        if self.system_identifier:
            return self.system_identifier
        return str(self.data.get("hwinfo", {}).get("hostname", self.instance_name))

    @property
    def omv_version(self) -> str:
        """Return the full OMV version string, e.g. ``8.8.3-1 (Synchrony)``."""
        return str(self.data.get("hwinfo", {}).get("version") or "unknown")

    @property
    def omv_model(self) -> str:
        """Return a human readable model, e.g. ``OpenMediaVault 8 (Synchrony)``."""
        match = re.match(r"^\s*(\d+)[^(]*(?:\((.+)\))?", self.omv_version)
        if not match:
            return "OpenMediaVault"
        major, codename = match.group(1), match.group(2)
        return f"OpenMediaVault {major}" + (f" ({codename})" if codename else "")

    def _check_version_change(self) -> None:
        """Reload the entry when OMV is upgraded/downgraded to adapt entities."""
        version = self.data.get("hwinfo", {}).get("version")
        if not version:
            return
        if self._known_version is None:
            self._known_version = version
            return
        if version != self._known_version:
            _LOGGER.info(
                "OpenMediaVault %s changed version %s -> %s, reloading entry",
                self.instance_name,
                self._known_version,
                version,
            )
            self._known_version = version
            if self.config_entry is not None:
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )

    # ---------------------------
    #   Orphan cleanup
    # ---------------------------
    @callback
    def async_cleanup_registries(self) -> tuple[int, int]:
        """Remove orphaned entities and empty/stale devices for this entry."""
        if (
            self.config_entry is None
            or not self.api.connected()
            or self._partial_failure
            or not self.data.get("hwinfo", {}).get("hostname")
            or not self.active_unique_ids
        ):
            return (0, 0)
        entry_id = self.config_entry.entry_id
        ent_reg = er.async_get(self.hass)
        dev_reg = dr.async_get(self.hass)

        removed_entities = 0
        for entity in er.async_entries_for_config_entry(ent_reg, entry_id):
            if entity.unique_id not in self.active_unique_ids:
                ent_reg.async_remove(entity.entity_id)
                removed_entities += 1

        used_devices = {
            entity.device_id
            for entity in er.async_entries_for_config_entry(ent_reg, entry_id)
            if entity.device_id
        }
        devices = dr.async_entries_for_config_entry(dev_reg, entry_id)

        # Collect any older instance base names before updating device names.
        old_base_names: set[str] = set()
        orig_name = self.config_entry.data.get(CONF_NAME)
        if isinstance(orig_name, str) and orig_name and orig_name != self.instance_name:
            old_base_names.add(orig_name)

        def _target_device_name(device: dr.DeviceEntry) -> str | None:
            keys = (getattr(device, "identifiers", None) or set()) | (
                getattr(device, "connections", None) or set()
            )
            return next(
                (self.device_names[k] for k in keys if k in self.device_names),
                None,
            )

        known_suffixes = {
            target[len(self.instance_name) :]
            for target in self.device_names.values()
            if target.startswith(f"{self.instance_name} ")
        }
        for prev_name in self.previous_device_names:
            for suffix in known_suffixes:
                if prev_name.endswith(suffix) and len(prev_name) > len(suffix):
                    old_base = prev_name[: -len(suffix)]
                    if old_base != self.instance_name:
                        old_base_names.add(old_base)
        for device in devices:
            if device.id not in used_devices:
                continue
            target_name = _target_device_name(device)
            dev_name = getattr(device, "name", None)
            if (
                isinstance(dev_name, str)
                and target_name
                and target_name.startswith(f"{self.instance_name} ")
            ):
                suffix = target_name[len(self.instance_name) :]
                if dev_name.endswith(suffix) and len(dev_name) > len(suffix):
                    old_base = dev_name[: -len(suffix)]
                    if old_base != self.instance_name:
                        old_base_names.add(old_base)

        removed_devices = 0
        known_suffixes = {
            target[len(self.instance_name) :]
            for target in self.device_names.values()
            if target.startswith(f"{self.instance_name} ")
        }
        for prev_name in self.previous_device_names:
            for suffix in known_suffixes:
                if prev_name.endswith(suffix) and len(prev_name) > len(suffix):
                    old_base = prev_name[: -len(suffix)]
                    if old_base != self.instance_name:
                        old_base_names.add(old_base)
        for device in devices:
            if device.id in used_devices:
                changes: dict[str, Any] = {}
                if device.sw_version != self.omv_version:
                    changes["sw_version"] = self.omv_version
                    changes["model"] = self.omv_model
                target_name = _target_device_name(device)
                if target_name and getattr(device, "name", None) != target_name:
                    changes["name"] = target_name
                if changes:
                    dev_reg.async_update_device(device.id, **changes)
                continue
            if any(
                d.via_device_id == device.id and d.id in used_devices for d in devices
            ):
                continue
            dev_reg.async_update_device(device.id, remove_config_entry_id=entry_id)
            removed_devices += 1

        # Propagate user-defined instance rename to entity_ids & custom names.
        new_slug = _slugify(self.instance_name)
        old_slug_map = [
            (_slugify(b), b)
            for b in old_base_names
            if _slugify(b) and _slugify(b) != new_slug
        ]
        if old_base_names and new_slug:
            for entity in er.async_entries_for_config_entry(ent_reg, entry_id):
                domain, _, object_id = entity.entity_id.partition(".")
                ent_changes: dict[str, Any] = {}
                for old_slug, _ in old_slug_map:
                    if object_id == old_slug or object_id.startswith(f"{old_slug}_"):
                        new_object_id = new_slug + object_id[len(old_slug) :]
                        new_entity_id = f"{domain}.{new_object_id}"
                        if new_entity_id != entity.entity_id:
                            existing = ent_reg.async_get(new_entity_id)
                            if existing is None:
                                ent_changes["new_entity_id"] = new_entity_id
                            elif (
                                getattr(existing, "config_entry_id", None) == entry_id
                                and existing.unique_id not in self.active_unique_ids
                            ):
                                ent_reg.async_remove(new_entity_id)
                                ent_changes["new_entity_id"] = new_entity_id
                        break
                custom_name = getattr(entity, "name", None)
                if isinstance(custom_name, str):
                    for old_base in old_base_names:
                        if custom_name.lower().startswith(f"{old_base.lower()} "):
                            ent_changes["name"] = (
                                f"{self.instance_name}{custom_name[len(old_base):]}"
                            )
                            break
                if ent_changes:
                    ent_reg.async_update_entity(entity.entity_id, **ent_changes)

        if removed_entities or removed_devices:
            _LOGGER.info(
                "OpenMediaVault %s: removed %s orphaned entities and %s stale devices",
                self.instance_name,
                removed_entities,
                removed_devices,
            )
        return (removed_entities, removed_devices)

    @callback
    def async_migrate_disk_unique_ids(self) -> int:
        """Migrate legacy /dev/sdX-based disk unique_ids to persistent WWN/serial IDs."""
        disk_inventory = self.full_inventory.get("disk") or self.data.get("disk")
        if self.config_entry is None or not disk_inventory:
            return 0
        orig_inst = str(self.config_entry.data.get(CONF_NAME, self.instance_name)).lower()
        ent_reg = er.async_get(self.hass)
        migrated = 0
        for stable_id, disk in disk_inventory.items():
            devname = str(disk.get("devicename") or "").lower()
            if not devname or devname == str(stable_id).lower():
                continue
            for domain, key in (("sensor", "disk"), ("binary_sensor", "disk_smart_problem")):
                old_uid = f"{orig_inst}-{key}-{devname}"
                new_uid = f"{orig_inst}-{key}-{str(stable_id).lower()}"
                old_eid = ent_reg.async_get_entity_id(domain, DOMAIN, old_uid)
                if (
                    isinstance(old_eid, str)
                    and ent_reg.async_get_entity_id(domain, DOMAIN, new_uid) is None
                ):
                    ent_reg.async_update_entity(old_eid, new_unique_id=new_uid)
                    migrated += 1
        return migrated

    # ---------------------------
    #   async_get_hwinfo
    # ---------------------------
    async def async_get_hwinfo(self) -> None:
        """Get hardware info from OMV."""
        raw_hwinfo = await self.api.async_query("System", "getInformation")
        if not isinstance(raw_hwinfo, dict) or not raw_hwinfo:
            self._partial_failure = True
            return
        self.data["hwinfo"] = parse_api(
            data=self.data["hwinfo"],
            source=raw_hwinfo,
            vals=[
                {"name": "hostname", "default": "unknown"},
                {"name": "version", "default": "unknown"},
                {"name": "cpuUsage", "default": 0.0},
                {"name": "cpuUtilization", "default": 0.0},
                {"name": "memTotal", "default": 0},
                {"name": "memUsed", "default": 0},
                {"name": "loadAverage_1", "source": "loadAverage/1min", "default": 0.0},
                {"name": "loadAverage_5", "source": "loadAverage/5min", "default": 0.0},
                {
                    "name": "loadAverage_15",
                    "source": "loadAverage/15min",
                    "default": 0.0,
                },
                {"name": "uptime", "default": "0 days 0 hours 0 minutes 0 seconds"},
                {"name": "configDirty", "type": "bool", "default": False},
                {"name": "rebootRequired", "type": "bool", "default": False},
                {"name": "availablePkgUpdates", "default": 0},
            ],
            ensure_vals=[
                {"name": "memUsage", "default": 0.0},
                {"name": "pkgUpdatesAvailable", "type": "bool", "default": False},
            ],
        )

        if not self.api.connected():
            return

        # OMV 7/8 reports CPU load under 'cpuUtilization'; OMV 5/6 uses 'cpuUsage'.
        if isinstance(raw_hwinfo, dict) and "cpuUtilization" in raw_hwinfo:
            self.data["hwinfo"]["cpuUsage"] = self.data["hwinfo"]["cpuUtilization"]

        tmp_uptime = 0
        if int(self.data["hwinfo"]["version"].split(".")[0]) > 5:
            tmp = float(self.data["hwinfo"]["uptime"])
            pos = abs(int(tmp))
            day = pos / (3600 * 24)
            rem = pos % (3600 * 24)
            hour = rem / 3600
            rem = rem % 3600
            mins = rem / 60
            secs = rem % 60
            res = "%d days %02d hours %02d minutes %02d seconds" % (
                day,
                hour,
                mins,
                secs,
            )
            if int(tmp) < 0:
                res = "-%s" % res
            uptime_parts = res.split(" ")
        else:
            uptime_parts = str(self.data["hwinfo"]["uptime"]).split(" ")

        tmp_uptime += int(uptime_parts[0]) * 86400  # days
        tmp_uptime += int(uptime_parts[2]) * 3600  # hours
        tmp_uptime += int(uptime_parts[4]) * 60  # minutes
        tmp_uptime += int(uptime_parts[6])  # seconds
        now = datetime.now().replace(microsecond=0)
        uptime_tm = datetime.timestamp(now - timedelta(seconds=tmp_uptime))
        self.data["hwinfo"]["uptimeEpoch"] = utc_from_timestamp(uptime_tm)

        self.data["hwinfo"]["cpuUsage"] = round(self.data["hwinfo"]["cpuUsage"], 1)
        mem_total = int(self.data["hwinfo"]["memTotal"])
        mem_used = int(self.data["hwinfo"]["memUsed"])
        raw_mem_util = raw_hwinfo.get("memUtilization")
        if raw_mem_util is not None:
            try:
                util_f = float(raw_mem_util)
                mem = util_f * 100.0 if util_f <= 1.0 else util_f
            except (TypeError, ValueError):
                mem = (mem_used / mem_total) * 100 if mem_total > 0 else 0.0
        else:
            mem = (mem_used / mem_total) * 100 if mem_total > 0 else 0.0
        self.data["hwinfo"]["memUsage"] = round(mem, 1)
        self.data["hwinfo"]["memUsedGB"] = round(mem_used / 1073741824, 1)
        self.data["hwinfo"]["memFreeGB"] = round(
            max(0, mem_total - mem_used) / 1073741824, 1
        )

        self.data["hwinfo"]["pkgUpdatesAvailable"] = (
            self.data["hwinfo"]["availablePkgUpdates"] > 0
        )

    # ---------------------------
    #   async_get_disk
    # ---------------------------
    async def async_get_disk(self) -> None:
        """Get all disks from OMV keyed by persistent physical ID."""
        raw_disks = await self.api.async_query("DiskMgmt", "enumerateDevices")
        if not isinstance(raw_disks, list):
            self._partial_failure = True
            return
        for entry in raw_disks:
            if isinstance(entry, dict):
                entry["stable_id"] = _disk_stable_id(entry)
                devname = str(entry.get("devicename") or "")
                entry["smart_supported"] = not devname.startswith(
                    SMART_UNSUPPORTED_PREFIXES
                )
        self.data["disk"] = parse_api(
            data={},
            source=raw_disks,
            key="stable_id",
            vals=[
                {"name": "stable_id"},
                {"name": "devicename"},
                {"name": "canonicaldevicefile"},
                {"name": "size", "default": "unknown"},
                {"name": "vendor", "default": "unknown"},
                {"name": "model", "default": "unknown"},
                {"name": "description", "default": "unknown"},
                {"name": "serialnumber", "default": "unknown"},
                {"name": "wwn", "default": "unknown"},
                {"name": "israid", "type": "bool", "default": False},
                {"name": "isroot", "type": "bool", "default": False},
                {"name": "isreadonly", "type": "bool", "default": False},
                {"name": "smart_supported", "type": "bool", "default": True},
            ],
            ensure_vals=[
                {"name": "temperature", "default": 0},
                {"name": "overallstatus", "default": ""},
                {"name": "monitor", "default": True},
                {"name": "smart_problem", "default": False},
                {"name": "Raw_Read_Error_Rate", "default": "unknown"},
                {"name": "Spin_Up_Time", "default": "unknown"},
                {"name": "Start_Stop_Count", "default": "unknown"},
                {"name": "Reallocated_Sector_Ct", "default": "unknown"},
                {"name": "Power_On_Hours", "default": "unknown"},
                {"name": "Power_Cycle_Count", "default": "unknown"},
                {"name": "Seek_Error_Rate", "default": "unknown"},
                {"name": "Load_Cycle_Count", "default": "unknown"},
                {"name": "Current_Pending_Sector", "default": "unknown"},
                {"name": "Offline_Uncorrectable", "default": "unknown"},
                {"name": "UDMA_CRC_Error_Count", "default": "unknown"},
                {"name": "Multi_Zone_Error_Rate", "default": "unknown"},
                {"name": "Wear_Leveling_Count", "default": "unknown"},
                {"name": "Percent_Lifetime_Remain", "default": "unknown"},
                {"name": "Media_Wearout_Indicator", "default": "unknown"},
            ],
        )
        self.full_inventory["disk"] = dict(self.data["disk"])
        selected_disks = self._option_selected(CONF_SELECTED_DISKS)
        if selected_disks:
            selected_lower = {s.lower() for s in selected_disks}
            self.data["disk"] = {
                uid: disk
                for uid, disk in self.data["disk"].items()
                if uid in selected_disks
                or uid.lower() in selected_lower
                or str(disk.get("devicename", "")).lower() in selected_lower
            }

    # ---------------------------
    #   async_get_smart
    # ---------------------------
    async def async_get_smart(self) -> None:
        """Get S.M.A.R.T. information from OMV."""
        tmp_smart_get_list = await self.api.async_query(
            "Smart", "getList", {"start": 0, "limit": -1}
        )
        if isinstance(tmp_smart_get_list, dict):
            tmp_smart_get_list = tmp_smart_get_list.get("data")
        if not isinstance(tmp_smart_get_list, list):
            self._partial_failure = True
            return
        if not tmp_smart_get_list:
            return

        self.data["disk"] = parse_api(
            data=self.data["disk"],
            source=tmp_smart_get_list,
            key_search="devicename",
            vals=[
                {"name": "temperature", "default": 0},
                {"name": "overallstatus", "default": ""},
                {"name": "monitor", "type": "bool", "default": True},
            ],
        )

        for uid in self.data["disk"]:
            if self.data["disk"][uid]["devicename"].startswith("mmcblk"):
                continue

            if self.data["disk"][uid]["devicename"].startswith("sr"):
                continue

            if self.data["disk"][uid]["devicename"].startswith("bcache"):
                continue

            if (
                self.data["disk"][uid]["wwn"] == ""
                or self.data["disk"][uid]["wwn"] == "unknown"
            ):
                continue

            raw_attrs = await self.api.async_query(
                "Smart",
                "getAttributes",
                {"devicefile": self.data["disk"][uid]["canonicaldevicefile"]},
            )
            if not isinstance(raw_attrs, list) or not raw_attrs:
                continue

            tracked_attrs = {
                "Raw_Read_Error_Rate",
                "Spin_Up_Time",
                "Start_Stop_Count",
                "Reallocated_Sector_Ct",
                "Power_On_Hours",
                "Power_Cycle_Count",
                "Seek_Error_Rate",
                "Load_Cycle_Count",
                "Current_Pending_Sector",
                "Offline_Uncorrectable",
                "UDMA_CRC_Error_Count",
                "Multi_Zone_Error_Rate",
                "Wear_Leveling_Count",
                "Percent_Lifetime_Remain",
                "Media_Wearout_Indicator",
            }
            for attr in raw_attrs:
                if not isinstance(attr, dict):
                    continue
                attr_name = str(attr.get("attrname") or "")
                if attr_name not in tracked_attrs:
                    try:
                        attr_id = int(attr.get("id", -1))
                    except (TypeError, ValueError):
                        attr_id = -1
                    attr_name = SMART_ID_FALLBACK.get(attr_id, "")
                if not attr_name:
                    continue
                raw_val = attr.get("rawvalue", 0)
                if isinstance(raw_val, str) and " " in raw_val:
                    raw_val = raw_val.split(" ")[0]
                self.data["disk"][uid][attr_name] = raw_val

        for uid, disk in self.data["disk"].items():
            # OMV explicitly marks virtual/unmonitored devices with monitor=false;
            # keep them visible for telemetry but do not raise a SMART problem.
            if not disk.get("monitor", True) or not disk.get("smart_supported", True):
                disk["smart_problem"] = False
                continue

            status = str(disk.get("overallstatus", "")).upper()
            bad_status = bool(status) and status not in (
                "GOOD",
                "PASSED",
                "OK",
                "HEALTHY",
                "UNKNOWN",
                "N/A",
                "SELF_ASSESSMENT_NOT_SUPPORTED",
                "NOT_SUPPORTED",
            )
            bad_sectors = False
            for counter_key in (
                "Reallocated_Sector_Ct",
                "Current_Pending_Sector",
                "Offline_Uncorrectable",
            ):
                try:
                    if int(disk.get(counter_key, 0)) > 0:
                        bad_sectors = True
                        break
                except (TypeError, ValueError):
                    pass
            disk["smart_problem"] = bad_status or bad_sectors

    # ---------------------------
    #   async_get_fs
    # ---------------------------
    async def async_get_fs(self) -> None:
        """Get all filesystems from OMV."""
        raw_fs = await self.api.async_query("FileSystemMgmt", "enumerateFilesystems")
        if not isinstance(raw_fs, list):
            self._partial_failure = True
            return
        self.data["fs"] = parse_api(
            data={},
            source=raw_fs,
            key="uuid",
            vals=[
                {"name": "uuid"},
                {"name": "parentdevicefile", "default": "unknown"},
                {"name": "label", "default": "unknown"},
                {"name": "type", "default": "unknown"},
                {"name": "mounted", "type": "bool", "default": False},
                {"name": "devicename", "default": "unknown"},
                {"name": "available", "default": 0},
                {"name": "size", "default": 0},
                {"name": "percentage", "default": 0},
                {"name": "_readonly", "type": "bool", "default": False},
                {"name": "_used", "type": "bool", "default": False},
                {"name": "propreadonly", "type": "bool", "default": False},
            ],
            skip=[
                {"name": "type", "value": "swap"},
                {"name": "type", "value": "iso9660"},
            ],
        )

        for uid in self.data["fs"]:
            tmp = self.data["fs"][uid]["devicename"]
            self.data["fs"][uid]["devicename"] = tmp[
                tmp.startswith("mapper/") and len("mapper/") :
            ]

            self.data["fs"][uid]["size"] = round(
                int(self.data["fs"][uid]["size"]) / 1073741824, 1
            )
            self.data["fs"][uid]["available"] = round(
                int(self.data["fs"][uid]["available"]) / 1073741824, 1
            )
        self.full_inventory["fs"] = dict(self.data["fs"])
        selected_fs = self._option_selected(CONF_SELECTED_FILESYSTEMS)
        if selected_fs:
            self.data["fs"] = {
                uid: fs
                for uid, fs in self.data["fs"].items()
                if uid in selected_fs
            }

    # ---------------------------
    #   async_get_service
    # ---------------------------
    async def async_get_service(self) -> None:
        """Get OMV services status."""
        tmp = await self.api.async_query("Services", "getStatus")
        if isinstance(tmp, dict):
            tmp = tmp.get("data")
        if not isinstance(tmp, list):
            self._partial_failure = True
            return

        self.data["service"] = parse_api(
            data={},
            source=tmp,
            key="name",
            vals=[
                {"name": "name"},
                {"name": "title", "default": "unknown"},
                {"name": "enabled", "type": "bool", "default": False},
                {"name": "running", "type": "bool", "default": False},
            ],
        )

    # ---------------------------
    #   async_get_plugin
    # ---------------------------
    async def async_get_plugin(self) -> None:
        """Get OMV plugin status."""
        raw_plugins = await self.api.async_query("Plugin", "enumeratePlugins")
        if not isinstance(raw_plugins, list) or not raw_plugins:
            self._partial_failure = True
            return
        self.data["plugin"] = parse_api(
            data={},
            source=raw_plugins,
            key="name",
            vals=[
                {"name": "name"},
                {"name": "installed", "type": "bool", "default": False},
            ],
        )

    # ---------------------------
    #   async_get_network
    # ---------------------------
    async def async_get_network(self) -> None:
        """Get OMV network interfaces status."""
        raw_net = await self.api.async_query("Network", "enumerateDevices")
        if not isinstance(raw_net, list):
            self._partial_failure = True
            return
        # OMV uses placeholder UUID fa4b1c66-ef79-11e5-87a0-0002b3a176b4 for
        # unmanaged interfaces; replace it with devicename so interfaces do not
        # overwrite each other (e.g., wlan0 overwriting end0).
        for iface in raw_net:
            if (
                isinstance(iface, dict)
                and iface.get("uuid") == "fa4b1c66-ef79-11e5-87a0-0002b3a176b4"
                and iface.get("devicename")
            ):
                iface["uuid"] = iface["devicename"]

        prev_network = self.data["network"]
        self.data["network"] = parse_api(
            data={},
            source=raw_net,
            key="uuid",
            vals=[
                {"name": "uuid"},
                {"name": "devicename", "default": "unknown"},
                {"name": "type", "default": "unknown"},
                {"name": "method", "default": "unknown"},
                {"name": "address", "default": "unknown"},
                {"name": "netmask", "default": "unknown"},
                {"name": "gateway", "default": "unknown"},
                {"name": "mtu", "default": 0},
                {"name": "link", "type": "bool", "default": False},
                {"name": "wol", "type": "bool", "default": False},
                {"name": "macaddress", "default": ""},
                {"name": "rx-current", "source": "stats/rx_bytes", "default": 0.0},
                {"name": "tx-current", "source": "stats/tx_bytes", "default": 0.0},
            ],
            ensure_vals=[
                {"name": "rx-previous", "default": 0.0},
                {"name": "tx-previous", "default": 0.0},
                {"name": "rx", "default": 0.0},
                {"name": "tx", "default": 0.0},
            ],
            skip=[
                {"name": "type", "value": "loopback"},
                {"name": "type", "value": "virtual"},
            ],
        )

        for uid, vals in self.data["network"].items():
            prev = prev_network.get(uid)
            if prev:
                vals["tx-previous"] = prev.get("tx-previous", 0.0)
                vals["rx-previous"] = prev.get("rx-previous", 0.0)
            current_tx = vals["tx-current"]
            previous_tx = vals["tx-previous"]
            if not previous_tx:
                previous_tx = current_tx

            delta_tx = max(0, current_tx - previous_tx) * 8
            self.data["network"][uid]["tx"] = round(
                delta_tx / self.option_scan_interval.seconds, 2
            )
            self.data["network"][uid]["tx-previous"] = current_tx

            current_rx = vals["rx-current"]
            previous_rx = vals["rx-previous"]
            if not previous_rx:
                previous_rx = current_rx

            delta_rx = max(0, current_rx - previous_rx) * 8
            self.data["network"][uid]["rx"] = round(
                delta_rx / self.option_scan_interval.seconds, 2
            )
            self.data["network"][uid]["rx-previous"] = current_rx

        # Remember best MAC address for Wake-on-LAN (prefer NIC with wol=True)
        fallback_mac: str | None = None
        for vals in self.data["network"].values():
            mac = str(vals.get("macaddress") or "").strip()
            if len(re.sub(r"[^0-9a-fA-F]", "", mac)) == 12:
                if vals.get("wol"):
                    self.wol_mac = mac
                    break
                if fallback_mac is None:
                    fallback_mac = mac
        else:
            if fallback_mac is not None:
                self.wol_mac = fallback_mac

    # ---------------------------
    #   async_get_kvm
    # ---------------------------
    async def async_get_kvm(self) -> None:
        """Get OMV KVM virtual machines."""
        tmp = await self.api.async_query("Kvm", "getVmList", {"start": 0, "limit": 999})
        if not isinstance(tmp, dict) or not isinstance(tmp.get("data"), list):
            self._partial_failure = True
            return

        self.data["kvm"] = parse_api(
            data={},
            source=tmp["data"],
            key="vmname",
            vals=[
                {"name": "vmname"},
                {"name": "type", "source": "virttype", "default": "unknown"},
                {"name": "memory", "source": "mem", "default": "unknown"},
                {"name": "cpu", "default": "unknown"},
                {"name": "state", "default": "unknown"},
                {"name": "architecture", "source": "arch", "default": "unknown"},
                {"name": "autostart", "default": "unknown"},
                {"name": "vncexists", "type": "bool", "default": False},
                {"name": "spiceexists", "type": "bool", "default": False},
                {"name": "vncport", "default": "unknown"},
                {"name": "snapshots", "source": "snaps", "default": "unknown"},
            ],
        )
        self.full_inventory["kvm"] = dict(self.data["kvm"])
        selected_kvm = self._option_selected(CONF_SELECTED_KVM)
        if selected_kvm:
            self.data["kvm"] = {
                uid: vm
                for uid, vm in self.data["kvm"].items()
                if uid in selected_kvm
            }

    # ---------------------------
    #   async_get_compose
    # ---------------------------
    async def async_get_compose(self) -> None:
        """Get OMV compose containers."""
        tmp = await self.api.async_query(
            "compose", "getContainerList", {"start": 0, "limit": 999}
        )
        if not isinstance(tmp, dict) or not isinstance(tmp.get("data"), list):
            self._partial_failure = True
            return

        self.data["compose"] = parse_api(
            data={},
            source=tmp["data"],
            key="name",
            vals=[
                {"name": "name"},
                {"name": "image", "default": "unknown"},
                {"name": "project", "default": "unknown"},
                {"name": "service", "default": "unknown"},
                {"name": "created", "default": "unknown"},
                {"name": "state", "default": "unknown"},
                {"name": "status", "default": ""},
            ],
        )
        self.full_inventory["compose"] = dict(self.data["compose"])
        selected_compose = self._option_selected(CONF_SELECTED_COMPOSE)
        if selected_compose:
            self.data["compose"] = {
                uid: container
                for uid, container in self.data["compose"].items()
                if uid in selected_compose
            }
        running = 0
        for container in self.data["compose"].values():
            container["health"] = _parse_compose_health(
                str(container.get("status", ""))
            )
            if str(container.get("state", "")).lower() == "running":
                running += 1
        total = len(self.data["compose"])
        self.data["compose_summary"] = {
            "total": total,
            "running": running,
            "stopped": total - running,
        }

    async def async_get_compose_stacks(self) -> None:
        """Get OMV compose files/stacks via compose.getFileList."""
        tmp = await self.api.async_query(
            "compose", "getFileList", {"start": 0, "limit": 999}
        )
        if not isinstance(tmp, dict) or not isinstance(tmp.get("data"), list):
            self._partial_failure = True
            return

        self.data["compose_stack"] = parse_api(
            data={},
            source=tmp["data"],
            key="uuid",
            vals=[
                {"name": "uuid"},
                {"name": "name"},
                {"name": "description", "default": ""},
                {"name": "status", "default": "unknown"},
            ],
        )

    def _k8s_enabled(self) -> bool:
        """Return True only if openmediavault-k8s is installed and k3s is enabled+running."""
        plugin = self.data.get("plugin", {}).get("openmediavault-k8s")
        if not (isinstance(plugin, dict) and plugin.get("installed")):
            return False
        k3s = self.data.get("service", {}).get("k3s")
        return bool(isinstance(k3s, dict) and k3s.get("enabled") and k3s.get("running"))

    async def async_get_k8s_node_cpu(self) -> None:
        """Fetch allocatable node CPU (denominator for workload CPU percentage)."""
        tmp = await self.api.async_query(
            "Kubectl", "getList", {"type": "nodes", "start": 0, "limit": -1}
        )
        if isinstance(tmp, dict) and isinstance(tmp.get("data"), list):
            self._k8s_node_cpu_millicores = parse_node_allocatable_cpu_millicores(
                tmp["data"]
            )

    async def async_get_k8s(self) -> None:
        """Get Kubernetes workloads (Deployment/StatefulSet/DaemonSet) and pod metrics."""
        tmp = await self.api.async_query(
            "Kubectl",
            "getList",
            {
                "type": "deployments,statefulsets,daemonsets,replicasets,pods",
                "start": 0,
                "limit": -1,
            },
        )
        if not isinstance(tmp, dict) or not isinstance(tmp.get("data"), list):
            self._partial_failure = True
            return

        pod_metrics: dict[tuple[str, str], tuple[float, float]] | None = None
        raw_metrics = await self.api.async_query(
            "Kubectl",
            "getList",
            {"type": "podmetrics.metrics.k8s.io", "start": 0, "limit": -1},
        )
        if isinstance(raw_metrics, dict) and isinstance(raw_metrics.get("data"), list):
            pod_metrics = parse_pod_metrics(raw_metrics["data"])

        workloads = build_k8s_workloads(
            tmp["data"], pod_metrics, self._k8s_node_cpu_millicores
        )
        self.full_inventory["k8s"] = dict(workloads)
        selected = self._option_selected(CONF_SELECTED_K8S)
        if selected:
            workloads = {u: w for u, w in workloads.items() if u in selected}
        self.data["k8s"] = workloads
        running = sum(1 for w in workloads.values() if w["state"] == "running")
        self.data["k8s_summary"] = {
            "total": len(workloads),
            "running": running,
            "not_running": len(workloads) - running,
        }

    async def async_recreate_k8s_pods(self, uid: str) -> None:
        """Delete all pods of a workload so Kubernetes recreates them."""
        wl = self.data.get("k8s", {}).get(uid)
        if not self.connected() or not wl or not wl.get("pods"):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        namespace = str(wl.get("namespace", ""))
        pods = [str(p) for p in wl["pods"]]
        if not is_valid_dns1123(namespace) or not all(is_valid_dns1123(p) for p in pods):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        for pod in pods:
            try:
                await self.api.async_query(
                    "Kubectl",
                    "delete",
                    {"type": "pods", "namespace": namespace, "name": pod},
                    timeout=K8S_DELETE_TIMEOUT,
                    disconnect_on_timeout=False,
                )
            except OMVTimeoutError:
                _LOGGER.debug(
                    "Kubectl.delete for pod %s/%s still running on OMV", namespace, pod
                )

    def _raid_rpc_service(self) -> str | None:
        """Return MdMgmt (OMV 7/8 plugin) or RaidMgmt (OMV 5/6 core), or None."""
        md_plugin = self.data.get("plugin", {}).get("openmediavault-md")
        if isinstance(md_plugin, dict) and md_plugin.get("installed"):
            return "MdMgmt"
        if re.match(r"^\s*[56]\.", self.omv_version):
            return "RaidMgmt"
        return None

    async def async_get_raid(self) -> None:
        """Get software RAID (mdadm) arrays via MdMgmt (OMV 7/8) or RaidMgmt (OMV 5/6)."""
        rpc_service = self._raid_rpc_service()
        if rpc_service is None:
            return
        tmp = await self.api.async_query(
            rpc_service, "getList", {"start": 0, "limit": 999}
        )
        source = tmp.get("data") if isinstance(tmp, dict) else tmp
        if not isinstance(source, list):
            self._partial_failure = True
            return

        self.data["raid"] = parse_api(
            data={},
            source=source,
            key="uuid",
            vals=[
                {"name": "uuid"},
                {"name": "devicefile"},
                {"name": "name", "default": "unknown"},
                {"name": "level", "default": "unknown"},
                {"name": "numdevices", "default": 0},
                {"name": "size", "default": 0},
                {"name": "state", "default": "unknown"},
                {"name": "description", "default": ""},
            ],
        )

        # Preserve raw member devices list & convert size + fetch getDetail
        raw_by_uuid = {
            str(item.get("uuid")): item
            for item in source
            if isinstance(item, dict) and item.get("uuid")
        }
        for uid, raid in self.data["raid"].items():
            raw_item = raw_by_uuid.get(uid, {})
            devicefile = str(raid.get("devicefile") or "")
            raid["devicename"] = devicefile.rsplit("/", 1)[-1] or str(
                raid.get("name") or uid
            )
            raid["devices"] = raw_item.get("devices", [])
            try:
                raid["size"] = round(int(raid.get("size", 0)) / 1073741824, 1)
            except (TypeError, ValueError):
                raid["size"] = 0.0

            detail = await self.api.async_query(
                rpc_service, "getDetail", {"devicefile": devicefile}
            )
            detail_text = (
                detail.get("detail", "")
                if isinstance(detail, dict)
                else (detail if isinstance(detail, str) else "")
            )
            raid.update(_parse_raid_detail(detail_text))
            state_lower = str(raid.get("state", "")).lower()
            raid["raid_problem"] = (
                "degraded" in state_lower
                or int(raid.get("failed_devices", 0)) > 0
            )

    # ---------------------------
    #   async_get_cputemp
    # ---------------------------
    async def async_get_cputemp(self) -> None:
        """Get CPU temperature from openmediavault-cputemp plugin."""
        tmp = await self.api.async_query("CpuTemp", "get")
        if not isinstance(tmp, dict) or "cputemp" not in tmp:
            self._partial_failure = True
            return
        try:
            self.data["hwinfo"]["cpuTemp"] = round(float(tmp["cputemp"]), 1)
        except (TypeError, ValueError):
            self._partial_failure = True

    # ---------------------------
    #   async_get_apt
    # ---------------------------
    async def async_get_apt(self) -> None:
        """Get list of upgradeable APT packages."""
        tmp = await self.api.async_query("Apt", "enumerateUpgraded")
        if not isinstance(tmp, list):
            self._partial_failure = True
            return
        self.data["apt"] = [
            {
                "name": pkg.get("name", "unknown"),
                "version": pkg.get("version", ""),
                "oldversion": pkg.get("oldversion", ""),
                "summary": pkg.get("summary", ""),
            }
            for pkg in tmp
            if isinstance(pkg, dict)
        ]
