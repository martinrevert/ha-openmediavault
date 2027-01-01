"""Unit tests for sensors, binary sensors, entity model, config flow, and entry lifecycle."""

from __future__ import annotations

import json
from pathlib import Path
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
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from custom_components.openmediavault import (
    async_remove_config_entry_device,
    async_remove_entry,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.openmediavault.binary_sensor import OMVBinarySensor
from custom_components.openmediavault.binary_sensor_types import (
    SENSOR_TYPES as BINARY_SENSOR_TYPES,
)
from custom_components.openmediavault.button import (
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
    OMVComposeSensor,
    OMVDiskSensor,
    OMVKVMSensor,
    OMVSensor,
    OMVUptimeSensor,
)
from custom_components.openmediavault.sensor_types import SENSOR_TYPES
from custom_components.openmediavault.update import (
    OMVSystemUpdate,
    async_setup_entry as update_async_setup_entry,
)


def _make_ctrl(use_ssl: bool = False) -> MagicMock:
    ctrl = MagicMock()
    ctrl.name = "OMV"
    ctrl.instance_name = "OMV"
    ctrl.device_names = {}
    ctrl.last_update_success = True
    ctrl.connected.return_value = True
    ctrl.option_smart_disable = False
    ctrl.api.async_query = AsyncMock()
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
        "fs": {
            "u1": {
                "uuid": "u1",
                "devicename": "sdb1",
                "percentage": 3,
                "available": 895.2,
                "size": 915.8,
            }
        },
        "network": {},
        "apt": [],
    }
    ctrl.async_request_refresh = AsyncMock()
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
        "OMVComposeSensor": OMVComposeSensor,
    }
    model_update_items("OMV", ctrl, added.extend, sensors, SENSOR_TYPES, dispatcher)
    assert any(e.unique_id == "omv-compose-portainer" for e in added)
    assert any(e.unique_id == "omv-fs_available-u1" for e in added)
    assert any(e.unique_id == "omv-system_cpuUsage" for e in added)


@pytest.mark.asyncio
async def test_uptime_and_kvm_sensor_actions() -> None:
    """OMVUptimeSensor, OMVKVMSensor, and OMVComposeSensor use isolated action methods."""
    ctrl = _make_ctrl()

    uptime = OMVUptimeSensor("OMV", "", ctrl, SENSOR_TYPES["system_uptimeEpoch"])
    await uptime.system_reboot()
    await uptime.system_shutdown()
    assert ctrl.api.async_query.await_count == 2

    # Calling Compose or KVM actions on Uptime (e.g. entity_id: all or area target)
    # must NEVER shut down or reboot the NAS.
    ctrl.api.async_query.reset_mock()
    await uptime.compose_stop()
    await uptime.compose_restart()
    await uptime.kvm_stop()
    ctrl.api.async_query.assert_not_awaited()

    kvm = OMVKVMSensor("OMV", "vm1", ctrl, SENSOR_TYPES["kvm"])
    # Calling Compose or System actions on KVM must be ignored too.
    await kvm.compose_stop()
    await kvm.system_shutdown()
    ctrl.api.async_query.assert_not_awaited()

    ctrl.api.async_query.return_value = {"data": [{"vmname": "vm1", "state": "running"}]}
    await kvm.kvm_stop()
    await kvm.kvm_restart()
    await kvm.kvm_snapshot()

    ctrl.api.async_query.return_value = {"data": [{"vmname": "vm1", "state": "shutoff"}]}
    await kvm.kvm_start()

    with pytest.raises(HomeAssistantError) as err_stop:
        await kvm.kvm_stop()
    assert err_stop.value.translation_key == "vm_not_running"

    ctrl.api.async_query.return_value = {"data": [{"vmname": "vm1", "state": "running"}]}
    with pytest.raises(HomeAssistantError) as err_start:
        await kvm.kvm_start()
    assert err_start.value.translation_key == "vm_not_powered_off"

    # Compose container control actions
    comp = OMVComposeSensor("OMV", "portainer", ctrl, SENSOR_TYPES["compose"])
    ctrl.api.async_query.reset_mock()
    await comp.system_shutdown()
    await comp.kvm_stop()
    ctrl.api.async_query.assert_not_awaited()

    await comp.compose_restart()
    await comp.compose_stop()
    await comp.compose_start()
    ctrl.api.async_query.assert_awaited_with(
        "compose",
        "doContainerCommand",
        {"id": "portainer", "command": "start", "command2": ""},
    )
    assert ctrl.async_request_refresh.await_count == 3

    ctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError) as err_comp:
        await comp.compose_restart()
    assert err_comp.value.translation_key == "not_connected"


