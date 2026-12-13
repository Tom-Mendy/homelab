# Off-site encrypted backups to Google Drive

This runbook documents the off-site disaster recovery backup pipeline for the
Talos Kubernetes homelab using a 5 TB Google One subscription (`mendytom64@gmail.com`)
as the remote object destination with client-side encryption before upload.

## Architecture

```mermaid
flowchart LR
    subgraph Local["On-site (Synology NFS + Talos)"]
        PG["Daily logical pg_dump CronJobs<br/>(12 CNPG clusters)"]
        VW["Vaultwarden encrypted backup<br/>(PG + files + age)"]
        FS["Synology NFS persistent data<br/>/volume1/k8s, forgejo, vaultwarden"]
        K8S["Kubernetes API<br/>(non-secret objects + PV inventory)"]
        WS["Workstation<br/>(etcd snapshot, configs, Git bundle)"]
    end

    subgraph Encrypt["Client-side encryption (AES-256 + Poly1305)"]
        DAILY["offsite-backup-daily<br/>(restic 0.20 + rclone 1.76)<br/>04:15 Paris"]
        CP["offsite-backup-control-plane.py<br/>(restic + rclone)"]
        VERIFY["offsite-backup-verify<br/>(prune + 5% check)<br/>Sun 06:00 Paris"]
    end

    GDRIVE["Google Drive (5 TB Google One)<br/>restic-homelab/<br/>scope: drive.file"]
    PROM["Pushgateway -> Prometheus<br/>Backup freshness & failure alerts"]

    PG --> FS
    VW --> FS
    FS --> DAILY
    K8S --> DAILY
    DAILY --> GDRIVE
    WS --> CP --> GDRIVE
    VERIFY --> GDRIVE
    DAILY --> PROM
    VERIFY --> PROM
```

## Security and immutability model

- **Client-side encryption before upload**: `restic` encrypts all file payloads,
  directory trees, filenames, and snapshot metadata with AES-256-CTR and
  Poly1305-AES before anything reaches `rclone` or Google Drive. Google only
  stores opaque encrypted pack files.
- **Least-privilege Google Drive OAuth (`drive.file`)**: `rclone` uses the
  `drive.file` scope instead of full `drive` access. The cluster can only read
  and write files inside the `restic-homelab` folder created by the backup
  client and cannot access personal files on `mendytom64@gmail.com`.
- **Read-only access to production data**: All production Synology NFS mounts in
  `offsite-backup` (`offsite-backup-k8s-ro`, `offsite-backup-forgejo-ro`,
  `offsite-backup-vaultwarden-ro`) are static `ReadOnlyMany` PVs mounted
  `readOnly: true`.
- **No cluster-wide Secret access**: The `offsite-backup-exporter` ClusterRole
  explicitly excludes `secrets`. Runtime secrets are recovered through the
  OpenBao PostgreSQL dump (with separately escrowed unseal shares) and the
  workstation's encrypted Talos `etcd` snapshot.
- **Google Drive trade-off vs S3 Object Lock**: Google Drive does not offer
  native WORM Object Lock. To mitigate accidental deletion or compromise:
  - Daily runs are append-only (`restic backup` never deletes data).
  - Retention pruning runs once weekly with generous retention (14 daily, 8
    weekly, 12 monthly, 3 yearly), and Google Drive's 30-day Trash provides an
    extra soft-delete buffer.
  - On-site backups on Synology NFS and workstation backups in
    `~/.local/state/homelab/` provide independent local copies (3-2-1-1-0).

## Coverage

### Daily in-cluster backup (`offsite-backup/offsite-backup-daily`)

Runs daily at `04:15 Europe/Paris` (after the `02:15`–`03:30` local database
and Vaultwarden backups finish):

- **Logical PostgreSQL backups**: `atuin`, `authentik`, `coder`, `forgejo`,
  `grafana`, `job-search-manager`, `openbao`, `openwebui`, `prowlarr`,
  `radarr`, `sonarr`, `vaultwarden`, and `wakapi`.
- **Application persistent state**: Forgejo Git repositories and data
  (`/volume1/forgejo`), Vaultwarden data and encrypted backup sets
  (`/volume1/vaultwarden` and `vaultwarden-backups`), Matrix/Tuwunel data and
  backups, Grafana data, Atuin config, Hindsight data, LibreChat data, Gonic
  data, Job Search Manager Garage/object backups, media app configs, and Coder
  workspaces (excluding `.cache`, `node_modules`, `target`, `.venv`).
- **Kubernetes cluster export**: Non-secret objects across all namespaces plus
  `pv-inventory.json` mapping every PVC to its Synology NFS path.
- **Explicit exclusions** (`kubernetes/gitops/apps/offsite-backup/excludes.txt`):
  live PostgreSQL `PGDATA` directories, archived NFS PVCs, Ollama model
  weights, Harbor registry/Trivy/Redis caches, Verdaccio npm cache, Prometheus
  TSDB/scratch, and `restic`'s own cache PVC.

### Control-plane backup (`scripts/offsite-backup-control-plane.py`)

Runs from the admin workstation (which holds `talosctl` `os:admin` access) and
pushes into the same encrypted repository under tag `control-plane`:

- Live Talos `etcd` snapshot (`etcd.snapshot`)
- Full `homelab` Git bundle (`homelab.bundle`)
- Live Talos machine configurations for `10.0.0.21`, `10.0.0.22`, `10.0.0.23`
- `talosconfig` and `SHA256SUMS`

