# Public Radarr and Sonarr access

Radarr is available at `https://radarr.tom-mendy.com` and Sonarr at
`https://sonarr.tom-mendy.com`. Public DNS records are unproxied CNAMEs to
`pangolin.tom-mendy.com`. Blocky resolves both names to Traefik (`10.0.0.70`)
on the LAN.

Requests pass through Pangolin, the existing Newt connector, Traefik HTTPS,
and the OAuth2 Proxy forward-auth middleware (`oauth2-proxy-radarr` /
`oauth2-proxy-sonarr` backed by Kanidm at `https://idm.tom-mendy.com`).
Pangolin resources target Traefik over HTTPS using each public hostname for
both SNI and the `Host` header. Never point these resources directly at the
application services, because those services rely on external authentication.

OAuth2 Proxy instances and `/oauth2` callback ingresses are declared in
`kubernetes/gitops/platform/oauth2-proxy/proxies.yaml`. Assign access in Kanidm
by adding users to `radarr-users` or `sonarr-users`; members of
`homelab-admins` can access both. Users outside these groups are denied.

Verify both public and LAN routes after changes:

```sh
curl -sSI https://radarr.tom-mendy.com/
curl -sSI https://sonarr.tom-mendy.com/
curl -sSI --resolve radarr.tom-mendy.com:443:10.0.0.70 \
  https://radarr.tom-mendy.com/
curl -sSI --resolve sonarr.tom-mendy.com:443:10.0.0.70 \
  https://sonarr.tom-mendy.com/
```

Anonymous requests, including application API paths, must redirect to the
Kanidm/OAuth2 Proxy login flow, and `/oauth2` callback paths must reach the
corresponding `oauth2-proxy` Service. Keep the application Services as
`ClusterIP` and retain the existing Synology NFS volumes.
