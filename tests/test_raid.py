"""Unit tests for OMV software RAID (mdadm) monitoring across OMV 5/6 and 7/8."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from custom_components.openmediavault import omv_controller as oc
from custom_components.openmediavault.binary_sensor import OMVBinarySensor
from custom_components.openmediavault.binary_sensor_types import (
    SENSOR_TYPES as BIN_TYPES,
)
from custom_components.openmediavault.sensor import OMVSensor
from custom_components.openmediavault.sensor_types import SENSOR_TYPES

from test_omv_controller import _make_controller  # type: ignore[import-not-found]

_RESHAPE_DETAIL = """\
Raid Level        : raid6
Array Size        : 65.48 TiB
Raid Devices      : 9
Total Devices     : 9
State             : clean, reshaping
Active Devices    : 9
Working Devices   : 9
Failed Devices    : 0
Spare Devices     : 0
Layout            : left-symmetric
Chunk Size        : 512K
Consistency Policy: bitmap
Reshape Status    : 1% complete
Delta Devices     : 1, (8->9)
"""


@pytest.mark.asyncio
async def test_raid_mdmgmt_reshape_and_degraded_repairs() -> None:
    """OMV 7/8 uses MdMgmt when openmediavault-md is installed and parses reshape/degraded."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"hostname": "omv8", "version": "8.8.3-1 (Synchrony)"}
    ctrl.data["plugin"] = {"openmediavault-md": {"installed": True}}

    async def _query(service: str, method: str, params=None):
        assert service == "MdMgmt"
        if method == "getList":
            return {
                "data": [
                    {
                        "devicefile": "/dev/md0",
                        "uuid": "e1869138:e3f094b5:7b37ba42:4aa7d8e4",
                        "name": "tank",
                        "level": "raid6",
                        "numdevices": 9,
                        "devices": ["/dev/sdb", "/dev/sdc"],
                        "size": "72000020152320",
                        "state": "clean, reshaping",
                    }
                ]
            }
        return {"detail": _RESHAPE_DETAIL}

    ctrl.api.async_query.side_effect = _query
    await ctrl.async_get_raid()

    uid = "e1869138:e3f094b5:7b37ba42:4aa7d8e4"
    raid = ctrl.data["raid"][uid]
    assert raid["devicename"] == "md0"
    assert raid["state"] == "clean, reshaping"
    assert raid["progress"] == 1
    assert raid["active_devices"] == 9
    assert raid["failed_devices"] == 0
    assert raid["layout"] == "left-symmetric"
    assert raid["chunk_size"] == "512K"
    assert raid["delta_devices"] == "1, (8->9)"
    assert raid["raid_problem"] is False

    # Entities expose state, progress %, and binary problem
    state_ent = OMVSensor("OMV", uid, ctrl, SENSOR_TYPES["raid"])
    assert state_ent.native_value == "clean, reshaping"
    assert state_ent.extra_state_attributes["level"] == "raid6"
    assert state_ent.extra_state_attributes["active_devices"] == 9

    prog_ent = OMVSensor("OMV", uid, ctrl, SENSOR_TYPES["raid_progress"])
    assert prog_ent.native_value == 1

    prob_ent = OMVBinarySensor("OMV", uid, ctrl, BIN_TYPES["raid_problem"])
    assert prob_ent.is_on is False

    # Simulate degraded state -> creates Repair issue; healthy -> deletes Repair issue
    raid["raid_problem"] = True
    with (
        patch.object(oc.ir, "async_create_issue") as create_issue,
        patch.object(oc.ir, "async_delete_issue") as delete_issue,
    ):
        ctrl._sync_repairs()
        assert any(
            c.kwargs.get("translation_key") == "raid_problem"
            for c in create_issue.call_args_list
        )
        raid["raid_problem"] = False
        ctrl._sync_repairs()
        assert any("raid_" in c.args[2] for c in delete_issue.call_args_list)


@pytest.mark.asyncio
async def test_raid_omv56_uses_raidmgmt_and_omv8_without_plugin_skips() -> None:
    """OMV 5/6 uses RaidMgmt; OMV 8 without openmediavault-md skips RAID polling."""
    ctrl = _make_controller()
    ctrl.data["hwinfo"] = {"hostname": "omv6", "version": "6.9.16-1 (Shaitan)"}
    ctrl.data["plugin"] = {}
    assert ctrl._raid_rpc_service() == "RaidMgmt"

    ctrl.api.async_query.return_value = None
    await ctrl.async_get_raid()
    assert ctrl._partial_failure is True

    ctrl_no_raid = _make_controller()
    ctrl_no_raid.data["hwinfo"] = {"hostname": "omv8", "version": "8.8.3-1 (Synchrony)"}
    ctrl_no_raid.data["plugin"] = {}
    assert ctrl_no_raid._raid_rpc_service() is None
    await ctrl_no_raid.async_get_raid()
    ctrl_no_raid.api.async_query.assert_not_called()
