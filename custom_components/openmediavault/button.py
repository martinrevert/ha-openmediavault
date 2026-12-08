"""OpenMediaVault button platform."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_SSL, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import OMVConfigEntry
from .const import DOMAIN
from .omv_controller import OMVControllerData

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OMVButtonEntityDescription(ButtonEntityDescription):
    """Describes an OpenMediaVault button entity."""

    rpc_method: str


BUTTON_DESCRIPTIONS: tuple[OMVButtonEntityDescription, ...] = (
    OMVButtonEntityDescription(
        key="system_reboot",
        translation_key="system_reboot",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        rpc_method="reboot",
    ),
    OMVButtonEntityDescription(
        key="system_shutdown",
        translation_key="system_shutdown",
        icon="mdi:power",
        entity_category=EntityCategory.CONFIG,
        rpc_method="shutdown",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OMVConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenMediaVault button entities."""
    inst = config_entry.data[CONF_NAME]
    controller = config_entry.runtime_data
    async_add_entities(
        OMVSystemButton(inst, controller, description)
        for description in BUTTON_DESCRIPTIONS
    )


class OMVSystemButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Representation of an OpenMediaVault system action button."""

    entity_description: OMVButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        inst: str,
        controller: OMVControllerData,
        description: OMVButtonEntityDescription,
    ) -> None:
        """Initialize the button entity."""
        super().__init__(controller)
        self.entity_description = description
        self._inst = inst
        self._ctrl = controller
        self._attr_unique_id = f"{inst.lower()}-{description.key}"

    @property
    def available(self) -> bool:
        """Return True if the OpenMediaVault coordinator is available."""
        return super().available and self._ctrl.connected()

    @property
    def device_info(self) -> DeviceInfo:
        """Attach button to the main OpenMediaVault System device."""
        hostname = self._ctrl.data.get("hwinfo", {}).get("hostname", self._inst)
        protocol = (
            "https" if self._ctrl.config_entry.data.get(CONF_SSL, False) else "http"
        )
        return DeviceInfo(
            connections={(DOMAIN, f"{hostname}")},
            identifiers={(DOMAIN, f"{hostname}")},
            name=f"{self._inst} System",
            manufacturer="OpenMediaVault",
            sw_version=f"{self._ctrl.data.get('hwinfo', {}).get('version', 'unknown')}",
            configuration_url=f"{protocol}://{self._ctrl.config_entry.data[CONF_HOST]}",
        )

    async def async_press(self) -> None:
        """Execute the OpenMediaVault system action."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        await self.hass.async_add_executor_job(
            self._ctrl.api.query,
            "System",
            self.entity_description.rpc_method,
            {"delay": 0},
        )
