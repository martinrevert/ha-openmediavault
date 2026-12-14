"""Tests for adaptive OMV version identification and orphan registry cleanup."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_omv_controller import _make_controller  # type: ignore[import-not-found]

from custom_components.openmediavault import omv_controller as oc


@pytest.mark.parametrize(
    ("version", "model"),
    [
        ("5.6.26-1 (Usul)", "OpenMediaVault 5 (Usul)"),
        ("6.9.16-1 (Shaitan)", "OpenMediaVault 6 (Shaitan)"),
        ("7.7.24-7 (Sandworm)", "OpenMediaVault 7 (Sandworm)"),
        ("8.8.3-1 (Synchrony)", "OpenMediaVault 8 (Synchrony)"),
        ("8.8.3-1", "OpenMediaVault 8"),
        ("weird", "OpenMediaVault"),
    ],
)
def test_omv_model(version: str, model: str) -> None:
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"version": version}
    assert ctrl.omv_version == version
    assert ctrl.omv_model == model


def test_omv_version_unknown() -> None:
    ctrl = _make_controller()
    assert ctrl.omv_version == "unknown"


def _ent(uid: str, eid: str, dev: str | None) -> SimpleNamespace:
    return SimpleNamespace(unique_id=uid, entity_id=eid, device_id=dev)


def _dev(did: str, sw: str, via: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(id=did, sw_version=sw, via_device_id=via)


def test_cleanup_upgrade_removes_orphans() -> None:
    """OMV 6 -> 8: flashmemory + empty Shaitan/unknown devices are removed."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1 (Synchrony)"}
    ctrl.active_unique_ids = {"omv-system_cpuUsage", "omv-service-ssh"}

    entities = [
        _ent("omv-system_cpuUsage", "sensor.cpu", "sys"),
        _ent("omv-service-ssh", "binary_sensor.ssh", "svc"),
        _ent("omv-service-flashmemory", "binary_sensor.flash", "svc"),
        _ent("omv-network-eth0", "sensor.eth0", "old"),
    ]
    remaining = entities[:2]
    devices = [
        _dev("sys", "6.5.3-1 (Shaitan)"),
        _dev("svc", "8.8.3-1 (Synchrony)", via="sys"),
        _dev("old", "6.3.6-2 (Shaitan)", via="sys"),
        _dev("ghost", "unknown"),
    ]
    ent_reg, dev_reg = MagicMock(), MagicMock()
    with (
        patch.object(oc.er, "async_get", return_value=ent_reg),
        patch.object(oc.dr, "async_get", return_value=dev_reg),
        patch.object(
            oc.er, "async_entries_for_config_entry", side_effect=[entities, remaining, remaining]
        ),
        patch.object(oc.dr, "async_entries_for_config_entry", return_value=devices),
    ):
        assert ctrl.async_cleanup_registries() == (2, 2)

    removed = {c.args[0] for c in ent_reg.async_remove.call_args_list}
    assert removed == {"binary_sensor.flash", "sensor.eth0"}
    calls = dev_reg.async_update_device.call_args_list
    assert any(
        c.args[0] == "sys" and c.kwargs.get("sw_version") == "8.8.3-1 (Synchrony)"
        for c in calls
    )
    removed_devs = {
        c.args[0] for c in calls if c.kwargs.get("remove_config_entry_id")
    }
    assert removed_devs == {"old", "ghost"}


def test_cleanup_keeps_parent_with_active_children() -> None:
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "6.9.16-1 (Shaitan)"}
    ctrl.active_unique_ids = {"omv-disk-sda"}
    entities = [_ent("omv-disk-sda", "sensor.sda", "child")]
    devices = [
        _dev("parent", "6.9.16-1 (Shaitan)"),
        _dev("child", "6.9.16-1 (Shaitan)", via="parent"),
    ]
    dev_reg = MagicMock()
    with (
        patch.object(oc.er, "async_get", return_value=MagicMock()),
        patch.object(oc.dr, "async_get", return_value=dev_reg),
        patch.object(oc.er, "async_entries_for_config_entry", return_value=entities),
        patch.object(oc.dr, "async_entries_for_config_entry", return_value=devices),
    ):
        assert ctrl.async_cleanup_registries() == (0, 0)
    dev_reg.async_update_device.assert_not_called()


