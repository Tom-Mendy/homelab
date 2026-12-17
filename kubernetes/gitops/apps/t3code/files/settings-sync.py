#!/usr/bin/env python3
"""Persist user settings/authentication and thread/session state off ephemeral home.

A native Kubernetes sidecar restores before the application starts and performs
its final sync after the application exits. Settings and state are copied, not
symlinked: applications may atomically replace config files, and SQLite WAL
databases must run on the local ephemeral home (never directly on NFS).
SQLite databases are snapshotted safely via sqlite3.Connection.backup() into a
local temporary file before being atomically copied to NFS.
No configuration or conversation contents are logged.
"""
import argparse
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import tempfile
import threading
import time

FILES = (
    ".gitconfig", ".ssh/known_hosts", ".ssh/config", ".ssh/id_ed25519", ".ssh/id_ed25519.pub",
    ".t3/service.env", ".t3/usage-host-id",
    ".t3/userdata/settings.json", ".t3/userdata/keybindings.json",
    ".t3/userdata/environment-id", ".t3/userdata/anonymous-id",
    ".t3/userdata/keybindings-migrations",
    ".codex/auth.json", ".codex/config.toml", ".codex/AGENTS.md", ".codex/instructions.md",
    ".local/share/opencode/auth.json", ".local/share/opencode/mcp-auth.json",
    ".local/share/forgejo-cli/keys.json",
    ".config/antigravity/credential-user-scope",
    ".gemini/config/config.json", ".gemini/config/mcp_config.json",
    ".gemini/antigravity-cli/settings.json", ".gemini/antigravity-cli/mcp_oauth_tokens.json",
    ".gemini/antigravity-cli/installation_id",
)
# Provider status snapshots used by T3 Code to hydrate saved Antigravity auth/models on startup
# (excludes nested caches such as npm/ and pull-requests/).
FILE_PATTERNS = (
    ".t3/caches/*.json",
)
DIRECTORIES = (
    ".config/gh",
    ".t3/userdata/secrets", ".t3/userdata/themes",
    ".t3/userdata/providers/antigravity",
    ".agents/skills", ".gemini/config/skills",
    ".codex/skills", ".codex/rules", ".config/opencode",
)
EXCLUDED = {"node_modules", ".git", "__pycache__", "logs", "log", "cache", "caches", "bin",
            "brain", "conversations", "presence", "annotations", "implicit", "builtin",
            "package-lock.json", "package.json", "bun.lock", "bun.lockb"}

# Thread/session state synced to the workspace PVC (/workspace/state).
STATE_SQLITE_PATTERNS = (
    ".t3/userdata/statev2.sqlite",
    ".t3/userdata/providers/antigravity/*/antigravity-acp/conversation_summaries.db",
    ".codex/state_*.sqlite",
    ".codex/thread_history_*.sqlite",
    ".codex/memories_*.sqlite",
    ".codex/goals_*.sqlite",
    ".local/share/opencode/opencode.db",
)
STATE_FILES = (
    ".t3/userdata/compacted-at-v2",
    ".t3/userdata/client-settings.json",
    ".t3/userdata/desktop-settings.json",
    ".codex/session_index.jsonl",
    ".codex/history.jsonl",
    ".gemini/antigravity-cli/history.jsonl",
)
STATE_DIR_PATTERNS = (
    ".t3/userdata/attachments",
    ".t3/userdata/browser-artifacts",
    ".t3/userdata/providers/antigravity/*/antigravity-acp/conversations",
    ".t3/userdata/providers/antigravity/*/antigravity-acp/brain",
    ".gemini/antigravity-cli/conversations",
    ".gemini/antigravity-cli/brain",
    ".codex/sessions",
    ".codex/attachments",
    ".codex/memories",
    ".local/share/opencode/storage",
)
STATE_EXCLUDED = {"node_modules", ".git", "__pycache__", "logs", "log", "cache", "caches", "bin",
                  "tmp", ".tmp", "presence", "builtin"}
COPY_CHUNK_BYTES = 1024 * 1024


