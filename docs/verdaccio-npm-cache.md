# Verdaccio npm cache

Verdaccio proxies public npm packages at
`https://verdaccio.home.tom-mendy.com/`. Traefik restricts access to the LAN
(`10.0.0.0/24`). Package publishing and user registration are disabled.

Set the npm registry on the workstation:

```sh
npm config set registry https://verdaccio.home.tom-mendy.com/ --location=user
npm ping
```

Bun reads the same user-level `.npmrc`, so `bun install` uses Verdaccio too.

Away from the LAN, use the public registry for one install:

```sh
npm ci --registry=https://registry.npmjs.org/
bun install --frozen-lockfile --registry=https://registry.npmjs.org/
```

To reset the default for both clients, run
`npm config delete registry --location=user`. Projects with an explicit
registry or custom tarball URLs can override the user setting.

Flux reconciles the manifests from `kubernetes/gitops/apps/verdaccio`. Apply
`kubernetes/bootstrap/verdaccio-reconciler.yaml` when bootstrapping a new cluster.
The single replica mounts the `verdaccio-storage` PVC through `nfs-k8s`.
Successful tarball downloads renew their seven-day lifetime. Verdaccio evicts
stale tarballs before serving requests and sweeps the cache every five minutes.
Package metadata can remain after the tarballs expire. The PVC size is a request,
so use NAS quotas or monitor directory growth to manage storage consumption.

The GitHub Actions ARC runners (including the scaled Sumfeet runner set) set
`NPM_CONFIG_REGISTRY` to `http://verdaccio.verdaccio.svc.cluster.local:4873/`
for npm and Bun.
