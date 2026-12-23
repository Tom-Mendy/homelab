import importlib.util
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
UPGRADE_PATH = ROOT / "kubernetes/maintenance/upgrade.py"


def load_upgrade():
    spec = importlib.util.spec_from_file_location("talos_maintenance_upgrade", UPGRADE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def make_cluster(namespace, name, *, instances=2, ready=2, hibernated=False):
    annotations = {"cnpg.io/hibernation": "on"} if hibernated else {}
    return {
        "metadata": {
            "namespace": namespace,
            "name": name,
            "annotations": annotations,
        },
        "spec": {
            "instances": instances,
            "enablePDB": True,
            "affinity": {"podAntiAffinityType": "required"},
        },
        "status": {
            "readyInstances": None if hibernated else ready,
            "currentPrimary": f"{name}-1",
            "targetPrimary": f"{name}-1",
            "phase": "Cluster in healthy state",
        },
    }


def make_pod(namespace, cluster, pod_name, node_name, *, ready=True):
    return {
        "metadata": {
            "namespace": namespace,
            "name": pod_name,
            "labels": {"cnpg.io/cluster": cluster},
        },
        "spec": {"nodeName": node_name},
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
        },
    }


class HealthyDatabasesTests(unittest.TestCase):
    def test_skips_hibernated_clusters_when_active_clusters_are_healthy(self):
        upgrade = load_upgrade()
        clusters = {
            "items": [
                make_cluster("authentik", "authentik-postgres", hibernated=True),
                make_cluster("forgejo", "forgejo-postgres"),
            ]
        }
        pods = {
            "items": [
                make_pod("forgejo", "forgejo-postgres", "forgejo-postgres-1", "node1"),
                make_pod("forgejo", "forgejo-postgres", "forgejo-postgres-2", "node3"),
            ]
        }
        with mock.patch.object(upgrade, "kube_json", side_effect=[clusters, pods]):
            databases = upgrade.healthy_databases()
        self.assertEqual(len(databases), 1)
        self.assertEqual(databases[0][0]["metadata"]["name"], "forgejo-postgres")

    def test_rejects_unhealthy_active_cluster(self):
        upgrade = load_upgrade()
        clusters = {
            "items": [
                make_cluster("authentik", "authentik-postgres", hibernated=True),
                make_cluster("forgejo", "forgejo-postgres", ready=1),
            ]
        }
        pods = {
            "items": [
                make_pod("forgejo", "forgejo-postgres", "forgejo-postgres-1", "node1"),
            ]
        }
        with mock.patch.object(upgrade, "kube_json", side_effect=[clusters, pods]):
            with self.assertRaisesRegex(RuntimeError, "forgejo/forgejo-postgres"):
                upgrade.healthy_databases()

    def test_rejects_when_all_clusters_are_hibernated(self):
        upgrade = load_upgrade()
        clusters = {
            "items": [
                make_cluster("authentik", "authentik-postgres", hibernated=True),
            ]
        }
        pods = {"items": []}
        with mock.patch.object(upgrade, "kube_json", side_effect=[clusters, pods]):
            with self.assertRaisesRegex(RuntimeError, "No active CloudNativePG clusters found"):
                upgrade.healthy_databases()


if __name__ == "__main__":
    unittest.main()