@pytest.mark.parametrize("case", ["disconnected", "no_hwinfo", "no_ids"])
def test_cleanup_safety_guard(case: str) -> None:
    """Cleanup never runs during outages or before entities exist."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1"}
    ctrl.active_unique_ids = {"x"}
    if case == "disconnected":
        ctrl.api.connected.return_value = False
    elif case == "no_hwinfo":
        ctrl.data["hwinfo"] = {}
    else:
        ctrl.active_unique_ids = set()
    with patch.object(oc.er, "async_get") as get:
        assert ctrl.async_cleanup_registries() == (0, 0)
        get.assert_not_called()


def test_version_change_schedules_reload() -> None:
    ctrl = _make_controller()
    ctrl._check_version_change()  # no version yet
    ctrl.data["hwinfo"] = {"version": "6.9.16-1 (Shaitan)"}
    ctrl._check_version_change()
    ctrl.hass.config_entries.async_schedule_reload.assert_not_called()
    ctrl._check_version_change()
    ctrl.hass.config_entries.async_schedule_reload.assert_not_called()
    ctrl.data["hwinfo"] = {"version": "8.8.3-1 (Synchrony)"}
    ctrl._check_version_change()
    ctrl.hass.config_entries.async_schedule_reload.assert_called_once_with("entry-1")


def test_cleanup_propagates_user_rename_to_devices_entities_and_repairs() -> None:
    """Renaming the entry title propagates to all devices, entity_ids, and Repairs."""
    ctrl = _make_controller()
    ctrl.config_entry.data["name"] = "OMV6"
    ctrl.config_entry.title = "MiNAS"
    ctrl.instance_name = "MiNAS"
    ctrl.name = "MiNAS"
    ctrl.data["hwinfo"] = {
        "hostname": "omv",
        "version": "8.8.3-1 (Synchrony)",
        "rebootRequired": True,
    }
    ctrl.active_unique_ids = {"omv6-system_cpuUsage", "omv6-disk-sda"}
    ctrl.device_names = {
        ("openmediavault", "omv"): "MiNAS System",
        ("openmediavault", "OMV6_Disk"): "MiNAS Disk",
    }
    entities = [
        _ent("omv6-system_cpuUsage", "sensor.omv6_system_cpu", "sys"),
        _ent("omv6-disk-sda", "sensor.omv6_sda", "disk"),
    ]
    sys_dev = _dev("sys", "8.8.3-1 (Synchrony)")
    sys_dev.name = "OMV6 System"
    sys_dev.identifiers = {("openmediavault", "omv")}
    sys_dev.connections = set()
    disk_dev = _dev("disk", "8.8.3-1 (Synchrony)", via="sys")
    disk_dev.name = "OMV6 Disk"
    disk_dev.identifiers = set()
    disk_dev.connections = {("openmediavault", "OMV6_Disk")}

    ent_reg, dev_reg = MagicMock(), MagicMock()
    ent_reg.async_get.side_effect = lambda eid: None
    with (
        patch.object(oc.er, "async_get", return_value=ent_reg),
        patch.object(oc.dr, "async_get", return_value=dev_reg),
        patch.object(oc.er, "async_entries_for_config_entry", return_value=entities),
        patch.object(
            oc.dr, "async_entries_for_config_entry", return_value=[sys_dev, disk_dev]
        ),
        patch.object(oc.ir, "async_create_issue") as create_issue,
    ):
        ctrl.async_cleanup_registries()
        ctrl._sync_repairs()

    calls = dev_reg.async_update_device.call_args_list
    names = {c.args[0]: c.kwargs.get("name") for c in calls}
    assert names == {"sys": "MiNAS System", "disk": "MiNAS Disk"}
    renamed = {
        c.args[0]: c.kwargs["new_entity_id"]
        for c in ent_reg.async_update_entity.call_args_list
    }
    assert renamed == {
        "sensor.omv6_system_cpu": "sensor.minas_system_cpu",
        "sensor.omv6_sda": "sensor.minas_sda",
    }
    assert create_issue.call_args.kwargs["translation_placeholders"] == {
        "name": "MiNAS"
    }


def test_cleanup_removes_stale_old_name_twin_and_renames_custom_name() -> None:
    """Stale twin blocking a renamed entity_id is pruned and custom name updated."""
    ctrl = _make_controller()
    ctrl.config_entry.data["name"] = "OMV6"
    ctrl.config_entry.title = "OMV8"
    ctrl.instance_name = "OMV8"
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1 (Synchrony)"}
    ctrl.active_unique_ids = {"omv6-fs-u1"}
    ent = _ent("omv6-fs-u1", "sensor.omv6_fs_sda1", "fs")
    ent.name = "OMV6 Filesystem sda1"
    twin = SimpleNamespace(unique_id="ghost", config_entry_id="entry-1")
    ent_reg = MagicMock()
    ent_reg.async_get.side_effect = lambda eid: twin
    with (
        patch.object(oc.er, "async_get", return_value=ent_reg),
        patch.object(oc.dr, "async_get", return_value=MagicMock()),
        patch.object(oc.er, "async_entries_for_config_entry", return_value=[ent]),
        patch.object(oc.dr, "async_entries_for_config_entry", return_value=[]),
    ):
        ctrl.async_cleanup_registries()
    ent_reg.async_remove.assert_called_once_with("sensor.omv8_fs_sda1")
    ent_reg.async_update_entity.assert_called_once_with(
        "sensor.omv6_fs_sda1",
        new_entity_id="sensor.omv8_fs_sda1",
        name="OMV8 Filesystem sda1",
    )


@pytest.mark.asyncio
async def test_device_rename_propagates_to_config_entry_title() -> None:
    """Renaming the System device in Devices UI updates config_entry.title."""
    from custom_components.openmediavault import async_setup_entry

    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    listeners: list[Any] = []

    def _listen(event_type: str, cb: Any) -> Any:
        listeners.append((event_type, cb))
        return lambda: None

    hass.bus.async_listen.side_effect = _listen

    entry = _make_controller().config_entry
    entry.title = "OMV6"

    with patch("custom_components.openmediavault.OMVControllerData") as ctrl_cls:
        ctrl = _make_controller()
        ctrl.instance_name = "OMV6"
        ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1 (Synchrony)"}
        ctrl.async_config_entry_first_refresh = AsyncMock()
        ctrl.async_cleanup_registries = MagicMock(return_value=(0, 0))
        ctrl_cls.return_value = ctrl

        assert await async_setup_entry(hass, entry) is True

    assert len(listeners) == 1
    _, handler = listeners[0]

    dev = SimpleNamespace(
        id="sys-dev",
        config_entries={"entry-1"},
        identifiers={("openmediavault", "omv")},
        name="OMV6 System",
        name_by_user="ServidorCasa System",
    )
    dev_reg = MagicMock()
    dev_reg.async_get.return_value = dev

    with patch("custom_components.openmediavault.dr.async_get", return_value=dev_reg):
        handler(
            SimpleNamespace(
                data={
                    "action": "update",
                    "device_id": "sys-dev",
                    "changes": {"name_by_user": "OMV6 System"},
                }
            )
        )

    dev_reg.async_update_device.assert_called_once_with("sys-dev", name_by_user=None)
    hass.config_entries.async_update_entry.assert_called_once_with(
        entry, title="ServidorCasa"
    )


def test_cleanup_second_rename_uses_previous_device_names() -> None:
    """Second consecutive rename (OMV6 -> OMV8 -> MiNAS) renames omv8_* entity_ids."""
    ctrl = _make_controller()
    ctrl.config_entry.data["name"] = "OMV6"
    ctrl.config_entry.title = "MiNAS"
    ctrl.instance_name = "MiNAS"
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1 (Synchrony)"}
    ctrl.active_unique_ids = {"omv6-system_cpuUsage"}
    ctrl.device_names = {("openmediavault", "omv"): "MiNAS System"}
    ctrl.previous_device_names = {"OMV8 System"}
    ent = _ent("omv6-system_cpuUsage", "sensor.omv8_system_cpu", "sys")
    sys_dev = _dev("sys", "8.8.3-1 (Synchrony)")
    sys_dev.name = "MiNAS System"
    ent_reg = MagicMock()
    ent_reg.async_get.return_value = None
    with (
        patch.object(oc.er, "async_get", return_value=ent_reg),
        patch.object(oc.dr, "async_get", return_value=MagicMock()),
        patch.object(oc.er, "async_entries_for_config_entry", return_value=[ent]),
        patch.object(oc.dr, "async_entries_for_config_entry", return_value=[sys_dev]),
    ):
        ctrl.async_cleanup_registries()
    ent_reg.async_update_entity.assert_called_once_with(
        "sensor.omv8_system_cpu", new_entity_id="sensor.minas_system_cpu"
    )


def test_cleanup_skips_when_partial_failure_occurred() -> None:
    """Partial RPC failure during startup blocks orphan deletion."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1"}
    ctrl.active_unique_ids = {"x"}
    ctrl._partial_failure = True
    with patch.object(oc.er, "async_get") as get:
        assert ctrl.async_cleanup_registries() == (0, 0)
        get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_service", ["Plugin", "CpuTemp", "Kvm", "compose"])