@pytest.mark.asyncio
async def test_update_entity_and_zeroconf_discovery() -> None:
    """UpdateEntity exposes OMV version/packages and Zeroconf discovers OMV hosts."""
    ctrl = _make_ctrl(use_ssl=True)
    hass = MagicMock()
    entry = ConfigEntry(
        data={CONF_NAME: "OMV", CONF_HOST: "192.168.1.10:90", CONF_SSL: True}
    )
    entry.runtime_data = ctrl

    added: list[OMVSystemUpdate] = []
    await update_async_setup_entry(hass, entry, added.extend)
    assert len(added) == 1
    upd = added[0]
    assert upd.available is True
    assert upd.installed_version == "8.8.3-1"
    assert upd.latest_version == "8.8.3-1"
    assert upd.release_summary is None
    assert upd.device_info["configuration_url"] == "https://192.168.1.10:90"

    # With pending packages including openmediavault itself
    ctrl.data["hwinfo"]["version"] = "8.11.0-1 (Synchrony)"
    ctrl.data["hwinfo"]["pkgUpdatesAvailable"] = True
    ctrl.data["hwinfo"]["availablePkgUpdates"] = 1
    ctrl.data["apt"] = [{"name": "openmediavault", "version": "8.11.0-3"}]
    assert upd.latest_version == "8.11.0-3 (Synchrony)"

    ctrl.data["hwinfo"]["availablePkgUpdates"] = 2
    ctrl.data["apt"] = [
        {"name": "openmediavault", "version": "8.11.0-3"},
        {"name": "docker-ce", "version": "29.10.2"},
    ]
    assert upd.latest_version == "8.11.0-3 (Synchrony) (+1 pkg)"
    assert "openmediavault (8.11.0-3)" in (upd.release_summary or "")

    # With pending non-OMV packages only
    ctrl.data["hwinfo"]["availablePkgUpdates"] = 1
    ctrl.data["apt"] = [{"name": "docker-ce", "version": "29.10.2"}]
    assert upd.latest_version == "8.11.0-1 (Synchrony) (+1 pkg)"
    assert upd.release_url == "https://192.168.1.10:90/#/system/updatemgmt/updates"
    assert upd.in_progress is False

    # Install updates unattended via Apt.upgrade + auto-apply configDirty
    ctrl.async_wait_bg_task = AsyncMock()
    ctrl.async_apply_config_changes = AsyncMock()
    poll_responses = iter(
        [
            "/tmp/bgstatus123",
            {"configDirty": True},
        ]
    )
    ctrl.api.async_query.side_effect = lambda *_a, **_kw: next(poll_responses)
    await upd.async_install(None, False)
    assert upd.in_progress is False
    ctrl.async_wait_bg_task.assert_awaited_once_with("/tmp/bgstatus123")
    ctrl.async_apply_config_changes.assert_awaited_once()
    ctrl.async_request_refresh.assert_awaited()

    # Apt.upgrade failure raises translatable update_failed
    ctrl.api.async_query.side_effect = None
    ctrl.api.async_query.return_value = None
    with pytest.raises(HomeAssistantError) as err_upd:
        await upd.async_install(None, False)
    assert err_upd.value.translation_key == "update_failed"
    assert upd.in_progress is False

    # Disconnected raises not_connected
    ctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError) as err_disc:
        await upd.async_install(None, False)
    assert err_disc.value.translation_key == "not_connected"
    ctrl.connected.return_value = True

    # Repair flow for config_dirty applies changes and clears issue
    from custom_components.openmediavault.repairs import (
        OMVConfigDirtyRepairFlow,
        async_create_fix_flow,
    )

    flow_repair = await async_create_fix_flow(
        hass, "entry-1_config_dirty", {"entry_id": "entry-1", "name": "OMV8"}
    )
    assert isinstance(flow_repair, OMVConfigDirtyRepairFlow)
    flow_repair.hass = hass
    flow_repair.async_show_form = MagicMock(
        side_effect=lambda **kwargs: {
            "type": "form",
            "errors": kwargs.get("errors"),
            "placeholders": kwargs.get("description_placeholders"),
        }
    )
    flow_repair.async_create_entry = MagicMock(return_value={"type": "create_entry"})
    flow_repair.async_abort = MagicMock(return_value={"type": "abort"})

    hass.config_entries.async_get_entry.return_value = None
    assert (await flow_repair.async_step_init(None))["type"] == "abort"

    hass.config_entries.async_get_entry.return_value = entry
    assert (await flow_repair.async_step_init(None))["type"] == "form"

    ctrl.async_apply_config_changes = AsyncMock(
        side_effect=HomeAssistantError("boom")
    )
    res_generic = await flow_repair.async_step_confirm({})
    assert res_generic["type"] == "form"
    assert res_generic["errors"] == {"base": "apply_failed"}
    assert res_generic["placeholders"]["error_detail"] == ""

    ctrl.api.last_error_body = (
        '{"error":{"message":"Failed to execute command \'export PATH=/bin; '
        'omv-salt deploy run k3s\' with exit code \'1\': failure"}}'
    )
    ctrl.async_apply_config_changes = AsyncMock(
        side_effect=HomeAssistantError(translation_key="command_failed")
    )
    res_cmd = await flow_repair.async_step_confirm({})
    assert res_cmd["type"] == "form"
    assert res_cmd["errors"] == {"base": "apply_command_failed"}
    assert "omv-salt deploy run k3s" in res_cmd["placeholders"]["error_detail"]
    assert "export PATH=" not in res_cmd["placeholders"]["error_detail"]

    from custom_components.openmediavault.repairs import _format_omv_error_detail

    assert _format_omv_error_detail("") == ""
    assert _format_omv_error_detail("   ") == ""
    assert _format_omv_error_detail("plain error").endswith("plain error\n```")
    assert _format_omv_error_detail("x" * 400).endswith("...\n```")

    ctrl.async_apply_config_changes = AsyncMock()
    assert (await flow_repair.async_step_confirm({}))["type"] == "create_entry"
    ctrl.async_apply_config_changes.assert_awaited_once()

    # Repair flow for reboot_required reboots OMV and clears issue
    from custom_components.openmediavault.repairs import OMVRebootRequiredRepairFlow

    flow_reboot = await async_create_fix_flow(
        hass, "entry-1_reboot_required", {"entry_id": "entry-1", "name": "OMV8"}
    )
    assert isinstance(flow_reboot, OMVRebootRequiredRepairFlow)
    flow_reboot.hass = hass
    flow_reboot.async_show_form = MagicMock(return_value={"type": "form"})
    flow_reboot.async_create_entry = MagicMock(return_value={"type": "create_entry"})
    flow_reboot.async_abort = MagicMock(return_value={"type": "abort"})

    hass.config_entries.async_get_entry.return_value = None
    assert (await flow_reboot.async_step_init(None))["type"] == "abort"

    hass.config_entries.async_get_entry.return_value = entry
    assert (await flow_reboot.async_step_init(None))["type"] == "form"

    ctrl.connected.return_value = False
    assert (await flow_reboot.async_step_confirm({}))["type"] == "form"

    ctrl.connected.return_value = True
    ctrl.api.async_query.reset_mock()
    assert (await flow_reboot.async_step_confirm({}))["type"] == "create_entry"
    ctrl.api.async_query.assert_awaited_with("System", "reboot", {"delay": 0})

    fallback_flow = await async_create_fix_flow(hass, "other_issue", None)
    assert not isinstance(fallback_flow, OMVConfigDirtyRepairFlow)

    # Zeroconf discovery flow
    flow = OMVConfigFlow()
    flow.hass = hass
    flow.context = {}
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    flow.async_show_form = MagicMock(return_value={"type": "form"})
    flow.async_create_entry = MagicMock(
        side_effect=lambda title, data: {"type": "create_entry", "title": title, "data": data}
    )

    info = ZeroconfServiceInfo(
        host="192.168.1.50", port=90, hostname="openmediavault.local."
    )
    assert (await flow.async_step_zeroconf(info))["type"] == "form"
    with patch("custom_components.openmediavault.config_flow.OpenMediaVaultAPI") as mock_api:
        mock_api.return_value.async_connect = AsyncMock(return_value=True)
        mock_api.return_value.async_close = AsyncMock()
        res = await flow.async_step_zeroconf_confirm(
            {
                CONF_NAME: "OMV",
                CONF_USERNAME: "admin",
                CONF_PASSWORD: "secret",
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
            }
        )
        assert res["type"] == "create_entry"
        assert res["data"][CONF_HOST] == "192.168.1.50:90"


