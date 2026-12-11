#!/usr/bin/env python3
"""Off-site encrypted backup and integrity verification runner.

Uses restic with an rclone Google Drive backend for client-side AES-256-CTR +
Poly1305-AES encryption before any data leaves the cluster. Pushes run metrics
to the in-cluster Prometheus Pushgateway.
"""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SECRETS_DIR = Path(os.environ.get("SECRETS_DIR", "/secrets"))
TMP_DIR = Path(os.environ.get("TMP_DIR", "/tmp"))
CACHE_DIR = Path(os.environ.get("RESTIC_CACHE_DIR", "/cache"))
SCRIPTS_DIR = Path(os.environ.get("SCRIPTS_DIR", "/scripts"))
REPOSITORY = os.environ.get("RESTIC_REPOSITORY", "rclone:gdrive:restic-homelab")
PUSHGATEWAY_URL = os.environ.get(
    "PUSHGATEWAY_URL",
    "http://pushgateway.pushgateway.svc.cluster.local:9091",
)
BACKUP_HOST = os.environ.get("RESTIC_HOST", "talos-homelab")
PACK_SIZE_MIB = os.environ.get("RESTIC_PACK_SIZE", "64")
RCLONE_CONNECTIONS = os.environ.get("RESTIC_RCLONE_CONNECTIONS", "2")
READ_DATA_SUBSET = os.environ.get("RESTIC_READ_DATA_SUBSET", "5%")

RCLONE_SERVE_ARGS = (
    "serve restic --stdio "
    "--config /tmp/rclone.conf "
    "--drive-chunk-size 64M "
    "--tpslimit 2 "
    "--tpslimit-burst 2 "
    "--drive-pacer-min-sleep 200ms "
    "--drive-pacer-burst 20 "
    "--low-level-retries 30 "
    "--retries 10 "
    "--retries-sleep 10s"
)

SKIP_NAMESPACES = {"talos-validation", "offsite-backup"}

SKIP_PVC_NAMES = {
    "ollama-data",
    "talos-harbor-registry",
    "talos-harbor-trivy",
    "talos-harbor-jobservice",
    "talos-harbor-redis",
    "verdaccio-storage",
    "nfs-probe-scratch",
    "forgejo-maintenance-backups",
}


def should_skip_pvc(namespace: str, pvc_name: str) -> str | None:
    if namespace in SKIP_NAMESPACES:
        return f"excluded namespace {namespace}"
    if pvc_name in SKIP_PVC_NAMES:
        return "regenerable cache or staging volume"
    # Live PostgreSQL PGDATA volumes are backed up cleanly via daily logical pg_dump PVCs.
    if (
        pvc_name.endswith(("-postgres-1", "-postgres-2", "-postgres-3"))
        or pvc_name.endswith(("-postgres19-1", "-postgres19-2", "-postgres19-3"))
        or pvc_name.endswith(("-postgres-data", "-postgres-data-v2"))
        or pvc_name == "postgres-data-v2"
    ):
        return "live PGDATA (covered by logical pg_dump backup PVC)"
    return None