async def test_startup_single_rpc_failure_preserves_plugin_and_cputemp_entities(
    failing_service: str,
) -> None:
    """A single failed Plugin, CpuTemp, Kvm, or compose call blocks orphan cleanup."""
    ctrl = _make_controller(smart_disable=True)
    ctrl.active_unique_ids = {"omv-system_cpuUsage"}

    async def _query(service: str, method: str, params=None):
        if service == failing_service:
            return {} if service in ("Kvm", "compose") else None
        if service == "System" and method == "getInformation":
            return {
                "hostname": "omv8",
                "version": "8.8.3-1 (Synchrony)",
                "cpuUtilization": 10.0,
                "memTotal": 4000000000,
                "memUsed": 1000000000,
                "uptime": 120,
                "configDirty": False,
                "rebootRequired": False,
                "availablePkgUpdates": 0,
            }
        if service == "Plugin":
            return [
                {"name": "openmediavault-compose", "installed": True},
                {"name": "openmediavault-kvm", "installed": True},
                {"name": "openmediavault-cputemp", "installed": True},
                {"name": "openmediavault-md", "installed": True},
            ]
        if service in ("DiskMgmt", "FileSystemMgmt", "Network"):
            return []
        if service == "Services":
            return {"data": []}
        if service == "Kvm":
            return {"data": [{"vmname": "vm1", "state": "running"}]}
        if service == "compose":
            return {"data": [{"name": "portainer", "state": "running"}]}
        if service == "MdMgmt":
            return {"data": []}
        if service == "CpuTemp":
            return {"cputemp": 45.0}
        return None

    ctrl.api.async_query.side_effect = _query
    await ctrl._async_update_data()
    assert ctrl._partial_failure is True

    with patch.object(oc.er, "async_get") as get_er:
        assert ctrl.async_cleanup_registries() == (0, 0)
        get_er.assert_not_called()


