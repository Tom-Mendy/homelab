# Public architecture overview

This project runs a three-node Talos Linux Kubernetes platform. Git is the
source of truth. Flux reads the repository, applies the cluster resources, and
reconciles Kustomizations and HelmReleases until the live state matches the
declared state.

## System map

```mermaid
flowchart TB
    Git[Forgejo Git repository] --> Source[Flux GitRepository]
    Source --> Kustomization[Flux Kustomizations]
    Kustomization --> Releases[Workloads and HelmReleases]

    subgraph Platform
        Network[Cilium, MetalLB, Traefik, cert-manager]
        Identity[Kanidm OIDC, OAuth2 Proxy, SPIFFE/SPIRE]
        Secrets[OpenBao and External Secrets Operator]
        Storage[Synology NFS nfs-k8s and iSCSI CSI]
        Database[CloudNativePG]
        Observability[Prometheus, Pushgateway, Grafana, Trivy]
        Autoscaling[KEDA]
    end

    subgraph Applications
        SelfHosted[Forgejo, Matrix, Vaultwarden, Gonic, Wakapi]
        Media[Radarr, Sonarr, Prowlarr, qBittorrent]
        AI[Ollama, LibreChat, Firecrawl, Hindsight]
        Automation[Forgejo Actions runners and GitHub ARC]
    end

    Releases --> Platform
    Releases --> Applications
    Network --> SelfHosted
    Network --> Media
    Network --> AI
    Identity --> SelfHosted
    Identity --> Media
    Identity --> AI
    Secrets --> Platform
    Secrets --> Applications
    Storage --> Applications
    Database --> SelfHosted
    Database --> AI
    Observability --> Platform
    Observability --> Applications
    Autoscaling --> Automation
```

## Layers and responsibilities

### Git and reconciliation

- `kubernetes/bootstrap/` holds the Flux reconcilers, RBAC, and Talos cluster
  configuration patches.
- `kubernetes/gitops/platform/` defines cluster-wide platform components
  (CloudNativePG, OpenBao, Kanidm, OAuth2 Proxy, SPIRE, Synology iSCSI block
  CSI, Trivy Operator, KEDA).
- `kubernetes/gitops/apps/` defines all live self-hosted applications,
  databases, backup CronJobs, and NetworkPolicies.
- `kubernetes/active-local-charts.txt` defines the local Helm charts validated
  alongside `kubernetes/gitops/` in Forgejo Actions CI.

### Platform services

- Cilium provides CNI networking and NetworkPolicy enforcement; MetalLB and
  Traefik handle L2 VIPs, ingress, and TLS (cert-manager DNS-01).
- Kanidm provides SSO through native OIDC, paired with OAuth2 Proxy for
  forward-auth on applications without native OIDC.
- SPIFFE/SPIRE issues workload identities for internal services and AI agents.
- OpenBao stores runtime secrets; External Secrets Operator synchronizes them
  into Kubernetes Secrets.
- The NFS subdir provisioner (`nfs-k8s`) provides shared POSIX PVCs on
  Synology NFS; `democratic-csi` provides dedicated iSCSI block storage for
  workloads requiring local POSIX/WAL semantics (such as Kanidm).
- CloudNativePG manages PostgreSQL clusters used by stateful services.
- Prometheus, Pushgateway, and Grafana provide metrics and dashboards; Trivy
  Operator scans running workloads for CVEs and exposed secrets.
- KEDA autoscales Forgejo Actions runners from the Forgejo PostgreSQL job
  queue.

## Persistent data and failure boundaries

Standard PVCs use the shared `nfs-k8s` StorageClass. Application data therefore
does not depend on the local disk of `node2` or `node3`, and workloads can
reschedule across workers during maintenance or a worker failure.

The design still has explicit trade-offs:

- `node1` is the only control-plane node.
- Synology NAS is a central storage dependency (mitigated by daily encrypted
  off-site `restic` backups to Google Drive).
- Several applications intentionally run a single replica.
- Hardware-specific workloads (such as GPU inference) are pinned to capable
  nodes.

Backup, node maintenance, storage, and disaster recovery procedures are
documented in `docs/`.

## Security and publication

Runtime credentials stay outside Git. Sensitive namespaces (`openbao`,
`vaultwarden`, `kanidm`, `offsite-backup`, `pushgateway`, `flux-system`) enforce
ingress `NetworkPolicy` boundaries. See [`publication.md`](publication.md)
before publishing a repository mirror.