@pytest.mark.asyncio
async def test_remove_entry_clears_only_entry_repairs() -> None:
    """Permanent config-entry removal deletes only that entry's repair issues."""
    hass = MagicMock()
    entry = ConfigEntry(entry_id="entry-1")
    issue_registry = MagicMock()
    issue_registry.issues = {
        ("openmediavault", "entry-1_reboot_required"): object(),
        ("openmediavault", "entry-1_smart_drive-scsi0"): object(),
        ("openmediavault", "other-entry_cleanup"): object(),
        ("other", "entry-1_other"): object(),
    }
    with (
        patch(
            "custom_components.openmediavault.ir.async_get",
            return_value=issue_registry,
        ),
        patch("custom_components.openmediavault.ir.async_delete_issue") as delete_issue,
    ):
        await async_remove_entry(hass, entry)
    assert {c.args[2] for c in delete_issue.call_args_list} == {
        "entry-1_reboot_required",
        "entry-1_smart_drive-scsi0",
    }


@pytest.mark.asyncio
async def test_button_platform_and_stale_device_removal() -> None:
    """Button platform exposes reboot/shutdown buttons and stale sub-devices can be removed."""
    ctrl = _make_ctrl(use_ssl=True)
    hass = MagicMock()

    entry = ConfigEntry(
        data={CONF_NAME: "OMV", CONF_HOST: "192.168.1.10:90", CONF_SSL: True}
    )
    entry.runtime_data = ctrl

    ctrl.async_wait_bg_task = AsyncMock()
    added: list = []
    await button_async_setup_entry(hass, entry, added.extend)
    assert len(added) == 14
    assert {b.unique_id for b in added} == {
        "omv-system_reboot",
        "omv-system_shutdown",
        "omv-system_standby",
        "omv-system_wol",
        "omv-system_check_updates",
        "omv-compose_prune_images",
        "omv-compose_prune_containers",
        "omv-compose_start-portainer",
        "omv-compose_stop-portainer",
        "omv-compose_restart-portainer",
        "omv-kvm_start-vm1",
        "omv-kvm_stop-vm1",
        "omv-kvm_restart-vm1",
        "omv-kvm_snapshot-vm1",
    }

    reboot_btn = added[0]
    assert reboot_btn.available is True
    assert reboot_btn.device_info["configuration_url"] == "https://192.168.1.10:90"
    await reboot_btn.async_press()
    ctrl.api.async_query.assert_awaited_with("System", "reboot", {"delay": 0})

    standby_btn = next(b for b in added if b.unique_id == "omv-system_standby")
    await standby_btn.async_press()
    ctrl.api.async_query.assert_awaited_with("System", "standby", {"delay": 0})

    check_upd_btn = next(b for b in added if b.unique_id == "omv-system_check_updates")
    ctrl.api.async_query.return_value = "/tmp/bgapt1"
    await check_upd_btn.async_press()
    ctrl.api.async_query.assert_awaited_with("Apt", "update")
    ctrl.async_wait_bg_task.assert_awaited_once_with("/tmp/bgapt1")

    compose_restart_btn = next(
        b for b in added if b.unique_id == "omv-compose_restart-portainer"
    )
    assert compose_restart_btn.available is True
    assert compose_restart_btn._attr_translation_placeholders == {"name": "portainer"}
    await compose_restart_btn.async_press()
    ctrl.api.async_query.assert_awaited_with(
        "compose",
        "doContainerCommand",
        {"id": "portainer", "command": "restart", "command2": ""},
    )

    kvm_start_btn = next(b for b in added if b.unique_id == "omv-kvm_start-vm1")
    assert kvm_start_btn.available is True
    assert kvm_start_btn.device_info["name"] == "OMV KVM"
    await kvm_start_btn.async_press()
    ctrl.api.async_query.assert_awaited_with(
        "Kvm",
        "doCommand",
        {"command": "poweron", "virttype": "qemu", "name": "vm1"},
    )

    kvm_snap_btn = next(b for b in added if b.unique_id == "omv-kvm_snapshot-vm1")
    await kvm_snap_btn.async_press()
    ctrl.api.async_query.assert_awaited_with(
        "Kvm",
        "addSnapshot",
        {"virttype": "qemu", "vmname": "vm1"},
    )

    # Disconnected / missing VM button raises translatable HomeAssistantError
    ctrl.data["kvm"] = {}
    assert kvm_start_btn.available is False
    with pytest.raises(HomeAssistantError):
        await kvm_start_btn.async_press()

    # Disconnected button raises translatable HomeAssistantError
    ctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError) as err_btn:
        await reboot_btn.async_press()
    assert err_btn.value.translation_key == "not_connected"
    with pytest.raises(HomeAssistantError):
        await kvm_start_btn.async_press()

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
    assert res_save["data"] == {
        CONF_SCAN_INTERVAL: 120,
        "storage_scan_interval": 0,
        CONF_SMART_DISABLE: True,
    }

    # With live full_inventory, resource selectors appear and preserve offline saved IDs
    ctrl = MagicMock()
    ctrl.full_inventory = {
        "disk": {"0x1111": {"devicename": "sda", "model": "WDC Red"}},
        "fs": {"fs-1": {"devicename": "sda1", "label": "data"}},
        "compose": {"nginx": {"name": "nginx"}},
        "kvm": {"debian12": {"vmname": "debian12"}},
    }
    entry.runtime_data = ctrl
    entry.options["selected_disks"] = ["offline-disk"]

    captured_schema: dict = {}

    def _capture_form(**kwargs):
        captured_schema["schema"] = kwargs["data_schema"].schema
        return {"type": "form"}

    handler.async_show_form = MagicMock(side_effect=_capture_form)
    await handler.async_step_basic_options(None)
    schema_keys = {str(k) for k in captured_schema["schema"]}
    assert {
        "selected_disks",
        "selected_filesystems",
        "selected_compose",
        "selected_kvm",
    } <= schema_keys

    res_sel = await handler.async_step_basic_options(
        {
            CONF_SCAN_INTERVAL: 60,
            "storage_scan_interval": 1800,
            CONF_SMART_DISABLE: False,
            "selected_disks": ["0x1111"],
            "selected_filesystems": ["fs-1"],
            "selected_compose": ["nginx"],
            "selected_kvm": ["debian12"],
        }
    )
    assert res_sel["data"]["selected_disks"] == ["0x1111"]
    assert res_sel["data"]["selected_compose"] == ["nginx"]
    assert res_sel["data"]["storage_scan_interval"] == 1800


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
        mock_api_cls.return_value.async_connect = AsyncMock(return_value=True)
        mock_api_cls.return_value.async_close = AsyncMock()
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

        # Failed reconfigure preserves user-typed CONF_NAME without mutating input
        flow._async_test_connection = AsyncMock(return_value="cannot_connect")
        bad_input = {
            CONF_NAME: "NewNAS",
            CONF_HOST: "192.168.1.99",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "bad",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        }
        res_rec_err = await flow.async_step_reconfigure(bad_input)
        assert res_rec_err["type"] == "form"
        assert bad_input[CONF_NAME] == "NewNAS"
        flow._async_test_connection = AsyncMock(return_value=None)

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
        ctrl.async_reset = AsyncMock()

        # Wrong login -> ConfigEntryAuthFailed
        ctrl.async_config_entry_first_refresh = AsyncMock(
            side_effect=ConfigEntryAuthFailed("Invalid credentials")
        )
        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)

        # Offline -> ConfigEntryNotReady
        ctrl.async_config_entry_first_refresh = AsyncMock(
            side_effect=ConfigEntryNotReady("Offline")
        )
        with pytest.raises(ConfigEntryNotReady):
            await async_setup_entry(hass, entry)

        # Success + unload
        ctrl.async_config_entry_first_refresh = AsyncMock(return_value=None)
        assert await async_setup_entry(hass, entry) is True
        assert entry.runtime_data is ctrl
        assert await async_unload_entry(hass, entry) is True
        ctrl.async_reset.assert_awaited_once()


