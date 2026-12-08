"""Unit tests for sensors, binary sensors, entity model, config flow, and entry lifecycle."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.device_registry import DeviceEntry

from custom_components.openmediavault import (
    async_remove_config_entry_device,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.openmediavault.binary_sensor import OMVBinarySensor
from custom_components.openmediavault.binary_sensor_types import (
    SENSOR_TYPES as BINARY_SENSOR_TYPES,
)
from custom_components.openmediavault.button import (
    OMVSystemButton,
    async_setup_entry as button_async_setup_entry,
)
from custom_components.openmediavault.config_flow import (
    OMVConfigFlow,
    OMVOptionsFlowHandler,
)
from custom_components.openmediavault.const import (
    CONF_SCAN_INTERVAL,
    CONF_SMART_DISABLE,
)
from custom_components.openmediavault.model import model_update_items
from custom_components.openmediavault.sensor import (
    OMVDiskSensor,
    OMVKVMSensor,
    OMVSensor,
    OMVUptimeSensor,
)
from custom_components.openmediavault.sensor_types import SENSOR_TYPES


def _make_ctrl(use_ssl: bool = False) -> MagicMock:
    ctrl = MagicMock()
    ctrl.name = "OMV"
    ctrl.connected.return_value = True
    ctrl.option_smart_disable = False
    ctrl.config_entry = ConfigEntry(
        data={CONF_HOST: "192.168.1.10:90", CONF_SSL: use_ssl}
    )
    ctrl.data = {
        "hwinfo": {
            "hostname": "omv8",
            "version": "8.8.3-1",
            "cpuUsage": 12.5,
            "memUsage": 42.0,
            "loadAverage_1": 0.2,
            "pkgUpdatesAvailable": False,
            "rebootRequired": False,
            "configDirty": False,
        },
        "disk": {
            "sda": {
                "devicename": "sda",
                "temperature": 35,
                "model": "SSD",
                "Reallocated_Sector_Ct": "0",
            }
        },
        "service": {
            "ssh": {"name": "ssh", "title": "SSH", "enabled": True, "running": True}
        },
        "compose": {
            "portainer": {
                "name": "portainer",
                "state": "running",
                "image": "portainer/portainer-ce:latest",
            }
        },
        "kvm": {
            "vm1": {"vmname": "vm1", "type": "qemu", "state": "running"},
        },
        "fs": {},
        "network": {},
    }
    return ctrl


def test_sensor_and_disk_entities_and_device_info() -> None:
    """OMVSensor and OMVDiskSensor expose native_value, unique_id, and HTTPS device_info."""
    ctrl = _make_ctrl(use_ssl=True)
    cpu = OMVSensor("OMV", "", ctrl, SENSOR_TYPES["system_cpuUsage"])
    assert cpu.entity_description.translation_key == "cpu_load"
    assert cpu.name is None
    assert cpu.unique_id == "omv-system_cpuUsage"
    assert cpu.native_value == 12.5
    assert cpu.available is True
    assert cpu.device_info["configuration_url"] == "https://192.168.1.10:90"
    assert cpu.extra_state_attributes["loadaverage_1"] == 0.2

    disk = OMVDiskSensor("OMV", "sda", ctrl, SENSOR_TYPES["disk"])
    assert disk.name == "sda"
    assert disk.unique_id == "omv-disk-sda"
    assert disk.native_value == 35
    assert disk.extra_state_attributes["reallocated_sector_ct"] == "0"
    assert disk.device_info["via_device"] == ("openmediavault", "omv8")


def test_binary_sensor_is_on_and_icon() -> None:
    """OMVBinarySensor reports is_on and dynamic enabled/disabled icons."""
    ctrl = _make_ctrl()
    svc = OMVBinarySensor("OMV", "ssh", ctrl, BINARY_SENSOR_TYPES["service"])
    assert svc.is_on is True
    assert svc.icon == "mdi:cog"

    ctrl.data["service"]["ssh"]["running"] = False
    assert svc.is_on is False
    assert svc.icon == "mdi:cog-off"


def test_model_update_items_registers_compose_and_system_entities() -> None:
    """model_update_items discovers dynamic entities and updates existing ones."""
    ctrl = _make_ctrl()
    added: list = []
    sensors: dict = {}
    dispatcher = {
        "OMVSensor": OMVSensor,
        "OMVDiskSensor": OMVDiskSensor,
        "OMVUptimeSensor": OMVUptimeSensor,
        "OMVKVMSensor": OMVKVMSensor,
    }
    model_update_items("OMV", ctrl, lambda ents, _: added.extend(ents), sensors, SENSOR_TYPES, dispatcher)
    assert any(e.unique_id == "omv-compose-portainer" for e in added)
    assert any(e.unique_id == "omv-system_cpuUsage" for e in added)


@pytest.mark.asyncio
async def test_uptime_and_kvm_sensor_actions() -> None:
    """OMVUptimeSensor and OMVKVMSensor invoke OMV RPC actions safely."""
    ctrl = _make_ctrl()
    hass = MagicMock()

    async def _run(func, *args):
        return func(*args)

    hass.async_add_executor_job.side_effect = _run

    uptime = OMVUptimeSensor("OMV", "", ctrl, SENSOR_TYPES["system_uptimeEpoch"])
    uptime.hass = hass
    await uptime.restart()
    await uptime.stop()
    assert ctrl.api.query.call_count == 2

    kvm = OMVKVMSensor("OMV", "vm1", ctrl, SENSOR_TYPES["kvm"])
    kvm.hass = hass
    ctrl.api.query.return_value = {"data": [{"vmname": "vm1", "state": "running"}]}
    await kvm.stop()
    await kvm.restart()
    await kvm.snapshot()

    ctrl.api.query.return_value = {"data": [{"vmname": "vm1", "state": "shutoff"}]}
    await kvm.start()

    # Translatable HomeAssistantError when VM is in wrong state
    with pytest.raises(HomeAssistantError) as err_stop:
        await kvm.stop()
    assert err_stop.value.translation_key == "vm_not_running"

    ctrl.api.query.return_value = {"data": [{"vmname": "vm1", "state": "running"}]}
    with pytest.raises(HomeAssistantError) as err_start:
        await kvm.start()
    assert err_start.value.translation_key == "vm_not_powered_off"


@pytest.mark.asyncio
async def test_button_platform_and_stale_device_removal() -> None:
    """Button platform exposes reboot/shutdown buttons and stale sub-devices can be removed."""
    ctrl = _make_ctrl(use_ssl=True)
    hass = MagicMock()

    async def _run(func, *args):
        return func(*args)

    hass.async_add_executor_job.side_effect = _run

    entry = ConfigEntry(data={CONF_NAME: "OMV", CONF_HOST: "192.168.1.10:90", CONF_SSL: True})
    entry.runtime_data = ctrl

    added: list[OMVSystemButton] = []
    await button_async_setup_entry(hass, entry, added.extend)
    assert len(added) == 2
    assert {b.unique_id for b in added} == {"omv-system_reboot", "omv-system_shutdown"}

    reboot_btn = added[0]
    reboot_btn.hass = hass
    assert reboot_btn.available is True
    assert reboot_btn.device_info["configuration_url"] == "https://192.168.1.10:90"
    await reboot_btn.async_press()
    ctrl.api.query.assert_called_with("System", "reboot", {"delay": 0})

    # Disconnected button raises translatable HomeAssistantError
    ctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError) as err_btn:
        await reboot_btn.async_press()
    assert err_btn.value.translation_key == "not_connected"

    # Stale sub-device removal allowed; active System device protected
    sys_dev = DeviceEntry(identifiers={("openmediavault", "omv8")})
    stale_dev = DeviceEntry(identifiers={("openmediavault", "old-disk")})
    assert await async_remove_config_entry_device(hass, entry, sys_dev) is False
    assert await async_remove_config_entry_device(hass, entry, stale_dev) is True


def test_options_flow_does_not_set_readonly_config_entry() -> None:
    """OMVOptionsFlowHandler works with HA 2025.12+ read-only config_entry property."""
    entry = ConfigEntry(options={CONF_SCAN_INTERVAL: 60, CONF_SMART_DISABLE: False})
    handler = OMVConfigFlow.async_get_options_flow(entry)
    assert isinstance(handler, OMVOptionsFlowHandler)


@pytest.mark.asyncio
async def test_options_flow_steps() -> None:
    """OMVOptionsFlowHandler renders form and persists updated options."""
    entry = ConfigEntry(options={CONF_SCAN_INTERVAL: 60, CONF_SMART_DISABLE: False})
    handler = OMVOptionsFlowHandler()
    handler._config_entry = entry
    handler.async_show_form = MagicMock(return_value={"type": "form"})
    handler.async_create_entry = MagicMock(
        side_effect=lambda title, data: {"type": "create_entry", "data": data}
    )

    res_form = await handler.async_step_init(None)
    assert res_form["type"] == "form"

    res_save = await handler.async_step_basic_options(
        {CONF_SCAN_INTERVAL: 120, CONF_SMART_DISABLE: True}
    )
    assert res_save["data"] == {CONF_SCAN_INTERVAL: 120, CONF_SMART_DISABLE: True}


@pytest.mark.asyncio
async def test_config_flow_user_reconfigure_and_reauth() -> None:
    """ConfigFlow supports user setup, reconfigure, and reauth steps."""
    hass = MagicMock()

    async def _run(func, *args):
        return func(*args)

    hass.async_add_executor_job.side_effect = _run
    hass.config_entries.async_entries.return_value = []

    flow = OMVConfigFlow()
    flow.hass = hass
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    flow.async_show_form = MagicMock(return_value={"type": "form"})
    flow.async_create_entry = MagicMock(
        side_effect=lambda title, data: {"type": "create_entry", "title": title, "data": data}
    )
    flow.async_update_reload_and_abort = MagicMock(
        side_effect=lambda entry, data_updates: {"type": "abort", "updates": data_updates}
    )

    # Initial empty form
    assert (await flow.async_step_user(None))["type"] == "form"

    user_input = {
        CONF_NAME: "OMV",
        CONF_HOST: "192.168.1.10:90",
        CONF_USERNAME: "admin",
        CONF_PASSWORD: "secret",
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
    }
    with patch("custom_components.openmediavault.config_flow.OpenMediaVaultAPI") as mock_api_cls:
        mock_api_cls.return_value.connect.return_value = True
        res = await flow.async_step_user(user_input)
        assert res["type"] == "create_entry"
        assert res["title"] == "OMV"

        entry = ConfigEntry(data=user_input)
        flow._get_reconfigure_entry = MagicMock(return_value=entry)
        res_rec = await flow.async_step_reconfigure(
            {
                CONF_HOST: "192.168.1.20:90",
                CONF_USERNAME: "admin",
                CONF_PASSWORD: "new",
                CONF_SSL: True,
                CONF_VERIFY_SSL: False,
            }
        )
        assert res_rec["type"] == "abort"

        flow._get_reauth_entry = MagicMock(return_value=entry)
        assert (await flow.async_step_reauth(entry.data))["type"] == "form"
        res_reauth = await flow.async_step_reauth_confirm(
            {CONF_USERNAME: "admin", CONF_PASSWORD: "new"}
        )
        assert res_reauth["type"] == "abort"


@pytest.mark.asyncio
async def test_setup_entry_auth_failed_and_not_ready() -> None:
    """async_setup_entry raises ConfigEntryAuthFailed on wrong_login and ConfigEntryNotReady on offline."""
    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    entry = ConfigEntry(
        entry_id="e1",
        data={
            CONF_NAME: "OMV",
            CONF_HOST: "192.168.1.10",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "bad",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )

    with patch("custom_components.openmediavault.OMVControllerData") as mock_cls:
        ctrl = mock_cls.return_value
        ctrl.host = "192.168.1.10"
        ctrl.async_hwinfo_update = AsyncMock()
        ctrl.async_update = AsyncMock()
        ctrl.async_reset = AsyncMock()
        ctrl.async_init = AsyncMock()

        # Wrong login -> ConfigEntryAuthFailed
        ctrl.api.error = "wrong_login"
        ctrl.api.connected.return_value = False
        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)

        # Offline -> ConfigEntryNotReady
        ctrl.api.error = "cannot_connect"
        ctrl.data = {}
        with pytest.raises(ConfigEntryNotReady):
            await async_setup_entry(hass, entry)

        # Success + unload
        ctrl.api.error = None
        ctrl.api.connected.return_value = True
        ctrl.data = {"hwinfo": {"hostname": "omv8"}}
        assert await async_setup_entry(hass, entry) is True
        assert entry.runtime_data is ctrl
        assert await async_unload_entry(hass, entry) is True
