# Portfolio summary

## Project

### Homelab Kubernetes platform

Designed and operated a three-node Talos Linux Kubernetes homelab managed with
Flux GitOps. Built local Helm charts and Kustomize overlays for platform and
application services, migrated identity and secrets to open-source tooling
(OpenBao, Kanidm, OAuth2 Proxy, SPIFFE/SPIRE), moved persistent workloads to
shared NFS/iSCSI storage, added KEDA-driven CI runner autoscaling, and
introduced CI gates for secret scanning, Helm rendering, Kubernetes schema
validation, and storage policy enforcement.

## Technologies

Talos Linux, Kubernetes, Cilium, Flux, Helm, Kustomize, CloudNativePG, OpenBao,
External Secrets Operator, Kanidm, OAuth2 Proxy, SPIFFE/SPIRE, Traefik,
cert-manager, NFS/iSCSI CSI, Prometheus, Grafana, Trivy Operator, KEDA, Forgejo
Actions, Python, Bash.

## What to discuss in an interview

- How GitOps ownership prevents live drift and enforces schema/policy checks in
  CI before reconciliation.
- Why worker-local persistent storage was replaced with shared NFS (`nfs-k8s`)
  and iSCSI block PVCs, backed by automated off-site encrypted `restic` backups.
- How secrets (OpenBao + ESO) and identities (Kanidm + OAuth2 Proxy + SPIRE)
  are kept outside Git and isolated with NetworkPolicies.
- How operational failures were turned into repeatable runbooks and automated
  health probes.
- Which risks remain accepted in a homelab (single control-plane node, central
  NAS) and how recovery is tested.

## CV version

> Built and operated a three-node Talos Linux Kubernetes homelab with Flux
> GitOps, Cilium, OpenBao, Kanidm, CloudNativePG, KEDA, Trivy Operator, and
> shared NFS/iSCSI storage. Added CI gates for secret scanning, manifest schema
> validation, chart rendering, and storage resilience, with encrypted off-site
> backups and documented recovery runbooks.