def test_i18n_translations_and_entity_keys() -> None:
    """strings.json, en.json, and es.json stay in parity and cover all translation_keys."""
    comp_dir = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "openmediavault"
    )
    strings = json.loads((comp_dir / "strings.json").read_text(encoding="utf-8"))
    en = json.loads(
        (comp_dir / "translations" / "en.json").read_text(encoding="utf-8")
    )
    es = json.loads(
        (comp_dir / "translations" / "es.json").read_text(encoding="utf-8")
    )

    def _resolve_refs(obj: object, root: dict[str, object]) -> object:
        if isinstance(obj, dict):
            return {k: _resolve_refs(v, root) for k, v in obj.items()}
        if (
            isinstance(obj, str)
            and obj.startswith("[%key:component::openmediavault::")
            and obj.endswith("%]")
        ):
            parts = obj[len("[%key:component::openmediavault::") : -2].split("::")
            cur: object = root
            for part in parts:
                assert isinstance(cur, dict)
                cur = cur[part]
            return _resolve_refs(cur, root)
        return obj

    assert _resolve_refs(strings, strings) == en

    def _leaves(obj: dict[str, object], prefix: str = "") -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in obj.items():
            full = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                out.update(_leaves(v, full))
            else:
                assert isinstance(v, str), f"Non-string leaf at {full}"
                out[full] = v
        return out

    import re

    en_leaves = _leaves(en)
    assert set(en_leaves) == set(_leaves(strings))

    translation_files = sorted((comp_dir / "translations").glob("*.json"))
    assert len(translation_files) >= 28
    for lang_file in translation_files:
        lang_data = json.loads(lang_file.read_text(encoding="utf-8"))
        lang_leaves = _leaves(lang_data)
        assert set(en_leaves) == set(lang_leaves), f"Missing/extra keys in {lang_file.name}"
        for key, en_val in en_leaves.items():
            val = lang_leaves[key]
            assert val.strip(), f"Empty translation for {key} in {lang_file.name}"
            assert "[%key:" not in val, f"Unresolved key reference in {lang_file.name}:{key}"
            en_ph = set(re.findall(r"\{[a-z_]+\}", en_val))
            lang_ph = set(re.findall(r"\{[a-z_]+\}", val))
            assert en_ph == lang_ph, (
                f"Placeholder mismatch in {lang_file.name}:{key}: expected {en_ph}, got {lang_ph}"
            )

    for desc in SENSOR_TYPES.values():
        if desc.translation_key:
            assert desc.translation_key in strings["entity"]["sensor"]
            assert desc.translation_key in es["entity"]["sensor"]

    for desc in BINARY_SENSOR_TYPES.values():
        if desc.translation_key:
            assert desc.translation_key in strings["entity"]["binary_sensor"]
            assert desc.translation_key in es["entity"]["binary_sensor"]

    ctrl = _make_ctrl()
    fs_avail = OMVSensor("OMV", "u1", ctrl, SENSOR_TYPES["fs_available"])
    assert fs_avail.entity_description.translation_key == "fs_available"
    assert fs_avail._attr_translation_placeholders == {"name": "sdb1"}
    assert fs_avail.name is None


