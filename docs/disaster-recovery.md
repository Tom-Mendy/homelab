# Disaster Recovery

## Recovery objectives

- Restore the Kubernetes control plane and workers.
- Restore Synology NFS access and the `nfs-k8s` provisioner.
- Restore Forgejo, Flux Operator, Flux, and application workloads.

## Single-service failure

Inspect Flux and workload status:

```bash
kubectl -n flux-system get gitrepositories,kustomizations,helmreleases
kubectl get pods -A
```

Fix desired state in Git. To request an immediate retry without the Flux CLI:

```bash
kubectl -n flux-system annotate helmrelease <name> \
  reconcile.fluxcd.io/requestedAt="$(date +%s)" --overwrite
```

## Node failure

1. Recover node OS and network access.
2. Confirm the remaining nodes and NFS storage are healthy.
3. Check that evicted workloads reschedule on another worker.
4. Reconcile failed Flux resources after the node returns.

```bash
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl get pvc,pv -A
kubectl -n flux-system get helmreleases
```

## Full cluster rebuild

The Git source is the in-cluster Forgejo service. Flux cannot bootstrap from it
until Forgejo is restored, so keep an external repository backup. Encrypted
off-site copies of `homelab.bundle`, Talos `etcd` snapshots, machine
configurations, PostgreSQL logical dumps, Forgejo repositories, and persistent
volumes are maintained in Google Drive via `restic` + `rclone`; see
[`docs/offsite-backup-gdrive.md`](offsite-backup-gdrive.md) for decryption and
extraction commands.

1. Rebuild Kubernetes and restore network access (recovering Talos machine
   configurations and `etcd.snapshot` from the off-site `control-plane`
   snapshot if needed).
2. Install the NFS provisioner and restore required static PV/PVC bindings from
   the exported `pv-inventory.json` and storage recovery inventory.
3. Restore Forgejo and its data from Synology NFS (or the off-site
   `homelab-daily` snapshot), then confirm SSH access to the `homelab`
   repository.
4. Follow `docs/flux-gitops.md` to install Flux Operator, create the SSH pull
   Secret, and apply the `FluxInstance`.
5. Restore application data backups and PostgreSQL dumps, then wait for all
   HelmReleases and Kustomizations to become ready.

## Post-recovery validation

```bash
kubectl get nodes -o wide
kubectl get pods -A
kubectl get svc,ingress -A
kubectl get pvc,pv -A
kubectl -n flux-system get fluxinstance,gitrepositories,kustomizations,helmreleases
```

Validate at least Homepage, Grafana, Prometheus, Forgejo, Vaultwarden, OpenBao,
DNS, ingress, databases, and application data.

## Caveats

- Resource exports are not equivalent to an etcd backup.
- Secrets and Git deploy keys must be backed up securely outside Git.
- Do not replace NFS-backed PVCs with worker-local storage.

## Accepted Risks, Single-Replica Services & RTO/RPO

| Component / Risk | Current Design | Target RPO | Target RTO | Recovery Path |
| --- | --- | --- | --- | --- |
| Control plane (`node1`) | Single Talos control-plane & etcd node | 24 h (daily off-site `etcd` snapshot) | 2–4 h | Re-image `node1` with Talos, restore `etcd` snapshot from off-site `restic` backup (`docs/offsite-backup-gdrive.md`) |
| Synology NAS (`10.0.0.11`) | Central NFS (`nfs-k8s`) & iSCSI LUN backend | 24 h (daily off-site `restic` backup) | 4–8 h | Repair/replace NAS export, restore PV directories and CNPG dumps from Google Drive `restic` repo |
| Traefik / MetalLB | Single Traefik replica on workers | 0 (stateless) | < 2 min | Automatic reschedule across `node2`/`node3` |
| Kanidm | Single StatefulSet writer on Synology iSCSI | 24 h (NFS backup PVC + off-site) | 15 min | Reschedules across `node2`/`node3`; restore `.json.gz` backup if LUN damaged |
| Vaultwarden / Forgejo / Grafana | Single app replica backed by 2-node CNPG | 24 h (nightly logical dumps + off-site) | 30 min | App reschedules automatically; CNPG fails over to standby replica |
| OpenBao | 3-replica HA StatefulSet + 3-node CNPG | 24 h | 15 min | Manual Shamir unseal from workstation recovery bundle (`docs/openbao-migration.md`) |

## Admin Ingress Boundaries

Every exposed admin or private application enforces one of the following
boundaries:

- **Native Kanidm OIDC**: Forgejo, Grafana, Harbor, LibreChat, Synology DSM.
- **OAuth2 Proxy forward-auth (Kanidm)**: Hindsight, Job Search Manager,
  Radarr, Sonarr, qBittorrent.
- **LAN IP allowlist (`10.0.0.0/24`) + private DNS**: Firecrawl, Verdaccio,
  devpi.
- **Application-native auth on LAN-only ingress**: Vaultwarden (master
  password + 2FA), OpenBao (token/OIDC), Prowlarr, Gonic, Atuin.
- **Accepted risk (LAN-only, read-mostly observability/control)**: Prometheus,
  Blocky, Flux Web UI, Homepage, SearXNG (never exposed through Pangolin).
