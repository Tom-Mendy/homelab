# Trivy Operator on Talos

Flux installs Trivy Operator in `trivy-system` using the pinned
[Aqua Security chart](https://github.com/aquasecurity/helm-charts/releases/tag/trivy-operator-0.39.0).
The operator scans workload images and audits Kubernetes configuration and RBAC
across the cluster. It runs up to two scan jobs at a time. Infrastructure
assessment is disabled to avoid mounting Talos host files.
Scan jobs and the built-in Trivy server use ephemeral storage. The operator
stores reports in the Kubernetes API.
The server shares its vulnerability database across scan jobs and avoids
filesystem cache locks when a workload has multiple containers.
The Helm post-renderer removes access to the kubelet proxy. Verify that
the rule still matches when upgrading the chart.

After restoring the `talos-bootstrap` Flux source, apply the dedicated
reconciler and verify that the release and reports are present.

```sh
kubectl --context talos-homelab apply -f kubernetes/bootstrap/trivy-operator-reconciler.yaml
flux --context talos-homelab get kustomization trivy-operator
flux --context talos-homelab get helmrelease trivy-operator -n trivy-system
kubectl --context talos-homelab get vulnerabilityreports,configauditreports -A
```

## Remediation checks

Aqua's v0.37.0 image includes containerd v2.4.2, which fixes
CVE-2026-95839. This release supersedes the
[local rebuild of v0.36.1](../kubernetes/trivy-operator/Dockerfile).
Flux pins the upstream operator and keeps the post-renderer that removes
access to `nodes/proxy`.

CloudNativePG 1.30.3 supports PostgreSQL 19 and runs instance-manager updates
in place. Verify the running manager with `/proc/1/exe version` from the
PostgreSQL container. An in-place update preserves the older bootstrap image
in the Pod specification, so the Trivy image report changes when the
Pod is recreated. Check replication and a recent backup before restarting a
cluster. Defer pod refreshes when instances are pending. On December 16 the
operator and ten refreshed clusters had 1,197 fewer findings across their
21 updated reports. OpenBao still had two ready instances and a pending third
replica, and its two running instance managers stayed on 1.30.1.

Compare image findings by digest and architecture. Replica reports and reports
for older ReplicaSets can count the same findings multiple times. Confirm the
running Pod image and its new report after each rollout.

The Prometheus release excludes the kube-state-metrics Secret collector. This
removes the exporter's cluster-wide Secret list and watch permissions and the
Secret count from the namespace dashboard. After reconciliation, check that
the exporter still serves pod, deployment and PVC metrics and that its service
account cannot list Secrets.

For the PostgreSQL 18.7 and 19.0 instances that use logical backups, the
Trixie `standard` image preserves JIT, locales and bundled extensions while
removing the in-image Barman Cloud tools. Before changing a server, check that
all instances are ready, replication is streaming and the latest backup
succeeded. Roll out one cluster at a time with a switchover. Verify both
instances use the new digest and run a fresh backup. Keep the `system` image
where in-core Barman Cloud is in use.

The logical backup CronJobs use Alpine PostgreSQL clients pinned by digest
and matched to the server major version. The
[backup client build](../kubernetes/postgres-backup-client/Dockerfile) removes
the unused `gosu` binary and server entrypoint. Scan the published digests
and run a live backup with each major version before updating the CronJobs.

Forgejo's own backup uses the upstream Docker Hub image so it can pull its
client during a Forgejo outage. Its backup shell bypasses the entrypoint and
does not invoke `gosu`, which Trivy still reports.

On December 16, ten clusters returned to two ready instances with streaming
replication after their switchovers. Each passed a fresh logical backup.
Trivy recorded 9,336 fewer findings across the 20 updated database pod reports
and 12 updated backup CronJob reports. The count includes findings repeated
across reports.

OpenBao had two of three database instances ready, with its third pod pending
while `node2` was cordoned. Its server image was deferred and its updated
backup CronJob completed a fresh TLS-verified logical backup. The Open WebUI
backup CronJob was removed. Its existing backup claim is retained in `ollama`.

The scanned PostgreSQL 17.12 Trixie image still reports `CVE-2026-6653` in
`libxml2` and contains the Debian snakeoil key. The Grafana database uses the
CloudNativePG certificates under `/controller/certificates/`. Cinny's
SendGrid matches are in the bundled Element Call JavaScript and remain open
pending upstream verification.

Cinny uses a
[rebuild of the upstream image](../kubernetes/cinny/Dockerfile) with current
Alpine packages. NGINX runs as UID 101 on container port 8080 with a read-only
root filesystem. Its cache and PID file use ephemeral volumes.

The [NFS provisioner build](../kubernetes/nfs-provisioner/Dockerfile) uses a
pinned upstream revision and patched Go dependencies. The release runs one
replica with the Recreate strategy because the provisioner's Endpoints lock is
incompatible with current client-go. Upgrade the existing Talos Helm release
with its live values and the image and security settings from
`kubernetes/nfs-provisioner/values.yaml`. Preserve the existing
`homelab-talos/nfs-k8s` provisioner identity and the Synology Talos export.
Verify that a fresh `nfs-k8s` claim binds and that both worker nodes can read
and write it.

The upstream Harbor 2.16.0 images contain vulnerable Photon `curl` and
`curl-libs` packages. The [Harbor image build](../kubernetes/harbor/patched-images/)
pins the upstream images and upgrades both packages to `8.23.0-1.ph5`.
The registry pulls these digest-pinned images through the Forgejo LAN
ingress, independently of Harbor. Re-scan the next upstream release before
switching back to upstream images.

Job Search Manager pins PostgreSQL 18.7 on Trixie for the database and
PostgreSQL 18.7 on Alpine for the backup client.
Trivy still reports CVE-2026-6653 in `libxml2` on PostgreSQL 18.7 and 19.0.
[Debian tracks the issue](https://security-tracker.debian.org/tracker/CVE-2026-6653)
without a fixed Trixie package.

Wakapi uses a [PostgreSQL 19.0 Trixie rebuild](../kubernetes/wakapi-postgres/Dockerfile)
that removes unused GnuPG packages and excludes Debian's snakeoil key from the
published image layers. CloudNativePG supplies the server key under
`/controller/certificates/`. Keep the CNPG runtime UID, PostgreSQL major
version and Trixie base when rebuilding. Verify streaming replication and a
fresh logical backup before and after the image switch.

Hindsight needs a paired API and control-plane upgrade. Follow the
[migration rehearsal](../kubernetes/hindsight/UPGRADE.md) before changing
either active image.

On December 5 CloudNativePG rebuilt the Authentik and Forgejo standby
instances after their primary servers had removed required WAL segments.
Fresh backups completed first. Both clusters returned to two ready instances
and streaming replication on their existing database images.

The Gonic rebuild upgrades FFmpeg on Alpine and clears CVE-2026-135736.
The [Gonic Deployment](../kubernetes/gitops/apps/music/gonic-deployment.json)
pins a published Harbor rebuild that clears CVE-2026-58016 in glib.
The scan still reports findings in the Go binary. Future
`3294de9-alpine2` builds require glib 2.88.4-r1 or later.

Portfolio, Gonic, and Vaultwarden use read-only container roots.
Gonic runs in the `music` namespace with the shared music library claim and
dedicated `gonic-data` claim. Vaultwarden listens
on container port 8080 and the Service routes port 80 to the named HTTP port.
The backup container uses the Vaultwarden UID to read the existing Synology
export. It keeps the data mount read-only and drops all capabilities. The
installer runs as UID 999.

The Talos Cilium Helm release uses chart 1.20.5. The agent scan clears
CVE-2026-109518 and still reports CVE-2026-136270. Preserve the live Helm
values during patch upgrades and verify the agent and Envoy DaemonSets
are ready on every node.

### December 13 security refresh

Same-database Trivy scans on linux/amd64 found these reductions in candidate
images:

| Image | Previous findings | Updated findings |
| --- | ---: | ---: |
| SumFeet Actions runner with Git LFS | 1,262 | 275 |
| democratic-csi v1.9.5 with Debian package updates | 1,931 | 1,403 |
| CSI node-driver-registrar v2.18.1 | 135 | 8 |
| CloudNativePG PostgreSQL 19.0 Trixie rebuild | 564 | 525 |
| Grafana 13.4.0 | 356 | 175 |
| AWS CLI 2.43.7 (`job-search-manager-objects-backup`) | 103 | 14 |
| Python 3.14 Alpine (`t3code` `settings-sync`) | 10 | 3 |

The SumFeet scan applies to the runner image and the init container that copies
its GitHub Actions runtime. The Docker-in-Docker image is pinned to the
previously running digest because the tested Docker 29.9.2 image had more
findings, including four critical findings.

The [Synology CSI rebuild](../kubernetes/synology-block/Dockerfile) keeps the
upstream driver and updates Debian packages. The registrar upgrade keeps the
existing driver name and host socket. After a CSI rollout, check that the
DaemonSet and driver registrations are ready on both iSCSI workers and that
Kanidm can read its mounted volume.

Grafana was the canary for the PostgreSQL 19.0 refresh, which was then extended
across all healthy PostgreSQL 19.0 clusters (`atuin`, `wakapi`, `prowlarr`,
`radarr`, `sonarr`, `vaultwarden`, `spire`, `authentik`, and `forgejo`) and
shared backup CronJobs. Simple shell init containers in `librechat`, `searxng`,
and `qbittorrent` were switched from large application images to pinned
`busybox:1.38.0` (0 findings), and shared backup CronJobs plus core app
Deployments were hardened with `readOnlyRootFilesystem: true`, `seccompProfile:
RuntimeDefault`, dropped capabilities, and non-root execution where supported.
