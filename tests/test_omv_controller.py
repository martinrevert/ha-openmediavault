"""Unit tests for OMVControllerData across OMV 5, 6, 7, and 8 payloads."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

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

from custom_components.openmediavault.const import (
    CONF_SCAN_INTERVAL,
    CONF_SMART_DISABLE,
)
from custom_components.openmediavault.omv_controller import (
    OMVControllerData,
    utc_from_timestamp,
)


def _make_controller(tmp_path: Path, smart_disable: bool = False) -> OMVControllerData:
    hass = MagicMock()
    hass.config.path.side_effect = lambda *parts: str(tmp_path.joinpath(*parts))

    async def _run_executor(func, *args):
        return func(*args)

    hass.async_add_executor_job.side_effect = _run_executor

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
    return ctrl


@pytest.mark.parametrize(
    ("omv_version", "uptime_val"),
    [
        ("5.6.26-1", "1 days 02 hours 03 minutes 04 seconds"),
        ("6.9.16-1", 3600),
        ("7.7.24-7", 7200),
        ("8.8.3-1", 10800),
    ],
)
def test_get_hwinfo_versions(
    tmp_path: Path, omv_version: str, uptime_val: str | int
) -> None:
    """System.getInformation parses cleanly for OMV 5, 6, 7, and 8."""
    ctrl = _make_controller(tmp_path)
    ctrl.api.query.return_value = {
        "hostname": "omv-nas",
        "version": omv_version,
        "cpuUsage": 23.4,
        "memTotal": 4000000000,
        "memUsed": 1000000000,
        "uptime": uptime_val,
        "configDirty": False,
        "rebootRequired": True,
        "availablePkgUpdates": 3,
        "loadAverage": {"1min": 0.5, "5min": 0.4, "15min": 0.3},
    }

    ctrl.get_hwinfo()
    hw = ctrl.data["hwinfo"]
    assert hw["hostname"] == "omv-nas"
    assert hw["version"] == omv_version
    assert hw["memUsage"] == 25.0
    assert hw["rebootRequired"] is True
    assert hw["pkgUpdatesAvailable"] is True
    assert hw["loadAverage_1"] == 0.5
    assert hw["uptimeEpoch"].tzinfo is not None


def test_get_disk_and_smart_handles_usb_500(tmp_path: Path) -> None:
    """get_smart skips unsupported devices and tolerates None (HTTP 500) on USB drives."""
    ctrl = _make_controller(tmp_path)
    ctrl.api.query.return_value = [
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
    ctrl.get_disk()
    assert "sda" in ctrl.data["disk"]
    assert "sdb" in ctrl.data["disk"]

    def _smart_query(service, method, params=None):
        if method == "getList":
            return {"data": [{"devicename": "sda", "temperature": 38}]}
        if method == "getAttributes":
            if params["devicefile"] == "/dev/sdb":
                return None  # Simulates HTTP 500 on USB drive
            return [
                {"attrname": "Reallocated_Sector_Ct", "threshold": 10, "rawvalue": "0 (0)"},
            ]
        return None

    ctrl.api.query.side_effect = _smart_query
    ctrl.get_smart()
    assert ctrl.data["disk"]["sda"]["temperature"] == 38
    assert ctrl.data["disk"]["sda"]["Reallocated_Sector_Ct"] == "0"


def test_get_fs_converts_gb_and_skips_swap(tmp_path: Path) -> None:
    """get_fs converts bytes to GB, strips mapper/, and skips swap/iso9660."""
    ctrl = _make_controller(tmp_path)
    ctrl.api.query.return_value = [
        {
            "uuid": "uuid-1",
            "devicename": "mapper/vg0-root",
            "type": "ext4",
            "mounted": True,
            "size": 10737418240,  # 10 GB
            "available": 5368709120,  # 5 GB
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

    ctrl.get_fs()
    assert "uuid-1" in ctrl.data["fs"]
    assert "uuid-swap" not in ctrl.data["fs"]
    assert ctrl.data["fs"]["uuid-1"]["devicename"] == "vg0-root"
    assert ctrl.data["fs"]["uuid-1"]["size"] == 10.0
    assert ctrl.data["fs"]["uuid-1"]["available"] == 5.0


def test_get_service_network_kvm_compose_and_none_safety(tmp_path: Path) -> None:
    """Services, network rates, KVM, and Compose parse cleanly and handle None."""
    ctrl = _make_controller(tmp_path)

    # Services (dict with data)
    ctrl.api.query.return_value = {
        "data": [{"name": "ssh", "title": "SSH", "enabled": True, "running": True}]
    }
    ctrl.get_service()
    assert ctrl.data["service"]["ssh"]["running"] is True

    # Services returning None does not crash
    ctrl.api.query.return_value = None
    ctrl.get_service()

    # Network (skips loopback, computes delta rates)
    ctrl.api.query.return_value = [
        {
            "uuid": "net-1",
            "devicename": "eth0",
            "type": "ethernet",
            "link": True,
            "stats": {"rx_packets": 1000.0, "tx_packets": 500.0},
        },
        {"uuid": "net-lo", "devicename": "lo", "type": "loopback"},
    ]
    ctrl.get_network()
    assert "net-1" in ctrl.data["network"]
    assert "net-lo" not in ctrl.data["network"]

    # Compose (OMV 6/7/8)
    ctrl.api.query.return_value = {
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
    ctrl.get_compose()
    assert ctrl.data["compose"]["portainer"]["state"] == "running"

    # Compose / KVM returning None does not crash
    ctrl.api.query.return_value = None
    ctrl.get_compose()
    ctrl.get_kvm()


@pytest.mark.asyncio
async def test_async_reset_closes_api(tmp_path: Path) -> None:
    """async_reset closes the underlying HTTP session cleanly."""
    ctrl = _make_controller(tmp_path, smart_disable=True)
    assert await ctrl.async_reset() is True
    ctrl.api.close.assert_called_once()


@pytest.mark.asyncio
async def test_coordinator_auto_recovers_after_omv_reboot(tmp_path: Path) -> None:
    """OMV going offline during reboot raises UpdateFailed and auto-recovers on next poll without reload."""
    ctrl = _make_controller(tmp_path, smart_disable=True)

    # 1. OMV is offline/rebooting -> connect fails -> UpdateFailed
    ctrl.api.connected.return_value = False
    ctrl.api.connect.return_value = False
    ctrl.api.error = "no_respose"
    with pytest.raises(UpdateFailed):
        await ctrl._async_update_data()

    # 2. Wrong credentials during poll -> ConfigEntryAuthFailed (triggers HA Reauth)
    ctrl.api.error = "wrong_login"
    with pytest.raises(ConfigEntryAuthFailed):
        await ctrl._async_update_data()

    # 3. OMV comes back online -> connect succeeds -> full refresh (hwinfo + plugin + disk + compose)
    def _connect_ok() -> bool:
        ctrl.api.connected.return_value = True
        ctrl.api.has_reconnected.return_value = True
        ctrl.api.error = None
        return True

    def _query(service, method, params=None):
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
        if service == "DiskMgmt":
            return []
        if service == "FileSystemMgmt":
            return []
        if service == "Network":
            return []
        if service == "Services":
            return {"data": []}
        if service == "compose":
            return {"data": [{"name": "portainer", "state": "running"}]}
        return None

    ctrl.api.connect.side_effect = _connect_ok
    ctrl.api.query.side_effect = _query

    data = await ctrl._async_update_data()
    assert data["hwinfo"]["hostname"] == "omv8"
    assert data["compose"]["portainer"]["state"] == "running"


def test_utc_from_timestamp() -> None:
    """utc_from_timestamp returns timezone-aware UTC datetime without pytz."""
    dt = utc_from_timestamp(1700000000)
    assert dt.tzinfo is not None
    assert dt.year == 2023
