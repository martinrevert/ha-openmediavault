"""Additional unit tests targeting >=95% Platinum coverage across core modules."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_SSL, CONF_USERNAME, CONF_VERIFY_SSL

from custom_components.openmediavault.apiparser import parse_api
from custom_components.openmediavault.binary_sensor import (
    OMVBinarySensor,
    async_setup_entry as binary_setup_entry,
)
from custom_components.openmediavault.binary_sensor_types import (
    OMVBinarySensorEntityDescription,
    SENSOR_TYPES as BIN_TYPES,
)
from custom_components.openmediavault.model import OMVEntity, model_async_setup_entry
from custom_components.openmediavault.omv_api import OpenMediaVaultAPI
from custom_components.openmediavault.sensor import (
    OMVSensor,
    async_setup_entry as sensor_setup_entry,
)
from custom_components.openmediavault.sensor_types import SENSOR_TYPES

from test_entities_and_flows import _make_ctrl  # type: ignore[import-not-found]
from test_omv_controller import _make_controller  # type: ignore[import-not-found]


def test_apiparser_advanced_branches() -> None:
    """Cover parse_api dict source, key_secondary, key_search, only, skip, zfs, and float regex."""
    # Single dict source + ZFS without uuid + float regex fallback
    res = parse_api(
        data={},
        source={"type": "zfs", "devicefile": "/dev/zvol/pool1", "rate": "12.567"},
        key="uuid",
        vals=[{"name": "rate", "default": 0.0}],
    )
    assert res["/dev/zvol/pool1"]["rate"] == 12.57

    # key_secondary + only + skip
    res2 = parse_api(
        data={},
        source=[
            {"id": "", "alt": "eth0", "kind": "phys", "skipme": "yes"},
            {"id": "", "alt": "eth1", "kind": "phys", "skipme": "no"},
            {"id": "", "alt": "eth2", "kind": "virt", "skipme": "no"},
        ],
        key="id",
        key_secondary="alt",
        only=[{"key": "kind", "value": "phys"}],
        skip=[{"name": "skipme", "value": "yes"}],
        vals=[{"name": "alt"}],
    )
    assert list(res2.keys()) == ["eth1"]

    # key_search + ensure_vals with uid + fill_vals_proc with unknown key
    res3 = parse_api(
        data=res2,
        source=[{"alt": "eth1", "speed": 1000}],
        key_search="alt",
        vals=[{"name": "speed", "default": 0}],
        ensure_vals=[{"name": "mtu", "default": 1500}],
        val_proc=[
            [
                {"name": "label"},
                {"action": "combine"},
                {"key": "missing_key"},
                {"text": "-ok"},
            ]
        ],
    )
    assert res3["eth1"]["mtu"] == 1500
    assert res3["eth1"]["label"] == "unknown-ok"

    # Empty source with no key fills defaults
    res4 = parse_api(data={}, source=[], vals=[{"name": "x", "default": "d"}])
    assert res4["x"] == "d"


@pytest.mark.asyncio
async def test_platform_setup_and_model_branches() -> None:
    """Cover sensor/binary_sensor async_setup_entry, model_async_setup_entry, and OMVEntity methods."""
    ctrl = _make_ctrl()
    ctrl.async_add_listener = MagicMock(return_value=lambda: None)
    entry = ConfigEntry(
        data={
            CONF_NAME: "OMV",
            CONF_HOST: "192.168.1.10",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "pw",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        }
    )
    entry.runtime_data = ctrl

    added_s: list = []
    await sensor_setup_entry(MagicMock(), entry, added_s.extend)
    assert len(added_s) > 0

    added_b: list = []
    await binary_setup_entry(MagicMock(), entry, added_b.extend)
    assert len(added_b) > 0

    # model_async_setup_entry registers services and listener
    added_m: list = []
    await model_async_setup_entry(
        MagicMock(),
        entry,
        added_m.extend,
        [("dummy_svc", None, "start")],
        {"system_cpuUsage": SENSOR_TYPES["system_cpuUsage"]},
        {"OMVSensor": OMVSensor},
    )
    assert len(added_m) == 1

    # OMVEntity base async methods raise NotImplementedError
    ent = OMVEntity("OMV", "", ctrl, SENSOR_TYPES["system_cpuUsage"])
    for meth in (ent.start, ent.stop, ent.restart, ent.reload, ent.snapshot):
        with pytest.raises(NotImplementedError):
            await meth()

    # Dynamic ha_group="data__..." & ha_connection_value="data__..." & available False
    dyn_desc = OMVBinarySensorEntityDescription(
        key="dyn",
        name="Dyn",
        ha_group="data__title",
        ha_connection="custom_conn",
        ha_connection_value="data__name",
        data_path="service",
        data_is_on="running",
        data_name="title",
        data_reference="name",
    )
    dyn = OMVBinarySensor("OMV", "ssh", ctrl, dyn_desc)
    info = dyn.device_info
    assert info["connections"] == {("custom_conn", "ssh")}
    assert info["name"] == "OMV SSH"

    ctrl.connected.return_value = False
    assert dyn.available is False

    # OMVBinarySensor icon=None when icon_enabled is empty
    ctrl.connected.return_value = True
    reb = OMVBinarySensor("OMV", "", ctrl, BIN_TYPES["system_rebootRequired"])
    assert reb.icon is None

    # OMVSensor data__ uom and None uom
    kvm_sensor = OMVSensor("OMV", "vm1", ctrl, SENSOR_TYPES["kvm"])
    assert kvm_sensor.native_unit_of_measurement is None
    dyn_uom_desc = SENSOR_TYPES["system_cpuUsage"]
    object.__setattr__(dyn_uom_desc, "native_unit_of_measurement", "data__uptime")
    try:
        ctrl.data["hwinfo"]["uptime"] = "hours"
        cpu = OMVSensor("OMV", "", ctrl, dyn_uom_desc)
        assert cpu.native_unit_of_measurement == "hours"
    finally:
        object.__setattr__(dyn_uom_desc, "native_unit_of_measurement", "%")


@pytest.mark.asyncio
async def test_api_error_strings_and_controller_partial_failures() -> None:
    """Cover error_to_strings branches, async_disconnect, and controller None RPCs."""
    hass = MagicMock()
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "pw")
    assert await api.async_query("System", "getInformation") is None

    for msg, expected in [
        ("Incorrect username or password", "wrong_login"),
        ("certificate verify failed", "ssl_verify_failed"),
        ("Some unknown error", "cannot_connect"),
    ]:
        api.error_to_strings(msg)
        assert api.error == expected

    # async_query RPC error (non-5001) returns None without disconnecting
    session = MagicMock()
    resp = MagicMock()
    resp.status = 200
    resp.text = AsyncMock(
        return_value='{"response": null, "error": {"code": 9999, "message": "Other"}}'
    )
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=resp)
    ctx.__aexit__ = AsyncMock(return_value=None)
    session.post.return_value = ctx
    session.close = AsyncMock()
    api._session = session
    api._connected = True
    assert await api.async_query("Sys", "bad") is None
    assert api.connected() is True

    await api.async_disconnect("testing", "boom")
    assert api.connected() is False

    ctrl = _make_controller()
    assert ctrl.option_scan_interval.total_seconds() == 60
    ctrl.api.async_query.return_value = None
    await ctrl.async_get_hwinfo()
    await ctrl.async_get_disk()
    await ctrl.async_get_fs()
    await ctrl.async_get_service()
    await ctrl.async_get_network()
    await ctrl.async_get_kvm()
    await ctrl.async_get_compose()
    assert ctrl._partial_failure is True
    await ctrl.async_get_cputemp()
    await ctrl.async_get_apt()


def test_update_entity_release_notes_many_packages() -> None:
    """Cover update.py release_notes truncation (>10 packages) and up-to-date state."""
    from custom_components.openmediavault.update import OMVSystemUpdate

    ctrl = _make_ctrl()
    ctrl.data["hwinfo"]["pkgUpdatesAvailable"] = True
    ctrl.data["apt"] = [{"name": f"pkg-{i}", "version": "1.0"} for i in range(12)]
    upd = OMVSystemUpdate("OMV", ctrl)
    assert upd.latest_version == "12 updates available"
    notes = upd.release_notes()
    assert notes is not None
    assert "pkg-0" in notes and "and 2 more" in notes

    ctrl.data["hwinfo"]["pkgUpdatesAvailable"] = False
    ctrl.data["apt"] = []
    assert upd.latest_version == upd.installed_version
    assert upd.release_notes() is None