def test_subdevice_uses_via_device_id_when_supported() -> None:
    """Sub-devices use via_device_id on HA 2026+ and fall back to via_device."""
    from custom_components.openmediavault import model as omv_model

    ctrl = _make_ctrl()
    ctrl.system_device_id = "sys-dev-uuid-123"
    disk = OMVDiskSensor("OMV", "sda", ctrl, SENSOR_TYPES["disk"])

    with patch.object(omv_model, "_SUPPORTS_VIA_DEVICE_ID", True):
        info = disk.device_info
    assert info["via_device_id"] == "sys-dev-uuid-123"
    assert "via_device" not in info

    with patch.object(omv_model, "_SUPPORTS_VIA_DEVICE_ID", False):
        legacy_info = disk.device_info
    assert legacy_info["via_device"] == ("openmediavault", "omv8")
    assert "via_device_id" not in legacy_info


def test_icons_json_matches_strings_and_services() -> None:
    """icons.json is valid JSON and covers all entity translation_keys and services."""
    comp_dir = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "openmediavault"
    )
    strings = json.loads((comp_dir / "strings.json").read_text(encoding="utf-8"))
    icons = json.loads((comp_dir / "icons.json").read_text(encoding="utf-8"))

    for platform, keys in strings["entity"].items():
        assert platform in icons["entity"]
        for key in keys:
            assert key in icons["entity"][platform], (
                f"Missing icon for {platform}.{key}"
            )

    for svc in strings["services"]:
        assert svc in icons["services"], f"Missing icon for service {svc}"

