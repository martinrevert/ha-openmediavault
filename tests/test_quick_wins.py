"""Tests for Quick Wins: HDD spindown, security hardening, numeric SMART IDs, WOL, Compose summary/prune, and icons.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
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
from homeassistant.exceptions import HomeAssistantError

from custom_components.openmediavault.binary_sensor import OMVBinarySensor
from custom_components.openmediavault.binary_sensor_types import (
    SENSOR_TYPES as BINARY_SENSOR_TYPES,
)
from custom_components.openmediavault.button import (
    OMVComposePruneButton,
    OMVWakeOnLANButton,
    _send_wol_packet,
    async_setup_entry as async_setup_buttons,
)
from custom_components.openmediavault.const import (
    CONF_STORAGE_SCAN_INTERVAL,
    TO_REDACT,
)
from custom_components.openmediavault.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.openmediavault.model import model_update_items
from custom_components.openmediavault.omv_controller import (
    OMVControllerData,
    _parse_compose_health,
    _sanitize_background_path,
)


def _make_entry(options: dict[str, Any] | None = None) -> ConfigEntry:
    return ConfigEntry(
        entry_id="entry_qw",
        title="OMV",
        data={
            CONF_NAME: "OMV",
            CONF_HOST: "192.168.1.10",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
        options=options or {},
    )


@pytest.mark.asyncio
async def test_security_hardening_bg_path_and_diagnostics_redaction() -> None:
    """Background task paths reject traversal and diagnostics redact sensitive fields."""
    assert _sanitize_background_path("/tmp/bgstatus123") == "/tmp/bgstatus123"
    for bad in ("", "   ", "/tmp/../etc/shadow", "..\\secret"):
        with pytest.raises(HomeAssistantError):
            _sanitize_background_path(bad)

    for key in ("serialnumber", "address", "netmask", "gateway", "macaddress"):
        assert key in TO_REDACT

    entry = _make_entry()
    ctrl = MagicMock()
    ctrl.data = {
        "disk": {"d1": {"serialnumber": "SN123456"}},
        "network": {
            "eth0": {
                "address": "192.168.1.10",
                "netmask": "255.255.255.0",
                "gateway": "192.168.1.1",
                "macaddress": "aa:bb:cc:dd:ee:ff",
            }
        },
    }
    entry.runtime_data = ctrl
    diag = await async_get_config_entry_diagnostics(MagicMock(), entry)
    assert diag["data"]["disk"]["d1"]["serialnumber"] == "**REDACTED**"
    assert diag["data"]["network"]["eth0"]["address"] == "**REDACTED**"
    assert diag["data"]["network"]["eth0"]["macaddress"] == "**REDACTED**"


@pytest.mark.asyncio
async def test_fast_fail_bg_task_on_apt_command_error() -> None:
    """async_wait_bg_task fails immediately on 'Failed to execute command'."""
    ctrl = OMVControllerData(MagicMock(), _make_entry())
    ctrl.api.async_query = AsyncMock(return_value=None)
    ctrl.api.last_error_body = '{"error": {"message": "Failed to execute command apt-get"}}'

    with (
        patch("custom_components.openmediavault.omv_controller.BG_TASK_POLL_INTERVAL", 0.0),
        pytest.raises(HomeAssistantError),
    ):
        await ctrl.async_wait_bg_task("/tmp/bgstatus_apt")

    assert ctrl.api.async_query.await_count == 1


@pytest.mark.asyncio
async def test_storage_scan_interval_spindown_throttling() -> None:
    """storage_scan_interval throttles FS and SMART queries while still running first poll."""
    entry = _make_entry(options={CONF_STORAGE_SCAN_INTERVAL: 3600})
    ctrl = OMVControllerData(MagicMock(), entry)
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
    ctrl = OMVControllerData(MagicMock(), _make_entry())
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

    # Verify model_update_items skips disk_smart_problem for mmcblk0
    added: list[Any] = []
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

    # Numeric ID fallback for SanDisk CRC (199), pending sectors (197), SSD wear (233)
    async def _smart_query(service: str, method: str, params: Any = None) -> Any:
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
async def test_mem_utilization_compose_health_summary_prune_and_wol() -> None:
    """Test memUtilization preference, Compose health/summary/prune, and Wake-on-LAN."""
    entry = _make_entry()
    ctrl = OMVControllerData(MagicMock(), entry)
    ctrl.api.connected = MagicMock(return_value=True)

    # memUtilization preferred (0-1 ratio -> percentage)
    ctrl.api.async_query = AsyncMock(
        return_value={
            "hostname": "omv8",
            "version": "8.11.0-3 (Synchrony)",
            "cpuUtilization": 10.0,
            "memTotal": 16 * 1073741824,
            "memUsed": 4 * 1073741824,
            "memUtilization": 0.375,
            "uptime": 3600,
            "configDirty": False,
            "rebootRequired": False,
            "availablePkgUpdates": 0,
        }
    )
    await ctrl.async_get_hwinfo()
    assert ctrl.data["hwinfo"]["memUsage"] == 37.5

    # Compose health & summary
    assert _parse_compose_health("Up 2 days (healthy)") == "healthy"
    assert _parse_compose_health("Up 10 minutes (unhealthy)") == "unhealthy"
    assert _parse_compose_health("Up 5 seconds (health: starting)") == "starting"
    assert _parse_compose_health("Exited (0) 3 hours ago") == "none"

    ctrl.api.async_query = AsyncMock(
        return_value={
            "data": [
                {
                    "name": "nginx",
                    "state": "running",
                    "status": "Up 3 days (healthy)",
                },
                {
                    "name": "db",
                    "state": "exited",
                    "status": "Exited (0) 1 hour ago",
                },
            ]
        }
    )
    await ctrl.async_get_compose()
    assert ctrl.data["compose"]["nginx"]["health"] == "healthy"
    assert ctrl.data["compose_summary"] == {"total": 2, "running": 1, "stopped": 1}

    # Network MAC capture for WOL (prefers interface with wol=True)
    ctrl.api.async_query = AsyncMock(
        return_value=[
            {
                "uuid": "u1",
                "devicename": "eth0",
                "type": "ethernet",
                "macaddress": "aa:bb:cc:dd:ee:01",
                "wol": False,
                "stats": {"rx_bytes": 0, "tx_bytes": 0},
            },
            {
                "uuid": "u2",
                "devicename": "eth1",
                "type": "ethernet",
                "macaddress": "aa:bb:cc:dd:ee:02",
                "wol": True,
                "stats": {"rx_bytes": 0, "tx_bytes": 0},
            },
        ]
    )
    await ctrl.async_get_network()
    assert ctrl.wol_mac == "aa:bb:cc:dd:ee:02"

    # WOL button & Compose prune buttons
    ctrl.data["plugin"] = {"openmediavault-compose": {"installed": True}}
    entry.runtime_data = ctrl
    ctrl.async_request_refresh = AsyncMock()
    ctrl.async_wait_bg_task = AsyncMock()

    added: list[Any] = []
    await async_setup_buttons(MagicMock(), entry, added.extend)

    wol_btns = [b for b in added if isinstance(b, OMVWakeOnLANButton)]
    prune_btns = [b for b in added if isinstance(b, OMVComposePruneButton)]
    assert len(wol_btns) == 1
    assert len(prune_btns) == 2

    # WOL button stays available even when OMV is offline!
    wol_btn = wol_btns[0]
    ctrl.api.connected = MagicMock(return_value=False)
    assert wol_btn.available is True
    assert wol_btn.device_info["name"] == "OMV System"
    wol_btn.hass = MagicMock()
    wol_btn.hass.async_add_executor_job = AsyncMock(
        side_effect=lambda fn, *args: fn(*args)
    )
    with patch("custom_components.openmediavault.button.socket.socket") as mock_sock:
        await wol_btn.async_press()
        sent_payload, sent_addr = (
            mock_sock.return_value.__enter__.return_value.sendto.call_args.args
        )
        assert len(sent_payload) == 102
        assert sent_addr == ("255.255.255.255", 9)

    with pytest.raises(ValueError):
        _send_wol_packet("invalid-mac")

    # Prune buttons call compose.doPrune with expected command
    ctrl.api.connected = MagicMock(return_value=True)
    ctrl.api.async_query = AsyncMock(return_value="/tmp/bgstatus_prune")
    for pbtn in prune_btns:
        assert pbtn.available is True
        assert pbtn.device_info["name"] == "OMV Compose"
        await pbtn.async_press()
    prune_cmds = [c.args[2]["command"] for c in ctrl.api.async_query.await_args_list]
    assert prune_cmds == ["image prune", "container prune"]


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
            assert key in icons["entity"][platform], f"Missing icon for {platform}.{key}"

    for svc in strings["services"]:
        assert svc in icons["services"], f"Missing icon for service {svc}"
