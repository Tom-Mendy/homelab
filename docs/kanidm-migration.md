# Authentik to Kanidm migration

The live Authentik inventory contained 10 OIDC applications, five
forward-auth applications, six non-built-in accounts, and 14 application
groups. As of 2026-12-12, Kubernetes identities, OIDC workloads, and forward-auth
routes are running in production on Kanidm + OAuth2 Proxy, with client and
cookie secrets stored in OpenBao and delivered via External Secrets Operator
(ESO). The former Authentik deployment has been retired and its PostgreSQL
cluster hibernated (`cnpg.io/hibernation: "on"`).

## Exposure & Staging status

Kanidm is running at [idm.tom-mendy.com](https://idm.tom-mendy.com/ui):

- **LAN:** Blocky split-DNS resolves `idm.tom-mendy.com` to `10.0.0.70`
  (local Traefik).
- **Public:** Cloudflare resolves `idm.tom-mendy.com` via an unproxied
  `CNAME` to `pangolin.tom-mendy.com`, routed through the `kanidm`
  Newt/Pangolin resource (`kubernetes/newt/upstream-values.yaml`) with
  valid Let's Encrypt TLS so public OIDC and forward-auth apps work
  outside the LAN.

On 2026-12-11, the StatefulSet reopened the same database after
rescheduling from node2 to node3 and back. The domain UUID was unchanged
and HTTPS health checks passed after each move. A reschedule briefly
interrupts service because Kanidm has one database writer.

The `pre-migration-storage-check.json.gz` backup on the NFS claim was
restored and verified against a scratch database. For manual backups,
keep the `.gz` suffix because the restore tool uses it to detect
compression. After cert-manager renews the certificate, reload Kanidm
using `kanidmd scripting reload` and check HTTPS health.

## Accounts & groups migrated

Authentik built-in accounts (`AnonymousUser`, `akadmin`, and
`ak-outpost-*`) were excluded. The six active accounts were created in
Kanidm with lowercase usernames (`Iname` syntax) and synced across all
14 application groups (`coder-users`, `flux-viewers`, `forgejo-users`,
`grafana-users`, `harbor-users`, `homelab-admins`, `homelab-guests`,
`infisical-users`, `matrix-users`, `openwebui-users`,
`qbittorrent-users`, `radarr-users`, `sonarr-users`, `synology-users`):

| Authentik username | Kanidm username | Kanidm UUID | Notes |
| --- | --- | --- | --- |
| `Tom` | `tom` | `1e1ee034-d2bf-466f-b16a-02f3eae70690` | Primary admin; existing app OIDC links updated |
| `Hermes` | `hermes` | `77e2be9a-5a95-494c-ab50-a4d3fb53052f` | No `mail` attribute |
| `enzo` | `enzo` | `7b571a87-8a29-42ad-95db-41ef925524d2` | No `mail` attribute |
| `matthieu` | `matthieu` | `9d03edc2-0206-4637-9806-22f9afc78c09` | — |
| `test-guest` | `test-guest` | `6a08b292-e1ba-4b27-87c5-bffa7c1eca7e` | — |
| `valerie` | `valerie` | `7bc762c1-6c44-4d9b-a9f6-2111bd45428f` | No `mail` attribute (may need `mail` set in Kanidm for LibreChat) |

Kanidm accounts do not inherit Authentik passwords or passkeys; each
user must enroll new credentials via a Kanidm reset token.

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

## OIDC clients (11)

Every client is configured in Kanidm with `prefer-short-username`,
strict redirect URIs, group scope maps (`groups`, `groups_name`), and
`homelab-admins` plus the additional group bindings below. Secrets are
stored in OpenBao (`workloads/*`) and synced to Kubernetes by ESO.

| Client | Kanidm callback | Additional groups | Status |
| --- | --- | --- | --- |
| Coder (`coder`) | `https://coder.tom-mendy.com/api/v2/users/oidc/callback` | `coder-users` | Migrated + DB `user_links` re-linked |
| Flux Web (`flux-web`) | `https://flux.home.tom-mendy.com/oauth2/callback` | `flux-viewers` | Migrated |
| Forgejo (`forgejo`) | `https://forgejo.tom-mendy.com/user/oauth2/kanidm/callback` | `homelab-guests`, `forgejo-users` | Migrated + DB `external_login_user` re-linked |
| Grafana (`grafana`) | `https://grafana.home.tom-mendy.com/login/generic_oauth` | `grafana-users` | Migrated + DB `user_auth` re-linked |
| Harbor (`harbor`) | `https://harbor.home.tom-mendy.com/c/oidc/callback` | `harbor-users` | Migrated + DB `oidc_user` re-linked |
| Matrix (`matrix`) | `https://matrix.tom-mendy.com/_matrix/client/unstable/login/sso/callback/matrix` | `matrix-users` | Migrated (`userid_claims = ["preferred_username"]`) |
| LibreChat (`openwebui`) | `https://librechat.home.tom-mendy.com/oauth/openid/callback` | `openwebui-users` | Migrated + MongoDB OIDC binding updated + `roles` claim map |
| OpenBao (`openbao`) | `https://secret.home.tom-mendy.com/ui/vault/auth/oidc/oidc/callback` (+ `http://localhost:8250/oidc/callback`) | Admins only | Configured (`auth/oidc`, role `admin`, policy `homelab-admin`, PKCE `S256`) |
| Wakapi (`wakapi`) | `https://webapi.tom-mendy.com/oidc/kanidm/callback` | Admins only | Migrated + DB `users` (`auth_type`/`sub`) re-linked |
| Infisical (`infisical`) | `https://infisical.home.tom-mendy.com/api/v1/sso/oidc/callback` | `infisical-users` | Kanidm client + OpenBao `workloads/kanidm/infisical-oidc` ready (UI handoff) |
| Synology DSM (`synology`) | `https://nas.tom-mendy.com` | `synology-users` | Migrated (legacy RS256 + PKCE disabled + COOP popup header) |

When migrating or restoring an existing LibreChat account, verify its account
mapping and update both `openidId` and `openidIssuer` on the existing MongoDB
user record. Use the Kanidm subject and the exact issuer advertised by the
`openwebui` client's OIDC discovery document. A stale issuer blocks login
even when the subject matches.

## Forward-auth applications (5)

Each route is protected by a dedicated `oauth2-proxy` deployment in the
`oauth2-proxy` namespace (`kubernetes/gitops/platform/oauth2-proxy`),
configured with PKCE (`S256`), `--oidc-email-claim=preferred_username`,
`--email-domain=*`, and priority-150 `/oauth2` Ingresses. Traefik
`Middleware` resources for all five apps point to their respective
`oauth2-proxy-<app>` Service.

| Application | Host | Additional groups | Status |
| --- | --- | --- | --- |
| Hindsight | `hindsight.home.tom-mendy.com` | Admins only | Migrated |
| Job Search Manager | `suivi-stage.home.tom-mendy.com` | Admins only | Migrated |
| qBittorrent | `torrent.tom-mendy.com` | `qbittorrent-users` | Migrated (LAN + public Pangolin verified) |
| Radarr | `radarr.tom-mendy.com` | `radarr-users` | Migrated (LAN + public Pangolin verified) |
| Sonarr | `sonarr.tom-mendy.com` | `sonarr-users` | Migrated (LAN + public Pangolin verified) |

## Remaining manual steps & rollback

1. **Enroll Kanidm credentials:** Generate credential reset links for
   `tom` and the other accounts (`kanidm person credential create-reset-token <user>`).
2. **Synology DSM & Infisical UI cutover:** Update OIDC discovery URL,
   client ID, and client secret in the Synology DSM and Infisical web UIs
   using the values stored in OpenBao (`workloads/kanidm/synology-oidc`
   and `workloads/kanidm/infisical-oidc`).
3. **Interactive verification:** Test sign-in (allowed and denied users)
   and verify existing data/roles are preserved across apps (including
   Matrix SSO on a fresh session and `valerie` on LibreChat).
4. **Rollback:** Previous Authentik Kubernetes OIDC secrets were backed
   up locally to `~/.local/share/homelab/openbao/authentik-oidc-rollback-secrets.json`
   and Authentik remains running untouched.
5. **Decommission Authentik:** Only after interactive verification
   passes, remove Authentik and its outpost Ingresses.

## Talos cutover on December 17

The five forward-auth routes redirect unauthenticated requests to Kanidm.
The Authentik server, worker, service and outpost routes were removed from
Talos. The Authentik backup schedule is suspended. Its database claims and
existing NFS backups are retained.

PostgreSQL was hibernated after a final dump from the promoted primary.
The checksummed `authentik-final.dump` and the saved Kubernetes definitions
are in `~/.local/share/homelab/authentik-retirement.AvxMOD`.
