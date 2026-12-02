# Wakapi

Wakapi accepts editor traffic at `https://webapi.tom-mendy.com/api`. Cloudflare
DNS points to Pangolin, which terminates TLS and routes through Newt to
`wakapi.wakapi.svc.cluster.local:3000`. Wakapi authenticates API requests.
Public signup is disabled.

The [Wakapi manifests](../kubernetes/gitops/apps/wakapi) use a two-instance
CloudNativePG cluster with separate `nfs-k8s` claims on the Synology export.
Wakapi itself is stateless and can run on any node.

## Recovery

Create the namespace from `kubernetes/gitops/apps/wakapi/namespace.yaml` and
restore the `wakapi-security` Secret from the operator's secure backup before
applying `kubernetes/bootstrap/wakapi-reconciler.yaml`. Keep the original
`WAKAPI_PASSWORD_SALT` with the database to preserve account logins.
`WAKAPI_COOKIE_KEY` preserves sessions across restarts. CloudNativePG manages
the PostgreSQL application credentials.

Verify `https://webapi.tom-mendy.com/api/health` returns `app=1` and `db=1`.

## Authentik sign-in

The [Authentik blueprint](../kubernetes/authentik/blueprints/96-wakapi.yaml)
registers the confidential `wakapi` client with a strict callback at
`https://webapi.tom-mendy.com/oidc/authentik/callback`. Its issuer is
`https://authentik.tom-mendy.com/application/o/wakapi/`. The application is
restricted to the `homelab-admins` group. Wakapi disables OIDC signup and
keeps password sign-in available for recovery.

Restore `wakapi-oidc` in the `wakapi` namespace before reconciling the
deployment. Its `client-secret` key must match the client secret on
Authentik's Wakapi provider. Authentik generates this value on first
creation.

The existing `tmendy` account is linked to the Authentik account `Tom`
by Authentik's user UUID. The link is stored in the Wakapi database with
`auth_type = 'authentik'` and the UUID in `sub`. Preserve the Authentik
user UUID when restoring both services.
