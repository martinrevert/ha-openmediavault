"""The OpenMediaVault integration."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_SSL
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir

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
    await controller.async_config_entry_first_refresh()

    config_entry.runtime_data = controller

    hostname = str(
        controller.data.get("hwinfo", {}).get("hostname", controller.instance_name)
    )
    protocol = "https" if config_entry.data.get(CONF_SSL, False) else "http"
    system_name = f"{controller.instance_name} System"
    dev_reg = dr.async_get(hass)
    sys_key = hostname
    existing_dev = (
        dev_reg.async_get_device(identifiers={(DOMAIN, hostname)})
        if hasattr(dev_reg, "async_get_device")
        else None
    )
    if (
        existing_dev is not None
        and isinstance(getattr(existing_dev, "config_entries", None), (set, list, tuple))
        and config_entry.entry_id not in existing_dev.config_entries
    ):
        sys_key = f"{hostname}_{config_entry.data.get(CONF_NAME, config_entry.entry_id)}"
    controller.system_identifier = sys_key
    controller.device_names[(DOMAIN, sys_key)] = system_name
    controller.previous_device_names = {
        dev.name
        for dev in dr.async_entries_for_config_entry(dev_reg, config_entry.entry_id)
        if isinstance(getattr(dev, "name", None), str) and dev.name
    }
    system_device = dev_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(DOMAIN, sys_key)},
        identifiers={(DOMAIN, sys_key)},
        name=system_name,
        manufacturer="OpenMediaVault",
        model=controller.omv_model,
        sw_version=controller.omv_version,
        configuration_url=f"{protocol}://{config_entry.data[CONF_HOST]}",
    )
    sys_id = getattr(system_device, "id", None)
    controller.system_device_id = sys_id if isinstance(sys_id, str) else None

    controller.async_migrate_disk_unique_ids()
    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    # Adaptive cleanup: drop entities/devices that no longer exist on this
    # OMV version (e.g. flashmemory after upgrade, removed disks/NICs, ghosts),
    # and propagate the active user-defined name across devices & entities.
    controller.async_cleanup_registries()

    @callback
    def _on_device_registry_updated(event: Event[Any]) -> None:
        """Propagate System device rename across all sibling devices & entities."""
        if event.data.get("action") != "update":
            return
        if "name_by_user" not in event.data.get("changes", {}):
            return
        dev_reg = dr.async_get(hass)
        device = dev_reg.async_get(event.data["device_id"])
        if device is None or config_entry.entry_id not in device.config_entries:
            return
        raw_sys = getattr(controller, "system_identifier", None)
        sys_key = (
            raw_sys
            if isinstance(raw_sys, str) and raw_sys
            else controller.data.get("hwinfo", {}).get("hostname")
        )
        is_system = bool(
            sys_key and (DOMAIN, str(sys_key)) in device.identifiers
        ) or (isinstance(device.name, str) and device.name.endswith(" System"))
        if not is_system or not device.name_by_user:
            return
        new_base = re.sub(
            r"\s+System$", "", device.name_by_user.strip(), flags=re.I
        ).strip()
        if not new_base or new_base == controller.instance_name:
            return
        dev_reg.async_update_device(device.id, name_by_user=None)
        hass.config_entries.async_update_entry(config_entry, title=new_base)

    config_entry.async_on_unload(
        hass.bus.async_listen(
            dr.EVENT_DEVICE_REGISTRY_UPDATED, _on_device_registry_updated
        )
    )
    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_update_listener)
    )

    return True


async def async_unload_entry(hass: HomeAssistant, config_entry: OMVConfigEntry) -> bool:
    """Unload an OpenMediaVault config entry."""
    unload_ok = bool(
        await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS)
    )
    if unload_ok:
        await config_entry.runtime_data.async_reset()

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, config_entry: OMVConfigEntry) -> None:
    """Delete repair issues when the config entry is permanently removed."""
    entry_id = config_entry.entry_id
    issue_registry = ir.async_get(hass)
    for domain, issue_id in list(issue_registry.issues):
        if domain == DOMAIN and issue_id.startswith(f"{entry_id}_"):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: OMVConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow removing stale sub-devices while protecting the active System device."""
    controller = getattr(config_entry, "runtime_data", None)
    if controller is None:
        return True

    raw_sys = getattr(controller, "system_identifier", None)
    sys_key = (
        raw_sys
        if isinstance(raw_sys, str) and raw_sys
        else controller.data.get("hwinfo", {}).get("hostname")
    )
    if sys_key and (DOMAIN, str(sys_key)) in device_entry.identifiers:
        return False

    return True
