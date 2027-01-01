"""Tests for Kubernetes (openmediavault-k8s) parsing, polling, actions, and Repairs."""

from __future__ import annotations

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

from custom_components.openmediavault.button import (
    OMVK8sRecreateButton,
    async_setup_entry as async_setup_buttons,
)
from custom_components.openmediavault.const import CONF_SELECTED_K8S
from custom_components.openmediavault.k8s import (
    build_k8s_workloads,
    is_valid_dns1123,
    parse_k8s_cpu_millicores,
    parse_k8s_memory_mib,
    parse_node_allocatable_cpu_millicores,
    parse_pod_metrics,
)
from custom_components.openmediavault.omv_api import OMVTimeoutError
from custom_components.openmediavault.omv_controller import (
    K8S_REPAIR_GRACE_SECONDS,
    OMVControllerData,
)


def _make_ctrl(options: dict[str, Any] | None = None) -> OMVControllerData:
    entry = ConfigEntry(
        entry_id="entry-k8s",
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
    ctrl = OMVControllerData(MagicMock(), entry)
    ctrl.api = MagicMock()
    ctrl.api.connected.return_value = True
    ctrl.api.async_query = AsyncMock()
    ctrl.async_request_refresh = AsyncMock()
    return ctrl


def _items() -> list[dict[str, Any]]:
    return [
        {
            "kind": "Deployment",
            "metadata": {"namespace": "default", "name": "web", "generation": 2},
            "spec": {"replicas": 2},
            "status": {"readyReplicas": 2, "updatedReplicas": 2, "observedGeneration": 2},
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
                    {"restartCount": 2, "image": "nginx:1", "ready": True, "state": {}}
                ]
            },
        },
        {
            "kind": "Pod",
            "metadata": {
                "namespace": "default",
                "name": "web-abc-2",
                "ownerReferences": [{"kind": "ReplicaSet", "name": "web-abc"}],
            },
            "status": {
                "containerStatuses": [
                    {"restartCount": 1, "image": "nginx:1", "ready": True, "state": {}}
                ]
            },
        },
        {
            "kind": "StatefulSet",
            "metadata": {"namespace": "db", "name": "pg", "generation": 1},
            "spec": {"replicas": 1},
            "status": {"readyReplicas": 0, "updatedReplicas": 1, "observedGeneration": 1},
        },
        {
            "kind": "Pod",
            "metadata": {
                "namespace": "db",
                "name": "pg-0",
                "ownerReferences": [{"kind": "StatefulSet", "name": "pg"}],
            },
            "status": {
                "containerStatuses": [
                    {
                        "restartCount": 5,
                        "image": "postgres:16",
                        "ready": False,
                        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                    }
                ]
            },
        },
        {
            "kind": "DaemonSet",
            "metadata": {"namespace": "kube-system", "name": "agent", "generation": 1},
            "status": {
                "desiredNumberScheduled": 0,
                "numberReady": 0,
                "updatedNumberScheduled": 0,
                "observedGeneration": 1,
            },
        },
        {
            "kind": "Deployment",
            "metadata": {"namespace": "default", "name": "rolling", "generation": 3},
            "spec": {"replicas": 1},
            "status": {"readyReplicas": 1, "updatedReplicas": 0, "observedGeneration": 2},
        },
        {
            "kind": "Pod",
            "metadata": {
                "namespace": "default",
                "name": "job-pod",
                "ownerReferences": [{"kind": "Job", "name": "batch"}],
            },
        },
        {"kind": "Job", "metadata": {"namespace": "default", "name": "batch"}},
        {"kind": "Deployment", "metadata": {}},
        "garbage",
    ]


