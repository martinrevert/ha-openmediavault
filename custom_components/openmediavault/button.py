"""OpenMediaVault button platform."""

from __future__ import annotations

from dataclasses import dataclass
import re
import socket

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
    rpc_service: str = "System"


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
    OMVButtonEntityDescription(
        key="system_standby",
        translation_key="system_standby",
        icon="mdi:power-sleep",
        entity_category=EntityCategory.CONFIG,
        rpc_method="standby",
    ),
    OMVButtonEntityDescription(
        key="system_check_updates",
        translation_key="system_check_updates",
        icon="mdi:package-up",
        entity_category=EntityCategory.CONFIG,
        rpc_service="Apt",
        rpc_method="update",
    ),
)


KVM_BUTTON_DESCRIPTIONS: tuple[OMVButtonEntityDescription, ...] = (
    OMVButtonEntityDescription(
        key="kvm_start",
        translation_key="kvm_start",
        icon="mdi:play",
        entity_category=EntityCategory.CONFIG,
        rpc_service="Kvm",
        rpc_method="poweron",
    ),
    OMVButtonEntityDescription(
        key="kvm_stop",
        translation_key="kvm_stop",
        icon="mdi:stop",
        entity_category=EntityCategory.CONFIG,
        rpc_service="Kvm",
        rpc_method="poweroff",
    ),
    OMVButtonEntityDescription(
        key="kvm_restart",
        translation_key="kvm_restart",
        device_class=ButtonDeviceClass.RESTART,
        icon="mdi:restart",
        entity_category=EntityCategory.CONFIG,
        rpc_service="Kvm",
        rpc_method="reboot",
    ),
    OMVButtonEntityDescription(
        key="kvm_snapshot",
        translation_key="kvm_snapshot",
        icon="mdi:camera-burst",
        entity_category=EntityCategory.CONFIG,
        rpc_service="Kvm",
        rpc_method="addSnapshot",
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

COMPOSE_STACK_BUTTON_DESCRIPTIONS: tuple[OMVButtonEntityDescription, ...] = (
    OMVButtonEntityDescription(
        key="compose_stack_pull",
        translation_key="compose_stack_pull",
        icon="mdi:cloud-download",
        entity_category=EntityCategory.CONFIG,
        rpc_method="pull",
    ),
    OMVButtonEntityDescription(
        key="compose_stack_up",
        translation_key="compose_stack_up",
        icon="mdi:arrow-up-bold-box-outline",
        entity_category=EntityCategory.CONFIG,
        rpc_method="up -d",
    ),
    OMVButtonEntityDescription(
        key="compose_stack_down",
        translation_key="compose_stack_down",
        icon="mdi:arrow-down-bold-box-outline",
        entity_category=EntityCategory.CONFIG,
        rpc_method="down",
    ),
)

COMPOSE_PRUNE_BUTTON_DESCRIPTIONS: tuple[OMVButtonEntityDescription, ...] = (
    OMVButtonEntityDescription(
        key="compose_prune_images",
        translation_key="compose_prune_images",
        icon="mdi:broom",
        entity_category=EntityCategory.CONFIG,
        rpc_service="compose",
        rpc_method="image prune",
    ),
    OMVButtonEntityDescription(
        key="compose_prune_containers",
        translation_key="compose_prune_containers",
        icon="mdi:delete-sweep-outline",
        entity_category=EntityCategory.CONFIG,
        rpc_service="compose",
        rpc_method="container prune",
    ),
)


def _send_wol_packet(mac_address: str) -> None:
    """Broadcast a Wake-on-LAN magic packet for the given MAC address."""
    mac_hex = re.sub(r"[^0-9a-fA-F]", "", mac_address)
    if len(mac_hex) != 12:
        raise ValueError(f"Invalid MAC address: {mac_address}")
    payload = b"\xff" * 6 + bytes.fromhex(mac_hex) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(payload, ("255.255.255.255", 9))


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OMVConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenMediaVault button entities."""
    inst = config_entry.data[CONF_NAME]
    controller = config_entry.runtime_data
    system_buttons: list[ButtonEntity] = [
        OMVSystemButton(inst, controller, description)
        for description in BUTTON_DESCRIPTIONS
    ]
    system_buttons.append(OMVWakeOnLANButton(inst, controller))
    async_add_entities(system_buttons)

    registered_compose: dict[str, OMVComposeButton] = {}
    registered_compose_stack: dict[str, OMVComposeStackButton] = {}
    registered_compose_prune: dict[str, OMVComposePruneButton] = {}
    registered_k8s: dict[str, OMVK8sRecreateButton] = {}
    registered_kvm: dict[str, OMVKVMButton] = {}

    @callback
    def _sync_dynamic_buttons() -> None:
        new_entities: list[ButtonEntity] = []
        compose_installed = bool(
            controller.data.get("plugin", {})
            .get("openmediavault-compose", {})
            .get("installed")
        )
        if compose_installed or controller.data.get("compose"):
            for description in COMPOSE_PRUNE_BUTTON_DESCRIPTIONS:
                if description.key not in registered_compose_prune:
                    pbtn = OMVComposePruneButton(inst, controller, description)
                    registered_compose_prune[description.key] = pbtn
                    new_entities.append(pbtn)
        for uid in controller.data.get("compose", {}):
            for description in COMPOSE_BUTTON_DESCRIPTIONS:
                key = f"{description.key}-{uid}"
                if key not in registered_compose:
                    btn = OMVComposeButton(inst, uid, controller, description)
                    registered_compose[key] = btn
                    new_entities.append(btn)
        for uid in controller.data.get("compose_stack", {}):
            for description in COMPOSE_STACK_BUTTON_DESCRIPTIONS:
                key = f"{description.key}-{uid}"
                if key not in registered_compose_stack:
                    sbtn = OMVComposeStackButton(inst, uid, controller, description)
                    registered_compose_stack[key] = sbtn
                    new_entities.append(sbtn)
        for uid in controller.data.get("k8s", {}):
            if uid not in registered_k8s:
                k8s_btn = OMVK8sRecreateButton(inst, uid, controller)
                registered_k8s[uid] = k8s_btn
                new_entities.append(k8s_btn)
        for uid in controller.data.get("kvm", {}):
            for description in KVM_BUTTON_DESCRIPTIONS:
                key = f"{description.key}-{uid}"
                if key not in registered_kvm:
                    kbtn = OMVKVMButton(inst, uid, controller, description)
                    registered_kvm[key] = kbtn
                    new_entities.append(kbtn)
        if new_entities:
            async_add_entities(new_entities)

    _sync_dynamic_buttons()
    config_entry.async_on_unload(controller.async_add_listener(_sync_dynamic_buttons))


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
        raw_sys = getattr(self._ctrl, "system_identifier", None)
        sys_key = (
            raw_sys
            if isinstance(raw_sys, str) and raw_sys
            else str(self._ctrl.data.get("hwinfo", {}).get("hostname", self._inst))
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

    async def async_press(self) -> None:
        """Execute the OpenMediaVault system action."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        if self.entity_description.rpc_service == "Apt":
            bg_filename = await self._ctrl.api.async_query(
                "Apt", self.entity_description.rpc_method
            )
            if isinstance(bg_filename, str) and bg_filename:
                await self._ctrl.async_wait_bg_task(bg_filename)
            await self.coordinator.async_request_refresh()
            return
        await self._ctrl.api.async_query(
            self.entity_description.rpc_service,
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


class OMVK8sRecreateButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Recreate all pods of a Kubernetes workload (Kubernetes restarts them)."""

    _attr_has_entity_name = True
    _attr_translation_key = "k8s_recreate_pods"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, inst: str, uid: str, controller: OMVControllerData) -> None:
        """Initialize the Kubernetes Recreate pods button."""
        super().__init__(controller)
        self._inst = inst
        self._uid = uid
        self._ctrl = controller
        wl = controller.data.get("k8s", {}).get(uid, {})
        display_name = str(wl.get("display_name", uid))
        self._attr_unique_id = f"{inst.lower()}-k8s_recreate_pods-{uid.lower()}"
        self._attr_translation_placeholders = {"name": display_name}
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def available(self) -> bool:
        """Return True when connected and the workload has pods to delete."""
        wl = self._ctrl.data.get("k8s", {}).get(self._uid, {})
        return bool(super().available and self._ctrl.connected() and wl.get("pods"))

    @property
    def device_info(self) -> DeviceInfo:
        """Attach button to the OpenMediaVault Kubernetes device."""
        return build_subdevice_info(self._ctrl, self._inst, "Kubernetes")

    async def async_press(self) -> None:
        """Delete the workload pods."""
        await self._ctrl.async_recreate_k8s_pods(self._uid)
        await self.coordinator.async_request_refresh()


class OMVKVMButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Control button (start/stop/restart/snapshot) for an OpenMediaVault KVM VM."""

    entity_description: OMVButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        inst: str,
        uid: str,
        controller: OMVControllerData,
        description: OMVButtonEntityDescription,
    ) -> None:
        """Initialize the KVM virtual machine button."""
        super().__init__(controller)
        self.entity_description = description
        self._inst = inst
        self._uid = uid
        self._ctrl = controller
        data = controller.data.get("kvm", {}).get(uid, {})
        vm_name = str(data.get("vmname", uid))
        self._attr_unique_id = f"{inst.lower()}-{description.key}-{vm_name.lower()}"
        self._attr_translation_placeholders = {"name": vm_name}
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
    def device_info(self) -> DeviceInfo:
        """Attach button to the OpenMediaVault KVM device."""
        return build_subdevice_info(self._ctrl, self._inst, "KVM")

    async def async_press(self) -> None:
        """Execute the KVM virtual machine action."""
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
        if self.entity_description.rpc_method == "addSnapshot":
            await self._ctrl.api.async_query(
                "Kvm",
                "addSnapshot",
                {"virttype": f"{vm_type}", "vmname": f"{vm_name}"},
            )
        else:
            await self._ctrl.api.async_query(
                "Kvm",
                "doCommand",
                {
                    "command": self.entity_description.rpc_method,
                    "virttype": f"{vm_type}",
                    "name": f"{vm_name}",
                },
            )
        await self.coordinator.async_request_refresh()


class OMVComposeStackButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Stack-level button (pull/up/down) for an OpenMediaVault Compose file."""

    entity_description: OMVButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        inst: str,
        uid: str,
        controller: OMVControllerData,
        description: OMVButtonEntityDescription,
    ) -> None:
        """Initialize the Docker Compose stack button."""
        super().__init__(controller)
        self.entity_description = description
        self._inst = inst
        self._uid = uid
        self._ctrl = controller
        data = controller.data.get("compose_stack", {}).get(uid, {})
        stack_name = str(data.get("name", uid))
        self._attr_unique_id = f"{inst.lower()}-{description.key}-{stack_name.lower()}"
        self._attr_translation_placeholders = {"name": stack_name}
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def available(self) -> bool:
        """Return True if coordinator is available and stack exists."""
        return (
            super().available
            and self._ctrl.connected()
            and self._uid in self._ctrl.data.get("compose_stack", {})
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Attach button to the OpenMediaVault Compose device."""
        return build_subdevice_info(self._ctrl, self._inst, "Compose")

    async def async_press(self) -> None:
        """Execute a stack-level Compose command (pull / up -d / down)."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        if self._uid not in self._ctrl.data.get("compose_stack", {}):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        bg_filename = await self._ctrl.api.async_query(
            "compose",
            "doCommand",
            {
                "uuid": self._uid,
                "command": self.entity_description.rpc_method,
                "command2": "",
            },
        )
        if isinstance(bg_filename, str) and bg_filename:
            await self._ctrl.async_wait_bg_task(bg_filename)
        await self.coordinator.async_request_refresh()


class OMVWakeOnLANButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Wake-on-LAN button for waking an offline/standby OpenMediaVault server."""

    _attr_has_entity_name = True
    _attr_translation_key = "system_wol"
    _attr_icon = "mdi:lan-connect"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, inst: str, controller: OMVControllerData) -> None:
        """Initialize the Wake-on-LAN button."""
        super().__init__(controller)
        self._inst = inst
        self._ctrl = controller
        self._attr_unique_id = f"{inst.lower()}-system_wol"
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def available(self) -> bool:
        """Remain available even when OMV is offline as long as a MAC is known."""
        wol_mac = getattr(self._ctrl, "wol_mac", None)
        return isinstance(wol_mac, str) and bool(wol_mac)

    @property
    def device_info(self) -> DeviceInfo:
        """Attach button to the main OpenMediaVault System device."""
        raw_sys = getattr(self._ctrl, "system_identifier", None)
        sys_key = (
            raw_sys
            if isinstance(raw_sys, str) and raw_sys
            else str(self._ctrl.data.get("hwinfo", {}).get("hostname", self._inst))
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

    async def async_press(self) -> None:
        """Send a Wake-on-LAN magic packet to the server's MAC address."""
        wol_mac = getattr(self._ctrl, "wol_mac", None)
        if not isinstance(wol_mac, str) or not wol_mac:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        await self.hass.async_add_executor_job(_send_wol_packet, wol_mac)


class OMVComposePruneButton(CoordinatorEntity[OMVControllerData], ButtonEntity):
    """Prune unused Docker images or containers via openmediavault-compose."""

    entity_description: OMVButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        inst: str,
        controller: OMVControllerData,
        description: OMVButtonEntityDescription,
    ) -> None:
        """Initialize the Docker Compose prune button."""
        super().__init__(controller)
        self.entity_description = description
        self._inst = inst
        self._ctrl = controller
        self._attr_unique_id = f"{inst.lower()}-{description.key}"
        controller.active_unique_ids.add(self._attr_unique_id)

    @property
    def available(self) -> bool:
        """Return True when the coordinator is connected."""
        return super().available and self._ctrl.connected()

    @property
    def device_info(self) -> DeviceInfo:
        """Attach button to the OpenMediaVault Compose device."""
        return build_subdevice_info(self._ctrl, self._inst, "Compose")

    async def async_press(self) -> None:
        """Execute compose.doPrune and wait for the background job."""
        if not self._ctrl.connected():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_connected",
            )
        bg_filename = await self._ctrl.api.async_query(
            "compose",
            "doPrune",
            {"command": self.entity_description.rpc_method},
        )
        if isinstance(bg_filename, str) and bg_filename:
            await self._ctrl.async_wait_bg_task(bg_filename)
        await self.coordinator.async_request_refresh()
