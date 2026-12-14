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

    # key_secondary + only + skip (key_secondary triggers when primary key is absent)
    res2 = parse_api(
        data={},
        source=[
            {"alt": "eth0", "kind": "phys", "skipme": "yes"},
            {"alt": "eth1", "kind": "phys", "skipme": "no"},
            {"alt": "eth2", "kind": "virt", "skipme": "no"},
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

    # OMVEntity base async methods safely ignore actions on unsupported entities
    ent = OMVEntity("OMV", "", ctrl, SENSOR_TYPES["system_cpuUsage"])
    for meth in (
        ent.system_reboot,
        ent.system_shutdown,
        ent.kvm_start,
        ent.kvm_stop,
        ent.kvm_restart,
        ent.kvm_snapshot,
        ent.compose_start,
        ent.compose_stop,
        ent.compose_restart,
    ):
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
    from unittest.mock import patch as _patch

    hass = MagicMock()
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "pw")
    dead_sess = MagicMock()
    dead_sess.post.side_effect = OSError("unreachable")
    dead_sess.detach = MagicMock()
    with _patch(
        "custom_components.openmediavault.omv_api.async_create_clientsession",
        return_value=dead_sess,
    ):
        assert await api.async_query("System", "getInformation") is None
    dead_sess.detach.assert_called_once()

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
    session.detach = MagicMock()
    api._session = session
    api._connected = True
    assert await api.async_query("Sys", "bad") is None
    assert api.connected() is True

    await api.async_disconnect("testing", "boom")
    assert api.connected() is False
    session.detach.assert_called_once()

    ctrl = _make_controller()
    assert ctrl.option_scan_interval.total_seconds() == 60
    ctrl.api.async_query.return_value = None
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
    """Cover update.py release_summary truncation (>15 packages) and up-to-date state."""
    from custom_components.openmediavault.update import OMVSystemUpdate

    ctrl = _make_ctrl()
    ctrl.data["hwinfo"]["pkgUpdatesAvailable"] = True
    ctrl.data["apt"] = [{"name": f"pkg-{i}", "version": "1.0"} for i in range(17)]
    upd = OMVSystemUpdate("OMV", ctrl)
    assert upd.latest_version == "8.8.3-1 (+17 pkg)"
    summary = upd.release_summary
    assert summary is not None
    assert "pkg-0" in summary and "and 2 more" in summary

    ctrl.data["apt"] = []
    ctrl.data["hwinfo"]["availablePkgUpdates"] = 3
    assert upd.release_summary == "3 package update(s) available in OpenMediaVault."

    ctrl.data["hwinfo"]["pkgUpdatesAvailable"] = False
    assert upd.latest_version == upd.installed_version
    assert upd.release_summary is None

    ctrl.data["hwinfo"] = {}
    assert upd.latest_version is None


@pytest.mark.asyncio
async def test_init_device_listener_guards_and_config_flow_errors() -> None:
    """Cover __init__.py event guards, config_flow error paths, and omv_api HTTP errors."""
    from types import SimpleNamespace
    from unittest.mock import patch
    from homeassistant.helpers.device_registry import DeviceEntry
    from custom_components.openmediavault import (
        async_remove_config_entry_device,
        async_setup_entry,
    )
    from custom_components.openmediavault.config_flow import OMVConfigFlow

    # async_remove_config_entry_device when runtime_data missing
    no_rt_entry = ConfigEntry(data={CONF_NAME: "OMV", CONF_HOST: "1.2.3.4"})
    assert (
        await async_remove_config_entry_device(
            MagicMock(), no_rt_entry, DeviceEntry(identifiers=set())
        )
        is True
    )

    # Device rename event guard branches
    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    listeners: list = []
    hass.bus.async_listen.side_effect = lambda ev, cb: listeners.append(cb) or (lambda: None)
    entry = _make_controller().config_entry
    with patch("custom_components.openmediavault.OMVControllerData") as cls:
        c = _make_controller()
        c.data["hwinfo"] = {"hostname": "omv", "version": "8.8.3-1"}
        c.async_config_entry_first_refresh = AsyncMock()
        c.async_cleanup_registries = MagicMock(return_value=(0, 0))
        cls.return_value = c
        assert await async_setup_entry(hass, entry) is True
    cb = listeners[0]
    cb(SimpleNamespace(data={"action": "create"}))
    cb(SimpleNamespace(data={"action": "update", "changes": {}}))
    dev_reg = MagicMock()
    dev_reg.async_get.return_value = None
    with patch("custom_components.openmediavault.dr.async_get", return_value=dev_reg):
        cb(SimpleNamespace(data={"action": "update", "device_id": "x", "changes": {"name_by_user": "a"}}))
        dev_reg.async_get.return_value = SimpleNamespace(
            id="x", config_entries={"entry-1"}, identifiers=set(), name="OMV Disk", name_by_user="Disk2"
        )
        cb(SimpleNamespace(data={"action": "update", "device_id": "x", "changes": {"name_by_user": "a"}}))

    # ConfigFlow duplicate name + connection error + reauth error
    flow = OMVConfigFlow()
    flow.hass = MagicMock()
    flow.hass.config_entries.async_entries.return_value = [entry]
    flow.async_show_form = MagicMock(return_value={"type": "form"})
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    res_dup = await flow.async_step_user(
        {CONF_NAME: "OMV", CONF_HOST: "h", CONF_USERNAME: "u", CONF_PASSWORD: "p", CONF_SSL: False, CONF_VERIFY_SSL: True}
    )
    assert res_dup["type"] == "form"

    flow.hass.config_entries.async_entries.return_value = []
    flow._async_test_connection = AsyncMock(return_value="cannot_connect")
    res_err = await flow.async_step_user(
        {CONF_NAME: "OMV2", CONF_HOST: "h", CONF_USERNAME: "u", CONF_PASSWORD: "p", CONF_SSL: False, CONF_VERIFY_SSL: True}
    )
    assert res_err["type"] == "form"

    flow._get_reauth_entry = MagicMock(return_value=entry)
    res_reauth_err = await flow.async_step_reauth_confirm({CONF_USERNAME: "u", CONF_PASSWORD: "p"})
    assert res_reauth_err["type"] == "form"

    # Non-500 HTTP error in async_query disconnects
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "pw")
    session = MagicMock()
    resp = MagicMock()
    resp.status = 403
    resp.text = AsyncMock(return_value="Forbidden")
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=resp)
    ctx.__aexit__ = AsyncMock(return_value=None)
    session.post.return_value = ctx
    session.detach = MagicMock()
    api._session = session
    api._connected = True
    assert await api.async_query("Sys", "get") is None
    assert api.connected() is False

    # JSONDecodeError in async_query
    resp.status = 200
    resp.text = AsyncMock(return_value="not-valid-json")
    api._connected = True
    assert await api.async_query("Sys", "get") is None

    # OMVComposeButton error guards (disconnected & missing container)
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.openmediavault.button import (
        COMPOSE_BUTTON_DESCRIPTIONS,
        OMVComposeButton,
    )

    cctrl = _make_ctrl()
    cbtn = OMVComposeButton("OMV", "portainer", cctrl, COMPOSE_BUTTON_DESCRIPTIONS[0])
    cctrl.data["compose"] = {}
    assert cbtn.available is False
    with pytest.raises(HomeAssistantError):
        await cbtn.async_press()
    cctrl.connected.return_value = False
    with pytest.raises(HomeAssistantError):
        await cbtn.async_press()

    # Cover can_skip missing-key empty match and model_update_items skip_empty
    skipped = parse_api(
        data={},
        source=[{"id": "1"}, {"id": "2", "opt": "x"}],
        key="id",
        skip=[{"name": "opt", "value": ""}],
        vals=[{"name": "id"}],
    )
    assert list(skipped.keys()) == ["2"]

    # Cover sensor.py KVM/Compose missing-name HomeAssistantError guards
    from custom_components.openmediavault.sensor import OMVComposeSensor, OMVKVMSensor

    sctrl = _make_ctrl()
    sctrl.data["kvm"]["vm1"]["state"] = "running"
    kvm_s = OMVKVMSensor("OMV", "vm1", sctrl, SENSOR_TYPES["kvm"])
    with pytest.raises(HomeAssistantError):
        await kvm_s.kvm_start()

    sctrl.data["compose"]["portainer"]["name"] = ""
    comp_s = OMVComposeSensor("OMV", "portainer", sctrl, SENSOR_TYPES["compose"])
    with pytest.raises(HomeAssistantError):
        await comp_s.compose_start()

    # Verify async_create_clientsession receives verify_ssl and post() does not override ssl
    from unittest.mock import patch

    ssl_api = OpenMediaVaultAPI(
        MagicMock(), "omv.local", "admin", "pw", use_ssl=True, verify_ssl=True
    )
    fake_sess = MagicMock()
    fake_sess.post.return_value = ctx
    fake_sess.detach = MagicMock()
    fake_sess.cookie_jar = []
    resp.status = 200
    resp.text = AsyncMock(return_value='{"response": {"authenticated": true}}')
    with patch(
        "custom_components.openmediavault.omv_api.async_create_clientsession",
        return_value=fake_sess,
    ) as create_sess:
        assert await ssl_api.async_connect() is True
    assert create_sess.call_args.kwargs["verify_ssl"] is True
    assert "ssl" not in fake_sess.post.call_args.kwargs
