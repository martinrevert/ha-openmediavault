"""OpenMediaVault native UpdateEntity platform."""

from __future__ import annotations

from homeassistant.components.update import UpdateEntity
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_SSL
from homeassistant.core import HomeAssistant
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

    def __init__(self, inst: str, controller: OMVControllerData) -> None:
        """Initialize the OpenMediaVault update entity."""
        super().__init__(controller)
        self._inst = inst
        self._ctrl = controller
        self._attr_unique_id = f"{inst.lower()}-system_updates"
        controller.active_unique_ids.add(self._attr_unique_id)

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
        """Return latest version string indicating pending package count when updates exist."""
        installed = self.installed_version
        if not installed:
            return None
        hwinfo = self.coordinator.data.get("hwinfo", {})
        if not hwinfo.get("pkgUpdatesAvailable"):
            return installed
        count = int(hwinfo.get("availablePkgUpdates", 0)) or len(
            self.coordinator.data.get("apt", [])
        )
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
        hostname = self.coordinator.data.get("hwinfo", {}).get("hostname", self._inst)
        protocol = (
            "https" if self._ctrl.config_entry.data.get(CONF_SSL, False) else "http"
        )
        target_name = f"{self._ctrl.instance_name} System"
        self._ctrl.device_names[(DOMAIN, f"{hostname}")] = target_name
        return DeviceInfo(
            connections={(DOMAIN, f"{hostname}")},
            identifiers={(DOMAIN, f"{hostname}")},
            name=target_name,
            manufacturer="OpenMediaVault",
            model=self._ctrl.omv_model,
            sw_version=self._ctrl.omv_version,
            configuration_url=f"{protocol}://{self._ctrl.config_entry.data[CONF_HOST]}",
        )
