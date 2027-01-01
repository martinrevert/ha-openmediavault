"""OpenMediaVault switch platform (Docker Compose containers & KVM VMs)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import CONF_NAME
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


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OMVConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenMediaVault switch entities for Compose containers and KVM VMs."""
    inst = config_entry.data[CONF_NAME]
    controller = config_entry.runtime_data

    registered_compose: dict[str, OMVComposeSwitch] = {}
    registered_kvm: dict[str, OMVKVMSwitch] = {}

    @callback
    def _sync_dynamic_switches() -> None:
        new_entities: list[SwitchEntity] = []
        for uid in controller.data.get("compose", {}):
            if uid not in registered_compose:
                sw = OMVComposeSwitch(inst, uid, controller)
                registered_compose[uid] = sw
                new_entities.append(sw)
        for uid in controller.data.get("kvm", {}):
            if uid not in registered_kvm:
                ksw = OMVKVMSwitch(inst, uid, controller)
                registered_kvm[uid] = ksw
                new_entities.append(ksw)
        if new_entities:
            async_add_entities(new_entities)

    _sync_dynamic_switches()
    config_entry.async_on_unload(controller.async_add_listener(_sync_dynamic_switches))


class OMVComposeSwitch(CoordinatorEntity[OMVControllerData], SwitchEntity):
    """Power switch (start/stop) for an OpenMediaVault Compose Docker container."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:docker"

    def __init__(
        self,
        inst: str,
        uid: str,
        controller: OMVControllerData,
    ) -> None:
        """Initialize the Docker Compose container switch."""
        super().__init__(controller)
        self._inst = inst
        self._uid = uid
        self._ctrl = controller
        data = controller.data.get("compose", {}).get(uid, {})
        container_name = str(data.get("name", uid))
        self._attr_name = container_name
        self._attr_unique_id = f"{inst.lower()}-compose_switch-{container_name.lower()}"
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
    def is_on(self) -> bool:
        """Return True when the container is running."""
        data = self._ctrl.data.get("compose", {}).get(self._uid, {})
        return str(data.get("state", "")).lower() == "running"

    @property
    def device_info(self) -> DeviceInfo:
        """Attach switch to the OpenMediaVault Compose device."""
        return build_subdevice_info(self._ctrl, self._inst, "Compose")

    async def _async_command(self, command: str) -> None:
        """Run a start or stop command on the container."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        container_name = (
            self._ctrl.data.get("compose", {}).get(self._uid, {}).get("name")
        )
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
                "command": command,
                "command2": "",
            },
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start the Docker container."""
        await self._async_command("start")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop the Docker container."""
        await self._async_command("stop")


class OMVKVMSwitch(CoordinatorEntity[OMVControllerData], SwitchEntity):
    """Power switch (poweron/poweroff) for an OpenMediaVault KVM virtual machine."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:server"

    def __init__(
        self,
        inst: str,
        uid: str,
        controller: OMVControllerData,
    ) -> None:
        """Initialize the KVM virtual machine switch."""
        super().__init__(controller)
        self._inst = inst
        self._uid = uid
        self._ctrl = controller
        data = controller.data.get("kvm", {}).get(uid, {})
        vm_name = str(data.get("vmname", uid))
        self._attr_name = vm_name
        self._attr_unique_id = f"{inst.lower()}-kvm_switch-{vm_name.lower()}"
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def available(self) -> bool:
        """Return True if coordinator is available and VM exists."""
        return (
            super().available
            and self._ctrl.connected()
            and self._uid in self._ctrl.data.get("kvm", {})
        )

    @property
    def is_on(self) -> bool:
        """Return True when the KVM virtual machine is running."""
        data = self._ctrl.data.get("kvm", {}).get(self._uid, {})
        return str(data.get("state", "")).lower() == "running"

    @property
    def device_info(self) -> DeviceInfo:
        """Attach switch to the OpenMediaVault KVM device."""
        return build_subdevice_info(self._ctrl, self._inst, "KVM")

    async def _async_command(self, command: str) -> None:
        """Run a poweron or poweroff command on the KVM VM."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        vm_data = self._ctrl.data.get("kvm", {}).get(self._uid, {})
        vm_name = vm_data.get("vmname")
        vm_type = vm_data.get("type", "")
        if not vm_name:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        await self._ctrl.api.async_query(
            "Kvm",
            "doCommand",
            {
                "command": command,
                "virttype": f"{vm_type}",
                "name": f"{vm_name}",
            },
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Power on the KVM virtual machine."""
        await self._async_command("poweron")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Power off the KVM virtual machine."""
        await self._async_command("poweroff")
