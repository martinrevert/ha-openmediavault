"""Definitions for OMV binary sensor entities."""
from dataclasses import dataclass, field
from typing import Any
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory

from .const import DOMAIN


DEVICE_ATTRIBUTES_SERVICE = [
    "name",
    "enabled",
]


@dataclass(frozen=True, kw_only=True)
class OMVBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Class describing OMV entities."""

    icon_enabled: str = ""
    icon_disabled: str = ""
    ha_group: str = ""
    ha_connection: str = ""
    ha_connection_value: str = ""
    data_path: str = ""
    data_is_on: str = "available"
    data_name: str = ""
    data_uid: str = ""
    data_reference: str = ""
    data_attributes_list: list[str] = field(default_factory=list)
    func: str = "OMVBinarySensor"


SENSOR_TYPES = {
    "system_rebootRequired": OMVBinarySensorEntityDescription(
        key="system_rebootRequired",
        translation_key="reboot_pending",
        icon_enabled="",
        icon_disabled="",
        device_class=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        ha_group="System",
        data_path="hwinfo",
        data_is_on="rebootRequired",
        data_name="",
        data_uid="",
        data_reference="",
    ),
    "system_configDirty": OMVBinarySensorEntityDescription(
        key="system_configDirty",
        translation_key="config_dirty",
        icon_enabled="",
        icon_disabled="",
        device_class=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        ha_group="System",
        data_path="hwinfo",
        data_is_on="configDirty",
        data_name="",
        data_uid="",
        data_reference="",
    ),
    "disk_smart_problem": OMVBinarySensorEntityDescription(
        key="disk_smart_problem",
        translation_key="disk_smart_problem",
        icon_enabled="mdi:harddisk-remove",
        icon_disabled="mdi:harddisk",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        ha_group="Disk",
        data_path="disk",
        data_is_on="smart_problem",
        data_name="devicename",
        data_uid="",
        data_reference="stable_id",
    ),
    "service": OMVBinarySensorEntityDescription(
        key="service",
        translation_key="service",
        icon_enabled="mdi:cog",
        icon_disabled="mdi:cog-off",
        device_class=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        ha_group="Services",
        ha_connection=DOMAIN,
        ha_connection_value="Services",
        data_path="service",
        data_is_on="running",
        data_name="title",
        data_uid="name",
        data_reference="name",
        data_attributes_list=DEVICE_ATTRIBUTES_SERVICE,
    ),
    "raid_problem": OMVBinarySensorEntityDescription(
        key="raid_problem",
        translation_key="raid_problem",
        icon_enabled="mdi:alert-circle",
        icon_disabled="mdi:check-circle",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        ha_group="RAID",
        data_path="raid",
        data_is_on="raid_problem",
        data_name="devicename",
        data_uid="",
        data_reference="uuid",
    ),
    "network_link": OMVBinarySensorEntityDescription(
        key="network_link",
        translation_key="network_link",
        icon_enabled="mdi:ethernet",
        icon_disabled="mdi:ethernet-off",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        ha_group="System",
        data_path="network",
        data_is_on="link",
        data_name="devicename",
        data_uid="",
        data_reference="uuid",
    ),
}

SENSOR_SERVICES: list[Any] = []
