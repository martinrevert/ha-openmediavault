"""The OpenMediaVault integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, PLATFORMS
from .omv_controller import OMVControllerData

type OMVConfigEntry = ConfigEntry[OMVControllerData]


async def _async_update_listener(
    hass: HomeAssistant, config_entry: OMVConfigEntry
) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(config_entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, config_entry: OMVConfigEntry) -> bool:
    """Set up OpenMediaVault from a config entry."""
    controller = OMVControllerData(hass, config_entry)
    await controller.async_hwinfo_update()
    await controller.async_update()

    if controller.api.error == "wrong_login":
        await controller.async_reset()
        raise ConfigEntryAuthFailed("Invalid OpenMediaVault credentials")

    if not controller.api.connected() or not controller.data.get("hwinfo"):
        await controller.async_reset()
        raise ConfigEntryNotReady(
            f"Unable to connect to OpenMediaVault at {controller.host}"
        )

    await controller.async_init()
    config_entry.runtime_data = controller

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_update_listener)
    )

    return True


async def async_unload_entry(hass: HomeAssistant, config_entry: OMVConfigEntry) -> bool:
    """Unload an OpenMediaVault config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        config_entry, PLATFORMS
    )
    if unload_ok:
        await config_entry.runtime_data.async_reset()

    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: OMVConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow removing stale sub-devices while protecting the active System device."""
    controller = getattr(config_entry, "runtime_data", None)
    if controller is None:
        return True

    hostname = controller.data.get("hwinfo", {}).get("hostname")
    if hostname and (DOMAIN, str(hostname)) in device_entry.identifiers:
        return False

    return True
