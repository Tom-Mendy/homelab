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
