# Infisical to OpenBao migration

OpenBao runs on Talos with External Secrets Operator (ESO). Three OpenBao
replicas share a CloudNativePG database with three replicas on `nfs-k8s`.
ESO uses short-lived Kubernetes service account tokens and namespace-scoped
OpenBao policies. Traefik serves the LAN UI at
[secret.home.tom-mendy.com](https://secret.home.tom-mendy.com/ui/) using a
Let's Encrypt certificate. Traefik and in-cluster clients validate the
OpenBao backend with its dedicated TLS CA.
[OpenBao PostgreSQL storage](https://openbao.org/docs/configuration/storage/postgresql/)
[ESO OpenBao provider](https://external-secrets.io/latest/provider/openbao/)

## Talos cutover status

On 2026-12-11, Flux switched all 15 Talos workload Secrets to OpenBao.
The production definitions are in
`kubernetes/gitops/platform/openbao-workloads`. Their names, types, and
data matched the parallel copies after cutover. The PostgreSQL backup job
completed after the import.

The encrypted recovery bundle is at
`~/.local/share/homelab/openbao/recovery.json.gpg` on the operator workstation.
The initial root token in that bundle has been revoked. Use the unseal
shares to recover the service or authorize generation of a new root token.
The rollback definitions for the seven manually removed syncs are in
`infisical-rollback-syncs.json` in the same directory. Git history retains
the definitions pruned by Flux.

The OpenBao StatefulSet uses `OnDelete`. For the read-only root filesystem
update, replace and unseal one standby at a time, and confirm it is ready
before replacing the next pod. Replace the active pod after both standbys
are ready. The server writes its rendered configuration to a dedicated
ephemeral `/tmp` volume.

## Infisical retirement

The Talos cutover now has 25 healthy ExternalSecrets. The Infisical
application, Redis workload, operator, CRDs, and Flux reconciliation were
removed on 2026-12-16. The historical chart values under
`kubernetes/flux/cluster/` and associated local charts describe the former
cluster. Use the Talos bootstrap paths for new deployments.

The `infisical` namespace holds the hibernated PostgreSQL cluster, application
recovery configuration, suspended backup CronJob, and retained PVCs. A final
dump was taken before hibernation. Both the Infisical and OpenBao dumps were
restored into disposable PostgreSQL instances. This validates the SQL
archives. A full OpenBao recovery drill also requires unsealing a restored
server with the original shares and checking its KV data.
[CloudNativePG hibernation](https://cloudnative-pg.io/docs/current/declarative_hibernation/)

For recovery of source-only data, rehydrate `infisical-postgres` by removing
its `cnpg.io/hibernation` annotation and recover the application manifests from
revision `8e558edfdc41514550c4ea255e908bed3486873f`. Keep the recovery instance
isolated from workload syncs. Before permanently deleting the retained data,
verify that any source-only projects and clients have been accounted for and
complete the full OpenBao recovery drill.

## Bring up OpenBao

1. Publish the platform manifests to the branch watched by `talos-bootstrap`,
   then apply `kubernetes/bootstrap/openbao-sync.yaml` to the Talos cluster.
   Check the CloudNativePG cluster, both Helm releases, and the OpenBao TLS
   Certificate. The Helm install can finish while OpenBao is sealed.

2. From a trusted operator workstation, port-forward `pod/openbao-0` in the
   `openbao` namespace to `127.0.0.1:8200`. Export
   `BAO_ADDR=https://127.0.0.1:8200` and set `BAO_CACERT` to a local copy of
   `ca.crt` from `openbao/openbao-tls`. Initialize once and distribute the
   Shamir shares to their custodians outside the cluster. Back up the shares
   independently of the database. Enter shares interactively and repeat the
   unseal procedure for each replica, including after pod restarts.

3. Port-forward `svc/openbao-active` after the first pod becomes active. With
   a bootstrap session, run the following and revoke the bootstrap token after
   configuration and data import. The Kubernetes auth backend uses the server
   pod's mounted service account token to review login requests.

   ```sh
   bao secrets enable -path=workloads kv-v2
   bao auth enable kubernetes
   bao write auth/kubernetes/config kubernetes_host=https://kubernetes.default.svc
   ./scripts/migrate-infisical-to-openbao.py configure-roles
   ```

## Verify before switching writers (historical procedure)

Confirm the current kubectl context is the Talos cluster and review
`kubernetes/gitops/platform/openbao/migration-targets.json` against the live
InfisicalStaticSecret targets. The inventory covers the 15 Kubernetes Secrets
produced by the 12 existing Talos syncs. The script seeds the rendered Secret
data under `workloads/<namespace>/<secret-name>` as base64 per key. This
preserves exact bytes, renamed source keys, and dockerconfigjson types.
A retry accepts an existing OpenBao entry only when its contents match.

```sh
./scripts/migrate-infisical-to-openbao.py seed
./scripts/migrate-infisical-to-openbao.py render-shadow | kubectl apply -f -
```

Wait for all shadow ExternalSecrets to report `Ready=True`. Each writes to a
Secret prefixed with `openbao-shadow-`. Then compare those Secrets to the
originals without displaying their data.

```sh
./scripts/migrate-infisical-to-openbao.py verify
```

Inventory and migrate Infisical projects, environments, and clients that do
not produce Kubernetes Secrets before retiring Infisical. The rendered
Kubernetes Secrets only contain keys used by these workloads.

## Switch writers and retain rollback (historical procedure)

1. Freeze edits to the source secrets and rerun the comparison. Generate the
   production resources with `./scripts/migrate-infisical-to-openbao.py render`.
   Review and commit the output under a Flux-managed path. Keep its reconciliation
   suspended until the Infisical writers are removed.
2. Remove each migrated Infisical sync from its GitOps source and reconcile.
   Explicitly delete the corresponding live sync resource where Flux pruning
   is disabled or the resource was applied by hand. Retain the Kubernetes
   Secrets and confirm the old writers are gone before enabling the new sync.
3. Enable reconciliation for the production ExternalSecrets. Confirm they all
   reach `Ready=True`, rerun the comparison while the shadow copies still
   exist, and verify workload health. Remove the shadow ExternalSecrets and
   shadow Secrets afterward.
4. Keep Infisical available through the rollback window. To roll back, suspend
   the production ESO reconciliation, delete the production ExternalSecrets,
   and restore the Infisical sync definitions. Both sync configurations use
   orphaned Secrets, so the workloads retain their existing Secret objects.

Before deleting retained Infisical data, run and restore-test the
`openbao-postgres-backup` CronJob dump. The data uses the shared NFS backup
PVC and must also reach offsite backup. Restore the database and OpenBao
server configuration into an isolated environment, unseal it with the
original shares, and verify the KV data before relying on the backup.