K8S_API_RESOURCES: list[tuple[str, str]] = [
    ("namespaces", "/api/v1/namespaces"),
    ("nodes", "/api/v1/nodes"),
    ("persistentvolumes", "/api/v1/persistentvolumes"),
    ("persistentvolumeclaims", "/api/v1/persistentvolumeclaims"),
    ("services", "/api/v1/services"),
    ("configmaps", "/api/v1/configmaps"),
    ("serviceaccounts", "/api/v1/serviceaccounts"),
    ("deployments", "/apis/apps/v1/deployments"),
    ("statefulsets", "/apis/apps/v1/statefulsets"),
    ("daemonsets", "/apis/apps/v1/daemonsets"),
    ("cronjobs", "/apis/batch/v1/cronjobs"),
    ("ingresses", "/apis/networking.k8s.io/v1/ingresses"),
    ("networkpolicies", "/apis/networking.k8s.io/v1/networkpolicies"),
    ("storageclasses", "/apis/storage.k8s.io/v1/storageclasses"),
    ("roles", "/apis/rbac.authorization.k8s.io/v1/roles"),
    ("rolebindings", "/apis/rbac.authorization.k8s.io/v1/rolebindings"),
    ("clusterroles", "/apis/rbac.authorization.k8s.io/v1/clusterroles"),
    ("clusterrolebindings", "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings"),
    ("certificates", "/apis/cert-manager.io/v1/certificates"),
    ("clusterissuers", "/apis/cert-manager.io/v1/clusterissuers"),
    ("cnpg-clusters", "/apis/postgresql.cnpg.io/v1/clusters"),
    ("flux-gitrepositories", "/apis/source.toolkit.fluxcd.io/v1/gitrepositories"),
    ("flux-helmrepositories", "/apis/source.toolkit.fluxcd.io/v1/helmrepositories"),
    ("flux-kustomizations", "/apis/kustomize.toolkit.fluxcd.io/v1/kustomizations"),
    ("flux-helmreleases", "/apis/helm.toolkit.fluxcd.io/v2/helmreleases"),
    ("infisical-connections", "/apis/secrets.infisical.com/v1beta1/infisicalconnections"),
    ("infisical-auths", "/apis/secrets.infisical.com/v1beta1/infisicalauths"),
    ("infisical-staticsecrets", "/apis/secrets.infisical.com/v1beta1/infisicalstaticsecrets"),
]


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def prepare_runtime_env() -> dict[str, str]:
    """Copy rclone.conf to writable /tmp so OAuth token refreshes succeed."""
    src_rclone = SECRETS_DIR / "rclone.conf"
    dst_rclone = TMP_DIR / "rclone.conf"
    if not src_rclone.is_file():
        raise RuntimeError(f"Missing rclone configuration at {src_rclone}")

    password_file = SECRETS_DIR / "RESTIC_PASSWORD"
    if not password_file.is_file():
        raise RuntimeError(f"Missing restic repository password at {password_file}")

    shutil.copyfile(src_rclone, dst_rclone)
    os.chmod(dst_rclone, 0o600)

    env = os.environ.copy()
    env["PATH"] = f"/tools:{env.get('PATH', '')}"
    env["RCLONE_CONFIG"] = str(dst_rclone)
    env["RCLONE_TEMP_DIR"] = str(TMP_DIR)
    env["RESTIC_REPOSITORY"] = REPOSITORY
    env["RESTIC_PASSWORD_FILE"] = str(password_file)
    env["RESTIC_CACHE_DIR"] = str(CACHE_DIR)
    return env


def restic_base_cmd() -> list[str]:
    return [
        "restic",
        "-o",
        f"rclone.args={RCLONE_SERVE_ARGS}",
        "-o",
        f"rclone.connections={RCLONE_CONNECTIONS}",
        "--retry-lock",
        "30m",
    ]


