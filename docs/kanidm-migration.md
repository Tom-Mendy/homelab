# Authentik to Kanidm migration

The live Authentik inventory contains 10 OIDC applications, five
forward-auth applications, eight active internal users, and one active
internal service account. The target is Kanidm for identities and OIDC,
with OAuth2 Proxy replacing the Authentik outposts.

## Staging status

Kanidm is running at [idm.tom-mendy.com](https://idm.tom-mendy.com/ui)
on the LAN. Blocky and the unproxied Cloudflare A record both resolve
`idm.tom-mendy.com` to the private Traefik address `10.0.0.70`.
On 2026-12-11, the StatefulSet reopened the same database after
rescheduling from node2 to node3 and back. The domain UUID was unchanged
and HTTPS health checks passed after each move. A reschedule briefly
interrupts service because Kanidm has one database writer.

The `pre-migration-storage-check.json.gz` backup on the NFS claim was
restored and verified against a scratch database. For manual backups,
keep the `.gz` suffix because the restore tool uses it to detect
compression. After cert-manager renews the certificate, reload Kanidm
using `kanidmd scripting reload` and check HTTPS health.

Authentik is still the provider for the applications below.

## Storage

Kanidm 1.12.3 enables SQLite WAL when it opens the database. SQLite does
not support WAL on a network filesystem. Talos currently offers only
`nfs-k8s`. Kanidm uses a dedicated Synology iSCSI LUN formatted with ext4 through
democratic-csi. Its `ReadWriteOncePod` claim and the target's one-session
limit prevent concurrent writers. Online backups use a separate
`nfs-k8s` claim. No Talos worker holds the only copy of the database.

The target is `iqn.2000-01.com.synology:homelab.kanidm` at
`10.0.0.11:3260`, LUN 1. It uses CHAP. Keep the `kanidm-iscsi-chap`
Secret available for disaster recovery. The CSI driver does not need a
DSM administrative login.

The Talos v1.14.7 installer uses Image Factory schematic
`c9078f9419961640c712a8bf2bb9174933dfcf1da383fd8ea2b7dc21493f8bac`
with `siderolabs/iscsi-tools`. Reboot one node at a time and
verify the `ext-iscsid` service before labeling the node
`homelab.tom-mendy.com/iscsi=true`. Restore OpenBao's unsealed replicas
between node restarts. Confirm the volume can remount and the database
opens after a reschedule between node2 and node3 before moving users.

[Kanidm SQLite backend source](https://github.com/kanidm/kanidm/blob/v1.12.3/server/lib/src/be/idl_sqlite.rs)
[SQLite write-ahead logging](https://www.sqlite.org/wal.html)

## Live OIDC clients

Each row has a separate confidential client. `homelab-admins` is allowed
for every client. The last column lists the additional Authentik bindings
to preserve. The redirect paths are the ones currently registered in
Authentik. Recheck them against the application before creating the new
client, especially when the callback embeds an auth provider name.

| Client | Current Authentik-registered callback | Additional groups |
| --- | --- | --- |
| Coder | `https://coder.tom-mendy.com/api/v2/users/oidc/callback` | `coder-users` |
| Flux Web | `https://flux.home.tom-mendy.com/oauth2/callback` | `flux-viewers` |
| Forgejo | `https://forgejo.tom-mendy.com/user/oauth2/authentik/callback` | `homelab-guests`, `forgejo-users` |
| Grafana | `https://grafana.home.tom-mendy.com/login/generic_oauth` | `grafana-users` |
| Harbor | `https://harbor.home.tom-mendy.com/c/oidc/callback` | `harbor-users` |
| Infisical | `https://infisical.home.tom-mendy.com/api/v1/sso/oidc/callback` | `infisical-users` |
| Matrix | `https://matrix.tom-mendy.com/_matrix/client/unstable/login/sso/callback/matrix` | `matrix-users` |
| LibreChat (`openwebui` client) | `https://librechat.home.tom-mendy.com/oauth/openid/callback` | `openwebui-users` |
| Synology DSM | `https://nas.tom-mendy.com` | `synology-users` |
| Wakapi | `https://webapi.tom-mendy.com/oidc/authentik/callback` | Admins only |

Forgejo and Wakapi currently have `authentik` in their callback paths.
Test account linking before replacing existing providers. A new issuer
can produce a different OIDC subject for the same person. Verify each
migration with an existing account and an account that should be denied,
and check that the existing account retains its data and roles.

## Live forward-auth applications

Each route needs its own OAuth2 Proxy client and callback. Keep
`homelab-admins` access and preserve the additional bindings below.

| Application | Host | Additional groups |
| --- | --- | --- |
| Hindsight | `hindsight.home.tom-mendy.com` | Admins only |
| Job Search Manager | `suivi-stage.home.tom-mendy.com` | Admins only |
| qBittorrent | `torrent.tom-mendy.com` | `qbittorrent-users` |
| Radarr | `radarr.tom-mendy.com` | `radarr-users` |
| Sonarr | `sonarr.tom-mendy.com` | `sonarr-users` |

Verify the sign-in redirect, OAuth2 callback, denied access, and
application logout before removing each corresponding outpost route.

## Cutover

1. Deploy Kanidm under its own hostname. Verify certificate renewal,
   backup restore, and access when either Talos worker is offline.
2. Recreate the user and group assignments. Have users enroll new
   credentials and passkeys. Identify the owner and purpose of the
   Authentik service account before moving its integrations.
3. Create each OIDC client with the exact callback, scopes, and group
   mappings. Store application client secrets and proxy cookie secrets
   in OpenBao and deliver Kubernetes copies through External Secrets
   Operator. Use each client's Kanidm discovery endpoint.
   [Kanidm OAuth2 configuration](https://kanidm.github.io/kanidm/stable/integrations/oauth2.html)
4. Migrate one application at a time and verify positive and negative
   sign-in cases. Keep its previous provider values available for
   rollback. Verify OpenBao and Kubernetes administrative recovery
   before changing administrative authentication.
5. Check for clients outside the inventory before retiring Authentik.
