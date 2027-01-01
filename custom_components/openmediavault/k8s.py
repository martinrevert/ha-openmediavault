"""Pure parsing and state helpers for OpenMediaVault Kubernetes (openmediavault-k8s)."""

from __future__ import annotations

import re
from typing import Any

DNS1123_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")

UNHEALTHY_CONTAINER_REASONS = frozenset(
    {
        "CrashLoopBackOff",
        "ImagePullBackOff",
        "ErrImagePull",
        "CreateContainerConfigError",
        "CreateContainerError",
        "InvalidImageName",
        "OOMKilled",
    }
)

WORKLOAD_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet"})

_CPU_SUFFIX_TO_MILLICORES: dict[str, float] = {
    "n": 1e-6,
    "u": 1e-3,
    "m": 1.0,
    "": 1000.0,
}

_MEM_SUFFIX_TO_BYTES: dict[str, float] = {
    "": 1.0,
    "Ki": 1024.0,
    "Mi": 1024.0**2,
    "Gi": 1024.0**3,
    "Ti": 1024.0**4,
    "Pi": 1024.0**5,
    "K": 1000.0,
    "k": 1000.0,
    "M": 1000.0**2,
    "G": 1000.0**3,
    "T": 1000.0**4,
    "P": 1000.0**5,
}

_QUANTITY_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)\s*$")


def is_valid_dns1123(name: str) -> bool:
    """Return True if name is a valid Kubernetes DNS-1123 label."""
    return isinstance(name, str) and bool(DNS1123_RE.fullmatch(name))


def parse_k8s_cpu_millicores(value: Any) -> float | None:
    """Parse a Kubernetes CPU quantity string into millicores."""
    if value is None:
        return None
    match = _QUANTITY_RE.match(str(value))
    if not match:
        return None
    num = float(match.group(1))
    suffix = match.group(2)
    factor = _CPU_SUFFIX_TO_MILLICORES.get(suffix)
    if factor is None:
        return None
    return num * factor


def parse_k8s_memory_mib(value: Any) -> float | None:
    """Parse a Kubernetes memory quantity string into MiB."""
    if value is None:
        return None
    match = _QUANTITY_RE.match(str(value))
    if not match:
        return None
    num = float(match.group(1))
    suffix = match.group(2)
    factor = _MEM_SUFFIX_TO_BYTES.get(suffix)
    if factor is None:
        return None
    return (num * factor) / (1024.0**2)


def parse_node_allocatable_cpu_millicores(nodes: list[Any]) -> float:
    """Sum allocatable CPU across Kubernetes nodes in millicores."""
    total = 0.0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        alloc = node.get("status", {}).get("allocatable", {})
        if isinstance(alloc, dict):
            cpu_m = parse_k8s_cpu_millicores(alloc.get("cpu"))
            if cpu_m is not None:
                total += cpu_m
    return total


def parse_pod_metrics(raw_metrics: list[Any]) -> dict[tuple[str, str], tuple[float, float]]:
    """Map (namespace, pod_name) -> (cpu_millicores, memory_mib) from PodMetrics items."""
    result: dict[tuple[str, str], tuple[float, float]] = {}
    for item in raw_metrics:
        if not isinstance(item, dict):
            continue
        meta = item.get("metadata") or {}
        ns = str(meta.get("namespace") or "")
        pod_name = str(meta.get("name") or "")
        if not ns or not pod_name:
            continue
        cpu_total = 0.0
        mem_total = 0.0
        for container in item.get("containers") or []:
            if not isinstance(container, dict):
                continue
            usage = container.get("usage") or {}
            cpu_m = parse_k8s_cpu_millicores(usage.get("cpu"))
            mem_mib = parse_k8s_memory_mib(usage.get("memory"))
            if cpu_m is not None:
                cpu_total += cpu_m
            if mem_mib is not None:
                mem_total += mem_mib
        result[(ns, pod_name)] = (cpu_total, mem_total)
    return result


