# Talos cluster maintenance

`homelab-cluster-upgrade.timer` runs on the NixOS administration workstation
every Sunday at 04:45 Europe/Paris. The user systemd manager runs while logged
out. A missed run catches up the next time the workstation starts. The
workstation needs LAN access to all three Talos endpoints and the Kubernetes API.
The unit uses the existing homelab Talos and Kubernetes configuration files.

The [upgrade script](../scripts/upgrade-talos-cluster.py) tracks stable patch
releases within the running Talos and Kubernetes minor branches. Review the
support matrix and release notes before advancing either minor branch. Talos
upgrades run one node at a time with normal Pod eviction. The script checks
cluster health and CloudNativePG replica recovery after every node before
starting the next one. It then runs a Kubernetes upgrade plan and applies the
cluster-wide upgrade through node1. If a Kubernetes upgrade is interrupted, the
next run retries that target before advancing further. Bootstrap manifest
pruning is disabled during unattended upgrades. Plan and review any cleanup
of obsolete resources separately.

```sh
python3 scripts/upgrade-talos-cluster.py
systemctl --user list-timers homelab-cluster-upgrade.timer
journalctl --user -u homelab-cluster-upgrade.service
```

Run the Python command to see the selected versions. To pause maintenance, stop
the timer. To retry after resolving a failed health check, start the service.
The lock coordinates invocations on this workstation. Pause the timer before
starting separate manual maintenance.

## PostgreSQL during node maintenance

The six CloudNativePG databases use two instances on different hosts. The
operator keeps their disruption budgets and switches a primary to a Ready
replica before eviction. Each instance uses its own `nfs-k8s` volume on Synology.
Replication covers node loss. The NAS remains a shared dependency, and database
backups remain necessary.

A drain can fail with a rate-limiter deadline after repeated API eviction
denials. Check PodDisruptionBudgets and the database's Ready replicas before
retrying. If a node is cordoned alongside another control-plane failure, check
etcd on all three nodes before rebooting either node. Check the workload
distribution if probes time out after a reboot. During the initial rollout,
node1 recovered its etcd and kubelet health after its workloads moved to node2
and node3.
