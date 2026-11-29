# Verdaccio npm cache

Verdaccio proxies public npm packages at
`https://verdaccio.home.tom-mendy.com/`. Traefik restricts access to the LAN
(`10.0.0.0/24`). Package publishing and user registration are disabled.

Set the npm registry on the workstation:

```sh
npm config set registry https://verdaccio.home.tom-mendy.com/ --location=user
npm ping
```

Away from the LAN, use the public registry for one install with
`npm ci --registry=https://registry.npmjs.org/`, or remove the user-level
setting with `npm config delete registry --location=user`. Projects with an
explicit registry or custom tarball URLs can override the user setting.

Flux reconciles the manifests from `talos/gitops/apps/verdaccio`. Apply
`talos/bootstrap/verdaccio-reconciler.yaml` when bootstrapping a new cluster.
The single replica mounts the `verdaccio-storage` PVC through `nfs-k8s`.
Cache files are disposable and refill from npmjs.org. The PVC size is a request,
so use NAS quotas or monitor directory growth to manage storage consumption.