def test_quantity_parsers_and_dns1123() -> None:
    """Kubernetes CPU/memory quantities and DNS-1123 names parse strictly."""
    assert parse_k8s_cpu_millicores("250m") == 250.0
    assert parse_k8s_cpu_millicores("2") == 2000.0
    assert parse_k8s_cpu_millicores("12500000n") == pytest.approx(12.5)
    assert parse_k8s_cpu_millicores("500u") == pytest.approx(0.5)
    assert parse_k8s_cpu_millicores("1x") is None
    assert parse_k8s_cpu_millicores("abc") is None
    assert parse_k8s_cpu_millicores(None) is None

    assert parse_k8s_memory_mib("128Mi") == 128.0
    assert parse_k8s_memory_mib("1Gi") == 1024.0
    assert parse_k8s_memory_mib("1048576") == 1.0
    assert parse_k8s_memory_mib("1024Ki") == 1.0
    assert parse_k8s_memory_mib("1M") == pytest.approx(0.9537, abs=1e-3)
    assert parse_k8s_memory_mib("5Zi") is None
    assert parse_k8s_memory_mib(None) is None
    assert parse_k8s_memory_mib("x") is None

    assert is_valid_dns1123("my-app-1")
    for bad in ("", "My-App", "a b", "a;rm", "-a", "a-", "a" * 64, 5):
        assert not is_valid_dns1123(bad)  # type: ignore[arg-type]

    assert parse_node_allocatable_cpu_millicores(
        [{"status": {"allocatable": {"cpu": "4"}}}, {"status": {"allocatable": {"cpu": "500m"}}}, "x", {"status": {}}]
    ) == 4500.0


def test_pod_metrics_and_workload_states() -> None:
    """Pod->ReplicaSet->Deployment resolution, states, metrics, and Job skipping."""
    metrics = parse_pod_metrics(
        [
            {
                "metadata": {"namespace": "default", "name": "web-abc-1"},
                "containers": [
                    {"usage": {"cpu": "100m", "memory": "64Mi"}},
                    {"usage": {"cpu": "50m", "memory": "32Mi"}},
                    "bad",
                ],
            },
            {
                "metadata": {"namespace": "default", "name": "web-abc-2"},
                "containers": [{"usage": {"cpu": "50m", "memory": "32Mi"}}],
            },
            {"metadata": {}},
            "bad",
        ]
    )
    wls = build_k8s_workloads(_items(), metrics, node_cpu_millicores=4000.0)

    web = wls["default/deployment/web"]
    assert web["state"] == "running"
    assert sorted(web["pods"]) == ["web-abc-1", "web-abc-2"]
    assert web["restarts"] == 3
    assert web["images"] == ["nginx:1"]
    assert web["cpu_millicores"] == 200.0
    assert web["memory_mib"] == 128.0
    assert web["cpu_percent"] == 5.0
    assert web["device_group"] == "Kubernetes default/web"

    pg = wls["db/statefulset/pg"]
    assert pg["state"] == "unavailable"
    assert pg["issues"] == ["CrashLoopBackOff"]
    assert pg["cpu_percent"] is None

    assert wls["kube-system/daemonset/agent"]["state"] == "scaled_down"
    assert wls["default/deployment/rolling"]["state"] == "progressing"
    assert not any("job" in uid for uid in wls)
    assert "job-pod" not in [p for w in wls.values() for p in w["pods"]]

    # Degraded: some replicas ready, but a container was OOMKilled
    items = _items()
    items[4]["status"]["readyReplicas"] = 1
    items[5]["status"]["containerStatuses"][0]["state"] = {}
    items[5]["status"]["containerStatuses"][0]["lastState"] = {
        "terminated": {"reason": "OOMKilled"}
    }
    items[5]["status"]["containerStatuses"][0]["ready"] = False
    wls2 = build_k8s_workloads(items)
    assert wls2["db/statefulset/pg"]["state"] == "degraded"
    assert wls2["db/statefulset/pg"]["issues"] == ["OOMKilled"]

    # Partial readiness without container issues is degraded too
    items = _items()
    items[0]["status"]["readyReplicas"] = 1
    assert build_k8s_workloads(items)["default/deployment/web"]["state"] == "degraded"


def test_k8s_enabled_double_gate() -> None:
    """Kubernetes is only polled when the plugin is installed AND k3s is enabled+running."""
    ctrl = _make_ctrl()
    assert ctrl._k8s_enabled() is False
    ctrl.data["plugin"] = {"openmediavault-k8s": {"installed": True}}
    assert ctrl._k8s_enabled() is False
    ctrl.data["service"] = {"k3s": {"enabled": True, "running": False}}
    assert ctrl._k8s_enabled() is False
    ctrl.data["service"] = {"k3s": {"enabled": True, "running": True}}
    assert ctrl._k8s_enabled() is True
    ctrl.data["plugin"] = {"openmediavault-k8s": {"installed": False}}
    assert ctrl._k8s_enabled() is False


