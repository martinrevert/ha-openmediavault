"""OMV HA shared entity model."""

from __future__ import annotations

import inspect
from logging import getLogger
from typing import Any, cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ATTRIBUTION, CONF_HOST, CONF_NAME, CONF_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, DOMAIN
from .helper import format_attribute
from .omv_controller import OMVControllerData

_LOGGER = getLogger(__name__)


def _supports_via_device_id() -> bool:
    """Return True if HA's DeviceRegistry supports via_device_id (HA 2026+)."""
    try:
        return (
            "via_device_id"
            in inspect.signature(dr.DeviceRegistry.async_get_or_create).parameters
        )
    except (AttributeError, TypeError, ValueError):
        return False


_SUPPORTS_VIA_DEVICE_ID = _supports_via_device_id()


# ---------------------------
#   model_async_setup_entry
# ---------------------------
async def model_async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    sensor_services: list[Any],
    sensor_types: dict[str, Any],
    dispatcher: dict[str, Any],
) -> None:
    """Set up OpenMediaVault entities and dynamically register new ones on refresh."""
    inst = config_entry.data[CONF_NAME]
    omv_controller: OMVControllerData = config_entry.runtime_data
    sensors: dict[str, Any] = {}

    platform = entity_platform.async_get_current_platform()
    for tmp in sensor_services:
        platform.async_register_entity_service(tmp[0], tmp[1], tmp[2])

    @callback
    def update_controller() -> None:
        """Discover any new dynamic entities on coordinator refresh."""
        model_update_items(
            inst,
            omv_controller,
            async_add_entities,
            sensors,
            sensor_types,
            dispatcher,
        )

    config_entry.async_on_unload(omv_controller.async_add_listener(update_controller))
    update_controller()


# ---------------------------
#   model_update_items
# ---------------------------
def model_update_items(
    inst: str,
    omv_controller: OMVControllerData,
    async_add_entities: AddEntitiesCallback,
    sensors: dict[str, Any],
    sensor_types: dict[str, Any],
    dispatcher: dict[str, Any],
) -> None:
    """Create entities for newly discovered items in coordinator data."""

    def _register_entity(
        _sensors: dict[str, Any], _item_id: str, _uid: str, _uid_sensor: Any
    ) -> Any:
        if _item_id in _sensors:
            return None

        _LOGGER.debug("Registering entity %s", _item_id)
        return dispatcher[_uid_sensor.func](
            inst=inst,
            uid=_uid,
            omv_controller=omv_controller,
            entity_description=_uid_sensor,
        )

    new_sensors = []
    for sensor, uid_sensor in sensor_types.items():
        if not uid_sensor.data_reference:
            path_data = omv_controller.data.get(uid_sensor.data_path, {})
            if hasattr(uid_sensor, "data_attribute"):
                if (
                    uid_sensor.data_attribute not in path_data
                    or path_data[uid_sensor.data_attribute] == "unknown"
                ):
                    continue
            elif hasattr(uid_sensor, "data_is_on"):
                if (
                    uid_sensor.data_is_on not in path_data
                    or path_data[uid_sensor.data_is_on] == "unknown"
                ):
                    continue

            item_id = f"{inst}-{sensor}"
            if tmp := _register_entity(sensors, item_id, "", uid_sensor):
                sensors[item_id] = tmp
                new_sensors.append(sensors[item_id])
        else:
            uid_data = omv_controller.data.get(uid_sensor.data_path, {})
            for uid in uid_data:
                if (
                    uid_sensor.key == "disk_smart_problem"
                    and uid_data[uid].get("smart_supported") is False
                ):
                    continue
                item_id = (
                    f"{inst}-{sensor}-{str(uid_data[uid].get(uid_sensor.data_reference, uid)).lower()}"
                )
                if tmp := _register_entity(sensors, item_id, uid, uid_sensor):
                    sensors[item_id] = tmp
                    new_sensors.append(sensors[item_id])

    if new_sensors:
        async_add_entities(new_sensors)


