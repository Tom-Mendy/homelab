# Jellyfin

Open [Jellyfin](https://jellyfin.home.tom-mendy.com/) from the LAN to create
the administrator account and add the Movies library at `/media/movies` and
the Shows library at `/media/tv`. Keep metadata and artwork in Jellyfin's
configuration volume. Jellyfin mounts the existing Radarr and Sonarr library
read-only. Use scheduled scans to pick up changes made over NFS.

Traefik limits the HTTPS route to `10.0.0.0/24`. Jellyfin uses its own accounts
and software transcoding.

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
