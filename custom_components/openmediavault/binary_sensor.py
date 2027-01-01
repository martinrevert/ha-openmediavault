"""OpenMediaVault binary sensor platform."""
from __future__ import annotations

from logging import getLogger
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .binary_sensor_types import (
    OMVBinarySensorEntityDescription,
    SENSOR_SERVICES,
    SENSOR_TYPES,
)
from .model import OMVEntity, model_async_setup_entry

_LOGGER = getLogger(__name__)

PARALLEL_UPDATES = 0


# ---------------------------
#   async_setup_entry
# ---------------------------
async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: Any,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up device tracker for OpenMediaVault component"""
    dispatcher = {
        "OMVBinarySensor": OMVBinarySensor,
    }
    await model_async_setup_entry(
        hass,
        config_entry,
        async_add_entities,
        SENSOR_SERVICES,
        SENSOR_TYPES,
        dispatcher,
    )


# ---------------------------
#   OMVBinarySensor
# ---------------------------
class OMVBinarySensor(OMVEntity, BinarySensorEntity):
    """Define an OpenMediaVault binary sensor."""

    entity_description: OMVBinarySensorEntityDescription

    @property
    def is_on(self) -> bool | None:
        """Return true if device is on."""
        val = self._data.get(self.entity_description.data_is_on)
        return bool(val) if val is not None else None

    @property
    def icon(self) -> str | None:
        """Return the icon."""
        if self.entity_description.icon_enabled:
            if self._data.get(self.entity_description.data_is_on):
                return str(self.entity_description.icon_enabled)
            return str(self.entity_description.icon_disabled)
        return None
