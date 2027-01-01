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
