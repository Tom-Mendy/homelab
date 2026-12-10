# LibreChat cutover

LibreChat runs in the `ollama` namespace at
<https://librechat.home.tom-mendy.com>. It uses the existing Ollama service and
Authentik OIDC client. The client accepts both callback URLs during the cutover.
The existing Authentik group and role mappings still control access.

MongoDB listens on loopback inside the LibreChat pod. MongoDB data, uploads,
avatars, and skills share the `librechat-data` claim on `nfs-k8s`. Keep one
replica and the Recreate rollout strategy so an upgrade does not start two
MongoDB processes against the same directory. Include this data in Synology
backups and use a MongoDB dump for a consistent database export.

## Bootstrap

1. Ensure `ollama/openwebui-oidc` exists and apply the updated Authentik blueprint
   from `kubernetes/authentik`.
2. Provision the `librechat-secrets` Secret in `ollama` from your secret store.
   Supply independently generated hex values for `JWT_SECRET`,
   `JWT_REFRESH_SECRET`, and `OPENID_SESSION_SECRET` (32 bytes each), plus
   `CREDS_KEY` (32 bytes) and `CREDS_IV` (16 bytes). Preserve these values when
   restoring LibreChat.
3. Once the manifests are on the branch tracked by Talos Flux, apply
   `kubernetes/bootstrap/librechat-reconciler.yaml` and reconcile the
   `librechat` Kustomization in `flux-system`. Blocky provides the LAN DNS
   record, and cert-manager issues the ingress certificate.

## Verify and retire Open WebUI

1. Check the ingress certificate and HTTPS `/health`. Sign in as an authorized
   user, confirm an unauthorized account is rejected, and send a prompt to Ollama.
2. Export any conversations needed from Open WebUI and verify the PostgreSQL
   backup. LibreChat starts with a new database. Open WebUI history, functions,
   and SearXNG integration are separate from this deployment.
3. On Talos, scale the old `ollama/open-webui` StatefulSet to zero and suspend
   its function sync if present. Keep the old database, backups, and claim for
   rollback. Restore the StatefulSet to one replica and use its original URL
   if rollback is needed. Retire the old ingress and callback after the rollback
   window.
