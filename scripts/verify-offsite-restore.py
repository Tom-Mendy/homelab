#!/usr/bin/env python3
"""Verify off-site Google Drive encrypted backups via real restore drills.

Performs:
  1. restic repository integrity check (--read-data-subset)
  2. Restore + validation of Kubernetes cluster export (pv-inventory.json, namespaces)
  3. Restore + validation of PostgreSQL logical dumps (PGDMP header / pg_restore --list)
  4. Restore + SHA-256 verification of Vaultwarden encrypted backup set
  5. Restore + git fsck --full of a Forgejo bare Git repository
  6. Restore + verification of the latest control-plane snapshot (etcd + git bundle)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_RECOVERY_DIR = Path.home() / ".config" / "homelab-recovery" / "offsite-backup"
DEFAULT_REPO = "rclone:gdrive:restic-homelab"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def restic_prefix(rclone_conf: Path) -> list[str]:
    rclone_args = (
        f"serve restic --stdio --config {rclone_conf} "
        "--drive-chunk-size 64M --tpslimit 2 --tpslimit-burst 2 "
        "--drive-pacer-min-sleep 200ms --drive-pacer-burst 20 "
        "--low-level-retries 30 --retries 10 --retries-sleep 10s"
    )
    if shutil.which("restic") and shutil.which("rclone"):
        return [
            "restic",
            "-o",
            f"rclone.args={rclone_args}",
            "-o",
            "rclone.connections=2",
            "--retry-lock",
            "30m",
        ]
    return [
        "nix",
        "shell",
        "nixpkgs#restic",
        "nixpkgs#rclone",
        "-c",
        "restic",
        "-o",
        f"rclone.args={rclone_args}",
        "-o",
        "rclone.connections=2",
        "--retry-lock",
        "30m",
    ]


def run_json(cmd: list[str], env: dict[str, str]) -> object:
    out = subprocess.check_output(cmd, env=env, text=True)
    return json.loads(out)


def find_latest_snapshot(
    base: list[str],
    env: dict[str, str],
    tag: str,
) -> dict[str, object] | None:
    snaps = run_json([*base, "snapshots", "--tag", tag, "--json"], env)
    if not isinstance(snaps, list) or not snaps:
        return None
    snaps.sort(key=lambda s: str(s.get("time", "")))
    return snaps[-1]


def list_snapshot_paths(base: list[str], env: dict[str, str], snap_id: str) -> list[str]:
    out = subprocess.check_output([*base, "ls", snap_id], env=env, text=True)
    return [line.strip() for line in out.splitlines() if line.strip().startswith("/")]


def verify_daily_snapshot(
    base: list[str],
    env: dict[str, str],
    snap: dict[str, object],
    work_dir: Path,
) -> dict[str, object]:
    snap_id = str(snap["short_id"])
    print(f"\n=== Verifying homelab-daily snapshot {snap_id} ({snap.get('time')}) ===")
    paths = list_snapshot_paths(base, env, snap_id)
    results: dict[str, object] = {"snapshot_id": snap_id, "time": snap.get("time"), "checks": {}}

    # 1. Restore Kubernetes cluster state export
    k8s_restore = work_dir / "k8s-export"
    subprocess.run(
        [*base, "restore", snap_id, "--target", str(k8s_restore), "--include", "/tmp/k8s-export"],
        env=env,
        check=True,
    )
    export_root = k8s_restore / "tmp" / "k8s-export"
    pv_inv = json.loads((export_root / "pv-inventory.json").read_text(encoding="utf-8"))
    ns_doc = json.loads((export_root / "namespaces.json").read_text(encoding="utf-8"))
    meta_doc = json.loads((export_root / "metadata.json").read_text(encoding="utf-8"))
    if not pv_inv or not ns_doc.get("items"):
        raise RuntimeError("Restored Kubernetes cluster export is empty")
    results["checks"]["k8s_export"] = {
        "ok": True,
        "pv_count": len(pv_inv),
        "namespace_count": len(ns_doc["items"]),
        "total_objects": meta_doc.get("totalObjects"),
    }
    print(
        f"  [OK] Kubernetes export: {meta_doc.get('totalObjects')} objects, "
        f"{len(ns_doc['items'])} namespaces, {len(pv_inv)} PVs"
    )

    # 2. Restore and verify PostgreSQL logical dumps from CNPG backup PVCs
    dump_files = sorted(
        p
        for p in paths
        if p.startswith("/sources/k8s/talos/")
        and "backups-pvc-" in p
        and p.endswith(".dump")
    )
    if not dump_files:
        raise RuntimeError("No PostgreSQL .dump files found in homelab-daily backup PVCs")
    # Pick the newest dump per backup PVC directory
    by_dir: dict[str, str] = {}
    for p in dump_files:
        parent = str(Path(p).parent)
        by_dir[parent] = p
    sample_dumps = list(by_dir.values())
    pg_restore_dir = work_dir / "pg-dumps"
    include_args: list[str] = []
    for p in sample_dumps:
        include_args.extend(["--include", p])
    subprocess.run(
        [*base, "restore", snap_id, "--target", str(pg_restore_dir), *include_args],
        env=env,
        check=True,
    )
    pg_checked: list[dict[str, object]] = []
    pg_restore_bin = shutil.which("pg_restore")
    for p in sample_dumps:
        restored = pg_restore_dir / p.lstrip("/")
        if not restored.is_file() or restored.stat().st_size == 0:
            raise RuntimeError(f"Restored PostgreSQL dump missing or empty: {p}")
        magic = restored.read_bytes()[:5]
        if magic != b"PGDMP":
            raise RuntimeError(f"Restored file does not have PGDMP custom dump header: {p}")
        toc_entries = None
        if pg_restore_bin:
            toc = subprocess.check_output([pg_restore_bin, "--list", str(restored)], text=True)
            toc_entries = len([ln for ln in toc.splitlines() if ln.strip() and not ln.startswith(";")])
        pg_checked.append(
            {
                "file": Path(p).name,
                "bytes": restored.stat().st_size,
                "pg_restore_toc_entries": toc_entries,
            }
        )
    results["checks"]["postgres_dumps"] = {"ok": True, "samples": pg_checked}
    print(f"  [OK] PostgreSQL dumps verified: {[item['file'] for item in pg_checked]}")

    # 3. Restore and verify latest Vaultwarden encrypted backup set (SHA256SUMS)
    vw_sums = sorted(p for p in paths if "vaultwarden-backups" in p and p.endswith("/SHA256SUMS"))
    if vw_sums:
        latest_vw_dir = str(Path(vw_sums[-1]).parent)
        vw_restore_dir = work_dir / "vaultwarden"
        subprocess.run(
            [*base, "restore", snap_id, "--target", str(vw_restore_dir), "--include", latest_vw_dir],
            env=env,
            check=True,
        )
        restored_vw = vw_restore_dir / latest_vw_dir.lstrip("/")
        for line in (restored_vw / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            expected_hash, filename = line.strip().split(None, 1)
            target_file = restored_vw / filename.strip()
            actual_hash = sha256_file(target_file)
            if actual_hash != expected_hash:
                raise RuntimeError(f"Vaultwarden checksum mismatch for {filename}")
        results["checks"]["vaultwarden_backup"] = {"ok": True, "set": Path(latest_vw_dir).name}
        print(f"  [OK] Vaultwarden encrypted backup checksums verified ({Path(latest_vw_dir).name})")

    # 4. Restore and git fsck --full a Forgejo bare Git repository
    git_heads = sorted(p for p in paths if p.startswith("/sources/forgejo/") and p.endswith(".git/HEAD"))
    if git_heads:
        # Prefer the homelab repo if present, otherwise first available bare repo
        chosen_head = next((p for p in git_heads if "/homelab.git/HEAD" in p), git_heads[0])
        repo_path = str(Path(chosen_head).parent)
        git_restore_dir = work_dir / "forgejo-git"
        subprocess.run(
            [*base, "restore", snap_id, "--target", str(git_restore_dir), "--include", repo_path],
            env=env,
            check=True,
        )
        restored_repo = git_restore_dir / repo_path.lstrip("/")
        subprocess.run(
            ["git", "--git-dir", str(restored_repo), "fsck", "--full"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        results["checks"]["forgejo_git_fsck"] = {"ok": True, "repo": Path(repo_path).name}
        print(f"  [OK] Forgejo Git repository passed git fsck --full ({Path(repo_path).name})")

    return results


def verify_control_plane_snapshot(
    base: list[str],
    env: dict[str, str],
    snap: dict[str, object],
    work_dir: Path,
) -> dict[str, object]:
    snap_id = str(snap["short_id"])
    print(f"\n=== Verifying control-plane snapshot {snap_id} ({snap.get('time')}) ===")
    cp_restore = work_dir / "control-plane"
    subprocess.run(
        [*base, "restore", snap_id, "--target", str(cp_restore)],
        env=env,
        check=True,
    )
    sums_files = list(cp_restore.rglob("SHA256SUMS"))
    if not sums_files:
        raise RuntimeError("No SHA256SUMS found in restored control-plane snapshot")
    cp_root = sums_files[0].parent
    verified_files: list[str] = []
    for line in (cp_root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        expected_hash, filename = line.strip().split(None, 1)
        target_file = cp_root / filename.strip()
        if sha256_file(target_file) != expected_hash:
            raise RuntimeError(f"Checksum mismatch in control-plane snapshot for {filename}")
        verified_files.append(filename.strip())

    bundle = cp_root / "homelab.bundle"
    if not bundle.is_file():
        raise RuntimeError("Missing homelab.bundle in control-plane snapshot")
    # Verify bundle readability inside a temporary bare git repo
    test_repo = work_dir / "bundle-check.git"
    subprocess.run(["git", "init", "--bare", str(test_repo)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(
        ["git", "--git-dir", str(test_repo), "bundle", "list-heads", str(bundle)],
        check=True,
        stdout=subprocess.DEVNULL,
    )

    etcd_snap = cp_root / "etcd.snapshot"
    if not etcd_snap.is_file() or etcd_snap.stat().st_size < 4096:
        raise RuntimeError("Missing or truncated etcd.snapshot in control-plane snapshot")

    print(
        f"  [OK] Control-plane artifacts verified: {len(verified_files)} checksummed files, "
        f"etcd.snapshot={etcd_snap.stat().st_size} bytes, homelab.bundle readable"
    )
    return {
        "snapshot_id": snap_id,
        "time": snap.get("time"),
        "ok": True,
        "verified_files": verified_files,
        "etcd_bytes": etcd_snap.stat().st_size,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run an end-to-end restore drill against the encrypted Google Drive restic repository.",
    )
    parser.add_argument("--recovery-dir", type=Path, default=DEFAULT_RECOVERY_DIR)
    parser.add_argument("--repository", default=DEFAULT_REPO)
    parser.add_argument(
        "--read-data-subset",
        default="1%",
        help="Subset of encrypted pack data to verify with restic check (default: 1%%)",
    )
    parser.add_argument("--report-json", type=Path, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    os.umask(0o077)
    rclone_conf = args.recovery_dir / "rclone.conf"
    password_path = args.recovery_dir / "restic-password"
    if not rclone_conf.is_file() or not password_path.is_file():
        raise RuntimeError(
            f"Missing credentials in {args.recovery_dir}. Run scripts/setup-gdrive-offsite-backup.py first."
        )

    work_dir = Path(tempfile.mkdtemp(prefix="homelab-restore-drill-"))
    os.chmod(work_dir, 0o700)
    try:
        tmp_rclone = work_dir / "rclone.conf"
        shutil.copyfile(rclone_conf, tmp_rclone)
        os.chmod(tmp_rclone, 0o600)

        env = os.environ.copy()
        env["RESTIC_REPOSITORY"] = args.repository
        env["RESTIC_PASSWORD_FILE"] = str(password_path)
        env["RCLONE_CONFIG"] = str(tmp_rclone)

        base = restic_prefix(tmp_rclone)

        print(f"=== Running restic check --read-data-subset={args.read_data_subset} ===")
        subprocess.run(
            [*base, "check", f"--read-data-subset={args.read_data_subset}"],
            env=env,
            check=True,
        )

        report: dict[str, object] = {
            "verifiedAtUtc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "repository": args.repository,
            "readDataSubset": args.read_data_subset,
        }

        daily_snap = find_latest_snapshot(base, env, "homelab-daily")
        if not daily_snap:
            raise RuntimeError("No snapshot with tag 'homelab-daily' found in repository")
        report["daily"] = verify_daily_snapshot(base, env, daily_snap, work_dir)

        cp_snap = find_latest_snapshot(base, env, "control-plane")
        if cp_snap:
            report["controlPlane"] = verify_control_plane_snapshot(base, env, cp_snap, work_dir)
        else:
            print("\nNote: no 'control-plane' snapshot present yet.")
            report["controlPlane"] = None

        if args.report_json:
            args.report_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(f"\nWrote restore verification report to {args.report_json}")

        print("\nALL OFF-SITE RESTORE VERIFICATION CHECKS PASSED.")
        return 0
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
