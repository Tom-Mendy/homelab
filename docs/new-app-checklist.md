# New Application Checklist

Use this checklist before adding or exposing a new Kubernetes workload under
`kubernetes/gitops/apps/<service>/`.

## 1. Storage

- Use `storageClassName: nfs-k8s` for standard persistent volumes.
- Never use `local-path` or worker-local storage.
- Use `democratic-csi` Synology iSCSI (`ReadWriteOncePod`) only when the
  application requires local POSIX/WAL semantics (such as SQLite WAL).
- Verify `./scripts/check-storage-policy.sh` passes.

## 2. Secrets & Identity

- Never commit credentials, tokens, or private keys to Git.
- Store runtime secrets in OpenBao (`workloads/<service>/...`) and sync them
  via External Secrets Operator (`kubernetes/gitops/platform/openbao-workloads`).
- Set `automountServiceAccountToken: false` unless the workload needs the
  Kubernetes API.

## 3. Probes, Resources & Security Context

- Define CPU/memory `requests` and memory `limits` on every container.
- Add `readinessProbe` and `livenessProbe` (plus `startupProbe` for slow boots).
- Run non-root (`runAsNonRoot: true`), `allowPrivilegeEscalation: false`,
  `readOnlyRootFilesystem: true`, `capabilities: { drop: [ALL] }`, and
  `seccompProfile: { type: RuntimeDefault }` wherever supported.
- Pin container images by exact tag and immutable `@sha256:` digest.
- Set `revisionHistoryLimit: 3` on Deployments to avoid stale Trivy reports.

## 4. Ingress, TLS & Authentication Boundaries

- Use `ingressClassName: talos-traefik` with `cert-manager.io/cluster-issuer:
  letsencrypt-cloudflare` (DNS-01).
- Protect every admin or private application with one of:
  - Native Kanidm OIDC (`https://idm.tom-mendy.com`).
  - `oauth2-proxy` forward-auth (`kubernetes/gitops/platform/oauth2-proxy/`).
  - Traefik `ipAllowList` middleware (`10.0.0.0/24`) for LAN-only tools.
- Add a namespace `NetworkPolicy` restricting ingress to authorized callers
  (Traefik, Prometheus, CNPG, intra-namespace).

## 5. Backups & Observability

- For PostgreSQL workloads, use CloudNativePG with a scheduled backup CronJob
  and confirm dumps are included in `offsite-backup-daily`.
- Confirm Prometheus alerts cover pod crashloops, PVC usage, cert expiry, and
  backup freshness.

## 6. Validation

```sh
./scripts/check-storage-policy.sh
./scripts/render-gitops-for-kubeconform.sh
kubeconform -strict -summary -ignore-missing-schemas .forgejo-rendered-gitops
rumdl check --fix .
```