# ---------------------------
#   OMVEntity
# ---------------------------
class OMVEntity(CoordinatorEntity[OMVControllerData]):
    """Define base OpenMediaVault entity backed by DataUpdateCoordinator."""

    entity_description: Any
    _attr_has_entity_name = True

    def __init__(
        self,
        inst: str,
        uid: str,
        omv_controller: OMVControllerData,
        entity_description: Any,
    ) -> None:
        """Initialize entity."""
        super().__init__(omv_controller)
        self.entity_description = entity_description
        self._inst = inst
        self._ctrl = omv_controller
        self._attr_extra_state_attributes = {ATTR_ATTRIBUTION: ATTRIBUTION}
        self._uid = uid

        data = self._data
        if self._uid:
            if self.entity_description.translation_key:
                self._attr_translation_placeholders = {
                    "name": str(data[self.entity_description.data_name])
                }
            elif self.entity_description.name:
                self._attr_name = (
                    f"{data[self.entity_description.data_name]} "
                    f"{self.entity_description.name}"
                )
            else:
                self._attr_name = f"{data[self.entity_description.data_name]}"
            self._attr_unique_id = (
                f"{self._inst.lower()}-{self.entity_description.key}-"
                f"{str(data.get(self.entity_description.data_reference, self._uid)).lower()}"
            )
        else:
            if (
                not self.entity_description.translation_key
                and self.entity_description.name
            ):
                self._attr_name = f"{self.entity_description.name}"
            self._attr_unique_id = f"{self._inst.lower()}-{self.entity_description.key}"
        self._ctrl.active_unique_ids.add(self._attr_unique_id)

    @property
    def _data(self) -> dict[str, Any]:
        """Return live data dictionary for this entity from the coordinator."""
        path_data = self.coordinator.data.get(self.entity_description.data_path, {})
        if self._uid:
            return cast(dict[str, Any], path_data.get(self._uid, {}))
        return cast(dict[str, Any], path_data)

    @property
    def available(self) -> bool:
        """Return True if coordinator is available and entity data is present."""
        if not super().available or not self._ctrl.connected():
            return False
        path_data = self.coordinator.data.get(self.entity_description.data_path, {})
        if self._uid:
            return self._uid in path_data
        return bool(path_data)

    @property
    def device_info(self) -> DeviceInfo:
        """Return a description for device registry."""
        dev_connection = DOMAIN
        dev_connection_value = f"{self._inst}_{self.entity_description.ha_group}"
        dev_group = self.entity_description.ha_group
        raw_sys = getattr(self._ctrl, "system_identifier", None)
        sys_key = (
            raw_sys
            if isinstance(raw_sys, str) and raw_sys
            else self._ctrl.data.get("hwinfo", {}).get("hostname", self._inst)
        )

        if self.entity_description.ha_group == "System":
            dev_connection_value = str(sys_key)

        if self.entity_description.ha_group.startswith("data__"):
            dev_group = self.entity_description.ha_group[6:]
            if dev_group in self._data:
                dev_group = self._data[dev_group]
                dev_connection_value = f"{self._inst}_{dev_group}"

        if self.entity_description.ha_connection:
            dev_connection = self.entity_description.ha_connection

        if self.entity_description.ha_connection_value:
            dev_connection_value = self.entity_description.ha_connection_value
            if dev_connection_value.startswith("data__"):
                dev_connection_value = dev_connection_value[6:]
                dev_connection_value = self._data.get(
                    dev_connection_value, dev_connection_value
                )

        target_name = f"{self._ctrl.instance_name} {dev_group}"
        self._ctrl.device_names[(dev_connection, f"{dev_connection_value}")] = (
            target_name
        )

        if self.entity_description.ha_group == "System":
            protocol = (
                "https" if self._ctrl.config_entry.data.get(CONF_SSL, False) else "http"
            )
            return DeviceInfo(
                connections={(dev_connection, f"{dev_connection_value}")},
                identifiers={(dev_connection, f"{dev_connection_value}")},
                name=target_name,
                manufacturer="OpenMediaVault",
                model=self._ctrl.omv_model,
                sw_version=self._ctrl.omv_version,
                configuration_url=f"{protocol}://{self._ctrl.config_entry.data[CONF_HOST]}",
            )

        return build_subdevice_info(
            self._ctrl,
            self._inst,
            dev_group,
            dev_connection=dev_connection,
            dev_connection_value=dev_connection_value,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        attributes = dict(super().extra_state_attributes or {})
        data = self._data
        for variable in self.entity_description.data_attributes_list:
            if variable in data:
                attributes[format_attribute(variable)] = data[variable]

        return attributes

    def _ignore_unsupported_action(self, action: str) -> None:
        """Ignore an entity action invoked on an incompatible sensor kind."""
        _LOGGER.warning(
            "Ignoring unsupported action %s on %s",
            action,
            getattr(self, "entity_id", None) or self._attr_unique_id,
        )

    async def system_reboot(self) -> None:
        """Ignore system_reboot on non-system entities."""
        self._ignore_unsupported_action("system_reboot")

    async def system_shutdown(self) -> None:
        """Ignore system_shutdown on non-system entities."""
        self._ignore_unsupported_action("system_shutdown")

    async def kvm_start(self) -> None:
        """Ignore kvm_start on non-KVM entities."""
        self._ignore_unsupported_action("kvm_start")

    async def kvm_stop(self) -> None:
        """Ignore kvm_stop on non-KVM entities."""
        self._ignore_unsupported_action("kvm_stop")

    async def kvm_restart(self) -> None:
        """Ignore kvm_restart on non-KVM entities."""
        self._ignore_unsupported_action("kvm_restart")

    async def kvm_snapshot(self) -> None:
        """Ignore kvm_snapshot on non-KVM entities."""
        self._ignore_unsupported_action("kvm_snapshot")

    async def compose_start(self) -> None:
        """Ignore compose_start on non-Compose entities."""
        self._ignore_unsupported_action("compose_start")

    async def compose_stop(self) -> None:
        """Ignore compose_stop on non-Compose entities."""
        self._ignore_unsupported_action("compose_stop")

    async def compose_restart(self) -> None:
        """Ignore compose_restart on non-Compose entities."""
        self._ignore_unsupported_action("compose_restart")


def build_subdevice_info(
    ctrl: OMVControllerData,
    inst: str,
    dev_group: str,
    dev_connection: str = DOMAIN,
    dev_connection_value: str | None = None,
) -> DeviceInfo:
    """Build DeviceInfo for a child device linked to the System device."""
    conn_val = dev_connection_value or f"{inst}_{dev_group}"
    target_name = f"{ctrl.instance_name} {dev_group}"
    ctrl.device_names[(dev_connection, conn_val)] = target_name
    raw_sys = getattr(ctrl, "system_identifier", None)
    sys_key = (
        raw_sys
        if isinstance(raw_sys, str) and raw_sys
        else ctrl.data.get("hwinfo", {}).get("hostname", inst)
    )

    sys_dev_id = getattr(ctrl, "system_device_id", None)
    if _SUPPORTS_VIA_DEVICE_ID and isinstance(sys_dev_id, str) and sys_dev_id:
        return DeviceInfo(
            connections={(dev_connection, conn_val)},
            name=target_name,
            manufacturer="OpenMediaVault",
            model=ctrl.omv_model,
            sw_version=ctrl.omv_version,
            via_device_id=sys_dev_id,  # type: ignore[typeddict-unknown-key]
        )

    return DeviceInfo(
        connections={(dev_connection, conn_val)},
        name=target_name,
        manufacturer="OpenMediaVault",
        model=ctrl.omv_model,
        sw_version=ctrl.omv_version,
        via_device=(DOMAIN, f"{sys_key}"),
    )
