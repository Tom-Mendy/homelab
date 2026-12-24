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
The single replica stores its disposable read-through cache in a `10Gi`
node-local `emptyDir` volume rather than NFS so concurrent `bun install`
requests stay sub-millisecond and immune to NAS or NFSv4 client stalls.
Successful tarball downloads asynchronously renew their seven-day lifetime
(debounced to at most once per hour per archive). Verdaccio evicts stale
tarballs asynchronously before serving uncached lookups and sweeps the cache
hourly. Package metadata can remain after tarballs expire.

The GitHub Actions ARC runners (including the scaled Sumfeet runner set) set
`NPM_CONFIG_REGISTRY` to `http://verdaccio.verdaccio.svc.cluster.local:4873/`
for npm and Bun. The Sumfeet runner also sets
`BUN_INSTALL_CACHE_DIR=/home/runner/_work/.bun-cache` so Bun extracts and
hardlinks packages inside the RAM-backed `/home/runner/_work` tmpfs without
cross-device copies from container overlayfs.
