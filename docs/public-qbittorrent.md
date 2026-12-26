# Public qBittorrent access

The canonical WebUI URL is `https://torrent.tom-mendy.com`.

## Request path

Browser -> Pangolin HTTPS -> Newt -> Traefik HTTPS -> OAuth2 Proxy forward-auth
(Kanidm OIDC) -> qBittorrent ClusterIP port 8080.

The qBittorrent ingress enforces forward-auth through
`oauth2-proxy-qbittorrent` (`kubernetes/gitops/platform/oauth2-proxy/proxies.yaml`),
with `/oauth2` routed to `oauth2-proxy-qbittorrent` for login callbacks against
Kanidm (`https://idm.tom-mendy.com`). Access is granted to `homelab-admins` and
`qbittorrent-users`. Blocky resolves `torrent.tom-mendy.com` to Traefik
(`10.0.0.70`) inside the LAN.

qBittorrent bypasses its own login for the connecting pod CIDR only. Keep
reverse-proxy support enabled for HTTPS headers, but leave its trusted
reverse-proxy list empty so `X-Forwarded-For` does not trigger a second login
prompt after OAuth2 Proxy.

## External Pangolin configuration

Pangolin resources are managed outside this Git repository. Target Traefik over
HTTPS with TLS server name `torrent.tom-mendy.com`, preserving the original
`Host` header and validating the backend certificate.

Do not target the qBittorrent ClusterIP Service directly: it bypasses Traefik's
OAuth2 Proxy middleware. Pangolin authentication may be disabled only when this
forward-auth protected Traefik path is used. No BitTorrent peer ports are
published by this change.

## Verification

```sh
curl -sSI --resolve torrent.tom-mendy.com:443:10.0.0.70 \
  https://torrent.tom-mendy.com/
curl -sSI https://torrent.tom-mendy.com/
```

An unauthenticated request must enter the Kanidm/OAuth2 Proxy login flow, not
return the qBittorrent WebUI. Verify login in a browser as an authorized user
and test both public TLS and the internal LAN route separately.
