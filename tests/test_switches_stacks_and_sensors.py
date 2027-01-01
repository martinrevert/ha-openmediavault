"""Tests for Compose/KVM switches, Compose stack buttons, and optional sensors."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_SSL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.exceptions import HomeAssistantError

from custom_components.openmediavault.binary_sensor import OMVBinarySensor
from custom_components.openmediavault.binary_sensor_types import (
    SENSOR_TYPES as BINARY_SENSOR_TYPES,
)
from custom_components.openmediavault.button import (
    COMPOSE_STACK_BUTTON_DESCRIPTIONS,
    OMVComposeStackButton,
    async_setup_entry as async_setup_buttons,
)
from custom_components.openmediavault.omv_controller import OMVControllerData
from custom_components.openmediavault.sensor import OMVSensor
from custom_components.openmediavault.sensor_types import SENSOR_TYPES
from custom_components.openmediavault.switch import (
    OMVComposeSwitch,
    OMVKVMSwitch,
    async_setup_entry as async_setup_switches,
)


def _make_entry() -> ConfigEntry:
    return ConfigEntry(
        entry_id="entry_1",
        title="OMV",
        data={
            CONF_NAME: "OMV",
            CONF_HOST: "192.168.1.10",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )


def _make_ctrl() -> MagicMock:
    ctrl = MagicMock()
    ctrl.instance_name = "OMV"
    ctrl.omv_model = "OpenMediaVault 8 (Synchrony)"
    ctrl.omv_version = "8.11.0-3 (Synchrony)"
    ctrl.active_unique_ids = set()
    ctrl.device_names = {}
    ctrl.system_device_id = "sys-dev-1"
    ctrl.last_update_success = True
    ctrl.connected.return_value = True
    ctrl.api = MagicMock()
    ctrl.api.async_query = AsyncMock(return_value=None)
    ctrl.async_request_refresh = AsyncMock()
    ctrl.async_wait_bg_task = AsyncMock()
    ctrl.async_add_listener = MagicMock(return_value=lambda: None)
    ctrl.data = {
        "hwinfo": {
            "hostname": "omv8",
            "version": "8.11.0-3 (Synchrony)",
            "loadAverage_1": 0.42,
            "loadAverage_5": 0.35,
            "loadAverage_15": 0.28,
            "memUsedGB": 4.5,
            "memFreeGB": 11.5,
        },
        "compose": {
            "mariadb": {"name": "mariadb", "state": "running"},
            "redis": {"name": "redis", "state": "exited"},
        },
        "compose_stack": {
            "uuid-stack-1": {
                "uuid": "uuid-stack-1",
                "name": "media",
                "description": "Media stack",
                "status": "UP",
            }
        },
        "kvm": {
            "debian12": {"vmname": "debian12", "type": "qemu", "state": "running"},
            "win11": {"vmname": "win11", "type": "qemu", "state": "shutoff"},
        },
        "fs": {
            "fs-1": {
                "uuid": "fs-1",
                "devicename": "sda1",
                "mounted": True,
                "_readonly": True,
                "fs_readonly_problem": True,
            },
            "fs-2": {
                "uuid": "fs-2",
                "devicename": "sdb1",
                "mounted": False,
                "_readonly": True,
                "fs_readonly_problem": False,
            },
        },
        "network": {
            "eth0": {"uuid": "eth0", "devicename": "eth0", "link": True},
        },
    }
    return ctrl


@pytest.mark.asyncio
async def test_compose_and_kvm_switches() -> None:
    """Switch platform exposes Compose container and KVM VM power switches."""
    entry = _make_entry()
    ctrl = _make_ctrl()
    entry.runtime_data = ctrl

    added: list[Any] = []
    await async_setup_switches(MagicMock(), entry, added.extend)

    compose_switches = {
        e.name: e for e in added if isinstance(e, OMVComposeSwitch)
    }
    kvm_switches = {e.name: e for e in added if isinstance(e, OMVKVMSwitch)}
    assert set(compose_switches) == {"mariadb", "redis"}
    assert set(kvm_switches) == {"debian12", "win11"}

    # Compose switch states & commands
    mariadb = compose_switches["mariadb"]
    redis = compose_switches["redis"]
    assert mariadb.is_on is True
    assert redis.is_on is False
    assert mariadb.available is True
    assert mariadb.device_info["name"] == "OMV Compose"

    await mariadb.async_turn_off()
    ctrl.api.async_query.assert_awaited_with(
        "compose",
        "doContainerCommand",
        {"id": "mariadb", "command": "stop", "command2": ""},
    )
    await redis.async_turn_on()
    ctrl.api.async_query.assert_awaited_with(
        "compose",
        "doContainerCommand",
        {"id": "redis", "command": "start", "command2": ""},
    )

    # KVM switch states & commands
    deb = kvm_switches["debian12"]
    win = kvm_switches["win11"]
    assert deb.is_on is True
    assert win.is_on is False
    assert deb.available is True
    assert deb.device_info["name"] == "OMV KVM"

    await deb.async_turn_off()
    ctrl.api.async_query.assert_awaited_with(
        "Kvm",
        "doCommand",
        {"command": "poweroff", "virttype": "qemu", "name": "debian12"},
    )
    await win.async_turn_on()
    ctrl.api.async_query.assert_awaited_with(
        "Kvm",
        "doCommand",
        {"command": "poweron", "virttype": "qemu", "name": "win11"},
    )

    # Disconnected and missing item guards
    ctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError):
        await mariadb.async_turn_on()
    with pytest.raises(HomeAssistantError):
        await deb.async_turn_on()

    ctrl.connected.return_value = True
    ctrl.data["compose"].pop("mariadb")
    ctrl.data["kvm"].pop("debian12")
    with pytest.raises(HomeAssistantError):
        await mariadb.async_turn_off()
    with pytest.raises(HomeAssistantError):
        await deb.async_turn_off()


@pytest.mark.asyncio
async def test_compose_stack_buttons_and_polling() -> None:
    """Compose stack buttons run pull / up -d / down via compose.doCommand."""
    entry = _make_entry()
    ctrl = _make_ctrl()
    entry.runtime_data = ctrl

    added: list[Any] = []
    await async_setup_buttons(MagicMock(), entry, added.extend)

    stack_buttons = [e for e in added if isinstance(e, OMVComposeStackButton)]
    assert len(stack_buttons) == len(COMPOSE_STACK_BUTTON_DESCRIPTIONS) == 3

    ctrl.api.async_query = AsyncMock(return_value="/tmp/bgstatus_stack")
    for btn in stack_buttons:
        assert btn.available is True
        assert btn.device_info["name"] == "OMV Compose"
        await btn.async_press()

    called_cmds = [
        call.args[2]["command"] for call in ctrl.api.async_query.await_args_list
    ]
    assert called_cmds == ["pull", "up -d", "down"]
    assert ctrl.async_wait_bg_task.await_count == 3

    # Guard paths: disconnected and removed stack
    ctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError):
        await stack_buttons[0].async_press()

    ctrl.connected.return_value = True
    ctrl.data["compose_stack"].clear()
    with pytest.raises(HomeAssistantError):
        await stack_buttons[0].async_press()


@pytest.mark.asyncio
async def test_controller_hwinfo_gb_and_compose_stacks() -> None:
    """Controller computes memUsedGB/memFreeGB and compose stacks."""
    hass = MagicMock()
    entry = _make_entry()
    ctrl = OMVControllerData(hass, entry)
    ctrl.api.connected = MagicMock(return_value=True)

    # hwinfo GB calculation
    ctrl.api.async_query = AsyncMock(
        return_value={
            "hostname": "omv8",
            "version": "8.11.0-3 (Synchrony)",
            "cpuUtilization": 12.3,
            "memTotal": 16 * 1073741824,
            "memUsed": 6 * 1073741824,
            "loadAverage": {"1min": 0.5, "5min": 0.4, "15min": 0.3},
            "uptime": 3600,
            "configDirty": False,
            "rebootRequired": False,
            "availablePkgUpdates": 0,
        }
    )
    await ctrl.async_get_hwinfo()
    assert ctrl.data["hwinfo"]["memUsedGB"] == 6.0
    assert ctrl.data["hwinfo"]["memFreeGB"] == 10.0
    assert ctrl.data["hwinfo"]["loadAverage_1"] == 0.5

    # compose.getFileList success + failure sets _partial_failure
    ctrl.api.async_query = AsyncMock(
        return_value={
            "total": 1,
            "data": [
                {
                    "uuid": "st-1",
                    "name": "media",
                    "description": "Media stack",
                    "status": "UP",
                }
            ],
        }
    )
    await ctrl.async_get_compose_stacks()
    assert "st-1" in ctrl.data["compose_stack"]
    assert ctrl.data["compose_stack"]["st-1"]["name"] == "media"

    ctrl._partial_failure = False
    ctrl.api.async_query = AsyncMock(return_value=None)
    await ctrl.async_get_compose_stacks()
    assert ctrl._partial_failure is True


def test_optional_disabled_by_default_sensors_and_fs_readonly_entity() -> None:
    """Optional diagnostic sensors default to disabled and report expected values."""
    ctrl = _make_ctrl()

    for key, expected in (
        ("system_loadAverage_1", 0.42),
        ("system_loadAverage_5", 0.35),
        ("system_loadAverage_15", 0.28),
        ("system_memUsed", 4.5),
        ("system_memFree", 11.5),
    ):
        desc = SENSOR_TYPES[key]
        assert desc.entity_registry_enabled_default is False
        ent = OMVSensor("OMV", "", ctrl, desc)
        assert ent.native_value == expected

    net_desc = BINARY_SENSOR_TYPES["network_link"]
    assert net_desc.entity_registry_enabled_default is False
    net_ent = OMVBinarySensor("OMV", "eth0", ctrl, net_desc)
    assert net_ent.is_on is True


@pytest.mark.asyncio
async def test_multi_nas_services_and_duplicate_hostname_isolation() -> None:
    """Multiple OMV instances get isolated Services and duplicate-hostname System devices."""
    from unittest.mock import patch

    from custom_components.openmediavault import async_setup_entry
    from custom_components.openmediavault.const import DOMAIN

    ctrl1 = _make_ctrl()
    ctrl1.instance_name = "NAS1"
    ctrl1.system_identifier = None
    ctrl1.data["service"] = {"ssh": {"name": "ssh", "title": "SSH", "running": True}}
    ctrl2 = _make_ctrl()
    ctrl2.instance_name = "NAS2"
    ctrl2.system_identifier = None
    ctrl2.data["service"] = {"ssh": {"name": "ssh", "title": "SSH", "running": True}}

    svc1 = OMVBinarySensor("NAS1", "ssh", ctrl1, BINARY_SENSOR_TYPES["service"])
    svc2 = OMVBinarySensor("NAS2", "ssh", ctrl2, BINARY_SENSOR_TYPES["service"])
    assert svc1.device_info["connections"] == {(DOMAIN, "NAS1_Services")}
    assert svc2.device_info["connections"] == {(DOMAIN, "NAS2_Services")}

    # Second OMV with the same default hostname ("openmediavault") disambiguates System device
    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    entry2 = ConfigEntry(
        entry_id="entry_2",
        title="NAS2",
        data={
            CONF_NAME: "NAS2",
            CONF_HOST: "192.168.1.20",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    existing_sys_dev = MagicMock()
    existing_sys_dev.config_entries = {"entry_1"}
    fake_dev_reg = MagicMock()
    fake_dev_reg.async_get_device.return_value = existing_sys_dev
    fake_dev_reg.async_get_or_create.return_value = MagicMock(id="sys-dev-2")

    with (
        patch("custom_components.openmediavault.OMVControllerData") as mock_ctrl_cls,
        patch(
            "custom_components.openmediavault.dr.async_get", return_value=fake_dev_reg
        ),
        patch(
            "custom_components.openmediavault.dr.async_entries_for_config_entry",
            return_value=[],
        ),
    ):
        mock_ctrl = mock_ctrl_cls.return_value
        mock_ctrl.instance_name = "NAS2"
        mock_ctrl.omv_model = "OpenMediaVault 8 (Synchrony)"
        mock_ctrl.omv_version = "8.11.0-3 (Synchrony)"
        mock_ctrl.device_names = {}
        mock_ctrl.data = {"hwinfo": {"hostname": "openmediavault"}}
        mock_ctrl.async_config_entry_first_refresh = AsyncMock()
        mock_ctrl.async_migrate_disk_unique_ids = MagicMock()
        mock_ctrl.async_cleanup_registries = MagicMock()

        assert await async_setup_entry(hass, entry2) is True
        assert mock_ctrl.system_identifier == "openmediavault_NAS2"
        create_kwargs = fake_dev_reg.async_get_or_create.call_args.kwargs
        assert create_kwargs["identifiers"] == {(DOMAIN, "openmediavault_NAS2")}
        assert create_kwargs["connections"] == {(DOMAIN, "openmediavault_NAS2")}


@pytest.mark.asyncio
async def test_mem_utilization_compose_health_summary_prune_and_wol() -> None:
    """Test memUtilization preference, Compose health/summary/prune, and Wake-on-LAN."""
    from unittest.mock import patch

    from custom_components.openmediavault.button import (
        OMVComposePruneButton,
        OMVWakeOnLANButton,
        _send_wol_packet,
    )
    from custom_components.openmediavault.omv_controller import _parse_compose_health

    entry = _make_entry()
    ctrl = OMVControllerData(MagicMock(), entry)
    ctrl.api.connected = MagicMock(return_value=True)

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

    ctrl.api.connected = MagicMock(return_value=True)
    ctrl.api.async_query = AsyncMock(return_value="/tmp/bgstatus_prune")
    for pbtn in prune_btns:
        assert pbtn.available is True
        assert pbtn.device_info["name"] == "OMV Compose"
        await pbtn.async_press()
    prune_cmds = [c.args[2]["command"] for c in ctrl.api.async_query.await_args_list]
    assert prune_cmds == ["image prune", "container prune"]

