#!/usr/bin/env python3
"""Persist user settings/authentication, thread state, and git workspaces off ephemeral home.

A native Kubernetes sidecar restores before the application starts and performs
its final sync after the application exits. Settings, state, and git workspaces
run on local ephemeral storage (NVMe) so builds, tests, file watchers, and
SQLite WAL databases never stall on NFS. Only durable data is synced to NFS:
- Settings/credentials -> /settings
- SQLite thread/session state and durable artifacts -> /workspace/state
- Git repositories (.git), uncommitted non-gitignored files, .env files, and
  active worktree overlays -> /workspace/workspace-sync (excluding gitignored
  build artifacts such as node_modules, target, dist, caches, etc.)
No configuration or conversation contents are logged.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import subprocess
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
# Exclude ephemeral tool output dumps (.system_generated/steps, tasks, logs) and scratch diffs.
STATE_EXCLUDED = {"node_modules", ".git", "__pycache__", "logs", "log", "cache", "caches", "bin",
                  "tmp", ".tmp", "presence", "builtin", ".system_generated", "scratch"}

# Heavy disposable directories never persisted for workspaces (and pruned when scanning for .env files).
WORKSPACE_IGNORED_DIRS = {
    ".git", "node_modules", ".pnpm-store", ".bun", "target", "dist", "build", "out",
    ".next", ".nuxt", ".astro", ".turbo", ".cache", ".parcel-cache", ".vite", ".expo",
    "coverage", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", ".gradle", "Pods", "vendor", "commercial", ".terraform",
}
ENV_EXAMPLE_NAMES = {".env.example", ".env.sample", ".env.template"}
ENV_SCAN_MAX_DEPTH = 4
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


def _atomic_write_bytes(target: Path, payload: bytes, mode: int = 0o600) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".settings-sync-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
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
        _atomic_write_bytes(target, payload, mode)
        if file_sigs is not None:
            file_sigs[relative] = sig
        if known_dest is not None:
            known_dest.add(relative)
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


def restore_state(state_root, home_root, db_sigs=None, file_sigs=None, known_dest=None):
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
        if known_dest is not None:
            known_dest.add(relative)
        file_count += 1

    return db_count, file_count


def backup_state(home_root, state_root, db_sigs=None, file_sigs=None, known_dest=None, force=False):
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
        if not force and db_sigs.get(relative) == sig_before:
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
        if not force and file_sigs.get(relative) == sig:
            continue
        mode = 0o700 if st.st_mode & stat.S_IXUSR else 0o600
        try:
            _atomic_copy_file(source, target, mode)
            file_sigs[relative] = sig
            if known_dest is not None:
                known_dest.add(relative)
            file_saved += 1
        except OSError as error:
            print("State file backup failed:", type(error).__name__, flush=True)

    # Prune deleted files only inside state directories currently present in home.
    # Avoid walking NFS on every steady-state tick when known_dest is tracked in memory.
    if known_dest is None or force:
        persisted_files, _ = _state_regular_files(state_root)
        if known_dest is not None:
            known_dest.clear()
            known_dest.update(persisted_files)
    else:
        persisted_files = set(known_dest)

    for relative in persisted_files - current_files:
        if any(relative.is_relative_to(d) for d in existing_dirs):
            (state_root / relative).unlink(missing_ok=True)
            file_sigs.pop(relative, None)
            if known_dest is not None:
                known_dest.discard(relative)

    return db_saved, file_saved


# ---------------------------------------------------------------------------
# Git-aware workspace persistence (local NVMe execution <-> selective NFS sync)
# ---------------------------------------------------------------------------


def _run_cmd(args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
    )


def _rsync_dir(source: Path, destination: Path, delete: bool = True, excludes: tuple[str, ...] = ()) -> None:
    destination.mkdir(mode=0o755, parents=True, exist_ok=True)
    cmd = ["rsync", "-a", "--no-owner", "--no-group"]
    if delete:
        cmd.append("--delete")
    for pattern in excludes:
        cmd.extend(["--exclude", pattern])
    cmd.extend([f"{source}/", f"{destination}/"])
    _run_cmd(cmd, check=True)


def _git_dir_fingerprint(git_dir: Path) -> tuple:
    """Fast local NVMe fingerprint of a .git directory to skip unchanged NFS rsyncs."""
    entries = []
    # Key files that change on commits, checkouts, staging, config, or rebases.
    for name in ("HEAD", "index", "packed-refs", "config", "FETCH_HEAD", "ORIG_HEAD"):
        p = git_dir / name
        try:
            st = p.stat()
            entries.append((name, st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            pass
    # Walk small metadata trees (refs, worktrees metadata, objects/pack) and objects/ top dirs.
    for sub in ("refs", "worktrees", "objects/pack", "info"):
        base = git_dir / sub
        if not base.is_dir():
            continue
        for parent, dirs, files in os.walk(base, followlinks=False):
            dirs.sort()
            files.sort()
            parent_path = Path(parent)
            for fname in files:
                if fname.endswith(".lock"):
                    continue
                fp = parent_path / fname
                try:
                    st = fp.stat()
                    entries.append((str(fp.relative_to(git_dir)), st.st_size, st.st_mtime_ns))
                except FileNotFoundError:
                    pass
    objects_dir = git_dir / "objects"
    if objects_dir.is_dir():
        try:
            for entry in sorted(os.scandir(objects_dir), key=lambda e: e.name):
                if entry.name in ("pack", "info"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    entries.append((f"objects/{entry.name}", st.st_mtime_ns))
                except FileNotFoundError:
                    pass
        except OSError:
            pass
    return tuple(entries)


def _find_env_files(work_tree: Path) -> set[str]:
    """Find non-example .env* files while pruning heavy build/dependency directories."""
    found = set()
    root_depth = len(work_tree.parts)
    for parent, dirs, files in os.walk(work_tree, followlinks=False):
        parent_path = Path(parent)
        depth = len(parent_path.parts) - root_depth
        if depth >= ENV_SCAN_MAX_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = [
                d for d in dirs
                if d not in WORKSPACE_IGNORED_DIRS and not (parent_path / d).is_symlink()
            ]
        for fname in files:
            if (fname == ".env" or fname.startswith(".env.")) and fname not in ENV_EXAMPLE_NAMES:
                fp = parent_path / fname
                if not fp.is_symlink() and fp.is_file():
                    found.add(fp.relative_to(work_tree).as_posix())
    return found


def _collect_git_overlay(work_tree: Path, git_dir: Path | None = None) -> tuple[dict[str, tuple], list[str]]:
    """Collect working-tree delta relative to the git index plus .env* files.

    Returns (files_meta, deleted_paths) where files_meta maps posix relpath to:
      ("file", size, mtime_ns, mode) or ("symlink", link_target)
    """
    cmd = ["git", "--no-optional-locks", "-c", "safe.directory=*"]
    if git_dir is not None:
        cmd.extend(["--git-dir", str(git_dir), "--work-tree", str(work_tree)])
    else:
        cmd.extend(["-C", str(work_tree)])
    cmd.extend(["status", "--porcelain=v1", "-z", "-uall"])

    proc = _run_cmd(cmd, check=False)
    overlay_paths = set()
    deleted_paths = set()
    if proc.returncode == 0:
        tokens = proc.stdout.split(b"\0")
        idx = 0
        while idx < len(tokens):
            raw = tokens[idx]
            idx += 1
            if not raw or len(raw) < 4:
                continue
            status = raw[:2].decode("utf-8", errors="replace")
            rel = raw[3:].decode("utf-8", errors="surrogateescape")
            x, y = status[0], status[1]
            # Renames/copies emit an additional NUL-terminated original path token.
            if x in ("R", "C"):
                idx += 1
            unmerged = status in ("DD", "AU", "UD", "UA", "DU", "AA", "UU")
            if status == "??" or y in ("M", "T") or unmerged:
                overlay_paths.add(rel)
            elif y == "D":
                deleted_paths.add(rel)

    # Always preserve .env* configuration files (usually gitignored).
    overlay_paths.update(_find_env_files(work_tree))

    files_meta: dict[str, tuple] = {}
    for rel in sorted(overlay_paths):
        full = work_tree / rel
        try:
            st = full.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            try:
                files_meta[rel] = ("symlink", os.readlink(full))
            except OSError:
                continue
        elif stat.S_ISREG(st.st_mode):
            files_meta[rel] = ("file", st.st_size, st.st_mtime_ns, stat.S_IMODE(st.st_mode))

    return files_meta, sorted(deleted_paths)


def _sync_overlay_to_nfs(work_tree: Path, overlay_dest: Path, files_meta: dict[str, tuple], deleted: list[str]) -> None:
    files_dir = overlay_dest / "files"
    if not files_meta and not deleted:
        if overlay_dest.exists():
            shutil.rmtree(overlay_dest, ignore_errors=True)
        return

    overlay_dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    files_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    symlinks = {}
    modes = {}
    kept_files = set()
    for rel, meta in files_meta.items():
        if meta[0] == "symlink":
            symlinks[rel] = meta[1]
            continue
        _, _size, _mtime_ns, mode = meta
        kept_files.add(rel)
        modes[rel] = mode
        src = work_tree / rel
        dst = files_dir / rel
        if src.is_file() and not src.is_symlink():
            _atomic_copy_file(src, dst, mode & 0o777 or 0o600)

    # Remove stale files from overlay_dest/files.
    for parent, dirs, files in os.walk(files_dir, topdown=False, followlinks=False):
        parent_path = Path(parent)
        for fname in files:
            fp = parent_path / fname
            rel = fp.relative_to(files_dir).as_posix()
            if rel not in kept_files:
                fp.unlink(missing_ok=True)
        if parent_path != files_dir:
            try:
                parent_path.rmdir()
            except OSError:
                pass

    manifest = {
        "files": sorted(kept_files),
        "modes": modes,
        "symlinks": symlinks,
        "deleted": deleted,
    }
    _atomic_write_bytes(overlay_dest / "manifest.json", (json.dumps(manifest, sort_keys=True) + "\n").encode("utf-8"))


def _apply_overlay_from_nfs(overlay_src: Path, work_tree: Path) -> int:
    manifest_path = overlay_src / "manifest.json"
    if not manifest_path.is_file():
        return 0
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0

    applied = 0
    files_dir = overlay_src / "files"
    modes = manifest.get("modes", {})
    for rel in manifest.get("deleted", []):
        target = work_tree / rel
        target.unlink(missing_ok=True)
        applied += 1

    for rel in manifest.get("files", []):
        src = files_dir / rel
        dst = work_tree / rel
        if not src.is_file():
            continue
        mode = int(modes.get(rel, 0o644))
        dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        if dst.is_symlink():
            dst.unlink(missing_ok=True)
        _atomic_copy_file(src, dst, mode)
        applied += 1

    for rel, link_target in manifest.get("symlinks", {}).items():
        dst = work_tree / rel
        dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        if dst.exists() or dst.is_symlink():
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
            else:
                dst.unlink(missing_ok=True)
        os.symlink(link_target, dst)
        applied += 1

    return applied


def _checkout_worktree_from_local_git(work_tree: Path) -> None:
    """Materialize tracked files from the local NVMe .git index/objects."""
    _run_cmd(
        ["git", "-c", "safe.directory=*", "-C", str(work_tree), "checkout-index", "-a", "-f"],
        check=False,
    )
    _run_cmd(
        ["git", "-c", "safe.directory=*", "-C", str(work_tree), "update-index", "-q", "--refresh"],
        check=False,
    )


def _parse_worktree_gitfile(git_file: Path) -> Path | None:
    try:
        text = git_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    raw = text[len("gitdir:"):].strip()
    return Path(raw)


def _misc_dir_fingerprint(entry: Path) -> tuple:
    if entry.is_file() and not entry.is_symlink():
        st = entry.stat()
        return (("file", st.st_size, st.st_mtime_ns),)
    items = []
    for parent, dirs, files in os.walk(entry, followlinks=False):
        parent_path = Path(parent)
        dirs[:] = sorted(d for d in dirs if d not in WORKSPACE_IGNORED_DIRS and not (parent_path / d).is_symlink())
        for fname in sorted(files):
            fp = parent_path / fname
            try:
                st = fp.lstat()
                items.append((str(fp.relative_to(entry)), st.st_size, st.st_mtime_ns))
            except FileNotFoundError:
                pass
    return tuple(items)


def _discover_active_worktrees(home_root: Path) -> list[dict]:
    """Return active git worktrees under <home>/.t3/worktrees."""
    wt_root = home_root / ".t3/worktrees"
    projects_root = home_root / "Projects"
    active = []
    if not wt_root.is_dir():
        return active
    for repo_dir in sorted(wt_root.iterdir()):
        if not repo_dir.is_dir() or repo_dir.is_symlink() or repo_dir.name.startswith("."):
            continue
        for wt_dir in sorted(repo_dir.iterdir()):
            if not wt_dir.is_dir() or wt_dir.is_symlink():
                continue
            git_file = wt_dir / ".git"
            if not git_file.is_file():
                continue
            gitdir = _parse_worktree_gitfile(git_file)
            if gitdir is None:
                continue
            # Expected: .../Projects/<repo>/.git/worktrees/<git_name>
            git_name = gitdir.name
            repo_name = repo_dir.name
            if not (projects_root / repo_name / ".git" / "worktrees" / git_name).is_dir():
                # Fallback: derive repo name from gitdir path (..../<repo>/.git/worktrees/<git_name>).
                parts = gitdir.parts
                if len(parts) >= 4 and parts[-2] == "worktrees" and parts[-3] == ".git":
                    repo_name = parts[-4]
                if not (projects_root / repo_name / ".git" / "worktrees" / git_name).is_dir():
                    continue
            active.append({
                "repo": repo_name,
                "git_name": git_name,
                "relpath": wt_dir.relative_to(wt_root).as_posix(),
            })
    return active


def backup_workspace(home_root, sync_root, cache=None, force=False) -> tuple[int, int]:
    """Sync local NVMe Projects and worktree overlays selectively to NFS.

    Returns (repos_synced, overlays_synced).
    """
    home_root, sync_root = Path(home_root), Path(sync_root)
    if cache is None:
        cache = {}
    git_sigs: dict = cache.setdefault("git_sigs", {})
    overlay_sigs: dict = cache.setdefault("overlay_sigs", {})
    misc_sigs: dict = cache.setdefault("misc_sigs", {})

    projects_root = home_root / "Projects"
    wt_root = home_root / ".t3/worktrees"
    if not projects_root.is_dir():
        return 0, 0

    sync_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    projects_dest = sync_root / "projects"
    projects_overlay_dest = sync_root / "projects-overlay"
    worktrees_overlay_dest = sync_root / "worktrees-overlay"
    misc_dest = sync_root / "projects-misc"

    repos_synced = 0
    overlays_synced = 0
    current_repos = set()
    current_misc = set()

    for entry in sorted(projects_root.iterdir()):
        if entry.is_symlink() or entry.name.startswith("."):
            continue
        if entry.is_dir() and (entry / ".git").is_dir():
            repo_name = entry.name
            current_repos.add(repo_name)
            git_dir = entry / ".git"
            sig = _git_dir_fingerprint(git_dir)
            if force or git_sigs.get(repo_name) != sig:
                _rsync_dir(git_dir, projects_dest / repo_name / ".git", delete=True, excludes=("*.lock",))
                git_sigs[repo_name] = sig
                repos_synced += 1

            files_meta, deleted = _collect_git_overlay(entry)
            ov_key = ("project", repo_name)
            ov_sig = (tuple(sorted(files_meta.items())), tuple(deleted))
            if force or overlay_sigs.get(ov_key) != ov_sig:
                _sync_overlay_to_nfs(entry, projects_overlay_dest / repo_name, files_meta, deleted)
                overlay_sigs[ov_key] = ov_sig
                overlays_synced += 1
        else:
            name = entry.name
            current_misc.add(name)
            sig = _misc_dir_fingerprint(entry)
            if force or misc_sigs.get(name) != sig:
                misc_dest.mkdir(mode=0o700, parents=True, exist_ok=True)
                if entry.is_dir():
                    _rsync_dir(entry, misc_dest / name, delete=True, excludes=tuple(WORKSPACE_IGNORED_DIRS))
                elif entry.is_file():
                    _atomic_copy_file(entry, misc_dest / name, stat.S_IMODE(entry.stat().st_mode) or 0o600)
                misc_sigs[name] = sig
                repos_synced += 1

    # Sync active worktree overlays and manifest.
    active_worktrees = _discover_active_worktrees(home_root)
    active_relpaths = set()
    for wt in active_worktrees:
        relpath = wt["relpath"]
        active_relpaths.add(relpath)
        wt_path = wt_root / relpath
        files_meta, deleted = _collect_git_overlay(wt_path)
        ov_key = ("worktree", relpath)
        ov_sig = (tuple(sorted(files_meta.items())), tuple(deleted))
        if force or overlay_sigs.get(ov_key) != ov_sig:
            _sync_overlay_to_nfs(wt_path, worktrees_overlay_dest / relpath, files_meta, deleted)
            overlay_sigs[ov_key] = ov_sig
            overlays_synced += 1

    manifest_payload = (json.dumps({"worktrees": active_worktrees}, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if force or cache.get("worktrees_manifest") != manifest_payload:
        _atomic_write_bytes(sync_root / "worktrees.json", manifest_payload)
        cache["worktrees_manifest"] = manifest_payload

    # Prune deleted repos and worktree overlays from NFS when known sets shrink.
    if projects_dest.is_dir():
        for existing in list(projects_dest.iterdir()):
            if existing.name not in current_repos:
                shutil.rmtree(existing, ignore_errors=True)
                shutil.rmtree(projects_overlay_dest / existing.name, ignore_errors=True)
                git_sigs.pop(existing.name, None)
                overlay_sigs.pop(("project", existing.name), None)

    if misc_dest.is_dir():
        for existing in list(misc_dest.iterdir()):
            if existing.name not in current_misc:
                if existing.is_dir():
                    shutil.rmtree(existing, ignore_errors=True)
                else:
                    existing.unlink(missing_ok=True)
                misc_sigs.pop(existing.name, None)

    known_wt_keys = {k[1] for k in list(overlay_sigs) if k[0] == "worktree"}
    for stale_rel in known_wt_keys - active_relpaths:
        shutil.rmtree(worktrees_overlay_dest / stale_rel, ignore_errors=True)
        overlay_sigs.pop(("worktree", stale_rel), None)

    migrated_marker = sync_root / ".migrated"
    if not migrated_marker.is_file():
        migrated_marker.touch(mode=0o600)

    return repos_synced, overlays_synced


def _copy_legacy_overlay_into_local(legacy_tree: Path, local_git_dir: Path, local_tree: Path) -> int:
    """Copy only dirty/untracked/deleted files and .env* from a legacy NFS checkout into local NVMe."""
    files_meta, deleted = _collect_git_overlay(legacy_tree, git_dir=local_git_dir)
    applied = 0
    for rel in deleted:
        (local_tree / rel).unlink(missing_ok=True)
        applied += 1
    for rel, meta in files_meta.items():
        dst = local_tree / rel
        dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        if meta[0] == "symlink":
            if dst.exists() or dst.is_symlink():
                dst.unlink(missing_ok=True)
            os.symlink(meta[1], dst)
            applied += 1
        else:
            src = legacy_tree / rel
            if src.is_file() and not src.is_symlink():
                if dst.is_symlink():
                    dst.unlink(missing_ok=True)
                _atomic_copy_file(src, dst, meta[3] or 0o644)
                applied += 1
    return applied


def _restore_single_worktree(
    projects_root: Path,
    wt_root: Path,
    repo_name: str,
    git_name: str,
    relpath: str,
    overlay_src: Path | None = None,
    legacy_wt_path: Path | None = None,
) -> bool:
    local_wt_gitdir = projects_root / repo_name / ".git" / "worktrees" / git_name
    if not local_wt_gitdir.is_dir():
        return False
    target_dir = wt_root / relpath
    target_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    git_file = target_dir / ".git"
    git_file.write_text(f"gitdir: {local_wt_gitdir}\n", encoding="utf-8")
    (local_wt_gitdir / "gitdir").write_text(f"{git_file}\n", encoding="utf-8")
    _checkout_worktree_from_local_git(target_dir)
    if overlay_src is not None and overlay_src.is_dir():
        _apply_overlay_from_nfs(overlay_src, target_dir)
    elif legacy_wt_path is not None and legacy_wt_path.is_dir():
        _copy_legacy_overlay_into_local(legacy_wt_path, local_wt_gitdir, target_dir)
    return True


def _seed_workspace_cache(home_root: Path, sync_root: Path, cache: dict) -> None:
    git_sigs: dict = cache.setdefault("git_sigs", {})
    overlay_sigs: dict = cache.setdefault("overlay_sigs", {})
    misc_sigs: dict = cache.setdefault("misc_sigs", {})
    projects_root = home_root / "Projects"
    wt_root = home_root / ".t3/worktrees"
    if projects_root.is_dir():
        for entry in sorted(projects_root.iterdir()):
            if entry.is_symlink() or entry.name.startswith("."):
                continue
            if entry.is_dir() and (entry / ".git").is_dir():
                git_sigs[entry.name] = _git_dir_fingerprint(entry / ".git")
                files_meta, deleted = _collect_git_overlay(entry)
                overlay_sigs[("project", entry.name)] = (tuple(sorted(files_meta.items())), tuple(deleted))
            else:
                misc_sigs[entry.name] = _misc_dir_fingerprint(entry)
    active = _discover_active_worktrees(home_root)
    for wt in active:
        relpath = wt["relpath"]
        files_meta, deleted = _collect_git_overlay(wt_root / relpath)
        overlay_sigs[("worktree", relpath)] = (tuple(sorted(files_meta.items())), tuple(deleted))
    manifest_file = sync_root / "worktrees.json"
    if manifest_file.is_file():
        cache["worktrees_manifest"] = manifest_file.read_bytes()


def restore_workspace(sync_root, home_root, legacy_workspace=None, cache=None) -> tuple[int, int]:
    """Restore git repositories and worktrees onto local NVMe.

    Performs an automatic one-time migration from legacy NFS /workspace/{projects,worktrees}
    if sync_root has not been initialized yet, without copying gitignored build artifacts.
    Returns (repos_restored, worktrees_restored).
    """
    sync_root, home_root = Path(sync_root), Path(home_root)
    if cache is None:
        cache = {}
    projects_root = home_root / "Projects"
    wt_root = home_root / ".t3/worktrees"
    projects_root.mkdir(mode=0o755, parents=True, exist_ok=True)
    wt_root.mkdir(mode=0o755, parents=True, exist_ok=True)

    migrated = (sync_root / ".migrated").is_file()
    if migrated or (sync_root / "projects").is_dir():
        repos_restored = 0
        projects_src = sync_root / "projects"
        projects_overlay_src = sync_root / "projects-overlay"
        worktrees_overlay_src = sync_root / "worktrees-overlay"
        misc_src = sync_root / "projects-misc"

        if projects_src.is_dir():
            for repo_dir in sorted(projects_src.iterdir()):
                src_git = repo_dir / ".git"
                if not src_git.is_dir():
                    continue
                target_repo = projects_root / repo_dir.name
                _rsync_dir(src_git, target_repo / ".git", delete=False, excludes=("*.lock",))
                _checkout_worktree_from_local_git(target_repo)
                _apply_overlay_from_nfs(projects_overlay_src / repo_dir.name, target_repo)
                repos_restored += 1

        if misc_src.is_dir():
            for entry in sorted(misc_src.iterdir()):
                if entry.is_dir():
                    _rsync_dir(entry, projects_root / entry.name, delete=False)
                elif entry.is_file():
                    _atomic_copy_file(entry, projects_root / entry.name, stat.S_IMODE(entry.stat().st_mode) or 0o644)

        worktrees_spec = []
        manifest_file = sync_root / "worktrees.json"
        if manifest_file.is_file():
            try:
                worktrees_spec = json.loads(manifest_file.read_text(encoding="utf-8")).get("worktrees", [])
            except (OSError, json.JSONDecodeError):
                worktrees_spec = []

        worktrees_restored = 0
        if worktrees_spec:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [
                    pool.submit(
                        _restore_single_worktree,
                        projects_root,
                        wt_root,
                        wt["repo"],
                        wt["git_name"],
                        wt["relpath"],
                        worktrees_overlay_src / wt["relpath"],
                        None,
                    )
                    for wt in worktrees_spec
                ]
                worktrees_restored = sum(1 for fut in futures if fut.result())

        _seed_workspace_cache(home_root, sync_root, cache)
        return repos_restored, worktrees_restored

    # One-time migration from legacy NFS /workspace/projects and /workspace/worktrees.
    if legacy_workspace is None:
        return 0, 0
    legacy_root = Path(legacy_workspace)
    legacy_projects = legacy_root / "projects"
    legacy_worktrees = legacy_root / "worktrees"
    if not legacy_projects.is_dir():
        return 0, 0

    print("Migrating legacy NFS workspace into local NVMe + selective sync...", flush=True)
    repos_restored = 0
    for entry in sorted(legacy_projects.iterdir()):
        if entry.is_symlink() or entry.name.startswith("."):
            continue
        if entry.is_dir() and (entry / ".git").is_dir():
            target_repo = projects_root / entry.name
            _rsync_dir(entry / ".git", target_repo / ".git", delete=False, excludes=("*.lock",))
            _checkout_worktree_from_local_git(target_repo)
            _copy_legacy_overlay_into_local(entry, target_repo / ".git", target_repo)
            repos_restored += 1
        elif entry.is_dir():
            _rsync_dir(entry, projects_root / entry.name, delete=False, excludes=tuple(WORKSPACE_IGNORED_DIRS))
        elif entry.is_file():
            _atomic_copy_file(entry, projects_root / entry.name, stat.S_IMODE(entry.stat().st_mode) or 0o644)

    legacy_wt_tasks = []
    if legacy_worktrees.is_dir():
        for repo_dir in sorted(legacy_worktrees.iterdir()):
            if not repo_dir.is_dir() or repo_dir.is_symlink() or repo_dir.name.startswith("."):
                continue
            for wt_dir in sorted(repo_dir.iterdir()):
                if not wt_dir.is_dir() or wt_dir.is_symlink():
                    continue
                git_file = wt_dir / ".git"
                if not git_file.is_file():
                    continue
                gitdir = _parse_worktree_gitfile(git_file)
                if gitdir is None:
                    continue
                git_name = gitdir.name
                repo_name = repo_dir.name
                if not (projects_root / repo_name / ".git" / "worktrees" / git_name).is_dir():
                    parts = gitdir.parts
                    if len(parts) >= 4 and parts[-2] == "worktrees" and parts[-3] == ".git":
                        repo_name = parts[-4]
                if not (projects_root / repo_name / ".git" / "worktrees" / git_name).is_dir():
                    continue
                relpath = wt_dir.relative_to(legacy_worktrees).as_posix()
                legacy_wt_tasks.append((repo_name, git_name, relpath, wt_dir))

    worktrees_restored = 0
    if legacy_wt_tasks:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [
                pool.submit(
                    _restore_single_worktree,
                    projects_root,
                    wt_root,
                    repo_name,
                    git_name,
                    relpath,
                    None,
                    wt_dir,
                )
                for repo_name, git_name, relpath, wt_dir in legacy_wt_tasks
            ]
            worktrees_restored = sum(1 for fut in futures if fut.result())

    # Persist the newly migrated clean workspace snapshot immediately so future boots are fast.
    backup_workspace(home_root, sync_root, cache, force=True)
    return repos_restored, worktrees_restored


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("snapshot", "restore", "watch"))
    parser.add_argument("--home", type=Path, default=Path("/home/coder"))
    parser.add_argument("--persist", type=Path, default=Path("/settings"))
    parser.add_argument("--state", type=Path, default=None)
    parser.add_argument("--workspace-sync", type=Path, default=None)
    parser.add_argument("--legacy-workspace", type=Path, default=None)
    parser.add_argument("--ensure-dir", type=Path, action="append", default=[])
    parser.add_argument("--interval", type=float, default=30)
    parser.add_argument("--state-interval", type=float, default=300)
    parser.add_argument("--workspace-interval", type=float, default=300)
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
    known_state_dest = set()
    workspace_cache = {}

    if args.action == "snapshot":
        print("Configuration files saved:", sync_configs(args.home, args.persist, force=True), flush=True)
        if args.state is not None:
            dbs, files = backup_state(args.home, args.state, db_sigs, file_sigs, known_state_dest, force=True)
            print("State snapshots saved (dbs, files):", dbs, files, flush=True)
        if args.workspace_sync is not None:
            repos, overlays = backup_workspace(args.home, args.workspace_sync, workspace_cache, force=True)
            print("Workspace snapshots saved (repos, overlays):", repos, overlays, flush=True)
        return

    t0 = time.monotonic()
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
        dbs, files = restore_state(args.state, args.home, db_sigs, file_sigs, known_state_dest)
        print("State snapshots restored (dbs, files):", dbs, files, flush=True)
    if args.workspace_sync is not None:
        prev_umask = os.umask(0o022)
        try:
            repos, worktrees = restore_workspace(
                args.workspace_sync, args.home, legacy_workspace=args.legacy_workspace, cache=workspace_cache
            )
        finally:
            os.umask(prev_umask)
        print(
            f"Workspace restored (repos, worktrees): {repos} {worktrees} in {time.monotonic() - t0:.1f}s",
            flush=True,
        )
    if args.action == "restore":
        return

    (args.home / ".config-sync-ready").touch(mode=0o600)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    last_state_sync = time.monotonic()
    last_workspace_sync = time.monotonic()

    while not stopped.wait(args.interval):
        try:
            sync_configs(args.home, args.persist, config_sigs, known_persist)
        except OSError as error:
            print("Configuration sync failed:", type(error).__name__, flush=True)
        now = time.monotonic()
        if args.state is not None and (now - last_state_sync) >= args.state_interval:
            try:
                backup_state(args.home, args.state, db_sigs, file_sigs, known_state_dest)
                last_state_sync = time.monotonic()
            except OSError as error:
                print("State sync failed:", type(error).__name__, flush=True)
        if args.workspace_sync is not None and (time.monotonic() - last_workspace_sync) >= args.workspace_interval:
            try:
                backup_workspace(args.home, args.workspace_sync, workspace_cache)
                last_workspace_sync = time.monotonic()
            except (OSError, subprocess.SubprocessError) as error:
                print("Workspace sync failed:", type(error).__name__, flush=True)

    print("Final configuration files saved:", sync_configs(args.home, args.persist, config_sigs, known_persist), flush=True)
    if args.state is not None:
        dbs, files = backup_state(args.home, args.state, db_sigs, file_sigs, known_state_dest)
        print("Final state snapshots saved (dbs, files):", dbs, files, flush=True)
    if args.workspace_sync is not None:
        repos, overlays = backup_workspace(args.home, args.workspace_sync, workspace_cache)
        print("Final workspace snapshots saved (repos, overlays):", repos, overlays, flush=True)


if __name__ == "__main__":
    main()
