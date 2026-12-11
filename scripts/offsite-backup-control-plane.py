#!/usr/bin/env python3
"""Back up Talos control-plane etcd snapshot, Git bundle, and recovery kit off-site.

Runs on the admin workstation (the only host holding talosctl os:admin access)
and uploads into the same client-side encrypted Google Drive restic repository
used by the in-cluster CronJobs, under tag 'control-plane'.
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
DEFAULT_TALOS_NODE = "10.0.0.21"
REPO_ROOT = Path(__file__).resolve().parent.parent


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


def capture_etcd_snapshot(node: str, dest: Path) -> None:
    print(f"Capturing Talos etcd snapshot from {node}...")
    subprocess.run(
        ["talosctl", "--nodes", node, "etcd", "snapshot", str(dest)],
        check=True,
    )
    size = dest.stat().st_size
    if size < 4096:
        raise RuntimeError(f"Captured etcd snapshot looks unexpectedly small ({size} bytes)")
    print(f"Captured etcd snapshot: {size} bytes")


def capture_git_bundle(repo_root: Path, dest: Path) -> None:
    print(f"Creating full Git bundle from {repo_root}...")
    subprocess.run(
        ["git", "-C", str(repo_root), "bundle", "create", str(dest), "--all"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "bundle", "verify", str(dest)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    print(f"Verified Git bundle: {dest.stat().st_size} bytes")


def capture_talos_machine_configs(nodes: list[str], out_dir: Path) -> list[str]:
    captured: list[str] = []
    for node in nodes:
        proc = subprocess.run(
            ["talosctl", "--nodes", node, "get", "machineconfig", "-o", "yaml"],
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            target = out_dir / f"machineconfig-{node}.yaml"
            target.write_text(proc.stdout, encoding="utf-8")
            os.chmod(target, 0o600)
            captured.append(target.name)
            print(f"Captured live machineconfig for {node}")
        else:
            print(f"Warning: could not fetch machineconfig from {node}: {proc.stderr.strip()}")
    return captured


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Back up Talos etcd snapshot, machine configs, and Git bundle to encrypted Google Drive restic repo.",
    )
    parser.add_argument("--recovery-dir", type=Path, default=DEFAULT_RECOVERY_DIR)
    parser.add_argument("--repository", default=DEFAULT_REPO)
    parser.add_argument("--etcd-node", default=DEFAULT_TALOS_NODE)
    parser.add_argument(
        "--config-nodes",
        nargs="+",
        default=["10.0.0.21", "10.0.0.22", "10.0.0.23"],
        help="Talos nodes whose live machineconfig should be archived",
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--host", default="workstation-talos")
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

    tmp_dir = Path(tempfile.mkdtemp(prefix="homelab-cp-backup-"))
    os.chmod(tmp_dir, 0o700)
    try:
        stage_dir = tmp_dir / "control-plane"
        stage_dir.mkdir(mode=0o700)

        etcd_path = stage_dir / "etcd.snapshot"
        capture_etcd_snapshot(args.etcd_node, etcd_path)

        bundle_path = stage_dir / "homelab.bundle"
        capture_git_bundle(args.repo_root, bundle_path)

        mc_files = capture_talos_machine_configs(args.config_nodes, stage_dir)

        # Include talosconfig if present (encrypted client-side by restic)
        talosconfig = Path.home() / ".talos" / "config"
        if talosconfig.is_file():
            shutil.copyfile(talosconfig, stage_dir / "talosconfig")
            os.chmod(stage_dir / "talosconfig", 0o600)

        # Write SHA256SUMS for every artifact in the staging directory
        checksum_lines: list[str] = []
        for item in sorted(stage_dir.iterdir()):
            if item.is_file() and item.name != "SHA256SUMS":
                checksum_lines.append(f"{sha256_file(item)}  {item.name}")
        (stage_dir / "SHA256SUMS").write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

        manifest = {
            "capturedAtUtc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "etcdNode": args.etcd_node,
            "machineConfigs": mc_files,
            "gitHead": subprocess.check_output(
                ["git", "-C", str(args.repo_root), "rev-parse", "HEAD"],
                text=True,
            ).strip(),
        }
        (stage_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Copy rclone.conf into temp dir so token refreshes stay writable
        tmp_rclone = tmp_dir / "rclone.conf"
        shutil.copyfile(rclone_conf, tmp_rclone)
        os.chmod(tmp_rclone, 0o600)

        env = os.environ.copy()
        env["RESTIC_REPOSITORY"] = args.repository
        env["RESTIC_PASSWORD_FILE"] = str(password_path)
        env["RCLONE_CONFIG"] = str(tmp_rclone)

        base = restic_prefix(tmp_rclone)
        subprocess.run([*base, "unlock"], env=env, check=True)
        proc = subprocess.run(
            [
                *base,
                "backup",
                "--host",
                args.host,
                "--tag",
                "control-plane",
                "--compression",
                "auto",
                "--pack-size",
                "32",
                str(stage_dir),
            ],
            env=env,
            check=True,
        )
        return proc.returncode
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