def run_cmd(
    cmd: list[str],
    env: dict[str, str],
    allowed_rcs: tuple[int, ...] = (0,),
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    log(f"Running: {' '.join(cmd)}")
    result = subprocess.run(
        cmd,
        env=env,
        text=True,
        capture_output=capture,
        check=False,
    )
    if result.returncode not in allowed_rcs:
        if capture and result.stderr:
            log(f"stderr: {result.stderr.strip()}")
        raise RuntimeError(
            f"Command exited with code {result.returncode}: {' '.join(cmd)}"
        )
    return result


def export_kubernetes_state(export_dir: Path) -> tuple[int, list[str]]:
    """Export non-secret Kubernetes cluster resources and resolve active Bound PV paths."""
    sa_dir = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    token_path = sa_dir / "token"
    ca_path = sa_dir / "ca.crt"
    if not token_path.is_file() or not ca_path.is_file():
        raise RuntimeError("In-cluster Kubernetes ServiceAccount credentials not found")

    token = token_path.read_text(encoding="utf-8").strip()
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
    api_host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
    api_port = os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
    base_url = f"https://{api_host}:{api_port}"

    if export_dir.exists():
        shutil.rmtree(export_dir)
    export_dir.mkdir(parents=True, mode=0o700)

    total_objects = 0
    pv_inventory: list[dict[str, object]] = []
    selected_k8s_paths: list[str] = []
    skipped_pvs: list[dict[str, str]] = []

    for name, api_path in K8S_API_RESOURCES:
        req = urllib.request.Request(
            f"{base_url}{api_path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        payload = None
        for attempt in range(1, 7):
            try:
                with urllib.request.urlopen(req, context=ssl_ctx, timeout=30) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    log(f"Skipping unavailable resource {name} ({api_path})")
                    payload = None
                    break
                if exc.code in (429, 500, 502, 503, 504) and attempt < 6:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    delay = float(retry_after) if (retry_after and retry_after.isdigit()) else min(2.0 ** attempt, 20.0)
                    log(f"Transient HTTP {exc.code} exporting {name}; retrying in {delay:.1f}s (attempt {attempt}/6)")
                    time.sleep(delay)
                    continue
                raise RuntimeError(f"Failed to export {name} ({api_path}): HTTP {exc.code}") from exc
        time.sleep(0.15)
        if payload is None:
            continue

        items = payload.get("items") or []
        for item in items:
            meta = item.get("metadata")
            if isinstance(meta, dict):
                meta.pop("managedFields", None)
        total_objects += len(items)

        out_path = export_dir / f"{name}.json"
        out_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

        if name == "persistentvolumes":
            for pv in items:
                spec = pv.get("spec") or {}
                claim = spec.get("claimRef") or {}
                nfs = spec.get("nfs") or {}
                phase = (pv.get("status") or {}).get("phase")
                ns = str(claim.get("namespace") or "")
                pvc = str(claim.get("name") or "")
                nfs_path = str(nfs.get("path") or "")
                pv_inventory.append(
                    {
                        "pv": pv.get("metadata", {}).get("name"),
                        "phase": phase,
                        "namespace": ns or None,
                        "pvc": pvc or None,
                        "storageClass": spec.get("storageClassName"),
                        "capacity": (spec.get("capacity") or {}).get("storage"),
                        "reclaimPolicy": spec.get("persistentVolumeReclaimPolicy"),
                        "nfsServer": nfs.get("server"),
                        "nfsPath": nfs_path or None,
                    }
                )
                if phase != "Bound" or not nfs_path.startswith("/volume1/k8s/"):
                    continue
                reason = should_skip_pvc(ns, pvc)
                if reason:
                    skipped_pvs.append({"namespace": ns, "pvc": pvc, "reason": reason})
                    continue
                local_path = "/sources/k8s/" + nfs_path[len("/volume1/k8s/") :]
                if Path(local_path).exists():
                    selected_k8s_paths.append(local_path)
                else:
                    skipped_pvs.append({"namespace": ns, "pvc": pvc, "reason": f"path missing: {local_path}"})

    selected_k8s_paths = sorted(set(selected_k8s_paths))

    metadata = {
        "exportedAtUtc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host": BACKUP_HOST,
        "totalObjects": total_objects,
        "selectedK8sPvPaths": selected_k8s_paths,
        "skippedPvs": skipped_pvs,
    }
    (export_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    (export_dir / "pv-inventory.json").write_text(
        json.dumps(pv_inventory, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    log(
        f"Exported {total_objects} non-secret Kubernetes objects to {export_dir}; "
        f"selected {len(selected_k8s_paths)} active Bound PVC directories (skipped {len(skipped_pvs)})"
    )
    return total_objects, selected_k8s_paths


def push_metrics(instance: str, metrics: list[str]) -> None:
    url = f"{PUSHGATEWAY_URL.rstrip('/')}/metrics/job/offsite-backup/instance/{instance}"
    body = ("\n".join(metrics) + "\n").encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            log(f"Pushed metrics to {url} (HTTP {resp.status})")
    except Exception as exc:
        log(f"Warning: failed to push metrics to {url}: {exc}")


def do_backup() -> int:
    start = time.time()
    status = 0
    partial_warning = 0
    files_new = 0
    bytes_added = 0
    total_bytes = 0
    k8s_objects = 0

    try:
        env = prepare_runtime_env()
        export_dir = TMP_DIR / "k8s-export"
        k8s_objects, active_k8s_paths = export_kubernetes_state(export_dir)

        base_sources = [
            str(export_dir),
            "/sources/forgejo",
            "/sources/vaultwarden",
        ]
        missing_base = [src for src in base_sources if not Path(src).exists()]
        if missing_base:
            raise RuntimeError(f"Required backup source paths missing: {missing_base}")
        if not active_k8s_paths:
            raise RuntimeError("No active Bound PVC paths resolved under /sources/k8s")

        sources = [*base_sources, *active_k8s_paths]
        log(f"Backing up {len(sources)} source paths:")
        for src in sources:
            log(f"  + {src}")

        run_cmd(restic_base_cmd() + ["unlock"], env=env, allowed_rcs=(0,))

        excludes_file = SCRIPTS_DIR / "excludes.txt"
        backup_cmd = restic_base_cmd() + [
            "backup",
            "--host",
            BACKUP_HOST,
            "--tag",
            "homelab-daily",
            "--compression",
            "auto",
            "--pack-size",
            PACK_SIZE_MIB,
            "--exclude-caches",
            "--exclude-file",
            str(excludes_file),
            "--json",
            *sources,
        ]
        result = run_cmd(backup_cmd, env=env, allowed_rcs=(0, 3), capture=True)

        summary: dict[str, object] | None = None
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                log(line)
                continue
            msg_type = event.get("message_type")
            if msg_type == "summary":
                summary = event
            elif msg_type == "error":
                log(f"restic error: {event}")

        if result.stderr.strip():
            for err_line in result.stderr.strip().splitlines()[:30]:
                log(f"restic stderr: {err_line}")

        if not summary or not summary.get("snapshot_id"):
            raise RuntimeError("restic backup did not produce a snapshot_id summary")

        if result.returncode == 3:
            partial_warning = 1
            log("Warning: restic exited with code 3 (some source files were unreadable during scan)")

        files_new = int(summary.get("files_new", 0))
        bytes_added = int(summary.get("data_added", 0))
        total_bytes = int(summary.get("total_bytes_processed", 0))
        snapshot_id = str(summary.get("snapshot_id"))
        log(
            f"Backup complete: snapshot={snapshot_id} files_new={files_new} "
            f"data_added={bytes_added} total_bytes={total_bytes}"
        )
        status = 1
        return 0
    except Exception as exc:
        log(f"Backup failed: {exc}")
        return 1
    finally:
        now = time.time()
        duration = now - start
        metrics = [
            "# HELP offsite_backup_last_attempt_timestamp_seconds Unix timestamp of the last off-site backup attempt.",
            "# TYPE offsite_backup_last_attempt_timestamp_seconds gauge",
            f"offsite_backup_last_attempt_timestamp_seconds {now:.0f}",
            "# HELP offsite_backup_last_status Status of the last off-site backup run (1=success, 0=failure).",
            "# TYPE offsite_backup_last_status gauge",
            f"offsite_backup_last_status {status}",
            "# HELP offsite_backup_partial_warning Whether restic reported unreadable source files (exit code 3).",
            "# TYPE offsite_backup_partial_warning gauge",
            f"offsite_backup_partial_warning {partial_warning}",
            "# HELP offsite_backup_duration_seconds Duration of the last off-site backup run.",
            "# TYPE offsite_backup_duration_seconds gauge",
            f"offsite_backup_duration_seconds {duration:.2f}",
            "# HELP offsite_backup_k8s_objects_exported Number of non-secret Kubernetes objects exported.",
            "# TYPE offsite_backup_k8s_objects_exported gauge",
            f"offsite_backup_k8s_objects_exported {k8s_objects}",
        ]
        if status == 1:
            metrics.extend(
                [
                    "# HELP offsite_backup_last_success_timestamp_seconds Unix timestamp of the last successful off-site backup.",
                    "# TYPE offsite_backup_last_success_timestamp_seconds gauge",
                    f"offsite_backup_last_success_timestamp_seconds {now:.0f}",
                    "# HELP offsite_backup_files_new New files added in the last backup snapshot.",
                    "# TYPE offsite_backup_files_new gauge",
                    f"offsite_backup_files_new {files_new}",
                    "# HELP offsite_backup_bytes_added Compressed encrypted bytes added to the repository.",
                    "# TYPE offsite_backup_bytes_added gauge",
                    f"offsite_backup_bytes_added {bytes_added}",
                    "# HELP offsite_backup_total_bytes Total source bytes processed in the last snapshot.",
                    "# TYPE offsite_backup_total_bytes gauge",
                    f"offsite_backup_total_bytes {total_bytes}",
                ]
            )
        push_metrics("daily", metrics)


def do_verify() -> int:
    start = time.time()
    status = 0
    try:
        env = prepare_runtime_env()
        run_cmd(restic_base_cmd() + ["unlock"], env=env, allowed_rcs=(0,))

        forget_cmd = restic_base_cmd() + [
            "forget",
            "--prune",
            "--group-by",
            "host,tags",
            "--keep-daily",
            "14",
            "--keep-weekly",
            "8",
            "--keep-monthly",
            "12",
            "--keep-yearly",
            "3",
        ]
        run_cmd(forget_cmd, env=env, allowed_rcs=(0,))

        check_cmd = restic_base_cmd() + [
            "check",
            f"--read-data-subset={READ_DATA_SUBSET}",
        ]
        run_cmd(check_cmd, env=env, allowed_rcs=(0,))
        log("Weekly retention prune and integrity check succeeded")
        status = 1
        return 0
    except Exception as exc:
        log(f"Verify/prune failed: {exc}")
        return 1
    finally:
        now = time.time()
        duration = now - start
        metrics = [
            "# HELP offsite_backup_verify_last_attempt_timestamp_seconds Unix timestamp of the last off-site verify/prune attempt.",
            "# TYPE offsite_backup_verify_last_attempt_timestamp_seconds gauge",
            f"offsite_backup_verify_last_attempt_timestamp_seconds {now:.0f}",
            "# HELP offsite_backup_verify_last_status Status of the last off-site verify/prune run (1=success, 0=failure).",
            "# TYPE offsite_backup_verify_last_status gauge",
            f"offsite_backup_verify_last_status {status}",
            "# HELP offsite_backup_verify_duration_seconds Duration of the last off-site verify/prune run.",
            "# TYPE offsite_backup_verify_duration_seconds gauge",
            f"offsite_backup_verify_duration_seconds {duration:.2f}",
        ]
        if status == 1:
            metrics.extend(
                [
                    "# HELP offsite_backup_verify_last_success_timestamp_seconds Unix timestamp of the last successful off-site verify/prune.",
                    "# TYPE offsite_backup_verify_last_success_timestamp_seconds gauge",
                    f"offsite_backup_verify_last_success_timestamp_seconds {now:.0f}",
                ]
            )
        push_metrics("verify", metrics)


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("backup", "verify"):
        print("Usage: offsite_backup.py <backup|verify>", file=sys.stderr)
        return 2
    if sys.argv[1] == "backup":
        return do_backup()
    return do_verify()


if __name__ == "__main__":
    raise SystemExit(main())