## Bootstrap procedure

1. Apply the cluster bootstrap resources:

   ```bash
   kubectl apply -f kubernetes/bootstrap/postgres-backups-sync.yaml
   kubectl apply -f kubernetes/bootstrap/offsite-backup-reconciler.yaml
   kubectl apply -f kubernetes/bootstrap/offsite-backup-storage.yaml
   ```

2. Run the interactive bootstrap script to authorize Google Drive
   (`mendytom64@gmail.com`), generate a 288-bit `RESTIC_PASSWORD`, initialize
   the encrypted repository, and create Secret
   `offsite-backup/offsite-backup-credentials`:

   ```bash
   python3 scripts/setup-gdrive-offsite-backup.py
   ```

   > [!IMPORTANT]
   > Using rclone's shared default Google Drive `client_id` works for initial
   > setup, but its shared project quota can trigger `rateLimitExceeded` bursts
   > and rclone plans to retire/heavily rate-limit it. For long-term
   > reliability, create a personal Desktop OAuth client in Google Cloud
   > Console (with Drive API enabled and OAuth consent screen published to
   > **Production**) and re-run with `--client-id` and `--client-secret`:
   >
   > ```bash
   > python3 scripts/setup-gdrive-offsite-backup.py \
   >   --client-id <ID> --client-secret <SECRET>
   > ```

3. **Offline key escrow**: Copy
   `~/.config/homelab-recovery/offsite-backup/restic-password` into an offline
   password manager and printed/offline recovery sheet outside the cluster.
   Without this passphrase, the encrypted Google Drive repository cannot be
   decrypted.

4. Reconcile Flux and trigger an initial test run:

   ```bash
   flux reconcile source git talos-bootstrap
   flux reconcile kustomization offsite-backup
   kubectl -n offsite-backup create job --from=cronjob/offsite-backup-daily manual-initial-backup
   kubectl -n offsite-backup logs -f job/manual-initial-backup
   ```

5. Run the control-plane off-site backup from the workstation:

   ```bash
   python3 scripts/offsite-backup-control-plane.py
   ```

## Monitoring and alerts

The CronJobs push metrics to Pushgateway
(`http://pushgateway.pushgateway.svc.cluster.local:9091/metrics/job/offsite-backup`),
scraped by Prometheus. Alert rules in
`kubernetes/gitops/apps/prometheus/values.yaml` monitor:

- `OffsiteBackupFailed`: daily backup exited non-zero (`critical`).
- `OffsiteBackupStale`: no successful daily backup in 36 hours (`warning`).
- `OffsiteBackupPartialWarning`: `restic` exited with code 3 due to unreadable
  files (`warning`).
- `OffsiteBackupVerifyFailed` / `OffsiteBackupVerifyStale`: weekly prune and
  cryptographic data-subset verification failures or staleness over 9 days.
- `LocalBackupCronJobFailed`: any in-cluster `*backup*` job failure.

## Restore procedures

Set up the environment using your escrowed credentials:

```bash
export RESTIC_REPOSITORY="rclone:gdrive:restic-homelab"
export RESTIC_PASSWORD_FILE="$HOME/.config/homelab-recovery/offsite-backup/restic-password"
export RCLONE_CONFIG="$HOME/.config/homelab-recovery/offsite-backup/rclone.conf"
```

### List snapshots

```bash
nix shell nixpkgs#restic nixpkgs#rclone -c \
  restic -o "rclone.args=serve restic --stdio --config $RCLONE_CONFIG" snapshots
```

### Restore a single database dump or service directory

```bash
mkdir -m 0700 /tmp/homelab-restore
nix shell nixpkgs#restic nixpkgs#rclone -c \
  restic -o "rclone.args=serve restic --stdio --config $RCLONE_CONFIG" \
  restore latest --tag homelab-daily \
  --target /tmp/homelab-restore \
  --include "/sources/forgejo"
```

### Full disaster recovery from bare metal

1. Reinstall `rclone` and `restic`, restore `rclone.conf` and `restic-password`
   from offline escrow.
2. Restore the latest `control-plane` snapshot to recover `homelab.bundle`,
   `etcd.snapshot`, `talosconfig`, and the three Talos machine configurations.
3. Rebuild the Talos nodes and restore `etcd` from `etcd.snapshot` (or bootstrap
   fresh Talos + Synology NFS + Flux using `homelab.bundle`).
4. Restore the latest `homelab-daily` snapshot into the Synology NFS exports
   using `/tmp/k8s-export/pv-inventory.json` to map each PVC directory.
5. Restore each CloudNativePG database from its latest `.dump` file using
   `pg_restore --clean --if-exists --no-owner --no-acl`.
6. Reconcile Flux and verify all workloads (`docs/disaster-recovery.md`).

## Quarterly restore verification drill

Run the automated verification drill at least quarterly (and after major backup
or storage changes):

```bash
python3 scripts/verify-offsite-restore.py --read-data-subset 5%
```

This script verifies encrypted repository integrity, restores the Kubernetes
cluster export, validates PostgreSQL custom-format dumps, verifies Vaultwarden
`SHA256SUMS`, runs `git fsck --full` on a restored Forgejo repository, and
verifies the latest `control-plane` snapshot (`etcd.snapshot` and
`homelab.bundle`), then deletes all temporary plaintext files.