def test_disk_stable_id_and_legacy_unique_id_migration() -> None:
    """Disks keep persistent WWN/serial IDs across sdX swaps and migrate legacy unique_ids."""
    assert oc._disk_stable_id({"wwn": "0x5000C500", "serialnumber": "S1", "devicename": "sda"}) == "0x5000c500"
    assert oc._disk_stable_id({"wwn": "unknown", "serialnumber": "WD-1234", "devicename": "sdb"}) == "wd-1234"
    assert oc._disk_stable_id({"wwn": "", "serialnumber": "unknown", "devicename": "mmcblk0"}) == "mmcblk0"

    ctrl = _make_controller()
    ctrl.config_entry.data["name"] = "OMV6"
    ctrl.data["disk"] = {
        "0x5000c500": {"devicename": "sdb", "stable_id": "0x5000c500"},
    }
    ent_reg = MagicMock()
    ent_reg.async_get_entity_id.side_effect = (
        lambda dom, _domain, uid: f"{dom}.omv6_sdb"
        if uid in ("omv6-disk-sdb", "omv6-disk_smart_problem-sdb")
        else None
    )
    with patch.object(oc.er, "async_get", return_value=ent_reg):
        assert ctrl.async_migrate_disk_unique_ids() == 2
    assert ent_reg.async_update_entity.call_count == 2

