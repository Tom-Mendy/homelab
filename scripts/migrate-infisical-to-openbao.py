#!/usr/bin/env python3
"""Seed OpenBao from running Secret consumers and verify ESO reproduces them."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

TARGETS = (
    Path(__file__).resolve().parents[1]
    / "kubernetes/gitops/platform/openbao/migration-targets.json"
)
SERVICE_ACCOUNT = "openbao-external-secrets"
MOUNT = "workloads"


def run(*args, payload=None, check=True):
    result = subprocess.run(
        args, input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    if check and result.returncode:
        # CLI output can contain credentials. Report the operation only.
        raise RuntimeError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result


def secret(target, prefix=""):
    return json.loads(
        run("kubectl", "-n", target["namespace"], "get", "secret",
            prefix + target["name"], "-o", "json").stdout
    )


def resource(api, kind, name, namespace=None, **fields):
    metadata = {"name": name}
    if namespace:
        metadata["namespace"] = namespace
    return {"apiVersion": api, "kind": kind, "metadata": metadata, **fields}


def namespace_resources(namespace):
    yield resource("v1", "ServiceAccount", SERVICE_ACCOUNT, namespace)
    yield resource(
        "external-secrets.io/v1",
        "ClusterSecretStore",
        f"openbao-{namespace}",
        spec={
            "conditions": [{"namespaces": [namespace]}],
            "provider": {
                "vault": {
                    "server": "https://openbao-active.openbao.svc.cluster.local:8200",
                    "path": MOUNT,
                    "version": "v2",
                    "caProvider": {
                        "type": "Secret",
                        "name": "openbao-tls",
                        "key": "ca.crt",
                        "namespace": "openbao",
                    },
                    "auth": {
                        "kubernetes": {
                            "mountPath": "kubernetes",
                            "role": f"eso-{namespace}",
                            "serviceAccountRef": {
                                "name": SERVICE_ACCOUNT,
                                "namespace": namespace,
                                "audiences": ["openbao"],
                            },
                        }
                    },
                }
            },
        },
    )


def render(targets, shadow):
    items = []
    for namespace in sorted({target["namespace"] for target in targets}):
        items.extend(namespace_resources(namespace))
    for target in targets:
        namespace, name = target["namespace"], target["name"]
        output = f"openbao-shadow-{name}" if shadow else name
        items.append(resource(
            "external-secrets.io/v1",
            "ExternalSecret",
            output,
            namespace,
            spec={
                "refreshInterval": "1m",
                "secretStoreRef": {
                    "kind": "ClusterSecretStore", "name": f"openbao-{namespace}"
                },
                "target": {
                    "name": output,
                    "creationPolicy": "Orphan",
                    "deletionPolicy": "Retain",
                    "template": {"type": target["type"], "mergePolicy": "Merge"},
                },
                "dataFrom": [{"extract": {
                    "key": f"{namespace}/{name}", "decodingStrategy": "Base64"
                }}],
            },
        ))
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}, indent=2))


def configure_roles(targets):
    for namespace in sorted({target["namespace"] for target in targets}):
        policy = "\n".join(
            f'path "{MOUNT}/data/{namespace}/{target["name"]}" {{ capabilities = ["read"] }}'
            for target in targets if target["namespace"] == namespace
        )
        role = f"eso-{namespace}"
        run("bao", "policy", "write", role, "-", payload=policy)
        run("bao", "write", f"auth/kubernetes/role/{role}",
            f"bound_service_account_names={SERVICE_ACCOUNT}",
            f"bound_service_account_namespaces={namespace}", "audience=openbao",
            f"token_policies={role}", "token_ttl=10m", "token_max_ttl=15m")


def seed(target):
    path = f'{target["namespace"]}/{target["name"]}'
    current = secret(target)
    values = current.get("data", {})
    if current.get("type") != target["type"] or not values:
        raise RuntimeError(f"{path} has an unexpected type or no data")

    if current["metadata"].get("ownerReferences"):
        raise RuntimeError(f"{path} has an owner reference. Resolve ownership before migration")

    result = run("bao", "kv", "put", f"-mount={MOUNT}", "-cas=0", path, "-",
                 payload=json.dumps(values), check=False)
    if result.returncode:
        existing = run("bao", "kv", "get", "-format=json", f"-mount={MOUNT}", path,
                       check=False)
        if existing.returncode or json.loads(existing.stdout)["data"]["data"] != values:
            raise RuntimeError(f"{path} could not be seeded or already has different data")
    print(f"Seeded {path}")


def verify(target):
    current = secret(target)
    shadow = secret(target, "openbao-shadow-")
    if current.get("type") != shadow.get("type") or current.get("data") != shadow.get("data"):
        raise RuntimeError(f'{target["namespace"]}/{target["name"]} differs from its OpenBao copy')
    print(f'Matched {target["namespace"]}/{target["name"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("configure-roles", "seed", "render-shadow",
                                           "render", "verify"))
    action = parser.parse_args().action
    targets = json.loads(TARGETS.read_text())
    if action in ("render-shadow", "render"):
        render(targets, shadow=action == "render-shadow")
    elif action == "configure-roles":
        configure_roles(targets)
    else:
        for target in targets:
            (seed if action == "seed" else verify)(target)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError) as error:
        sys.exit(str(error))
