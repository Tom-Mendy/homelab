# Backup Procedures

This document defines practical backup steps for this homelab repository
and cluster workloads.

## Scope

- Git repository content (`kubernetes/`, `docs/`, `scripts/`)
- Kubernetes manifests as deployed state (export)
- Persistent data for stateful apps

## Backup policy

- **Config backups**: before every infrastructure change and at least weekly
- **Data backups**: daily logical PostgreSQL dumps (all 12 CloudNativePG
  clusters), daily Vaultwarden encrypted backups, and daily client-side
  encrypted off-site `restic` snapshots to Google Drive (5 TB Google One)
- **Control-plane backups**: Talos `etcd` snapshot, machine configurations, and
  Git bundle pushed off-site via `scripts/offsite-backup-control-plane.py`
- **Validation**: weekly automated `restic check --read-data-subset=5%` and
  quarterly end-to-end restore drills via `scripts/verify-offsite-restore.py`

See [`docs/offsite-backup-gdrive.md`](offsite-backup-gdrive.md) for the full
off-site encrypted backup architecture, bootstrap, and restore runbooks.

## Important storage rule

Kubernetes persistent data must not use worker-local storage. Standard PVCs
should use the shared Synology NFS-backed `nfs-k8s` StorageClass so workloads can
survive the loss or shutdown of a worker node. S3-compatible storage is reserved
for backups, artifacts, and object data; it is not a general POSIX PVC
replacement.

## 1) Repository backup

The git remote is the primary backup for infrastructure code.

Recommended:

```bash
git status
git add -A
git commit -m "backup: snapshot infrastructure state"
git push
```

Optional archive export:

```bash
mkdir -p backups
tar -czf backups/homelab-$(date +%F).tar.gz \
 kubernetes docs scripts README.md
```

## 2) Kubernetes resource export

Use this to capture current cluster object state (useful before upgrades).

```bash
mkdir -p backups/k8s-$(date +%F)
kubectl get ns -o yaml > backups/k8s-$(date +%F)/namespaces.yaml

for ns in flux-system traefik blocky homepage prometheus grafana \
  music vaultwarden forgejo matrix default; do
 kubectl get all,cm,secret,ing,pvc -n "$ns" -o yaml \
  > backups/k8s-$(date +%F)/${ns}.yaml || true
done
```

Notes:

- Secrets exported this way are sensitive; store encrypted.
- This is not a full etcd snapshot.

## 3) Persistent data backup

Stateful services in this repo include at least:

- `vaultwarden`
- `forgejo`
- `grafana`
- `prometheus`
- `music` (`gonic-data` PVC)
- `matrix` (`tuwunel-data` and `tuwunel-backups`)
- Harbor registry data, job logs, and Trivy cache

Recommended approach:

1. Identify PVC/PV used by each service.
2. Use storage-level snapshots or application-native export.
3. Store backups off-cluster (NAS/off-site).

Matrix-specific online backup, Synology snapshot, and restore steps are in
`kubernetes/matrix/README.md`.

### Harbor database upgrades

Pause registry writes before making a database dump for a schema upgrade.
The December 17 Harbor 2.16.0 cutover dump, PostgreSQL globals and checksum
are in `~/.local/share/homelab/harbor-2.16-cutover.Ms6DeV` on the operator
workstation. The upgrade kept the original registry and database PVCs.
Schema 190 was rehearsed against a restored copy of a pre-upgrade dump.

Harbor schema upgrades require restoring the pre-upgrade database for
rollback. Preserve the previous release values and stop registry writes
before restoring. [Harbor Helm upgrade guide](https://goharbor.io/docs/2.16.0/administration/upgrade/helm-upgrade/)

### Job Search Manager Garage

The object backup CronJob copies documents to the shared backup claim. It
does not capture Garage metadata, including the layout and credentials.

Before upgrading across a Garage metadata format change, stop Garage and
archive the entire data claim. Verify the archive and checksum before
starting the new image. To roll back across the 2.5 format change, stop
Garage and restore the matching pre-upgrade volume archive before starting
the previous image. Preserve the Garage runtime Secret alongside the backup.

The December 17 upgrade archive is
`garage-pre-2.6.0-20261217T081226Z.tar.gz` at the root of
`job-search-manager-backups`. The adjacent `.sha256` file and `.files` listing
record its integrity check and contents.

### Forgejo major upgrades

Flush Forgejo's queues before stopping the Deployment. The maintenance job
defined in `kubernetes/forgejo/templates/maintenance-backup.yaml` stops Forgejo
and backs up PostgreSQL and `/data` to the `forgejo-maintenance-backups` NFS
claim. Apply the maintenance resources before running the job. On Talos, run
the rendered job directly because the live Deployment is outside Flux
reconciliation. Start the new image only after the job completes and writes
`manifest.json` with `state: complete`.

Keep the matching database dump, data archive, and Deployment manifest
together. To roll back after a schema migration, stop Forgejo and restore the
database and data from that set before starting the previous image.
[Forgejo upgrade guide](https://forgejo.org/docs/v17.0/admin/upgrade/)

## 4) Pre-maintenance backup checklist

Before a cluster upgrade, GitOps migration, or destructive maintenance:

1. Push all pending Git changes.
2. Export Kubernetes resources.
3. Verify latest backup for critical application data.
4. Confirm restore instructions are available (`docs/disaster-recovery.md`).

## 5) Verification checklist

- Confirm backup files exist and are readable.
- Verify file sizes are non-zero.
- For one service, perform a restore drill in a test namespace or isolated environment.
