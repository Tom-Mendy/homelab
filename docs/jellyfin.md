# Jellyfin

Open [Jellyfin](https://jellyfin.home.tom-mendy.com/) from the LAN to create
the administrator account and add the Movies library at `/media/movies` and
the Shows library at `/media/tv`. Keep metadata and artwork in Jellyfin's
configuration volume. Jellyfin mounts the existing Radarr and Sonarr library
read-only. Use scheduled scans to pick up changes made over NFS.

Traefik limits the HTTPS route to `10.0.0.0/24`.

## Hardware transcoding

Jellyfin prefers the GTX 1080 on `node3` and falls back to the Intel HD 630 on
`node2` when the NVIDIA node or its GPU slot is unavailable. The pod selects
NVENC or VA-API at startup based on its allocated device. Kubernetes
re-evaluates the preference when scheduling a pod. To return to `node3` after
maintenance, restart the deployment when the node has a free GPU slot.

The GTX 1080 has two time-sliced slots. Ollama requests one and unloads idle
models after one minute by default. Both workloads share the physical GPU's
memory and processing capacity.

On a rebuild, install the [Intel Talos schematic][intel-schematic] on
`node2`. It includes both `i915` and `iscsi-tools`. Apply the [node2 runtime
patch][intel-runtime] and the [Intel device plugin][intel-plugin] before
reconciling Jellyfin. The Intel plugin registers `nvidia.com/gpu` on `node2`
so Jellyfin can request the same resource on either worker. The `nvidia`
runtime handler uses plain runc on `node2`. CUDA consumers such as Ollama
must select the NVIDIA node with `gpu: "true"`.

[intel-schematic]: https://factory.talos.dev/schematics/faf8cda8f02221b31dc8338abdf17f91405e352f697a05b13c13a118ad8476d8
[intel-runtime]: ../kubernetes/bootstrap/talos/jellyfin-intel-node2.yaml
[intel-plugin]: ../kubernetes/bootstrap/jellyfin-intel-device.yaml

## Sign in with Kanidm

Choose **Kanidm** on the Jellyfin web login page and sign in with your Kanidm
account. The first sign-in automatically creates a matching Jellyfin account.
If you instead want to keep an existing local Jellyfin account, watch history,
and library permissions, sign in with its password first and open
[Link an SSO account](https://jellyfin.home.tom-mendy.com/sso/link) to link
Kanidm to it. For a TV or a mobile app that supports Quick Connect, generate a
code in the app and enter it under **Quick Connect** in the signed-in Jellyfin
web interface. Keep a separate local Jellyfin administrator with a password for
recovery.

Kanidm limits this client to `homelab-admins` and `jellyfin-users` and passes
short group names in the `groups` claim (`groups`, `groups_name`). On each
Kanidm sign-in, the SSO plugin syncs permissions from those groups:

- `homelab-admins`: administrator rights and access to all libraries.
- `jellyfin-users`: standard viewer access to all libraries.

For a new viewer, add their Kanidm account to `jellyfin-users`. Their Jellyfin
account and library access are provisioned automatically on their first Kanidm
sign-in.

The pinned [SSO Authentication plugin](https://github.com/be-nj/jellyfin-sso)
uses the `jellyfin` public OIDC client with PKCE and the exact callback
`https://jellyfin.home.tom-mendy.com/sso/oidc/callback/kanidm`. Its initial
configuration is seeded from Git. Later plugin settings and account links
are stored on `jellyfin-config`. Restore that claim to recover the links.

## Add a library

In Jellyfin, open **Dashboard → Libraries → Add Media Library**. Select the
content type and choose a folder visible to the Jellyfin pod. A library can
include several folders. For a folder already under the mounted Synology
library, use its path under `/media`.

For a separate Synology share, create a static read-only NFS PV and a matching
PVC in `media`, then add a read-only mount to the Jellyfin Deployment. For
example, the music share is `10.0.0.11:/volume1/music`. Give Jellyfin its own
read-only PV and PVC for that export, mount it at `/music`, and then add a
**Music** library pointing there. Gonic's existing claim lives in the `music`
namespace. Check the Jellyfin account's library permissions after adding it.

Jellyfin 12.4 supports Movies, TV Shows, Music, Music Videos, Home Videos and
Photos, and Books (including audiobooks and comics). It also supports mixed
Movies and TV Shows, although dedicated libraries usually fetch better
metadata. Live TV and DVR are configured separately through a tuner or M3U
source. See the [Jellyfin library guide](https://jellyfin.org/docs/general/server/libraries/).

## Storage and recovery

The `media/jellyfin-config` claim on `nfs-k8s` holds the database, metadata,
and settings. Jellyfin recommends local storage for SQLite. To keep the
database movable between workers, this deployment uses one replica on NFSv4.1
and seeds SQLite with rollback journaling and full synchronization. Use
Jellyfin's dashboard to create a backup before upgrading and copy the backup
off the configuration volume. Restore that backup from the administration UI
with the matching Jellyfin version. The cache and in-progress transcodes are
disposable.

On a cluster rebuild, restore the `media-data-pvc` and `jellyfin-config`
bindings before reconciling Jellyfin if their data already exists on Synology.
Register the scoped reconciler once the `media` namespace and
`talos-bootstrap` Flux source are available.

```sh
kubectl apply -f kubernetes/bootstrap/jellyfin-reconciler.yaml
flux reconcile kustomization jellyfin -n flux-system --with-source
kubectl -n media rollout status deployment/jellyfin
kubectl -n media wait --for=condition=Ready certificate/jellyfin-tls
curl -fsS https://jellyfin.home.tom-mendy.com/health
```
