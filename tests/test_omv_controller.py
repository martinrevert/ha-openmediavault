"""Async unit tests for OMVControllerData across OMV 5, 6, 7, and 8 payloads."""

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
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.openmediavault import omv_controller as oc
from custom_components.openmediavault.const import (
    CONF_SCAN_INTERVAL,
    CONF_SMART_DISABLE,
)
from custom_components.openmediavault.omv_controller import (
    OMVControllerData,
    utc_from_timestamp,
)


def _make_controller(smart_disable: bool = False) -> OMVControllerData:
    hass = MagicMock()
    entry = ConfigEntry(
        entry_id="entry-1",
        data={
            CONF_NAME: "OMV",
            CONF_HOST: "192.168.1.10:90",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
        options={
            CONF_SCAN_INTERVAL: 60,
            CONF_SMART_DISABLE: smart_disable,
        },
    )
    ctrl = OMVControllerData(hass, entry)
    ctrl.api = MagicMock()
    ctrl.api.connected.return_value = True
    ctrl.api.has_reconnected.return_value = False
    ctrl.api.async_connect = AsyncMock(return_value=True)
    ctrl.api.async_close = AsyncMock()
    ctrl.api.async_query = AsyncMock()
    return ctrl


@pytest.mark.parametrize(
    ("omv_version", "uptime_val", "cpu_field"),
    [
        ("5.6.26-1", "1 days 02 hours 03 minutes 04 seconds", "cpuUsage"),
        ("6.9.16-1", 3600, "cpuUsage"),
        ("7.7.24-7", 7200, "cpuUtilization"),
        ("8.8.3-1", 10800, "cpuUtilization"),
    ],
)
@pytest.mark.asyncio
async def test_get_hwinfo_versions(
    omv_version: str, uptime_val: str | int, cpu_field: str
) -> None:
    """System.getInformation parses cpuUsage (OMV 5/6) and cpuUtilization (OMV 7/8)."""
    ctrl = _make_controller()
    ctrl.api.async_query.return_value = {
        "hostname": "omv-nas",
        "version": omv_version,
        cpu_field: 23.4,
        "memTotal": 4000000000,
        "memUsed": 1000000000,
        "uptime": uptime_val,
        "configDirty": False,
        "rebootRequired": True,
        "availablePkgUpdates": 3,
        "loadAverage": {"1min": 0.5, "5min": 0.4, "15min": 0.3},
    }

    await ctrl.async_get_hwinfo()
    hw = ctrl.data["hwinfo"]
    assert hw["hostname"] == "omv-nas"
    assert hw["version"] == omv_version
    assert hw["cpuUsage"] == 23.4
    assert hw["memUsage"] == 25.0
    assert hw["rebootRequired"] is True
    assert hw["pkgUpdatesAvailable"] is True
    assert hw["loadAverage_1"] == 0.5
    assert hw["uptimeEpoch"].tzinfo is not None


@pytest.mark.asyncio
async def test_get_disk_and_smart_handles_usb_500() -> None:
    """async_get_smart skips unsupported devices and tolerates None (HTTP 500) on USB."""
    ctrl = _make_controller()
    ctrl.api.async_query.return_value = [
        {
            "devicename": "sda",
            "canonicaldevicefile": "/dev/sda",
            "size": 500107862016,
            "vendor": "Samsung",
            "model": "SSD",
            "description": "SSD",
            "serialnumber": "S123",
            "wwn": "0x5002538",
            "israid": False,
            "isroot": True,
            "isreadonly": False,
        },
        {
            "devicename": "sdb",
            "canonicaldevicefile": "/dev/sdb",
            "size": 1000204886016,
            "vendor": "USB",
            "model": "USB HDD",
            "description": "USB",
            "serialnumber": "U999",
            "wwn": "0x50014ee",
            "israid": False,
            "isroot": False,
            "isreadonly": False,
        },
        {
            "devicename": "mmcblk0",
            "canonicaldevicefile": "/dev/mmcblk0",
            "size": 32000000000,
            "wwn": "0x123",
        },
    ]
    await ctrl.async_get_disk()
    assert "0x5002538" in ctrl.data["disk"]
    assert "0x50014ee" in ctrl.data["disk"]

    async def _smart_query(service, method, params=None):
        if method == "getList":
            return {"data": [{"devicename": "sda", "temperature": 38}]}
        if method == "getAttributes":
            if params["devicefile"] == "/dev/sdb":
                return None  # Simulates HTTP 500 on USB drive
            return [
                {
                    "attrname": "Reallocated_Sector_Ct",
                    "threshold": 10,
                    "rawvalue": "0 (0)",
                },
            ]
        return None

    ctrl.api.async_query.side_effect = _smart_query
    await ctrl.async_get_smart()
    assert ctrl.data["disk"]["0x5002538"]["temperature"] == 38
    assert ctrl.data["disk"]["0x5002538"]["Reallocated_Sector_Ct"] == "0"


@pytest.mark.asyncio
async def test_get_fs_converts_gb_and_skips_swap() -> None:
    """async_get_fs converts bytes to GB, strips mapper/, and skips swap/iso9660."""
    ctrl = _make_controller()
    ctrl.api.async_query.return_value = [
        {
            "uuid": "uuid-1",
            "devicename": "mapper/vg0-root",
            "type": "ext4",
            "mounted": True,
            "size": 10737418240,
            "available": 5368709120,
            "percentage": 50,
        },
        {
            "uuid": "uuid-swap",
            "devicename": "sda3",
            "type": "swap",
            "mounted": True,
            "size": 2147483648,
            "available": 0,
            "percentage": 0,
        },
    ]

    await ctrl.async_get_fs()
    assert "uuid-1" in ctrl.data["fs"]
    assert "uuid-swap" not in ctrl.data["fs"]
    assert ctrl.data["fs"]["uuid-1"]["devicename"] == "vg0-root"
    assert ctrl.data["fs"]["uuid-1"]["size"] == 10.0
    assert ctrl.data["fs"]["uuid-1"]["available"] == 5.0

    # When a removable USB filesystem disappears, it must be removed from data
    # (becoming unavailable) instead of being divided again to 0.0 GB.
    ctrl.api.async_query.return_value = []
    await ctrl.async_get_fs()
    assert "uuid-1" not in ctrl.data["fs"]


@pytest.mark.asyncio
async def test_get_service_network_kvm_compose_and_none_safety() -> None:
    """Services, network rates, KVM, and Compose parse cleanly and handle None."""
    ctrl = _make_controller()

    ctrl.api.async_query.return_value = {
        "data": [{"name": "ssh", "title": "SSH", "enabled": True, "running": True}]
    }
    await ctrl.async_get_service()
    assert ctrl.data["service"]["ssh"]["running"] is True

    ctrl.api.async_query.return_value = None
    await ctrl.async_get_service()

    ctrl.api.async_query.return_value = [
        {
            "uuid": "fa4b1c66-ef79-11e5-87a0-0002b3a176b4",
            "devicename": "end0",
            "type": "ethernet",
            "link": True,
            "stats": {"rx_bytes": 1000.0, "tx_bytes": 500.0},
        },
        {
            "uuid": "fa4b1c66-ef79-11e5-87a0-0002b3a176b4",
            "devicename": "wlan0",
            "type": "wifi",
            "link": False,
            "stats": {"rx_bytes": 0.0, "tx_bytes": 0.0},
        },
        {"uuid": "fa4b1c66-ef79-11e5-87a0-0002b3a176b4", "devicename": "veth1", "type": "virtual"},
        {"uuid": "net-lo", "devicename": "lo", "type": "loopback"},
    ]
    await ctrl.async_get_network()
    assert "end0" in ctrl.data["network"]
    assert "wlan0" in ctrl.data["network"]
    assert "veth1" not in ctrl.data["network"]
    assert "net-lo" not in ctrl.data["network"]

    ctrl.api.async_query.return_value = {
        "data": [
            {
                "name": "portainer",
                "image": "portainer/portainer-ce:latest",
                "project": "portainer",
                "service": "portainer",
                "state": "running",
            }
        ]
    }
    await ctrl.async_get_compose()
    assert ctrl.data["compose"]["portainer"]["state"] == "running"

    ctrl.api.async_query.return_value = None
    await ctrl.async_get_compose()
    await ctrl.async_get_kvm()


@pytest.mark.asyncio
async def test_async_reset_closes_api() -> None:
    """async_reset closes the underlying aiohttp session cleanly."""
    ctrl = _make_controller(smart_disable=True)
    assert await ctrl.async_reset() is True
    ctrl.api.async_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_async_reset_preserves_repair_issues() -> None:
    """Unloading must not delete repair issues or discard ignored state."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"rebootRequired": True, "configDirty": True}
    ctrl.data["disk"] = {
        "drive-scsi0": {"devicename": "sda", "smart_problem": True}
    }
    ctrl.data["raid"] = {"md0": {"devicename": "md0", "raid_problem": True}}
    with patch.object(oc.ir, "async_delete_issue") as delete_issue:
        assert await ctrl.async_reset() is True
    delete_issue.assert_not_called()
    ctrl.api.async_close.assert_awaited_once()


def test_sync_repairs_creates_and_clears_issues() -> None:
    """Repairs are created while active and cleared when conditions resolve."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"rebootRequired": True, "configDirty": True}
    ctrl.data["disk"] = {"sda": {"devicename": "sda", "smart_problem": True}}
    ctrl.data["raid"] = {"md0": {"devicename": "md0", "raid_problem": True}}
    issue_ids = {
        "entry-1_reboot_required",
        "entry-1_config_dirty",
        "entry-1_smart_sda",
        "entry-1_raid_md0",
    }
    with (
        patch.object(oc.ir, "async_create_issue") as create_issue,
        patch.object(oc.ir, "async_delete_issue") as delete_issue,
    ):
        ctrl._sync_repairs()
        assert {c.args[2] for c in create_issue.call_args_list} == issue_ids
        delete_issue.assert_not_called()

        ctrl.data["hwinfo"] = {"rebootRequired": False, "configDirty": False}
        ctrl.data["disk"]["sda"]["smart_problem"] = False
        ctrl.data["raid"]["md0"]["raid_problem"] = False
        ctrl._sync_repairs()
        assert {c.args[2] for c in delete_issue.call_args_list} == issue_ids


@pytest.mark.asyncio
async def test_coordinator_auto_recovers_after_omv_reboot() -> None:
    """OMV going offline during reboot raises UpdateFailed and auto-recovers on next poll."""
    ctrl = _make_controller(smart_disable=True)

    # 1. OMV is offline/rebooting -> UpdateFailed
    ctrl.api.connected.return_value = False
    ctrl.api.async_connect.return_value = False
    ctrl.api.error = "no_respose"
    with pytest.raises(UpdateFailed):
        await ctrl._async_update_data()

    # 2. Wrong credentials during poll -> ConfigEntryAuthFailed
    ctrl.api.error = "wrong_login"
    with pytest.raises(ConfigEntryAuthFailed):
        await ctrl._async_update_data()

    # 3. OMV comes back online -> full parallel refresh
    async def _connect_ok() -> bool:
        ctrl.api.connected.return_value = True
        ctrl.api.has_reconnected.return_value = True
        ctrl.api.error = None
        return True

    async def _query(service, method, params=None):
        if service == "System" and method == "getInformation":
            return {
                "hostname": "omv8",
                "version": "8.8.3-1",
                "cpuUsage": 10.0,
                "memTotal": 4000000000,
                "memUsed": 1000000000,
                "uptime": 120,
                "configDirty": False,
                "rebootRequired": False,
                "availablePkgUpdates": 0,
            }
        if service == "Plugin":
            return [{"name": "openmediavault-compose", "installed": True}]
        if service in ("DiskMgmt", "FileSystemMgmt", "Network"):
            return []
        if service == "Services":
            return {"data": []}
        if service == "compose":
            return {"data": [{"name": "portainer", "state": "running"}]}
        return None

    ctrl.api.async_connect.side_effect = _connect_ok
    ctrl.api.async_query.side_effect = _query

    data = await ctrl._async_update_data()
    assert data["hwinfo"]["hostname"] == "omv8"
    assert data["compose"]["portainer"]["state"] == "running"


@pytest.mark.asyncio
async def test_cputemp_apt_smart_problem_and_repairs() -> None:
    """Test CpuTemp, Apt pending packages, SMART health alert, and Repair Issues."""
    ctrl = _make_controller()
    ctrl.api.async_query.return_value = {"cputemp": 57.939}
    await ctrl.async_get_cputemp()
    assert ctrl.data["hwinfo"]["cpuTemp"] == 57.9

    ctrl.api.async_query.return_value = [
        {"name": "openmediavault", "version": "8.8.4-1", "oldversion": "8.8.3-1", "summary": "OMV"}
    ]
    await ctrl.async_get_apt()
    assert len(ctrl.data["apt"]) == 1
    assert ctrl.data["apt"][0]["name"] == "openmediavault"

    # SMART problem detection & repair issues
    ctrl.data["hwinfo"]["rebootRequired"] = True
    ctrl.data["hwinfo"]["configDirty"] = True
    ctrl.data["disk"] = {
        "sda": {
            "devicename": "sda",
            "canonicaldevicefile": "/dev/sda",
            "wwn": "0x1",
            "overallstatus": "BAD_SECTOR",
            "smart_problem": True,
        }
    }
    ctrl._sync_repairs()

    # Clear all issues when healthy
    ctrl.data["hwinfo"]["rebootRequired"] = False
    ctrl.data["hwinfo"]["configDirty"] = False
    ctrl.data["disk"]["sda"]["smart_problem"] = False
    ctrl._sync_repairs()


def test_utc_from_timestamp() -> None:
    """utc_from_timestamp returns timezone-aware UTC datetime without pytz."""
    dt = utc_from_timestamp(1700000000)
    assert dt.tzinfo is not None
    assert dt.year == 2023


@pytest.mark.asyncio
async def test_smart_healthy_statuses_do_not_false_positive() -> None:
    """OMV 8 overallstatus PASSED/OK/HEALTHY must not trigger smart_problem."""
    ctrl = _make_controller()
    ctrl.data["disk"] = {
        "w1": {
            "devicename": "sdc",
            "canonicaldevicefile": "/dev/sdc",
            "wwn": "",
            "Reallocated_Sector_Ct": 0,
        }
    }
    for healthy in ("GOOD", "PASSED", "OK", "HEALTHY"):
        ctrl.api.async_query.return_value = {
            "data": [{"devicename": "sdc", "temperature": 33, "overallstatus": healthy}]
        }
        await ctrl.async_get_smart()
        assert ctrl.data["disk"]["w1"]["smart_problem"] is False


@pytest.mark.asyncio
async def test_smart_respects_per_device_monitor_flag() -> None:
    """monitor=false suppresses SMART problems while physical disks still alert."""
    ctrl = _make_controller()
    ctrl.data["disk"] = {
        "drive-scsi0": {
            "devicename": "sda",
            "canonicaldevicefile": "/dev/sda",
            "wwn": "",
        },
        "0x5000": {
            "devicename": "sdb",
            "canonicaldevicefile": "/dev/sdb",
            "wwn": "0x5000",
        },
        "0x6000": {
            "devicename": "sdc",
            "canonicaldevicefile": "/dev/sdc",
            "wwn": "",
        },
        "0x7000": {
            "devicename": "sdd",
            "canonicaldevicefile": "/dev/sdd",
            "wwn": "0x7000",
        },
    }

    async def _smart_query(service: str, method: str, params=None):
        if method == "getList":
            return {
                "data": [
                    {
                        "devicename": "sda",
                        "temperature": 0,
                        "overallstatus": "BAD_STATUS",
                        "monitor": False,
                    },
                    {
                        "devicename": "sdb",
                        "temperature": 33,
                        "overallstatus": "BAD_SECTOR",
                        "monitor": True,
                    },
                    {
                        "devicename": "sdc",
                        "temperature": 0,
                        "overallstatus": "BAD_STATUS",
                    },
                    {
                        "devicename": "sdd",
                        "temperature": 34,
                        "overallstatus": "GOOD",
                        "monitor": False,
                    },
                ]
            }
        if method == "getAttributes":
            return [
                {
                    "attrname": "Reallocated_Sector_Ct",
                    "threshold": 10,
                    "rawvalue": "5",
                }
            ]
        return None

    ctrl.api.async_query.side_effect = _smart_query
    await ctrl.async_get_smart()

    assert ctrl.data["disk"]["drive-scsi0"]["monitor"] is False
    assert ctrl.data["disk"]["drive-scsi0"]["smart_problem"] is False
    assert ctrl.data["disk"]["0x5000"]["monitor"] is True
    assert ctrl.data["disk"]["0x5000"]["smart_problem"] is True
    assert ctrl.data["disk"]["0x6000"]["monitor"] is True
    assert ctrl.data["disk"]["0x6000"]["smart_problem"] is True
    assert ctrl.data["disk"]["0x7000"]["monitor"] is False
    assert ctrl.data["disk"]["0x7000"]["smart_problem"] is False


@pytest.mark.asyncio
async def test_partial_failure_flag_set_on_all_failed_or_malformed_rpcs() -> None:
    """Every failed or malformed RPC sets _partial_failure so orphan cleanup is skipped."""
    # 1. Plugin.enumeratePlugins returning None or empty list
    for bad_plugins in (None, []):
        ctrl = _make_controller()
        ctrl.api.async_query.return_value = bad_plugins
        await ctrl.async_get_plugin()
        assert ctrl._partial_failure is True

    # 2. CpuTemp.get returning None, missing key, or non-numeric value
    for bad_cputemp in (None, {}, {"cputemp": "invalid"}):
        ctrl = _make_controller()
        ctrl.api.async_query.return_value = bad_cputemp
        await ctrl.async_get_cputemp()
        assert ctrl._partial_failure is True

    # 3. Kvm.getVmList and compose.getContainerList returning dict without 'data'
    for bad_payload in (None, {}, {"total": 0}, {"data": "not-a-list"}):
        ctrl_kvm = _make_controller()
        ctrl_kvm.api.async_query.return_value = bad_payload
        await ctrl_kvm.async_get_kvm()
        assert ctrl_kvm._partial_failure is True

        ctrl_comp = _make_controller()
        ctrl_comp.api.async_query.return_value = bad_payload
        await ctrl_comp.async_get_compose()
        assert ctrl_comp._partial_failure is True

    # 4. hwinfo, network, service, smart, raid, apt returning None / malformed
    for method_name in (
        "async_get_hwinfo",
        "async_get_network",
        "async_get_service",
        "async_get_smart",
        "async_get_apt",
    ):
        ctrl = _make_controller()
        ctrl.api.async_query.return_value = None
        await getattr(ctrl, method_name)()
        assert ctrl._partial_failure is True, f"{method_name} did not set _partial_failure"


@pytest.mark.asyncio
async def test_apply_config_changes_and_bg_task_wait() -> None:
    """async_apply_config_changes calls Config.applyChangesBg and waits for Exec.isRunning."""
    from homeassistant.exceptions import HomeAssistantError

    ctrl = _make_controller()
    responses = iter(
        [
            "/tmp/bgapply1",
            {"running": True, "filename": "/tmp/bgapply1"},
            {"running": False, "filename": "/tmp/bgapply1"},
        ]
    )
    ctrl.api.async_query.side_effect = lambda *_a, **_kw: next(responses)
    with patch("custom_components.openmediavault.omv_controller.asyncio.sleep", new=AsyncMock()):
        await ctrl.async_apply_config_changes()

    # Timeout raises update_failed
    with pytest.raises(HomeAssistantError) as err_to:
        await ctrl.async_wait_bg_task("/tmp/bgapply_to", timeout=0.0)
    assert err_to.value.translation_key == "update_failed"

    # If bg status drops because nginx/omv-engined restarted, configDirty=False confirms success
    ctrl.api.async_query.side_effect = None
    ctrl.api.async_query.return_value = "/tmp/bgapply_restart"
    with (
        patch.object(
            ctrl,
            "async_wait_bg_task",
            new=AsyncMock(side_effect=HomeAssistantError("restarting")),
        ),
        patch.object(
            ctrl.api,
            "async_query",
            new=AsyncMock(side_effect=["/tmp/bgapply_restart", {"configDirty": False}]),
        ),
    ):
        await ctrl.async_apply_config_changes()

    # Empty response from applyChangesBg raises update_failed
    ctrl.api.async_query.side_effect = None
    ctrl.api.async_query.return_value = None
    with pytest.raises(HomeAssistantError) as err_fail:
        await ctrl.async_apply_config_changes()
    assert err_fail.value.translation_key == "update_failed"

    # Disconnected raises not_connected
    ctrl.api.connected.return_value = False
    with pytest.raises(HomeAssistantError) as err_disc:
        await ctrl.async_apply_config_changes()
    assert err_disc.value.translation_key == "not_connected"


@pytest.mark.asyncio
async def test_background_path_sanitization_and_fast_fail_on_command_error() -> None:
    """Background task paths reject traversal and fast-fail on real command errors."""
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.openmediavault.omv_controller import _sanitize_background_path

    assert _sanitize_background_path("/tmp/bgstatus123") == "/tmp/bgstatus123"
    for bad in ("", "   ", "/tmp/../etc/shadow", "..\\secret"):
        with pytest.raises(HomeAssistantError):
            _sanitize_background_path(bad)

    ctrl = _make_controller()
    ctrl.api.async_query = AsyncMock(return_value=None)
    ctrl.api.last_error_body = (
        '{"error": {"message": "Failed to execute command apt-get"}}'
    )

    with (
        patch(
            "custom_components.openmediavault.omv_controller.BG_TASK_POLL_INTERVAL", 0.0
        ),
        pytest.raises(HomeAssistantError) as err_cmd,
    ):
        await ctrl.async_wait_bg_task("/tmp/bgstatus_apt")

    assert err_cmd.value.translation_key == "command_failed"
    assert ctrl.api.async_query.await_count == 1

    # async_apply_config_changes re-raises command_failed without masking it
    ctrl.api.async_query = AsyncMock(side_effect=["/tmp/bgapply_cmd", None])
    with (
        patch(
            "custom_components.openmediavault.omv_controller.BG_TASK_POLL_INTERVAL", 0.0
        ),
        pytest.raises(HomeAssistantError) as err_apply_cmd,
    ):
        await ctrl.async_apply_config_changes()
    assert err_apply_cmd.value.translation_key == "command_failed"


@pytest.mark.asyncio
async def test_storage_scan_interval_spindown_throttling() -> None:
    """storage_scan_interval throttles FS and SMART queries while still running first poll."""
    from custom_components.openmediavault.const import CONF_STORAGE_SCAN_INTERVAL

    ctrl = _make_controller()
    ctrl.config_entry.options[CONF_STORAGE_SCAN_INTERVAL] = 3600
    ctrl.api.connected = MagicMock(return_value=True)
    ctrl.api.has_reconnected = MagicMock(return_value=False)
    ctrl.data["plugin"] = {"openmediavault-compose": {"installed": False}}
    ctrl._last_hwinfo_refresh = 999999999.0

    ctrl.async_get_hwinfo = AsyncMock()
    ctrl.async_get_network = AsyncMock()
    ctrl.async_get_service = AsyncMock()
    ctrl.async_get_fs = AsyncMock(
        side_effect=lambda: ctrl.data["fs"].setdefault("fs1", {"uuid": "fs1"})
    )
    ctrl.async_get_smart = AsyncMock()

    await ctrl._async_update_data()
    assert ctrl.async_get_fs.await_count == 1
    assert ctrl.async_get_smart.await_count == 1

    # Second poll immediately after -> FS & SMART skipped to allow HDD spindown
    await ctrl._async_update_data()
    assert ctrl.async_get_fs.await_count == 1
    assert ctrl.async_get_smart.await_count == 1


@pytest.mark.asyncio
async def test_smart_numeric_id_fallback_wear_and_unsupported_skip() -> None:
    """Numeric SMART IDs match vendor names, detect pending sectors, and skip mmcblk/sr/bcache."""
    from custom_components.openmediavault.binary_sensor import OMVBinarySensor
    from custom_components.openmediavault.binary_sensor_types import (
        SENSOR_TYPES as BINARY_SENSOR_TYPES,
    )
    from custom_components.openmediavault.model import model_update_items

    ctrl = _make_controller()
    ctrl.api.connected = MagicMock(return_value=True)

    ctrl.api.async_query = AsyncMock(
        return_value=[
            {
                "devicename": "sda",
                "canonicaldevicefile": "/dev/sda",
                "wwn": "0x5000c50012345678",
                "serialnumber": "S1",
            },
            {
                "devicename": "mmcblk0",
                "canonicaldevicefile": "/dev/mmcblk0",
                "wwn": "",
                "serialnumber": "SD1",
            },
        ]
    )
    await ctrl.async_get_disk()
    assert ctrl.data["disk"]["0x5000c50012345678"]["smart_supported"] is True
    assert ctrl.data["disk"]["sd1"]["smart_supported"] is False

    added: list = []
    model_update_items(
        "OMV",
        ctrl,
        added.extend,
        {},
        {"disk_smart_problem": BINARY_SENSOR_TYPES["disk_smart_problem"]},
        {"OMVBinarySensor": OMVBinarySensor},
    )
    assert len(added) == 1
    assert added[0]._uid == "0x5000c50012345678"

    async def _smart_query(service: str, method: str, params=None):
        if method == "getList":
            return {
                "data": [
                    {
                        "devicename": "sda",
                        "temperature": 35,
                        "overallstatus": "GOOD",
                        "monitor": True,
                    }
                ]
            }
        if method == "getAttributes":
            return [
                {"id": 199, "attrname": "SATA_CRC_Error", "rawvalue": "3"},
                {"id": 197, "attrname": "Vendor_Pending", "rawvalue": "2 (0 0)"},
                {"id": 233, "attrname": "Vendor_Wear", "rawvalue": "94"},
                {"id": 9, "attrname": "Power_On_Hours", "rawvalue": "1234"},
            ]
        return None

    ctrl.api.async_query = AsyncMock(side_effect=_smart_query)
    await ctrl.async_get_smart()
    disk = ctrl.data["disk"]["0x5000c50012345678"]
    assert disk["UDMA_CRC_Error_Count"] == "3"
    assert disk["Current_Pending_Sector"] == "2"
    assert disk["Media_Wearout_Indicator"] == "94"
    assert disk["Power_On_Hours"] == "1234"
    assert disk["smart_problem"] is True


@pytest.mark.asyncio
async def test_resource_selection_filters_preserve_full_inventory() -> None:
    """OptionsFlow allowlists filter exposed data while keeping full_inventory intact."""
    from custom_components.openmediavault.const import (
        CONF_SELECTED_COMPOSE,
        CONF_SELECTED_DISKS,
        CONF_SELECTED_FILESYSTEMS,
        CONF_SELECTED_KVM,
    )

    ctrl = _make_controller()
    ctrl.api.connected = MagicMock(return_value=True)
    ctrl.config_entry.options.update(
        {
            CONF_SELECTED_DISKS: ["sda"],  # devicename fallback match
            CONF_SELECTED_FILESYSTEMS: ["fs-1"],
            CONF_SELECTED_COMPOSE: ["nginx"],
            CONF_SELECTED_KVM: ["debian12"],
        }
    )

    ctrl.api.async_query = AsyncMock(
        return_value=[
            {"devicename": "sda", "canonicaldevicefile": "/dev/sda", "wwn": "0x1111"},
            {"devicename": "sdb", "canonicaldevicefile": "/dev/sdb", "wwn": "0x2222"},
        ]
    )
    await ctrl.async_get_disk()
    assert set(ctrl.full_inventory["disk"]) == {"0x1111", "0x2222"}
    assert set(ctrl.data["disk"]) == {"0x1111"}

    ctrl.api.async_query = AsyncMock(
        return_value=[
            {"uuid": "fs-1", "devicename": "sda1", "type": "ext4", "size": 1073741824, "available": 536870912},
            {"uuid": "fs-2", "devicename": "sdb1", "type": "ext4", "size": 1073741824, "available": 536870912},
        ]
    )
    await ctrl.async_get_fs()
    assert set(ctrl.full_inventory["fs"]) == {"fs-1", "fs-2"}
    assert set(ctrl.data["fs"]) == {"fs-1"}

    ctrl.api.async_query = AsyncMock(
        return_value={
            "data": [
                {"name": "nginx", "state": "running", "status": "Up 1 day (healthy)"},
                {"name": "redis", "state": "exited", "status": "Exited (0)"},
            ]
        }
    )
    await ctrl.async_get_compose()
    assert set(ctrl.full_inventory["compose"]) == {"nginx", "redis"}
    assert set(ctrl.data["compose"]) == {"nginx"}
    assert ctrl.data["compose_summary"] == {"total": 1, "running": 1, "stopped": 0}

    ctrl.api.async_query = AsyncMock(
        return_value={
            "data": [
                {"vmname": "debian12", "virttype": "qemu", "state": "running"},
                {"vmname": "win11", "virttype": "qemu", "state": "shutoff"},
            ]
        }
    )
    await ctrl.async_get_kvm()
    assert set(ctrl.full_inventory["kvm"]) == {"debian12", "win11"}
    assert set(ctrl.data["kvm"]) == {"debian12"}
