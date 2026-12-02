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
replicas before and after applying updates. Kubernetes waits for all three
nodes to run the latest stable Talos patch. The jobs track stable patch
releases within the installed minor branches. Advance minor releases through
a separate maintenance window after reviewing release notes and compatibility.

The chart lives at [kubernetes/maintenance](../kubernetes/maintenance). Talos supplies and
rotates its API credentials through a Talos ServiceAccount in the maintenance
namespace. Kubernetes RBAC gives the job's Kubernetes ServiceAccount read
access for health checks and write access to the maintenance state ConfigMap.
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
starting a manual upgrade. A failed Kubernetes upgrade records its target for
the next run. Bootstrap manifest pruning is disabled during unattended upgrades.

## PostgreSQL during node maintenance

The six CloudNativePG databases use two instances on different hosts. The
operator keeps their disruption budgets and switches a primary to a Ready
replica before eviction. Each instance uses its own `nfs-k8s` volume on Synology.
Replication covers node loss. The NAS remains a shared dependency, and database
backups remain necessary.

A drain can fail with a rate-limiter deadline after repeated API eviction
denials. Check PodDisruptionBudgets and the database's Ready replicas before
retrying. If a node is cordoned alongside another control-plane failure, check
etcd on all three nodes before rebooting either node. Check workload
distribution if probes time out after a reboot. During the initial rollout,
node1 recovered etcd and kubelet health after its workloads moved to node2
and node3.
