"""Diagnostics support for OpenMediaVault."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import OMVConfigEntry
from .const import TO_REDACT


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: OMVConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    controller = config_entry.runtime_data
    return {
        "entry": {
            "data": async_redact_data(config_entry.data, TO_REDACT),
            "options": async_redact_data(config_entry.options, TO_REDACT),
        },
        "data": async_redact_data(controller.data, TO_REDACT),
    }