def _is_sqlite_sidecar_or_db(name: str) -> bool:
    return any(suffix in name for suffix in (".sqlite", ".db-wal", ".db-shm")) or name.endswith(".db")


def _is_ephemeral_config(name: str) -> bool:
    return name.startswith("cloud-health-")


def _atomic_copy_file(source: Path, target: Path, mode: int) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".settings-sync-", dir=target.parent)
    try:
        with source.open("rb") as src_handle, os.fdopen(fd, "wb") as dst_handle:
            os.fchmod(dst_handle.fileno(), mode)
            shutil.copyfileobj(src_handle, dst_handle, COPY_CHUNK_BYTES)
            dst_handle.flush()
            os.fsync(dst_handle.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configuration_files(root):
    root = Path(root)
    selected = set()
    for name in FILES:
        path = root / name
        if path.is_file() and not path.is_symlink():
            selected.add(Path(name))
    for pattern in FILE_PATTERNS:
        parent = (root / pattern).parent
        if not parent.is_dir() or parent.is_symlink():
            continue
        for path in root.glob(pattern):
            if (
                not path.name.startswith(".")
                and not _is_ephemeral_config(path.name)
                and not path.is_symlink()
                and path.is_file()
            ):
                selected.add(path.relative_to(root))
    for directory in DIRECTORIES:
        start = root / directory
        if not start.is_dir() or start.is_symlink():
            continue
        for parent, dirs, files in os.walk(start, followlinks=False):
            parent = Path(parent)
            dirs[:] = [name for name in dirs if name not in EXCLUDED and not (parent / name).is_symlink()]
            for name in files:
                path = parent / name
                if (
                    name not in EXCLUDED
                    and not _is_ephemeral_config(name)
                    and not path.is_symlink()
                    and path.is_file()
                    and not _is_sqlite_sidecar_or_db(name)
                ):
                    selected.add(path.relative_to(root))
    return selected


def sync_configs(source, destination, file_sigs=None, known_dest=None, force=False):
    source, destination = Path(source), Path(destination)
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths = configuration_files(source)
    for relative in sorted(paths):
        original, target = source / relative, destination / relative
        try:
            st = original.stat()
        except FileNotFoundError:
            continue  # an application atomically replaced/deleted it during scan
        if not stat.S_ISREG(st.st_mode):
            continue
        sig = (st.st_size, st.st_mtime_ns)
        if not force and file_sigs is not None and file_sigs.get(relative) == sig:
            continue
        try:
            payload = original.read_bytes()
        except FileNotFoundError:
            continue
        mode = 0o700 if st.st_mode & stat.S_IXUSR else 0o600
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.is_file() and not target.is_symlink() and target.read_bytes() == payload:
            if file_sigs is not None:
                file_sigs[relative] = sig
            if known_dest is not None:
                known_dest.add(relative)
            continue
        fd, temporary = tempfile.mkstemp(prefix=".settings-sync-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), mode)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            if file_sigs is not None:
                file_sigs[relative] = sig
            if known_dest is not None:
                known_dest.add(relative)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    existing_dest = configuration_files(destination) if (known_dest is None or force) else set(known_dest)
    for relative in existing_dest - paths:
        (destination / relative).unlink(missing_ok=True)
        if file_sigs is not None:
            file_sigs.pop(relative, None)
        if known_dest is not None:
            known_dest.discard(relative)
    return len(paths)


def _sqlite_files(root: Path) -> set[Path]:
    selected = set()
    for pattern in STATE_SQLITE_PATTERNS:
        for path in root.glob(pattern):
            if path.is_file() and not path.is_symlink():
                selected.add(path.relative_to(root))
    return selected


def _state_regular_files(root: Path) -> tuple[set[Path], set[Path]]:
    selected = set()
    existing_dirs = set()
    for name in STATE_FILES:
        path = root / name
        if path.is_file() and not path.is_symlink():
            selected.add(Path(name))
    for pattern in STATE_DIR_PATTERNS:
        for start in root.glob(pattern):
            if not start.is_dir() or start.is_symlink():
                continue
            existing_dirs.add(start.relative_to(root))
            for parent, dirs, files in os.walk(start, followlinks=False):
                parent = Path(parent)
                dirs[:] = [name for name in dirs if name not in STATE_EXCLUDED and not (parent / name).is_symlink()]
                for name in files:
                    path = parent / name
                    if (
                        name not in STATE_EXCLUDED
                        and not name.endswith(".lock")
                        and not path.is_symlink()
                        and path.is_file()
                        and not _is_sqlite_sidecar_or_db(name)
                    ):
                        selected.add(path.relative_to(root))
    return selected, existing_dirs


def _sqlite_signature(path: Path):
    sig = []
    for suffix in ("", "-wal"):
        candidate = Path(f"{path}{suffix}")
        try:
            st = candidate.stat()
            sig.append((st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            sig.append(None)
    return tuple(sig)


def _staging_tmp_dir(home_root: Path) -> Path:
    ram_tmp = Path("/tmp")
    if ram_tmp.is_dir() and os.access(ram_tmp, os.W_OK):
        return ram_tmp / "settings-sync-sqlite"
    return home_root / ".settings-sync-tmp"


def _backup_sqlite(source: Path, target: Path, tmp_dir: Path) -> bool:
    try:
        if source.stat().st_size == 0:
            return False
    except FileNotFoundError:
        return False

    tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, local_tmp_name = tempfile.mkstemp(prefix="sqlite-backup-", suffix=".sqlite", dir=tmp_dir)
    os.close(fd)
    local_tmp = Path(local_tmp_name)
    src_conn = None
    dst_conn = None
    try:
        src_conn = sqlite3.connect(str(source), timeout=15.0)
        dst_conn = sqlite3.connect(str(local_tmp))
        src_conn.backup(dst_conn, pages=256, sleep=0.02)
        dst_conn.close()
        dst_conn = None
        src_conn.close()
        src_conn = None
        if local_tmp.stat().st_size == 0:
            return False
        _atomic_copy_file(local_tmp, target, 0o600)
        return True
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()
        local_tmp.unlink(missing_ok=True)


def restore_state(state_root, home_root, db_sigs=None, file_sigs=None):
    state_root, home_root = Path(state_root), Path(home_root)
    if db_sigs is None:
        db_sigs = {}
    if file_sigs is None:
        file_sigs = {}
    if not state_root.is_dir():
        return 0, 0

    db_count = 0
    for relative in sorted(_sqlite_files(state_root)):
        source = state_root / relative
        target = home_root / relative
        if not source.is_file() or source.stat().st_size == 0:
            continue
        _atomic_copy_file(source, target, 0o600)
        for suffix in ("-wal", "-shm"):
            Path(f"{target}{suffix}").unlink(missing_ok=True)
        db_sigs[relative] = _sqlite_signature(target)
        db_count += 1

    file_count = 0
    state_files, _ = _state_regular_files(state_root)
    for relative in sorted(state_files):
        source = state_root / relative
        target = home_root / relative
        if not source.is_file():
            continue
        mode = 0o700 if source.stat().st_mode & stat.S_IXUSR else 0o600
        _atomic_copy_file(source, target, mode)
        st = target.stat()
        file_sigs[relative] = (st.st_size, st.st_mtime_ns)
        file_count += 1

    return db_count, file_count


def backup_state(home_root, state_root, db_sigs=None, file_sigs=None, force=False):
    home_root, state_root = Path(home_root), Path(state_root)
    state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if db_sigs is None:
        db_sigs = {}
    if file_sigs is None:
        file_sigs = {}

    tmp_dir = _staging_tmp_dir(home_root)
    db_saved = 0
    for relative in sorted(_sqlite_files(home_root)):
        source = home_root / relative
        target = state_root / relative
        sig_before = _sqlite_signature(source)
        if not force and db_sigs.get(relative) == sig_before and target.is_file():
            continue
        try:
            if _backup_sqlite(source, target, tmp_dir):
                sig_after = _sqlite_signature(source)
                if sig_after == sig_before:
                    db_sigs[relative] = sig_after
                else:
                    db_sigs.pop(relative, None)
                db_saved += 1
        except (OSError, sqlite3.Error) as error:
            print("SQLite state backup failed:", type(error).__name__, flush=True)

    file_saved = 0
    current_files, existing_dirs = _state_regular_files(home_root)
    for relative in sorted(current_files):
        source = home_root / relative
        target = state_root / relative
        try:
            st = source.stat()
        except FileNotFoundError:
            continue
        sig = (st.st_size, st.st_mtime_ns)
        if not force and file_sigs.get(relative) == sig and target.is_file():
            continue
        mode = 0o700 if st.st_mode & stat.S_IXUSR else 0o600
        try:
            _atomic_copy_file(source, target, mode)
            file_sigs[relative] = sig
            file_saved += 1
        except OSError as error:
            print("State file backup failed:", type(error).__name__, flush=True)

    # Prune deleted files only inside state directories currently present in home.
    persisted_files, _ = _state_regular_files(state_root)
    for relative in persisted_files - current_files:
        if any(relative.is_relative_to(d) for d in existing_dirs):
            (state_root / relative).unlink(missing_ok=True)
            file_sigs.pop(relative, None)

    return db_saved, file_saved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("snapshot", "restore", "watch"))
    parser.add_argument("--home", type=Path, default=Path("/home/coder"))
    parser.add_argument("--persist", type=Path, default=Path("/settings"))
    parser.add_argument("--state", type=Path, default=None)
    parser.add_argument("--ensure-dir", type=Path, action="append", default=[])
    parser.add_argument("--interval", type=float, default=15)
    parser.add_argument("--state-interval", type=float, default=60)
    args = parser.parse_args()
    os.umask(0o077)

    for directory in args.ensure_dir:
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    if args.state is not None:
        args.state.mkdir(mode=0o700, parents=True, exist_ok=True)

    config_sigs = {}
    known_persist = set()
    db_sigs = {}
    file_sigs = {}

    if args.action == "snapshot":
        print("Configuration files saved:", sync_configs(args.home, args.persist, force=True), flush=True)
        if args.state is not None:
            dbs, files = backup_state(args.home, args.state, db_sigs, file_sigs, force=True)
            print("State snapshots saved (dbs, files):", dbs, files, flush=True)
        return

    count = sync_configs(args.persist, args.home, force=True)
    print("Configuration files restored:", count, flush=True)
    # Seed config_sigs from restored home files so watch loop skips unchanged files on NFS.
    for relative in configuration_files(args.home):
        try:
            st = (args.home / relative).stat()
            config_sigs[relative] = (st.st_size, st.st_mtime_ns)
            known_persist.add(relative)
        except FileNotFoundError:
            pass
    if args.state is not None:
        dbs, files = restore_state(args.state, args.home, db_sigs, file_sigs)
        print("State snapshots restored (dbs, files):", dbs, files, flush=True)
    if args.action == "restore":
        return

    (args.home / ".config-sync-ready").touch(mode=0o600)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    last_state_sync = time.monotonic()

    while not stopped.wait(args.interval):
        try:
            sync_configs(args.home, args.persist, config_sigs, known_persist)
        except OSError as error:
            print("Configuration sync failed:", type(error).__name__, flush=True)
        if args.state is not None and (time.monotonic() - last_state_sync) >= args.state_interval:
            try:
                backup_state(args.home, args.state, db_sigs, file_sigs)
                last_state_sync = time.monotonic()
            except OSError as error:
                print("State sync failed:", type(error).__name__, flush=True)

    print("Final configuration files saved:", sync_configs(args.home, args.persist, force=True), flush=True)
    if args.state is not None:
        dbs, files = backup_state(args.home, args.state, db_sigs, file_sigs, force=True)
        print("Final state snapshots saved (dbs, files):", dbs, files, flush=True)


if __name__ == "__main__":
    main()
