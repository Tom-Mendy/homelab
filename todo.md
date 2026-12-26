# Homelab Hardening TODO

## Phase P0 - Secrets

- [x] Move committed runtime secrets to Infisical where needed.
- [x] Verify synced Kubernetes Secrets for Traefik, GitHub ARC, Newt, SearXNG,
      media VPN, Atuin, and Keel.
- [x] Remove Grafana committed admin secret and rely on Helm-generated admin
      credentials.
- [ ] Optional: move Forgejo runner live-only Secret to OpenBao.
- [x] Optional: purge/rotate old Git history secrets if this repository was
      pushed/shared while secrets were committed.
- [x] Add secret scanning CI with gitleaks or equivalent.

## Phase P1 - GitOps Reproducibility

- [x] Pin floating Helm chart `targetRevision: "*"` values to live deployed
      chart versions.
- [x] Pin `latest` image tags to exact tags or digests.
  - [x] Pin running app images with researched exact tags and digests.
  - [x] Review and pin Forgejo runner job image label
        `ghcr.io/catthehacker/ubuntu:act-latest`.
  - [x] Pin GitHub ARC runner image after digest is known.
  - [x] Decide whether unused Wakapi chart should be pinned or removed.
- [x] Replace remaining legacy raw manifests with chart values/templates where
      this reduces drift.
  - [x] Remove Blocky raw manifest duplicate.
  - [x] Remove Navidrome raw manifest duplicate.
  - [x] Convert Trilium raw manifest to local Helm chart.
  - [x] Remove Prometheus raw ingress/storage duplicates.
  - [x] Remove Ollama raw GPU/ingress/runtimeclass duplicates.
  - [x] Remove Keel raw ingress duplicate.
  - [x] Convert OpenWebUI raw ingress include to a local extras chart.
  - [x] Remove obsolete GitHub runner placeholder Secret.
  - [x] Review remaining raw support manifests and keep only intentional ones.
- [x] Add full Helm render/lint coverage in CI.
- [x] Add kubeconform or equivalent schema validation in CI.

## Phase P1 - Reliability Proof

- [ ] Prove backup restore for Vaultwarden.
- [ ] Prove backup restore for Forgejo.
- [ ] Prove backup restore for Grafana/Prometheus.
- [x] Add restore automation or repeatable restore proof reports for critical
      services (`scripts/verify-offsite-restore.py`, `docs/offsite-backup-gdrive.md`).
  - [x] Choose an off-site encrypted backup target (Google One 5 TB on
        `mendytom64@gmail.com` via `restic` + `rclone` `drive.file` scope).
  - [ ] Optional: add an independent S3/WORM cold archive target (AWS Glacier
        Deep Archive or OVHcloud Cold Archive) for secondary immutability.
  - [ ] Back up NAS photos and other irreplaceable personal shares with
        encrypted, versioned restic repositories (once exported/configured).
  - [x] Back up Kubernetes cluster resources, persistent application state,
        Talos `etcd` snapshots, and all 12 CloudNativePG database dumps off-site.
  - [x] Define a quarterly restore test with checksum verification and an
        application recovery check (`scripts/verify-offsite-restore.py`).
- [x] Add minimum alerts for backup freshness (done in Prometheus), certificate
      expiry, PVC usage, NFS availability (done), and pod restarts/crash loops.
- [x] Add minimum probes/resources for exposed or persistent workloads.
- [x] Add admin ingress boundaries for exposed admin apps using native OIDC,
      Kanidm/OAuth2 Proxy, IP allowlist, or an explicit accepted-risk note.
- [x] Add NetworkPolicies for sensitive namespaces.
- [x] Review Forgejo runner privileged Docker-in-Docker controls and document
      accepted risk or hardening plan.

## Phase P2 - Operations

- [x] Update the README and portfolio summary after secret and version changes.
- [x] Document cluster rebuild from scratch.
- [x] Document the required `rumdl check --fix .` workflow.
- [x] Add a new-app checklist covering storage, secrets, probes, resources,
      ingress auth, backups, and alerts.
- [x] Review single-replica critical services and choose explicit accepted risk
      or HA plan.
- [x] Review Synology NFS as central dependency and document recovery path.
- [x] Document RTO/RPO for accepted single control-plane and NFS dependency
      risks.
- [ ] Plan the migration away from Synology-specific services.
  - [ ] Evaluate Immich for photo management.
  - [ ] Evaluate OpenCloud for file management.
  - [ ] Evaluate Syncthing for device synchronization.

## Phase P2 - Public repository cleanup

- [x] Remove personal activity reports, backlogs, Hermes planning material, and
      the network migration scratchpad from the current tree.
- [x] Remove the unused public export and anonymization workflow.
- [x] Remove the duplicate GitHub validation workflow and keep Forgejo Actions
      as the repository CI.
- [x] Keep intentionally public service domains and live architecture values.
- [x] Decide not to rewrite Git history. Removed files remain available in old
      commits.

## Phase P3 - Later

- [x] Migrate Forgejo from SQLite to CloudNativePG before runner autoscaling.
- [x] Install KEDA and scale Forgejo runners from the PostgreSQL job backlog.
  - [x] Keep one job per runner with `--wait` and runner capacity set to one.
  - [x] Set minimum and maximum runner counts and validate queue behavior.
- [ ] Consider extra control-plane/etcd nodes if hardware budget allows.
- [ ] Benchmark NFS latency/throughput for media, Forgejo, Prometheus.
- [ ] Review MetalLB/Traefik ingress throughput and failover behavior.

## Phase P3 - Developer package caches

- [x] Cache container images with [Harbor](docs/harbor-proxy-cache.md).
- [x] Run [Verdaccio](https://www.verdaccio.org/docs/caching/) as a read-only
      npm proxy over HTTPS on the LAN. Store cached tarballs on an `nfs-k8s` PVC.
  - [x] Configure the registry in the NixOS workstation's user-level package
        manager settings. Verify an existing project's lockfile works and repeat
        the install with an empty client cache to confirm the proxy serves the
        tarballs without downloading them again. Document how to switch back
        to the public registry when away from the LAN.
- [ ] Run [devpi](https://github.com/devpi/devpi/blob/main/doc/quickstart-pypimirror.rst)
      as a PyPI caching mirror over HTTPS on the LAN, with an `nfs-k8s` PVC.
      Verify that a second install with an empty client cache reuses the mirror.
- [ ] Set up a signed [Nix binary cache](https://nix.dev/guides/recipes/add-binary-cache.html)
      for locally built Nix outputs. Choose the server implementation and verify
      that the NixOS workstation can fetch a cached build alongside the default
      `cache.nixos.org` substituter.
- [ ] Pilot [Kellnr](https://kellnr.io/documentation) as a crates.io proxy over
      HTTPS on the LAN, with an `nfs-k8s` PVC. Test Cargo source replacement
      with an existing lockfile and verify cache hits from an empty client cache.
- [ ] Evaluate [Blaze's shared build cache](https://ix.dev/blaze/learn/sharing)
      for compiled Rust artifacts. Test reuse of a build between the NixOS
      workstation and a CI runner.
