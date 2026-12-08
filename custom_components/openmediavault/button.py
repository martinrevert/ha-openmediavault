"""OpenMediaVault button platform."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_SSL, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import OMVConfigEntry
from .const import DOMAIN
from .model import build_subdevice_info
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


COMPOSE_BUTTON_DESCRIPTIONS: tuple[OMVButtonEntityDescription, ...] = (
    OMVButtonEntityDescription(
        key="compose_start",
        translation_key="compose_start",
        icon="mdi:play",
        entity_category=EntityCategory.CONFIG,
        rpc_method="start",
    ),
    OMVButtonEntityDescription(
        key="compose_stop",
        translation_key="compose_stop",
        icon="mdi:stop",
        entity_category=EntityCategory.CONFIG,
        rpc_method="stop",
    ),
    OMVButtonEntityDescription(
        key="compose_restart",
        translation_key="compose_restart",
        device_class=ButtonDeviceClass.RESTART,
        icon="mdi:restart",
        entity_category=EntityCategory.CONFIG,
        rpc_method="restart",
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

    registered_compose: dict[str, OMVComposeButton] = {}

    @callback
    def _sync_compose_buttons() -> None:
        new_entities: list[OMVComposeButton] = []
        for uid in controller.data.get("compose", {}):
            for description in COMPOSE_BUTTON_DESCRIPTIONS:
                key = f"{description.key}-{uid}"
                if key not in registered_compose:
                    btn = OMVComposeButton(inst, uid, controller, description)
                    registered_compose[key] = btn
                    new_entities.append(btn)
        if new_entities:
            async_add_entities(new_entities)

    _sync_compose_buttons()
    config_entry.async_on_unload(controller.async_add_listener(_sync_compose_buttons))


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
        controller.active_unique_ids.add(self._attr_unique_id)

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

    async def async_press(self) -> None:
        """Execute the OpenMediaVault system action."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        await self._ctrl.api.async_query(
            "System",
            self.entity_description.rpc_method,
            {"delay": 0},
        )


class OMVComposeButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Control button (start/stop/restart) for an OpenMediaVault Compose container."""

    entity_description: OMVButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        inst: str,
        uid: str,
        controller: OMVControllerData,
        description: OMVButtonEntityDescription,
    ) -> None:
        """Initialize the Docker Compose container button."""
        super().__init__(controller)
        self.entity_description = description
        self._inst = inst
        self._uid = uid
        self._ctrl = controller
        data = controller.data.get("compose", {}).get(uid, {})
        container_name = str(data.get("name", uid))
        self._attr_unique_id = f"{inst.lower()}-{description.key}-{container_name.lower()}"
        self._attr_translation_placeholders = {"name": container_name}
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def available(self) -> bool:
        """Return True if coordinator is available and container exists."""
        return (
            super().available
            and self._ctrl.connected()
            and self._uid in self._ctrl.data.get("compose", {})
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Attach button to the OpenMediaVault Compose device."""
        return build_subdevice_info(self._ctrl, self._inst, "Compose")

    async def async_press(self) -> None:
        """Execute the Docker Compose container lifecycle command."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        container_name = self._ctrl.data.get("compose", {}).get(self._uid, {}).get("name")
        if not container_name:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        await self._ctrl.api.async_query(
            "compose",
            "doContainerCommand",
            {
                "id": container_name,
                "command": self.entity_description.rpc_method,
                "command2": "",
            },
        )
        await self.coordinator.async_request_refresh()
