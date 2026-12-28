# Jellyfin

Open [Jellyfin](https://jellyfin.home.tom-mendy.com/) from the LAN to create
the administrator account and add the Movies library at `/media/movies` and
the Shows library at `/media/tv`. Keep metadata and artwork in Jellyfin's
configuration volume. Jellyfin mounts the existing Radarr and Sonarr library
read-only. Use scheduled scans to pick up changes made over NFS.

Traefik limits the HTTPS route to `10.0.0.0/24`. Jellyfin uses software
transcoding.

## Sign in with Kanidm

Sign in to Jellyfin with your existing password and open
[Link an SSO account](https://jellyfin.home.tom-mendy.com/sso/link). Choose
Kanidm and sign in with your own Kanidm account. The link keeps your existing
Jellyfin account, watch history, and library permissions. On later visits,
choose **Kanidm** on the Jellyfin web login page. For a TV or a mobile app
that supports Quick Connect, generate a code in the app and enter it under
**Quick Connect** in the signed-in Jellyfin web interface. Keep a separate
local Jellyfin administrator with a password for recovery.

Kanidm limits this client to `homelab-admins` and `jellyfin-users`.
For a new viewer, add their Kanidm account to `jellyfin-users`, create their
Jellyfin account under **Dashboard → Users**, and select which libraries they
can access. They can then link the accounts. Jellyfin manages administrator
rights and library access locally.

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
