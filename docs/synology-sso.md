# Synology DSM login through Kanidm

DSM uses native OIDC at `https://nas.tom-mendy.com/`. Kanidm client
`synology` permits `homelab-admins` and `synology-users`; DSM keeps its
own account permissions. SSO does not create DSM accounts or grant DSM
administrator rights.

Local DSM accounts require DSM 7.2 or later. Select `Domain/LDAP/local`
under **Account type**.

Kanidm client requirements (`synology`):

- Confidential OAuth2 client with `RS256` legacy crypto enabled
  (`kanidm system oauth2 warning-enable-legacy-crypto synology`) and
  PKCE disabled (`kanidm system oauth2 warning-insecure-client-disable-pkce synology`).
- `prefer-short-username` enabled so `preferred_username` matches the
  local DSM account name.
- `Cross-Origin-Opener-Policy: unsafe-none` on the Kanidm Traefik
  `IngressRoute` so DSM's popup OIDC callback retains `window.opener`.
- Client secret archived in OpenBao at `workloads/kanidm/synology-oidc`
  (`SYNOLOGY_OIDC_CLIENT_SECRET`, base64-encoded).

Check the Kanidm discovery URL before saving DSM SSO settings
(`id_token_signing_alg_values_supported` must contain `RS256`):

```bash
curl --fail --show-error --max-time 15 \
  https://idm.tom-mendy.com/oauth2/openid/synology/.well-known/openid-configuration
```

In DSM, open **Control Panel > Domain/LDAP > SSO Client**. Enable the OpenID
Connect SSO service, open its settings, and enter these values:

| Setting | Value |
| --- | --- |
| Profile | `OIDC` |
| Account type | `Domain/LDAP/local` |
| Name | `Kanidm` |
| Well Known URL | `https://idm.tom-mendy.com/oauth2/openid/synology/.well-known/openid-configuration` |
| Application ID | `synology` |
| Application Key | Value of `SYNOLOGY_OIDC_CLIENT_SECRET` (from Kanidm `show-basic-secret synology` or OpenBao `workloads/kanidm/synology-oidc`) |
| Redirect URI | `https://nas.tom-mendy.com` |
| Authorization Scope | `openid profile email` |
| Username Claim | `preferred_username` |

Save the settings. Keep password login available and leave **Select SSO by
default on the login page** disabled until verification passes. DSM and the
browser must both reach and trust the Kanidm HTTPS endpoint (`idm.tom-mendy.com`).

Use a private browser window, allow pop-ups for DSM, and sign in through
Kanidm. Verify the expected DSM username and permissions. Test an allowed
non-admin account and an account outside both Kanidm access groups. Confirm
the latter cannot authenticate to this application. Finally, test direct local
administrator login while Kanidm is unavailable.

If DSM reports an invalid account, check the `preferred_username` claim against
the existing DSM account. For `not privilege`, check pop-up blocking and the
redirect URI. Use the exact origin above, without a trailing slash or
`#/signin`. A future DSM hostname change must update both the blueprint and
DSM's redirect URI. Use one canonical DSM origin.

If DSM cannot obtain information about the SSO server, check the discovery URL
before changing certificates or credentials:

```bash
curl --fail --show-error --max-time 15 \
  https://authentik.tom-mendy.com/application/o/synology/.well-known/openid-configuration
kubectl -n authentik get pods -o wide
```

HTTP 503 means the ingress has no available Authentik server. Check server
readiness and logs. A NAS restart also interrupts Authentik's NFS-backed
PostgreSQL storage, so confirm database recovery before retrying SSO.

After the 2026-10-04 upgrade to DSM 7.4.1-90080, PostgreSQL on `node3`
experienced slow NFSv4.1 file opens. Authentik health checks exceeded their
three-second timeout and the ingress returned HTTP 503. NFS SEQUENCE replies
persistently carried `SEQ4_STATUS_RECALLABLE_STATE_REVOKED` on `node3`, while
`node2` had normal latency. NFSv3 provided temporary recovery.

Draining `node3` and closing every Synology NFS mount reset its stale client
state. The same 192-operation file-open benchmark then completed in 0.066
seconds, with 0.422 ms p95 latency. The Authentik PostgreSQL PV
`pvc-838dd586-f332-46ea-b676-84a72bbad01b` was restored to
`mountOptions: [nfsvers=4.1]`. PostgreSQL recovered on `node3`, and discovery
and health endpoints returned HTTP 200. The database retains no node placement
restriction; both workers use the shared `nfs-k8s` storage class.

After the subsequent operator-initiated node updates and reboots, all three
nodes returned Ready with kernel `6.8.0-142-generic`. PostgreSQL's actual mount
remained NFSv4.1. The scratch-volume benchmark passed on both workers with p95
latency below 1 ms, all six CloudNativePG clusters were healthy, and Authentik
discovery and readiness returned HTTP 200.

For rollback, sign in with the local DSM administrator and disable **Enable
OpenID Connect SSO service**. Keep that account and its credentials available
outside Authentik. NFS storage and file-sharing credentials are independent
of this browser login integration.

References: [Authentik Synology integration](https://integrations.goauthentik.io/infrastructure/synology-dsm/)
and [DSM SSO client documentation](https://kb.synology.com/en-us/DSM/help/DSM/AdminCenter/file_directory_service_sso?version=7).
