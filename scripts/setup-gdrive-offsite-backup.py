#!/usr/bin/env python3
"""Bootstrap Google Drive OAuth + client-side encrypted restic repository.

Stores private recovery material ONLY in ~/.config/homelab-recovery/offsite-backup
(mode 0700/0600) and syncs the Kubernetes Secret into namespace offsite-backup.
Never writes credentials into the Git repository.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_RECOVERY_DIR = Path.home() / ".config" / "homelab-recovery" / "offsite-backup"
DEFAULT_REPO = "rclone:gdrive:restic-homelab"
DEFAULT_REMOTE_NAME = "gdrive"
DEFAULT_REMOTE_DIR = "restic-homelab"
DEFAULT_NAMESPACE = "offsite-backup"
DEFAULT_SECRET_NAME = "offsite-backup-credentials"


def resolve_tool(name: str, nix_pkg: str) -> list[str]:
    found = shutil.which(name)
    if found:
        return [found]
    if shutil.which("nix"):
        return ["nix", "shell", f"nixpkgs#{nix_pkg}", "-c", name]
    raise RuntimeError(f"Required tool '{name}' not found in PATH and 'nix' is unavailable")


def run_tool(
    cmd: list[str],
    env: dict[str, str] | None = None,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        env=env,
        text=True,
        capture_output=capture,
        check=check,
    )


def ensure_password(password_path: Path) -> str:
    if password_path.is_file():
        value = password_path.read_text(encoding="utf-8").strip()
        if len(value) >= 24:
            print(f"Reusing existing restic password at {password_path}")
            return value
    value = secrets.token_urlsafe(36)
    password_path.write_text(value + "\n", encoding="utf-8")
    os.chmod(password_path, 0o600)
    print(f"Generated new 288-bit restic repository password at {password_path}")
    return value


def extract_token_json(raw: str) -> str:
    text = raw.strip()
    if text.startswith("{") and text.endswith("}"):
        json.loads(text)
        return text
    # rclone authorize prints a marker block around the JSON token
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        json.loads(candidate)
        return candidate
    raise ValueError("Could not parse OAuth token JSON from input")


def build_rclone_config(
    remote_name: str,
    token_json: str,
    scope: str,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> str:
    lines = [
        f"[{remote_name}]",
        "type = drive",
        f"scope = {scope}",
    ]
    if client_id:
        lines.append(f"client_id = {client_id}")
    if client_secret:
        lines.append(f"client_secret = {client_secret}")
    lines.append(f"token = {token_json}")
    lines.append("team_drive =")
    return "\n".join(lines) + "\n"


def configure_gdrive_remote(
    rclone_conf: Path,
    remote_name: str,
    scope: str,
    client_id: str | None,
    client_secret: str | None,
) -> None:
    rclone_cmd = resolve_tool("rclone", "rclone")
    cmd = [
        *rclone_cmd,
        "config",
        "create",
        remote_name,
        "drive",
        f"scope={scope}",
        "config_is_local=true",
        "config_change_team_drive=false",
        "--config",
        str(rclone_conf),
    ]
    if client_id:
        cmd.append(f"client_id={client_id}")
    if client_secret:
        cmd.append(f"client_secret={client_secret}")
    print(
        "Launching Google Drive OAuth authorization in your browser...\n"
        "Sign in with mendytom64@gmail.com and approve the least-privilege "
        f"'{scope}' permission.",
        flush=True,
    )
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=None, check=True)
    os.chmod(rclone_conf, 0o600)
    print(f"Wrote owner-only rclone config to {rclone_conf}")


def init_repository(
    rclone_conf: Path,
    password_path: Path,
    remote_name: str,
    remote_dir: str,
    repo: str,
) -> None:
    rclone_cmd = resolve_tool("rclone", "rclone")
    restic_cmd = resolve_tool("restic", "restic")

    env = os.environ.copy()
    env["RCLONE_CONFIG"] = str(rclone_conf)
    env["RESTIC_REPOSITORY"] = repo
    env["RESTIC_PASSWORD_FILE"] = str(password_path)

    print(f"Ensuring Google Drive folder {remote_name}:{remote_dir} exists...")
    run_tool([*rclone_cmd, "mkdir", f"{remote_name}:{remote_dir}"], env=env, check=True)

    # Ensure rclone is in PATH for restic when running under nix
    rclone_args = (
        f"serve restic --stdio --config {rclone_conf} "
        "--drive-chunk-size 64M --tpslimit 5 --tpslimit-burst 5"
    )
    if shutil.which("restic") and shutil.which("rclone"):
        base_restic = ["restic", "-o", f"rclone.args={rclone_args}"]
    else:
        base_restic = [
            "nix",
            "shell",
            "nixpkgs#restic",
            "nixpkgs#rclone",
            "-c",
            "restic",
            "-o",
            f"rclone.args={rclone_args}",
        ]

    probe = run_tool([*base_restic, "cat", "config"], env=env, capture=True, check=False)
    if probe.returncode == 0:
        print(f"Encrypted restic repository already initialized at {repo}")
        return

    print(f"Initializing new client-side encrypted restic repository at {repo}...")
    run_tool([*base_restic, "init"], env=env, check=True)
    print("Restic repository initialized successfully.")


def apply_k8s_secret(
    rclone_conf: Path,
    password_path: Path,
    namespace: str,
    secret_name: str,
    context: str | None,
) -> None:
    kubectl = shutil.which("kubectl")
    if not kubectl:
        raise RuntimeError("kubectl not found in PATH")

    base = [kubectl]
    if context:
        base.extend(["--context", context])

    manifest = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": secret_name,
            "namespace": namespace,
        },
        "type": "Opaque",
        "stringData": {
            "RESTIC_PASSWORD": password_path.read_text(encoding="utf-8").strip(),
            "rclone.conf": rclone_conf.read_text(encoding="utf-8"),
        },
    }
    proc = subprocess.run(
        [*base, "apply", "-f", "-"],
        input=json.dumps(manifest),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to apply Kubernetes Secret: {proc.stderr.strip()}")
    print(f"Applied Kubernetes Secret {namespace}/{secret_name}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bootstrap Google Drive OAuth and encrypted restic repository for homelab off-site backups.",
    )
    parser.add_argument(
        "--recovery-dir",
        type=Path,
        default=DEFAULT_RECOVERY_DIR,
        help=f"Owner-only local directory for recovery credentials (default: {DEFAULT_RECOVERY_DIR})",
    )
    parser.add_argument(
        "--scope",
        default="drive.file",
        choices=["drive.file", "drive"],
        help="Google Drive OAuth scope (default: drive.file for least privilege)",
    )
    parser.add_argument("--client-id", default=None, help="Optional personal Google Cloud OAuth client ID")
    parser.add_argument(
        "--client-secret",
        default=None,
        help="Optional personal Google Cloud OAuth client secret",
    )
    parser.add_argument(
        "--token-json",
        default=None,
        help="Pre-authorized rclone Google Drive OAuth token JSON (skips browser flow)",
    )
    parser.add_argument(
        "--reuse-rclone-conf",
        action="store_true",
        help="Reuse existing rclone.conf in recovery-dir without re-authorizing",
    )
    parser.add_argument("--remote-name", default=DEFAULT_REMOTE_NAME)
    parser.add_argument("--remote-dir", default=DEFAULT_REMOTE_DIR)
    parser.add_argument("--namespace", default=DEFAULT_NAMESPACE)
    parser.add_argument("--secret-name", default=DEFAULT_SECRET_NAME)
    parser.add_argument("--kube-context", default=None)
    parser.add_argument("--skip-k8s-secret", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    os.umask(0o077)
    args.recovery_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(args.recovery_dir, 0o700)

    password_path = args.recovery_dir / "restic-password"
    rclone_conf = args.recovery_dir / "rclone.conf"
    ensure_password(password_path)

    if args.reuse_rclone_conf and rclone_conf.is_file():
        print(f"Reusing existing rclone config at {rclone_conf}")
    elif args.token_json:
        token_json = extract_token_json(args.token_json)
        conf_text = build_rclone_config(
            remote_name=args.remote_name,
            token_json=token_json,
            scope=args.scope,
            client_id=args.client_id,
            client_secret=args.client_secret,
        )
        rclone_conf.write_text(conf_text, encoding="utf-8")
        os.chmod(rclone_conf, 0o600)
        print(f"Wrote owner-only rclone config to {rclone_conf}")
    else:
        configure_gdrive_remote(
            rclone_conf=rclone_conf,
            remote_name=args.remote_name,
            scope=args.scope,
            client_id=args.client_id,
            client_secret=args.client_secret,
        )

    repo = f"rclone:{args.remote_name}:{args.remote_dir}"
    init_repository(rclone_conf, password_path, args.remote_name, args.remote_dir, repo)

    if not args.skip_k8s_secret:
        apply_k8s_secret(
            rclone_conf=rclone_conf,
            password_path=password_path,
            namespace=args.namespace,
            secret_name=args.secret_name,
            context=args.kube_context,
        )

    print(
        "\nIMPORTANT — Offline key escrow:\n"
        f"  1. Back up '{password_path}' in an offline password manager / printed recovery sheet.\n"
        "     Without this password, the encrypted Google Drive repository cannot be decrypted.\n"
        f"  2. Keep '{rclone_conf}' owner-only (0600) and never commit it to Git."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
