"""OpenMediaVault native UpdateEntity platform."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_SSL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import OMVConfigEntry
from .const import DOMAIN
from .omv_controller import OMVControllerData

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OMVConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenMediaVault native Update entity."""
    inst = config_entry.data[CONF_NAME]
    controller = config_entry.runtime_data
    async_add_entities([OMVSystemUpdate(inst, controller)])


class OMVSystemUpdate(CoordinatorEntity[OMVControllerData], UpdateEntity):
    """Native Home Assistant Update entity for OpenMediaVault system packages."""

    _attr_has_entity_name = True
    _attr_translation_key = "system_updates"
    _attr_title = "OpenMediaVault"
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    )

    def __init__(self, inst: str, controller: OMVControllerData) -> None:
        """Initialize the OpenMediaVault update entity."""
        super().__init__(controller)
        self._inst = inst
        self._ctrl = controller
        self._in_progress = False
        self._attr_unique_id = f"{inst.lower()}-system_updates"
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def in_progress(self) -> bool:
        """Return True while an OpenMediaVault APT upgrade is running."""
        return self._in_progress

    @property
    def release_url(self) -> str:
        """Return direct URL to OpenMediaVault Update Management."""
        protocol = (
            "https" if self._ctrl.config_entry.data.get(CONF_SSL, False) else "http"
        )
        return f"{protocol}://{self._ctrl.config_entry.data[CONF_HOST]}/#/system/updatemgmt/updates"

    @property
    def available(self) -> bool:
        """Return True if coordinator is available and hwinfo is loaded."""
        return (
            super().available
            and self._ctrl.connected()
            and bool(self.coordinator.data.get("hwinfo"))
        )

    @property
    def installed_version(self) -> str | None:
        """Return currently installed OpenMediaVault version."""
        version = self.coordinator.data.get("hwinfo", {}).get("version")
        return str(version) if version and version != "unknown" else None

    @property
    def latest_version(self) -> str | None:
        """Return latest OMV version (or installed + pending APT package count)."""
        installed = self.installed_version
        if not installed:
            return None
        hwinfo = self.coordinator.data.get("hwinfo", {})
        if not hwinfo.get("pkgUpdatesAvailable"):
            return installed
        packages = self.coordinator.data.get("apt", [])
        count = int(hwinfo.get("availablePkgUpdates", 0)) or len(packages)

        omv_pkg = next(
            (
                pkg
                for pkg in packages
                if isinstance(pkg, dict)
                and pkg.get("name") == "openmediavault"
                and pkg.get("version")
            ),
            None,
        )
        if omv_pkg is not None:
            codename_match = re.search(r"(\s*\([^)]+\))\s*$", installed)
            codename = codename_match.group(1) if codename_match else ""
            target = f"{omv_pkg['version']}{codename}"
            other_count = max(0, count - 1)
            return f"{target} (+{other_count} pkg)" if other_count > 0 else target

        suffix = f"+{count} pkg" if count > 0 else "update available"
        return f"{installed} ({suffix})"

    @property
    def release_summary(self) -> str | None:
        """Return a summary of pending APT packages."""
        hwinfo = self.coordinator.data.get("hwinfo", {})
        if not hwinfo.get("pkgUpdatesAvailable"):
            return None
        packages = self.coordinator.data.get("apt", [])
        if not packages:
            count = int(hwinfo.get("availablePkgUpdates", 0))
            return f"{count} package update(s) available in OpenMediaVault."
        lines = [
            f"- {pkg.get('name', 'unknown')} ({pkg.get('version', '?')})"
            for pkg in packages[:15]
        ]
        if len(packages) > 15:
            lines.append(f"... and {len(packages) - 15} more.")
        return "\n".join(lines)

    @property
    def device_info(self) -> DeviceInfo:
        """Attach update entity to the main OpenMediaVault System device."""
        raw_sys = getattr(self._ctrl, "system_identifier", None)
        sys_key = (
            raw_sys
            if isinstance(raw_sys, str) and raw_sys
            else str(
                self.coordinator.data.get("hwinfo", {}).get("hostname", self._inst)
            )
        )
        protocol = (
            "https" if self._ctrl.config_entry.data.get(CONF_SSL, False) else "http"
        )
        target_name = f"{self._ctrl.instance_name} System"
        self._ctrl.device_names[(DOMAIN, sys_key)] = target_name
        return DeviceInfo(
            connections={(DOMAIN, sys_key)},
            identifiers={(DOMAIN, sys_key)},
            name=target_name,
            manufacturer="OpenMediaVault",
            model=self._ctrl.omv_model,
            sw_version=self._ctrl.omv_version,
            configuration_url=f"{protocol}://{self._ctrl.config_entry.data[CONF_HOST]}",
        )

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install pending APT updates unattended via OpenMediaVault Apt.upgrade."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        if self._in_progress:
            return

        was_dirty = bool(self._ctrl.data.get("hwinfo", {}).get("configDirty"))
        self._in_progress = True
        self.async_write_ha_state()
        try:
            bg_filename = await self._ctrl.api.async_query("Apt", "upgrade")
            if not isinstance(bg_filename, str) or not bg_filename:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="update_failed",
                )

            await self._ctrl.async_wait_bg_task(bg_filename)

            # If OMV was clean before the upgrade and package postinst marked
            # modules dirty, apply those upgrade-induced changes automatically
            # so no intrusive "Pending configuration changes" repair appears.
            if not was_dirty:
                hwinfo = await self._ctrl.api.async_query("System", "getInformation")
                if isinstance(hwinfo, dict) and hwinfo.get("configDirty"):
                    await self._ctrl.async_apply_config_changes()
        finally:
            self._in_progress = False
            self.async_write_ha_state()
            await self.coordinator.async_request_refresh()
