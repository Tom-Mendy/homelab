# Harbor

Harbor is deployed from the official `harbor/harbor` Helm chart. The chart
stores image data and job logs on `nfs-k8s` PVCs, and bootstrap credentials are
synced from Infisical at `/harbor`.

Before reconciliation, create an Infisical Kubernetes identity for the Harbor
namespace, grant it read access to `/harbor`, and replace
`REPLACE_WITH_HARBOR_INFISICAL_IDENTITY_ID` in `values.yaml`. Add these secrets
to the path:

- `HARBOR_ADMIN_PASSWORD`
- `HARBOR_SECRET_KEY` (16 characters)
- `HARBOR_CORE_SECRET` (16 characters)
- `HARBOR_JOBSERVICE_SECRET` (16 characters)
- `HARBOR_REGISTRY_SECRET` (16 characters)
- `HARBOR_REGISTRY_PASSWORD`
- `HARBOR_REGISTRY_HTPASSWD` (bcrypt htpasswd entry for the registry user)

Harbor's OIDC provider is declared in the Authentik blueprint. The live Harbor
configuration is managed once by the `harbor-config` HelmRelease.

Proxy-cache projects, the private `homelab` project and their scanner policies
are managed by `harbor-config`; see `docs/harbor-proxy-cache.md` for upstream
credentials, containerd mirror setup, and rollback instructions. Forgejo
BuildKit CI is documented in `docs/forgejo-buildkit.md`.

## Cold-start recovery

Harbor and the NFS provisioner reference digest-pinned images in Harbor. The
Synology serves their images through a read-only registry on TCP 3172, outside
Kubernetes. Talos tries that mirror first and falls back to Harbor for cache
misses. Apply the [Talos mirror patch][mirror] to replacement nodes before
scheduling workloads.

Before changing a Harbor or NFS provisioner image digest, publish the image to
Harbor and run `./scripts/build-harbor-recovery-cache.sh /path/to/new-cache`
against the updated manifests. Transfer the output to a staging directory on
the Synology. On the Synology, merge it into
`/volume1/docker/harbor-image-cache/cache` with
`rsync -a --ignore-existing /path/to/new-cache/ /volume1/docker/harbor-image-cache/cache/`.
Keep the previous digests for rollback. Verify the new digests over TLS on the
cache endpoint before applying the manifests.

The [Compose definition][compose] runs in Synology Container Manager with an
automatic restart policy. Its bind mounts expect the official Linux AMD64
`talosctl` binary, the cache and the TLS files under
`/volume1/docker/harbor-image-cache`. Keep the TLS private key on the Synology.
When replacing the server certificate, update the trusted CA in the Talos
mirror patch as part of the same change.

[mirror]: ../bootstrap/talos/harbor-recovery-mirror.yaml
[compose]: ../../infrastructure/synology/harbor-image-cache/compose.yaml
