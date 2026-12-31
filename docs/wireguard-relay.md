# WireGuard relay

The OVH VPS listens on UDP 51821 and forwards selected private destinations to a
Kubernetes relay over WireGuard. Mobile profiles keep the VPS endpoint and public
key across relay moves. Pangolin remains available independently.

The deployment in `kubernetes/wireguard-relay/relay.yaml` runs one replica and
uses a Kubernetes Secret named `wireguard-relay` with a `relay.conf` key. Restore
that secret from a private backup before applying the manifest to a rebuilt
cluster. The pod uses its own network namespace. A privileged init container
enables forwarding there, and the relay container uses `NET_ADMIN` to configure
the interface and firewall. The workload needs no persistent volume.

On OVH, `wg-quick@wg-pilot.service` loads `/etc/wireguard/wg-pilot.conf` at boot.
Back up that file privately along with the UFW rules. The VPS forwards only the
configured hosts, Traefik HTTPS, and Blocky UDP DNS. IPv4 forwarding is persisted
in `/etc/sysctl.d/90-wireguard-relay.conf`. The relay pod proxies UDP DNS to
Blocky so existing profiles can keep using `10.0.0.71`.

After replacing the relay pod, check that the VPS sees a fresh WireGuard
handshake. From a VPN client, query Blocky at `10.0.0.71` for
`jellyfin.home.tom-mendy.com` and open the HTTPS URL. The expected DNS answer is
`10.0.0.70`.