@pytest.mark.asyncio
async def test_k8s_polling_metrics_optional_and_selection() -> None:
    """Workloads are polled; missing metrics-server never marks a partial failure."""
    ctrl = _make_ctrl(options={CONF_SELECTED_K8S: ["default/deployment/web"]})

    async def _router(service: str, method: str, params: Any = None, **_: Any) -> Any:
        assert service == "Kubectl"
        if params["type"] == "nodes":
            return {"data": [{"status": {"allocatable": {"cpu": "4"}}}]}
        if params["type"].startswith("deployments"):
            return {"data": _items()}
        return None  # metrics-server missing

    ctrl.api.async_query = AsyncMock(side_effect=_router)
    await ctrl.async_get_k8s_node_cpu()
    assert ctrl._k8s_node_cpu_millicores == 4000.0

    await ctrl.async_get_k8s()
    assert ctrl._partial_failure is False
    assert set(ctrl.full_inventory["k8s"]) > {"default/deployment/web", "db/statefulset/pg"}
    assert set(ctrl.data["k8s"]) == {"default/deployment/web"}
    assert ctrl.data["k8s"]["default/deployment/web"]["memory_mib"] is None
    assert ctrl.data["k8s_summary"] == {"total": 1, "running": 1, "not_running": 0}

    # Workload listing failure is a partial failure (cleanup must not run)
    ctrl.api.async_query = AsyncMock(return_value=None)
    await ctrl.async_get_k8s()
    assert ctrl._partial_failure is True
    await ctrl.async_get_k8s_node_cpu()  # tolerant of failures


@pytest.mark.asyncio
async def test_update_cycle_skips_kubectl_when_disabled() -> None:
    """A full poll issues zero Kubectl RPCs unless plugin + k3s are active."""
    ctrl = _make_ctrl()
    ctrl.data["plugin"] = {"openmediavault-compose": {"installed": False}}
    ctrl._last_hwinfo_refresh = 10**12
    for name in (
        "async_get_hwinfo",
        "async_get_network",
        "async_get_service",
        "async_get_fs",
        "async_get_smart",
    ):
        setattr(ctrl, name, AsyncMock())
    ctrl.data["k8s"] = {"stale": {}}
    await ctrl._async_update_data()
    assert ctrl.data["k8s"] == {}
    assert ctrl.data["k8s_summary"] == {}
    assert not [
        c for c in ctrl.api.async_query.await_args_list if c.args[0] == "Kubectl"
    ]

    ctrl.data["plugin"]["openmediavault-k8s"] = {"installed": True}
    ctrl.data["service"] = {"k3s": {"enabled": True, "running": True}}
    ctrl.async_get_k8s_node_cpu = AsyncMock()
    ctrl.async_get_k8s = AsyncMock()
    await ctrl._async_update_data()
    ctrl.async_get_k8s_node_cpu.assert_awaited_once()
    ctrl.async_get_k8s.assert_awaited_once()


