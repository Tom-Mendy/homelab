#!/usr/bin/env python3
"""Apply stable patch releases to the homelab control plane."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.request import Request, urlopen

NODES = {"node1": "10.0.0.21", "node2": "10.0.0.22", "node3": "10.0.0.23"}
ENDPOINTS = ",".join(NODES.values())
TALOS = ["talosctl", "--context", "homelab-talos", "--endpoints", ENDPOINTS]
KUBE = ["kubectl", "--context", "talos-homelab", "--request-timeout=20s"]
SCHEMATIC = "376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba"
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


def run(args, *, capture=False, timeout=60):
    return subprocess.run(
        args, check=True, text=True, capture_output=capture, timeout=timeout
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


def check_database_replicas():
    clusters = kube_json("get", "clusters.postgresql.cnpg.io", "--all-namespaces")["items"]
    if not clusters:
        raise RuntimeError("No CloudNativePG clusters found")
    pods = kube_json("get", "pods", "--all-namespaces", "-l", "cnpg.io/podRole")["items"]
    for cluster in clusters:
        namespace = cluster["metadata"]["namespace"]
        name = cluster["metadata"]["name"]
        spec = cluster["spec"]
        status = cluster.get("status", {})
        ready_nodes = {
            pod["spec"]["nodeName"]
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
            or len(ready_nodes) != spec["instances"]
            or status.get("currentPrimary") != status.get("targetPrimary")
            or status.get("phase") != "Cluster in healthy state"
        ):
            raise RuntimeError(f"Database replicas are not healthy across nodes: {namespace}/{name}")


def check_health():
    run([
        *TALOS, "health", "--nodes", NODES["node1"], "--control-plane-nodes", ENDPOINTS,
        "--wait-timeout", "3m",
    ], timeout=210)
    deadline = time.monotonic() + 300
    while True:
        try:
            check_database_replicas()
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


def check_schematic(address):
    extensions = run([*TALOS, "-n", address, "get", "extensions", "-o", "json"], capture=True)
    decoder = json.JSONDecoder()
    while extensions.strip():
        extension, end = decoder.raw_decode(extensions.lstrip())
        metadata = extension["spec"]["metadata"]
        if metadata["name"] == "schematic":
            if metadata["version"] == SCHEMATIC:
                return
            break
        extensions = extensions.lstrip()[end:]
    raise RuntimeError(f"Unexpected Image Factory schematic on {address}")


def upgrade(apply, kube_marker):
    talos, kubernetes = installed_versions(inventory())
    talos_target = latest_talos(minor(talos))
    kube_target = latest_kubernetes(minor(kubernetes))
    if talos_target < max(talos.values()) or kube_target < max(kubernetes.values()):
        raise RuntimeError("A release endpoint returned a version older than the running cluster")
    pending = [name for name, current in talos.items() if current < talos_target]
    if kube_marker.exists():
        interrupted = version(kube_marker.read_text().strip())
        if interrupted[:2] != minor(kubernetes) or interrupted < max(kubernetes.values()):
            raise RuntimeError("Interrupted Kubernetes upgrade conflicts with the running version")
        kube_target = interrupted
    kube_pending = kube_marker.exists() or any(
        current < kube_target for current in kubernetes.values()
    )
    print(f"Talos {tag(talos_target)}: {', '.join(pending) or 'up to date'}", flush=True)
    print(f"Kubernetes {tag(kube_target)}: {'pending' if kube_pending else 'up to date'}", flush=True)
    if not apply or not (pending or kube_pending):
        return

    for name in pending:
        check_schematic(NODES[name])
    check_health()
    image = f"factory.talos.dev/metal-installer/{SCHEMATIC}:{tag(talos_target)}"
    for name in pending:
        print(f"Upgrading Talos on {name}", flush=True)
        run([
            *TALOS, "upgrade", "-n", NODES[name], "--image", image, "--wait",
            "--drain-timeout", "15m", "--timeout", "35m",
        ], timeout=2400)
        check_health()
        current, _ = installed_versions(inventory())
        if current[name] != talos_target:
            raise RuntimeError(f"{name} did not boot into {tag(talos_target)}")

    if kube_pending:
        args = [
            *TALOS, "upgrade-k8s", "-n", NODES["node1"], "--to", tag(kube_target)[1:],
            "--manifests-no-prune",
        ]
        run([*args, "--dry-run", "--pre-pull-images=false"], timeout=300)
        pending_file = kube_marker.with_suffix(".tmp")
        pending_file.write_text(tag(kube_target) + "\n")
        pending_file.replace(kube_marker)
        run(args, timeout=3600)
        check_health()
        _, current = installed_versions(inventory())
        if any(number != kube_target for number in current.values()):
            raise RuntimeError(f"Kubelets did not all reach {tag(kube_target)}")
        kube_marker.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply updates; default shows the plan")
    args = parser.parse_args()
    state_home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    state = state_home / "homelab-cluster-upgrade"
    kube_marker = state / "kubernetes-in-progress"
    if not args.apply:
        upgrade(False, kube_marker)
        return
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "upgrade.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        upgrade(True, kube_marker)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Maintenance stopped: {error}") from error
