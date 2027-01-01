"""End-to-end tests against real Home Assistant Core via pytest-homeassistant-custom-component."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.openmediavault.const import DOMAIN


def _fake_rpc_router(service: str, method: str, params: Any = None) -> Any:
    """Return realistic OpenMediaVault 8 RPC responses for full HA Core setup."""
    if service == "System" and method == "getInformation":
        return {
            "hostname": "omv8",
            "version": "8.11.0-3 (Synchrony)",
            "cpuUtilization": 14.5,
            "memTotal": 16 * 1073741824,
            "memUsed": 6 * 1073741824,
            "memUtilization": 0.375,
            "loadAverage": {"1min": 0.4, "5min": 0.3, "15min": 0.2},
            "uptime": 7200,
            "configDirty": False,
            "rebootRequired": False,
            "availablePkgUpdates": 0,
        }
    if service == "Plugin" and method == "enumeratePlugins":
        return [
            {"name": "openmediavault-compose", "installed": True},
            {"name": "openmediavault-cputemp", "installed": True},
            {"name": "openmediavault-k8s", "installed": True},
        ]
    if service == "DiskMgmt" and method == "enumerateDevices":
        return [
            {
                "devicename": "sda",
                "canonicaldevicefile": "/dev/sda",
                "size": "1000204886016",
                "vendor": "ATA",
                "model": "WDC WD10EFRX",
                "serialnumber": "WD-123456",
                "wwn": "0x50014ee201234567",
            }
        ]
    if service == "Smart" and method == "getList":
        return {
            "data": [
                {
                    "devicename": "sda",
                    "temperature": 34,
                    "overallstatus": "GOOD",
                    "monitor": True,
                }
            ]
        }
    if service == "Smart" and method == "getAttributes":
        return [
            {"id": 5, "attrname": "Reallocated_Sector_Ct", "rawvalue": "0"},
            {"id": 9, "attrname": "Power_On_Hours", "rawvalue": "1000"},
        ]
    if service == "FileSystemMgmt" and method == "enumerateFilesystems":
        return [
            {
                "uuid": "fs-uuid-1",
                "devicename": "sda1",
                "type": "ext4",
                "mounted": True,
                "size": 1000 * 1073741824,
                "available": 400 * 1073741824,
                "percentage": 60,
            }
        ]
    if service == "Network" and method == "enumerateDevices":
        return [
            {
                "uuid": "net-uuid-1",
                "devicename": "end0",
                "type": "ethernet",
                "link": True,
                "wol": True,
                "macaddress": "aa:bb:cc:dd:ee:ff",
                "stats": {"rx_bytes": 10000, "tx_bytes": 5000},
            }
        ]
    if service == "Services" and method == "getStatus":
        return {
            "data": [
                {"name": "ssh", "title": "SSH", "enabled": True, "running": True},
                {"name": "k3s", "title": "Kubernetes", "enabled": True, "running": True},
            ]
        }
    if service == "Kubectl" and method == "getList":
        ktype = params["type"]
        if ktype == "nodes":
            return {"data": [{"status": {"allocatable": {"cpu": "4"}}}]}
        if ktype == "podmetrics.metrics.k8s.io":
            return {
                "data": [
                    {
                        "metadata": {"namespace": "default", "name": "web-abc-1"},
                        "containers": [{"usage": {"cpu": "100m", "memory": "64Mi"}}],
                    }
                ]
            }
        return {
            "data": [
                {
                    "kind": "Deployment",
                    "metadata": {"namespace": "default", "name": "web", "generation": 1},
                    "spec": {"replicas": 1},
                    "status": {
                        "readyReplicas": 1,
                        "updatedReplicas": 1,
                        "observedGeneration": 1,
                    },
                },
                {
                    "kind": "ReplicaSet",
                    "metadata": {
                        "namespace": "default",
                        "name": "web-abc",
                        "ownerReferences": [{"kind": "Deployment", "name": "web"}],
                    },
                },
                {
                    "kind": "Pod",
                    "metadata": {
                        "namespace": "default",
                        "name": "web-abc-1",
                        "ownerReferences": [{"kind": "ReplicaSet", "name": "web-abc"}],
                    },
                    "status": {
                        "containerStatuses": [
                            {"restartCount": 0, "image": "nginx:1", "ready": True}
                        ]
                    },
                },
            ]
        }
    if service == "compose" and method == "getContainerList":
        return {
            "data": [
                {
                    "name": "mariadb",
                    "image": "mariadb:11",
                    "project": "db",
                    "service": "mariadb",
                    "state": "running",
                    "status": "Up 2 days (healthy)",
                }
            ]
        }
    if service == "compose" and method == "getFileList":
        return {
            "data": [
                {"uuid": "stack-uuid-1", "name": "db", "description": "DB", "status": "UP"}
            ]
        }
    if service == "CpuTemp" and method == "get":
        return {"cputemp": 45.2}
    return None


@pytest.mark.asyncio
async def test_real_ha_core_setup_entities_devices_and_unload(
    hass: HomeAssistant,
) -> None:
    """Full setup, entity/device registration, and clean unload on real HA Core."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="OMV8",
        data={
            CONF_NAME: "OMV8",
            CONF_HOST: "192.168.1.50",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.openmediavault.omv_controller.OpenMediaVaultAPI"
    ) as mock_api_cls:
        api = mock_api_cls.return_value
        api.connected = MagicMock(return_value=True)
        api.has_reconnected = MagicMock(return_value=False)
        api.async_connect = AsyncMock(return_value=True)
        api.async_close = AsyncMock()
        api.async_query = AsyncMock(side_effect=_fake_rpc_router)
        api.error = None
        api.last_error_body = ""

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        dev_reg = dr.async_get(hass)
        devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
        device_names = {d.name for d in devices}
        assert "OMV8 System" in device_names
        assert "OMV8 Compose" in device_names
        assert "OMV8 Disk" in device_names
        assert "OMV8 Filesystem" in device_names
        assert "OMV8 Services" in device_names
        assert "OMV8 Kubernetes" in device_names

        ent_reg = er.async_get(hass)
        entities = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        domains = {e.domain for e in entities}
        assert {"sensor", "binary_sensor", "button", "switch", "update"} <= domains
        unique_ids = {e.unique_id for e in entities}
        assert "omv8-k8s_state-default/deployment/web" in unique_ids
        assert "omv8-k8s_recreate_pods-default/deployment/web" in unique_ids
        assert "omv8-k8s_total" in unique_ids

        # Verify states in real HA state machine
        assert hass.states.get("switch.omv8_compose_mariadb") is not None
        assert hass.states.get("switch.omv8_compose_mariadb").state == "on"
        assert hass.states.get("update.omv8_system_system_updates") is not None

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        api.async_close.assert_awaited_once()