@pytest.mark.asyncio
async def test_recreate_pods_validation_timeout_and_button() -> None:
    """Recreate pods validates names, tolerates slow deletes, and gates availability."""
    ctrl = _make_ctrl()
    ctrl.data["k8s"] = build_k8s_workloads(_items())
    uid = "default/deployment/web"

    calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    async def _delete(service: str, method: str, params: Any = None, **kw: Any) -> Any:
        calls.append((method, params, kw))
        if params["name"] == "web-abc-1":
            raise OMVTimeoutError("slow")
        return None

    ctrl.api.async_query = AsyncMock(side_effect=_delete)
    await ctrl.async_recreate_k8s_pods(uid)
    assert [c[1]["name"] for c in calls] == ["web-abc-1", "web-abc-2"]
    assert all(c[0] == "delete" and c[2]["disconnect_on_timeout"] is False for c in calls)
    assert calls[0][2]["timeout"] == 10.0

    # Invalid names are refused before any RPC is sent
    calls.clear()
    ctrl.data["k8s"][uid]["pods"] = ["bad;name"]
    with pytest.raises(HomeAssistantError):
        await ctrl.async_recreate_k8s_pods(uid)
    assert calls == []
    ctrl.data["k8s"][uid]["pods"] = ["web-abc-1"]
    ctrl.data["k8s"][uid]["namespace"] = "Bad NS"
    with pytest.raises(HomeAssistantError):
        await ctrl.async_recreate_k8s_pods(uid)
    ctrl.data["k8s"][uid]["namespace"] = "default"

    # Unknown workload / no pods / disconnected
    with pytest.raises(HomeAssistantError):
        await ctrl.async_recreate_k8s_pods("nope")
    with pytest.raises(HomeAssistantError):
        await ctrl.async_recreate_k8s_pods("kube-system/daemonset/agent")
    ctrl.api.connected.return_value = False
    with pytest.raises(HomeAssistantError):
        await ctrl.async_recreate_k8s_pods(uid)
    ctrl.api.connected.return_value = True

    # Button platform wiring
    entry = ConfigEntry(entry_id="e", data={CONF_NAME: "OMV", CONF_HOST: "h"})
    entry.runtime_data = ctrl
    ctrl.data["k8s"] = build_k8s_workloads(_items())
    ctrl.data["plugin"] = {}
    added: list[Any] = []
    await async_setup_buttons(MagicMock(), entry, added.extend)
    k8s_btns = {b._uid: b for b in added if isinstance(b, OMVK8sRecreateButton)}
    assert set(k8s_btns) == set(ctrl.data["k8s"])
    web_btn = k8s_btns[uid]
    assert web_btn.unique_id == "omv-k8s_recreate_pods-default/deployment/web"
    assert web_btn.available is True
    assert k8s_btns["kube-system/daemonset/agent"].available is False
    assert web_btn.device_info["name"] == "OMV Kubernetes"
    assert web_btn._attr_translation_placeholders == {"name": "default/web"}

    ctrl.api.async_query = AsyncMock(return_value=None)
    await web_btn.async_press()
    assert ctrl.api.async_query.await_count == 2
    ctrl.async_request_refresh.assert_awaited()


def test_k8s_repair_only_after_grace_period() -> None:
    """Repairs appear only after 5 minutes unhealthy and clear once healthy/removed."""
    ctrl = _make_ctrl()
    ctrl.data["k8s"] = {
        "db/statefulset/pg": {"state": "degraded", "display_name": "db/pg"},
        "default/deployment/web": {"state": "running", "display_name": "default/web"},
    }
    issue = "entry-k8s_k8s_db/statefulset/pg"
    path = "custom_components.openmediavault.omv_controller"

    with (
        patch(f"{path}.ir.async_create_issue") as create,
        patch(f"{path}.ir.async_delete_issue") as delete,
        patch(f"{path}.monotonic") as clock,
    ):
        clock.return_value = 1000.0
        ctrl._sync_k8s_repairs("entry-k8s")
        create.assert_not_called()

        clock.return_value = 1000.0 + K8S_REPAIR_GRACE_SECONDS - 1
        ctrl._sync_k8s_repairs("entry-k8s")
        create.assert_not_called()

        clock.return_value = 1000.0 + K8S_REPAIR_GRACE_SECONDS
        ctrl._sync_k8s_repairs("entry-k8s")
        create.assert_called_once()
        args, kwargs = create.call_args
        assert args[2] == issue
        assert kwargs["translation_key"] == "k8s_workload_problem"
        assert kwargs["translation_placeholders"] == {
            "name": ctrl.instance_name,
            "workload": "db/pg",
            "state": "degraded",
        }
        assert kwargs["is_fixable"] is False

        # Recovery clears the issue and resets the timer
        ctrl.data["k8s"]["db/statefulset/pg"]["state"] = "running"
        ctrl._sync_k8s_repairs("entry-k8s")
        assert any(c.args[2] == issue for c in delete.call_args_list)
        assert "db/statefulset/pg" not in ctrl._k8s_unhealthy_since

        # Removed workloads clean up their timer and issue
        ctrl.data["k8s"]["db/statefulset/pg"]["state"] = "unavailable"
        ctrl._sync_k8s_repairs("entry-k8s")
        assert "db/statefulset/pg" in ctrl._k8s_unhealthy_since
        del ctrl.data["k8s"]["db/statefulset/pg"]
        delete.reset_mock()
        ctrl._sync_k8s_repairs("entry-k8s")
        assert "db/statefulset/pg" not in ctrl._k8s_unhealthy_since
        assert any(c.args[2] == issue for c in delete.call_args_list)
