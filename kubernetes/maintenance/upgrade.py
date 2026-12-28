#!/usr/bin/env python3
"""Apply stable patch releases to the homelab control plane."""

import argparse
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

NODES = {"node1": "10.0.0.21", "node2": "10.0.0.22", "node3": "10.0.0.23"}
ENDPOINTS = ",".join(NODES.values())
TALOS = ["talosctl", "--endpoints", ENDPOINTS]
KUBE = ["kubectl", "--request-timeout=20s"]
STATE = "cluster-maintenance-state"
DATABASE = "clusters.postgresql.cnpg.io"
INSTANCE_ROLE = "cnpg.io/instanceRole"
HEALTHY_DATABASE = "Cluster in healthy state"
APPROVED_SCHEMATICS = {
    "376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba",
    "c9078f9419961640c712a8bf2bb9174933dfcf1da383fd8ea2b7dc21493f8bac",
    "faf8cda8f02221b31dc8338abdf17f91405e352f697a05b13c13a118ad8476d8",
    "4ba64c429e0aa252d716a668cf66b056b6ee3805f0ee0d7258a3a71e81df8e50",
}
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


def run(args, *, capture=False, timeout=60, stdin=None):
    return subprocess.run(
        args, check=True, text=True, stdout=subprocess.PIPE if capture else None,
        timeout=timeout, input=stdin,
    ).stdout


def kube_json(*args):
    return json.loads(run([*KUBE, *args, "-o", "json"], capture=True))


def version(tag):
    match = VERSION.fullmatch(tag)
    if not match:
        raise ValueError(f"Expected a stable patch release, got {tag!r}")
    return tuple(map(int, match.groups()))


def release(url):
    request = Request(url, headers={"User-Agent": "homelab-cluster-maintenance"})
    with urlopen(request, timeout=30) as response:
        return response.read().decode()


def inventory():
    nodes = {node["metadata"]["name"]: node for node in kube_json("get", "nodes")["items"]}
    if nodes.keys() != NODES.keys():
        raise RuntimeError(f"Unexpected node inventory: {', '.join(nodes)}")
    for name, node in nodes.items():
        addresses = node["status"]["addresses"]
        labels = node["metadata"]["labels"]
        if (
            {"type": "InternalIP", "address": NODES[name]} not in addresses
            or "node-role.kubernetes.io/control-plane" not in labels
        ):
            raise RuntimeError(f"Unexpected address or role for {name}")
    return nodes


def installed_versions(nodes):
    talos = {}
    kubernetes = {}
    for name, node in nodes.items():
        info = node["status"]["nodeInfo"]
        match = re.fullmatch(r"Talos \((v[\d.]+)\)", info["osImage"])
        if not match:
            raise RuntimeError(f"Unexpected OS image on {name}: {info['osImage']}")
        talos[name] = version(match[1])
        kubernetes[name] = version(info["kubeletVersion"])
    return talos, kubernetes


def minor(versions):
    branches = {number[:2] for number in versions.values()}
    if len(branches) != 1:
        raise RuntimeError(f"Mixed minor versions require operator review: {versions}")
    return branches.pop()


def latest_talos(branch):
    releases = json.loads(
        release("https://api.github.com/repos/siderolabs/talos/releases?per_page=100")
    )
    candidates = [
        version(item["tag_name"])
        for item in releases
        if not item["draft"] and not item["prerelease"]
        and VERSION.fullmatch(item["tag_name"])
    ]
    matching = [candidate for candidate in candidates if candidate[:2] == branch]
    if not matching:
        raise RuntimeError(f"No stable Talos releases found for branch {branch}")
    return max(matching)


def latest_kubernetes(branch):
    major, minor_version = branch
    target = version(release(f"https://dl.k8s.io/release/stable-{major}.{minor_version}.txt").strip())
    if target[:2] != branch:
        raise RuntimeError(f"Kubernetes release endpoint returned an unexpected branch: {target}")
    return target


def tag(number):
    return "v" + ".".join(map(str, number))


