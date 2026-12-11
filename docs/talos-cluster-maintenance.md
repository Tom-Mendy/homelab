# Talos cluster maintenance

The `talos-maintenance` namespace runs four Kubernetes CronJobs on the Talos
nodes each Sunday, in the Europe/Paris timezone.

| Time | Job |
| --- | --- |
| 04:45 | Upgrade Talos on node1 |
| 05:45 | Upgrade Talos on node2 |
| 06:45 | Upgrade Talos on node3 |
| 07:45 | Upgrade Kubernetes across the cluster |

Each Talos job runs on a different node from the one it reboots. The jobs use
a shared lock in Kubernetes and check etcd, the control plane, and PostgreSQL
replicas before and after applying updates. Before draining a node for a Talos
patch, the job switches any PostgreSQL primaries on that node to Ready replicas
on other nodes and waits for each former primary to rejoin as a replica.
Talos patch jobs preserve each node's approved Image Factory schematic,
including the iSCSI extension on node2 and node3.
Kubernetes waits for all three nodes to run the latest stable Talos patch.
The jobs track stable patch
releases within the installed minor branches. Advance minor releases through
a separate maintenance window after reviewing release notes and compatibility.

The chart lives at [kubernetes/maintenance](../kubernetes/maintenance). Talos supplies and
rotates its API credentials through a Talos ServiceAccount in the maintenance
namespace. Kubernetes RBAC gives the job's Kubernetes ServiceAccount read
access for health checks and write access to the maintenance state ConfigMap.
It can patch CloudNativePG cluster status to request planned switchovers.
Restrict Pod, Job, Secret, and Talos ServiceAccount management in this namespace
to trusted operators. The Talos credential has permission to upgrade the cluster.

## Operations

On a rebuilt cluster, create the dedicated namespace, apply the bundled
`talos-api-access.yaml` machine config patch with `--mode=no-reboot` on
each control-plane node, and wait for the `serviceaccounts.talos.dev` CRD.
Install the chart with the following command from the repository root.

```sh
helm upgrade --install cluster-maintenance kubernetes/maintenance \
  --namespace talos-maintenance
kubectl -n talos-maintenance get cronjobs,jobs
kubectl -n talos-maintenance logs job/JOB_NAME
```

Set `--set suspend=true` on the Helm release before starting manual
maintenance. Suspension blocks new schedules. Check for running jobs before
starting a manual upgrade. Pass exactly one node to `talosctl upgrade` and
confirm it is schedulable and its workloads have recovered before proceeding.
A failed Kubernetes upgrade records its target for the next run. Bootstrap
manifest pruning is disabled during unattended upgrades.

## Kubelet memory headroom

Talos 1.14 uses `KubeletConfig.config` for the kubelet overrides on these nodes.
The patches preserve the existing CPU, ephemeral storage, and PID reservations.
`mergeDefaultEvictionSettings` preserves the default disk and inode thresholds.

| Node | System memory | Kubernetes memory | Hard memory eviction | Estimated allocatable memory |
| --- | ---: | ---: | ---: | ---: |
| node1 | 768 MiB | 768 MiB | 500 MiB | 5.64 GiB |
| node2 | 1 GiB | 2 GiB | 500 MiB | 11.86 GiB |
| node3 | 1 GiB | 2 GiB | 500 MiB | 27.78 GiB |

The larger reservations on node2 and node3 leave more room for system and
control-plane load. The allocatable estimates use the nodes' reported capacity
and subtract both memory reservations and the hard eviction threshold. See the
[Kubernetes node allocatable documentation](https://kubernetes.io/docs/tasks/administer-cluster/reserve-compute-resources/).

Use the [node1 patch](../kubernetes/bootstrap/talos/kubelet-memory-node1.yaml)
for `10.0.0.21` and the [shared patch](../kubernetes/bootstrap/talos/kubelet-memory-node2-node3.yaml)
for `10.0.0.22` and `10.0.0.23`. From the repository root, preview the change
for each node with its matching patch. For node1:

```sh
talosctl --context homelab-talos --nodes 10.0.0.21 patch machineconfig \
  --mode=no-reboot --dry-run \
  --patch-file kubernetes/bootstrap/talos/kubelet-memory-node1.yaml
```

Save the current machine config in the private recovery location before rollout.
Apply one node at a time by dropping `--dry-run`. The kubelet may restart.
Before proceeding to the next node, check that the node is Ready, etcd is
healthy, and the new reservations and eviction thresholds appear in the running
kubelet configuration. For node1:

```sh
kubectl get node node1 -o jsonpath='{.status.allocatable.memory}{"\n"}'
kubectl get --raw /api/v1/nodes/node1/proxy/configz |
  jq '.kubeletconfig | {systemReserved, kubeReserved, evictionHard}'
talosctl --context homelab-talos --nodes 10.0.0.21 service etcd
```

If the node fails to recover, restore its saved machine config before
continuing.

## PostgreSQL during node maintenance

The CloudNativePG databases use two instances on different hosts. Their
disruption budgets remain enabled throughout a switchover and drain. Each
instance uses its own `nfs-k8s` volume on Synology.
Replication covers node loss. The NAS remains a shared dependency, and database
backups remain necessary.

A drain can fail with a rate-limiter deadline after repeated API eviction
denials. Check PodDisruptionBudgets and the database's Ready replicas before
retrying. A failed drain can leave the target cordoned. Once the operation has
stopped, verify the target is Ready and etcd is healthy on all three nodes before
running `kubectl uncordon NODE`. Check workload
distribution if probes time out after a reboot. During the initial rollout,
node1 recovered etcd and kubelet health after its workloads moved to node2
and node3.
