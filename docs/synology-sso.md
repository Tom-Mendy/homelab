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

If DSM cannot obtain information about the SSO server, check the Kanidm
discovery URL and pod health before changing certificates or credentials:

```bash
curl --fail --show-error --max-time 15 \
  https://idm.tom-mendy.com/oauth2/openid/synology/.well-known/openid-configuration
kubectl -n kanidm get pods -o wide
```

HTTP 503 means Traefik has no ready Kanidm backend. Check Kanidm pod readiness,
Synology iSCSI volume mount status, and certificate reload state.

For rollback, sign in with the local DSM administrator and disable **Enable
OpenID Connect SSO service**. Keep that account and its credentials available
outside Kanidm. NFS storage and file-sharing credentials are independent of
this browser login integration.

References: [Kanidm OAuth2 documentation](https://kanidm.github.io/kanidm/stable/integrations/oauth2.html)
and [DSM SSO client documentation](https://kb.synology.com/en-us/DSM/help/DSM/AdminCenter/file_directory_service_sso_client?version=7).
