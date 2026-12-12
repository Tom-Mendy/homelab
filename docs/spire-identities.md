# SPIFFE/SPIRE workload identities and native AI agents

SPIFFE/SPIRE runs on the Talos cluster in the `spire-system` namespace to issue
short-lived cryptographic identities (X.509-SVIDs and JWT-SVIDs) to Kubernetes
workloads and AI agents without permanent static credentials.

## Architecture

- **Trust domain**: `homelab.tom-mendy.com`
- **Cluster**: `homelab-talos`
- **Datastore**: CloudNativePG PostgreSQL 19 cluster `spire-postgres` (2
  instances on `nfs-k8s`, `sslmode=verify-full` via `spire-postgres-ca`)
- **SPIRE stack**: Hardened SPIRE Helm chart (`spiffe/spire` + `spiffe/spire-crds`)
  in `kubernetes/gitops/platform/spire/`:
  - `spire-server` + `spire-controller-manager` (`watchClassless: true`)
  - `spire-agent` DaemonSet on all Talos nodes (`kubeletAddress.mode: hostip`)
  - `spiffe-csi-driver` DaemonSet (`/var/lib/kubelet`) exposing
    `unix:///run/spire/sockets/spire-agent.sock` via `csi.spiffe.io`
  - `spiffe-oidc-discovery-provider` served over HTTPS via Traefik at
    `https://spiffe.home.tom-mendy.com` (`/.well-known/openid-configuration` and
    `/keys`, Let's Encrypt DNS-01 certificate `spiffe-oidc-tls`)

## Registered workload identities (`ClusterSPIFFEID`)

Managed in `kubernetes/gitops/platform/spire-identities/identities.yaml`:

| Name | Selector | SPIFFE ID |
| --- | --- | --- |
| `agent-hermes` | `ns=agent`, `app.kubernetes.io/name=hermes` | `spiffe://homelab.tom-mendy.com/ns/agent/sa/hermes` |
| `agent-t3code` | `ns=agent`, `app.kubernetes.io/name=t3code` | `spiffe://homelab.tom-mendy.com/ns/agent/sa/t3code` |
| `agent-hindsight` | `ns=agent`, `app.kubernetes.io/name=hindsight` | `spiffe://homelab.tom-mendy.com/ns/agent/sa/hindsight` |
| `cluster-workloads-optin` | `podLabel: spiffe.io/spire-managed-identity=true` | `spiffe://homelab.tom-mendy.com/ns/<ns>/sa/<sa>` |

## OpenBao JWT integration (`auth/spire`)

OpenBao validates SPIRE JWT-SVIDs directly through `https://spiffe.home.tom-mendy.com`:

- Mount: `auth/spire` (`type=jwt`, `oidc_discovery_url=https://spiffe.home.tom-mendy.com`, `bound_issuer=https://spiffe.home.tom-mendy.com`)
- Audience: `https://secret.home.tom-mendy.com`
- Scoped roles (`token_ttl=1h`, `token_max_ttl=4h`):
  - `hermes` (`bound_subject=spiffe://homelab.tom-mendy.com/ns/agent/sa/hermes`, policy `spire-agent-hermes`: read `workloads/data/agent/hermes-*`)
  - `t3code` (`bound_subject=spiffe://homelab.tom-mendy.com/ns/agent/sa/t3code`, policy `spire-agent-t3code`: read `workloads/data/agent/t3code-*` + `workloads/data/agent/portfolio-registry-auth`)
  - `hindsight` (`bound_subject=spiffe://homelab.tom-mendy.com/ns/agent/sa/hindsight`, policy `spire-agent-hindsight`: read `workloads/data/agent/hindsight-*`)

Workloads mount the `csi.spiffe.io` volume at `/run/spire/sockets` with
`SPIFFE_ENDPOINT_SOCKET=unix:///run/spire/sockets/spire-agent.sock`, fetch a
JWT-SVID for audience `https://secret.home.tom-mendy.com`, and exchange it at
`POST https://secret.home.tom-mendy.com/v1/auth/spire/login`.

## Native AI agent workloads (Coder replacement)

Coder has been decommissioned and replaced by native Flux-managed Deployments in
the `agent` namespace (`kubernetes/bootstrap/agents-sync.yaml`):

- **Hermes** (`kubernetes/gitops/apps/hermes/`): ServiceAccount `agent/hermes`,
  static NFS PV `hermes-data-pv` preserving Matrix E2EE state and workspace data,
  OpenBao ESO secret `agent/hermes-matrix`, SPIFFE CSI socket mounted.
- **T3Code** (`kubernetes/gitops/apps/t3code/`): ServiceAccount `agent/t3code`,
  fixed pod hostname `t3-1e5fc791-f90e-478f-8075-48e0dbb10fa1` preserved across
  restarts for `t3connect` pairing, native `settings-sync` sidecar backed by
  static NFS PV `t3code-settings-pv`, SPIFFE CSI socket mounted.