def build_k8s_workloads(
    items: list[Any],
    pod_metrics: dict[tuple[str, str], tuple[float, float]] | None = None,
    node_cpu_millicores: float = 0.0,
) -> dict[str, dict[str, Any]]:
    """Build workload dictionary keyed by '<namespace>/<kind>/<name>'."""
    workloads: dict[str, dict[str, Any]] = {}
    rs_to_deploy: dict[tuple[str, str], str] = {}
    pods_raw: list[dict[str, Any]] = []

    # First pass: index Deployments, StatefulSets, DaemonSets, ReplicaSets, and Pods
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        meta = item.get("metadata") or {}
        ns = str(meta.get("namespace") or "")
        name = str(meta.get("name") or "")
        if not ns or not name:
            continue

        if kind == "ReplicaSet":
            for owner in meta.get("ownerReferences") or []:
                if isinstance(owner, dict) and owner.get("kind") == "Deployment":
                    owner_name = str(owner.get("name") or "")
                    if owner_name:
                        rs_to_deploy[(ns, name)] = f"{ns}/deployment/{owner_name}"
                        break
            continue

        if kind == "Pod":
            pods_raw.append(item)
            continue

        if kind not in WORKLOAD_KINDS:
            continue

        spec = item.get("spec") or {}
        status = item.get("status") or {}
        generation = int(meta.get("generation") or 0)
        observed_gen = int(status.get("observedGeneration") or 0)

        if kind == "DaemonSet":
            desired = int(status.get("desiredNumberScheduled") or 0)
            ready = int(status.get("numberReady") or 0)
            updated = int(status.get("updatedNumberScheduled") or 0)
        else:
            raw_replicas = spec.get("replicas")
            desired = int(raw_replicas) if raw_replicas is not None else 1
            ready = int(status.get("readyReplicas") or 0)
            updated = int(status.get("updatedReplicas") or 0)

        uid = f"{ns}/{kind.lower()}/{name}"
        workloads[uid] = {
            "uid": uid,
            "namespace": ns,
            "kind": kind,
            "name": name,
            "display_name": f"{ns}/{name}",
            "device_group": f"Kubernetes {ns}/{name}",
            "replicas_desired": desired,
            "replicas_ready": ready,
            "replicas_updated": updated,
            "generation": generation,
            "observed_generation": observed_gen,
            "pods": [],
            "images": [],
            "restarts": 0,
            "issues": [],
            "cpu_millicores": None,
            "cpu_percent": None,
            "memory_mib": None,
            "state": "running",
        }

    # Second pass: attach Pods to their owning Deployment / StatefulSet / DaemonSet
    for pod in pods_raw:
        meta = pod.get("metadata") or {}
        ns = str(meta.get("namespace") or "")
        pod_name = str(meta.get("name") or "")
        owner_uid: str | None = None
        for owner in meta.get("ownerReferences") or []:
            if not isinstance(owner, dict):
                continue
            o_kind = str(owner.get("kind") or "")
            o_name = str(owner.get("name") or "")
            if o_kind == "ReplicaSet":
                owner_uid = rs_to_deploy.get((ns, o_name))
            elif o_kind in ("StatefulSet", "DaemonSet"):
                owner_uid = f"{ns}/{o_kind.lower()}/{o_name}"
            if owner_uid:
                break

        if not owner_uid or owner_uid not in workloads:
            continue

        wl = workloads[owner_uid]
        wl["pods"].append(pod_name)

        pod_status = pod.get("status") or {}
        for cstatus in pod_status.get("containerStatuses") or []:
            if not isinstance(cstatus, dict):
                continue
            wl["restarts"] += int(cstatus.get("restartCount") or 0)
            image = str(cstatus.get("image") or "")
            if image and image not in wl["images"]:
                wl["images"].append(image)

            cstate = cstatus.get("state") or {}
            waiting_reason = str((cstate.get("waiting") or {}).get("reason") or "")
            if (
                waiting_reason in UNHEALTHY_CONTAINER_REASONS
                and waiting_reason not in wl["issues"]
            ):
                wl["issues"].append(waiting_reason)

            last_term = (cstatus.get("lastState") or {}).get("terminated") or {}
            term_reason = str(last_term.get("reason") or "")
            if (
                term_reason in UNHEALTHY_CONTAINER_REASONS
                and not cstatus.get("ready", False)
                and term_reason not in wl["issues"]
            ):
                wl["issues"].append(term_reason)

    # Third pass: compute final state and aggregate PodMetrics
    for wl in workloads.values():
        desired = wl["replicas_desired"]
        ready = wl["replicas_ready"]
        updated = wl["replicas_updated"]
        generation = wl["generation"]
        observed_gen = wl["observed_generation"]
        has_issues = bool(wl["issues"])

        if desired == 0:
            wl["state"] = "scaled_down"
        elif ready == 0:
            wl["state"] = "unavailable"
        elif has_issues or ready < desired:
            wl["state"] = "degraded"
        elif updated < desired or (generation > 0 and observed_gen < generation):
            wl["state"] = "progressing"
        else:
            wl["state"] = "running"

        if pod_metrics is not None and wl["pods"]:
            ns = wl["namespace"]
            matched = [
                pod_metrics[(ns, p)]
                for p in wl["pods"]
                if (ns, p) in pod_metrics
            ]
            if matched:
                cpu_m = sum(m[0] for m in matched)
                mem_mib = sum(m[1] for m in matched)
                wl["cpu_millicores"] = round(cpu_m, 2)
                wl["memory_mib"] = round(mem_mib, 1)
                if node_cpu_millicores > 0:
                    wl["cpu_percent"] = round(
                        (cpu_m / node_cpu_millicores) * 100.0, 2
                    )

    return workloads
