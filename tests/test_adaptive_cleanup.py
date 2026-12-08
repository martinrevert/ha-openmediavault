"""Tests for adaptive OMV version identification and orphan registry cleanup."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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


@pytest.mark.parametrize(
    ("name", "version", "expected"),
    [
        ("OMV6", "8.8.3-1 (Synchrony)", "OMV8"),
        ("omv 6", "7.7.24-7 (Sandworm)", "omv 7"),
        ("OMV6", "10.0.1-1 (Future)", "OMV10"),
        ("OMV8", "6.9.16-1 (Shaitan)", "OMV6"),
        ("MyNAS", "8.8.3-1", "MyNAS"),
        ("OMV6", "unknown", "OMV6"),
    ],
)
def test_display_name_adapts_to_major(name: str, version: str, expected: str) -> None:
    ctrl = _make_controller()
    ctrl.instance_name = name
    ctrl.data["hwinfo"] = {"version": version}
    assert ctrl.display_name == expected


def test_cleanup_renames_devices_entities_and_title() -> None:
    ctrl = _make_controller()
    ctrl.instance_name = "OMV6"
    ctrl.config_entry.title = "OMV6"
    ctrl.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1 (Synchrony)"}
    ctrl.active_unique_ids = {"omv6-system_cpuUsage", "omv6-disk-sda"}
    entities = [
        _ent("omv6-system_cpuUsage", "sensor.omv6_system_cpu", "sys"),
        _ent("omv6-disk-sda", "sensor.omv6_sda", "disk"),
    ]
    sys_dev = _dev("sys", "8.8.3-1 (Synchrony)")
    sys_dev.name = "OMV6 System"
    disk_dev = _dev("disk", "8.8.3-1 (Synchrony)", via="sys")
    disk_dev.name = "OMV6 Disk"
    ent_reg, dev_reg = MagicMock(), MagicMock()
    ent_reg.async_get.side_effect = lambda eid: None
    with (
        patch.object(oc.er, "async_get", return_value=ent_reg),
        patch.object(oc.dr, "async_get", return_value=dev_reg),
        patch.object(oc.er, "async_entries_for_config_entry", return_value=entities),
        patch.object(
            oc.dr, "async_entries_for_config_entry", return_value=[sys_dev, disk_dev]
        ),
    ):
        ctrl.async_cleanup_registries()

    calls = dev_reg.async_update_device.call_args_list
    names = {c.args[0]: c.kwargs.get("name") for c in calls}
    assert names == {"sys": "OMV8 System", "disk": "OMV8 Disk"}
    renamed = {
        c.args[0]: c.kwargs["new_entity_id"]
        for c in ent_reg.async_update_entity.call_args_list
    }
    assert renamed == {
        "sensor.omv6_system_cpu": "sensor.omv8_system_cpu",
        "sensor.omv6_sda": "sensor.omv8_sda",
    }
    ctrl.hass.config_entries.async_update_entry.assert_called_once_with(
        ctrl.config_entry, title="OMV8"
    )

def test_cleanup_removes_stale_old_version_twin_and_renames_custom_name() -> None:
    ctrl = _make_controller()
    ctrl.instance_name = "OMV6"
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