def healthy_databases():
    clusters = kube_json("get", DATABASE, "--all-namespaces")["items"]
    if not clusters:
        raise RuntimeError("No CloudNativePG clusters found")
    pods = kube_json("get", "pods", "--all-namespaces", "-l", "cnpg.io/podRole")["items"]
    databases = []
    for cluster in clusters:
        metadata = cluster["metadata"]
        annotations = metadata.get("annotations", {})
        if annotations.get("cnpg.io/hibernation") == "on":
            continue
        namespace = metadata["namespace"]
        name = metadata["name"]
        spec = cluster["spec"]
        status = cluster.get("status", {})
        ready_pods = {
            pod["metadata"]["name"]: pod
            for pod in pods
            if pod["metadata"]["namespace"] == namespace
            and pod["metadata"]["labels"].get("cnpg.io/cluster") == name
            and not pod["metadata"].get("deletionTimestamp")
            and any(
                condition["type"] == "Ready" and condition["status"] == "True"
                for condition in pod.get("status", {}).get("conditions", [])
            )
        }
        if (
            spec["instances"] < 2
            or not spec.get("enablePDB", True)
            or spec.get("affinity", {}).get("podAntiAffinityType") != "required"
            or status.get("readyInstances") != spec["instances"]
            or len({pod["spec"]["nodeName"] for pod in ready_pods.values()}) != spec["instances"]
            or status.get("currentPrimary") != status.get("targetPrimary")
            or status.get("currentPrimary") not in ready_pods
            or status.get("phase") != HEALTHY_DATABASE
        ):
            raise RuntimeError(f"Database replicas are not healthy across nodes: {namespace}/{name}")
        databases.append((cluster, ready_pods))
    if not databases:
        raise RuntimeError("No active CloudNativePG clusters found")
    return databases


def move_database_primaries(target, apply):
    deadline = time.monotonic() + 300
    databases = healthy_databases()
    while True:
        for cluster, pods in databases:
            primary = cluster["status"]["currentPrimary"]
            if pods[primary]["spec"]["nodeName"] == target:
                break
        else:
            return

        if time.monotonic() >= deadline:
            raise RuntimeError(f"Ran out of time preparing PostgreSQL for {target}")
        metadata = cluster["metadata"]
        namespace, name = metadata["namespace"], metadata["name"]
        fenced = json.loads(metadata.get("annotations", {}).get("cnpg.io/fencedInstances", "[]"))
        candidates = sorted(
            pod_name for pod_name, pod in pods.items()
            if pod["spec"]["nodeName"] != target
            and pod["metadata"]["labels"].get(INSTANCE_ROLE) == "replica"
            and pod_name not in fenced
        )
        if "*" in fenced or primary in fenced or not candidates:
            raise RuntimeError(f"No eligible switchover for {namespace}/{name} off {target}")
        replica = candidates[0]
        print(f"{namespace}/{name}: switch {primary} to {replica} before draining {target}")
        # Request a CloudNativePG switchover and reject stale cluster state.
        patch = {
            "metadata": {"resourceVersion": metadata["resourceVersion"]},
            "status": {
                "targetPrimary": replica,
                "targetPrimaryTimestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "phase": "Switchover in progress",
                "phaseReason": f"Switching over to {replica}",
            },
        }
        args = [
            *KUBE, "-n", namespace, "patch", DATABASE, name,
            "--subresource=status", "--type=merge", "-p", json.dumps(patch),
        ]
        if not apply:
            run([*args, "--dry-run=server"], capture=True)
            databases = [(other, instances) for other, instances in databases if other is not cluster]
            continue
        run(args)

        while time.monotonic() < deadline:
            try:
                databases = healthy_databases()
            except RuntimeError as error:
                print(f"Waiting for PostgreSQL: {error}")
            else:
                for updated, instances in databases:
                    if updated["metadata"]["uid"] == metadata["uid"]:
                        break
                else:
                    raise RuntimeError(f"Database disappeared during switchover: {namespace}/{name}")
                if (
                    updated["status"]["currentPrimary"] == replica
                    and instances[replica]["metadata"]["labels"].get(INSTANCE_ROLE) == "primary"
                    and instances[primary]["metadata"]["labels"].get(INSTANCE_ROLE) == "replica"
                ):
                    break
            time.sleep(5)
        else:
            raise RuntimeError(f"Switchover did not complete for {namespace}/{name}")


def check_health():
    run([
        *TALOS, "health", "--nodes", NODES["node1"], "--control-plane-nodes", ENDPOINTS,
        "--wait-timeout", "3m",
    ], timeout=210)
    deadline = time.monotonic() + 300
    while True:
        try:
            healthy_databases()
            break
        except (RuntimeError, subprocess.SubprocessError) as error:
            if time.monotonic() >= deadline:
                raise
            print(f"Waiting for PostgreSQL: {error}", flush=True)
            time.sleep(15)
    for name, node in inventory().items():
        if node["spec"].get("unschedulable"):
            raise RuntimeError(f"{name} is cordoned")
        conditions = {item["type"]: item["status"] for item in node["status"]["conditions"]}
        if conditions.get("Ready") != "True" or any(
            conditions.get(kind) != "False" for kind in ("MemoryPressure", "DiskPressure", "PIDPressure")
        ):
            raise RuntimeError(f"{name} is not Ready or has resource pressure")


def installed_schematic(address):
    extensions = run([*TALOS, "-n", address, "get", "extensions", "-o", "json"], capture=True)
    decoder = json.JSONDecoder()
    while extensions.strip():
        extension, end = decoder.raw_decode(extensions.lstrip())
        metadata = extension["spec"]["metadata"]
        if metadata["name"] == "schematic":
            if metadata["version"] in APPROVED_SCHEMATICS:
                return metadata["version"]
            break
        extensions = extensions.lstrip()[end:]
    raise RuntimeError(f"Unexpected Image Factory schematic on {address}")


def state():
    return kube_json("-n", os.environ["POD_NAMESPACE"], "get", "configmap", STATE)


def save_state(config, data):
    config["data"] = data
    run([*KUBE, "replace", "-f", "-"], stdin=json.dumps(config))


@contextmanager
def maintenance_lock():
    config = state()
    data = config.get("data", {})
    if int(data.get("lockUntil", "0")) > time.time():
        raise RuntimeError(f"Another maintenance job holds the lock: {data.get('holder')}")
    uid = os.environ["POD_UID"]
    # A crashed Job cannot outlive its active deadline. Wait longer before
    # allowing a different Job to move the next node.
    data.update(holder=uid, lockUntil=str(int(time.time()) + 7200))
    save_state(config, data)
    try:
        yield
    finally:
        config = state()
        data = config["data"]
        if data.get("holder") == uid:
            del data["holder"]
            del data["lockUntil"]
            save_state(config, data)


def node_upgrade(target, current, desired, apply):
    address = NODES[target]
    schematic = installed_schematic(address)
    print(f"{target} running {tag(current)}, latest patch {tag(desired)}")
    if current == desired:
        return
    if apply and os.environ["NODE_NAME"] == target:
        raise RuntimeError("The maintenance Pod is running on the node selected for reboot")
    move_database_primaries(target, apply)
    if not apply:
        return
    image = f"factory.talos.dev/metal-installer/{schematic}:{tag(desired)}"
    run([
        *TALOS, "upgrade", "-n", address, "--image", image, "--wait",
        "--drain-timeout", "15m", "--timeout", "35m",
    ], timeout=2400)
    check_health()
    installed, _ = installed_versions(inventory())
    if installed[target] != desired:
        raise RuntimeError(f"{target} did not boot into {tag(desired)}")


def kubernetes_upgrade(versions, apply):
    branch = minor(versions)
    config = state()
    data = config.get("data", {})
    pending = data.get("pendingKubernetes")
    target = version(pending) if pending else latest_kubernetes(branch)
    if target[:2] != branch or target < max(versions.values()):
        raise RuntimeError("Kubernetes target conflicts with the running version")
    target_tag = tag(target)
    print(f"Kubernetes {target_tag}: {'pending' if pending or min(versions.values()) < target else 'up to date'}")
    if not pending and min(versions.values()) == target:
        return
    args = [
        *TALOS, "upgrade-k8s", "-n", NODES["node1"], "--to", target_tag[1:],
        "--manifests-no-prune",
    ]
    run([*args, "--dry-run", "--pre-pull-images=false"], timeout=300)
    if not apply:
        return
    data["pendingKubernetes"] = target_tag
    save_state(config, data)
    run(args, timeout=2400)
    check_health()
    _, current = installed_versions(inventory())
    if any(number != target for number in current.values()):
        raise RuntimeError(f"Kubelets did not all reach {target_tag}")
    config = state()
    del config["data"]["pendingKubernetes"]
    save_state(config, config["data"])


def upgrade(target, apply):
    talos, kubernetes = installed_versions(inventory())
    talos_target = latest_talos(minor(talos))
    if talos_target < max(talos.values()):
        raise RuntimeError("The Talos release endpoint returned a downgrade")
    check_health()
    if target in NODES:
        node_upgrade(target, talos[target], talos_target, apply)
    else:
        if apply and any(current != talos_target for current in talos.values()):
            raise RuntimeError(f"Finish rolling out Talos {tag(talos_target)} before Kubernetes")
        kubernetes_upgrade(kubernetes, apply)


def configure_kubectl():
    credentials = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{
            "name": "in-cluster",
            "cluster": {
                "server": "https://kubernetes.default.svc",
                "certificate-authority": str(credentials / "ca.crt"),
            },
        }],
        "users": [{
            "name": "maintenance",
            "user": {"tokenFile": str(credentials / "token")},
        }],
        "contexts": [{
            "name": "maintenance",
            "context": {"cluster": "in-cluster", "user": "maintenance"},
        }],
        "current-context": "maintenance",
    }
    path = Path("/work/kubeconfig")
    path.write_text(json.dumps(config))
    KUBE.extend(["--kubeconfig", str(path)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=[*NODES, "kubernetes"])
    parser.add_argument("--apply", action="store_true", help="apply updates; default shows the plan")
    args = parser.parse_args()
    configure_kubectl()
    if args.apply:
        with maintenance_lock():
            upgrade(args.target, True)
    else:
        upgrade(args.target, False)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Maintenance stopped: {error}") from error
