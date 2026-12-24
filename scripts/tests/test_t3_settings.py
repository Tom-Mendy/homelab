"""Configuration-only persistence must never snapshot projects or runtimes."""
import importlib.util
import pathlib
import tempfile
import unittest

HELPER = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/gitops/apps/t3code/files/settings-sync.py"


class SettingsTests(unittest.TestCase):
    def test_only_allowlisted_configuration_is_copied(self):
        self.assertTrue(HELPER.is_file(), "configuration-only persistence helper is missing")
        spec = importlib.util.spec_from_file_location("settings_sync", HELPER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            home, persist = root / "home", root / "persist"
            files = {
                ".codex/config.toml": "model='test'",
                ".codex/auth.json": '{"test_fixture":true}',
                ".t3/userdata/settings.json": "{}",
                ".t3/caches/antigravity.json": '{"status":"ready","auth":{"status":"authenticated"}}',
                ".t3/caches/.tmp-antigravity.json": '{"excluded":"hidden-temp"}',
                ".t3/caches/npm/pkg/meta.json": '{"excluded":"npm-cache"}',
                ".t3/caches/pull-requests/pr-v2.json": '{"excluded":"pr-cache"}',
                ".t3/userdata/secrets/cloud-cli-oauth-token.bin": "oauth-secret",
                ".t3/userdata/secrets/cloud-health-jti-abc.bin": "excluded-health-nonce",
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/acp_token.json": '{"token":"test"}',
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/antigravity-oauth-token": '{"auth_method":"consumer"}',
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/builtin/keep.txt": "excluded-builtin",
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/brain/artifact.md": "excluded-brain",
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/conversations/chat.pb": "excluded-chat",
                ".gemini/config/mcp_config.json": '{"mcpServers":{}}',
                ".gemini/antigravity-cli/settings.json": '{"model":"Gemini 4 Neon (Medium)"}',
                ".agents/skills/cloudflare/SKILL.md": "# Cloudflare",
                ".config/opencode/opencode.json": "{}",
                ".config/gh/hosts.yml": "github.com: {user: test}",
                ".config/gh/config.yml": "git_protocol: https",
                ".gitconfig": "[credential \"https://github.com\"]\n\thelper = !gh auth git-credential\n",
                ".ssh/known_hosts": "github.com ssh-ed25519 test-fixture",
                ".ssh/config": "Host github.com\n  IdentityFile ~/.ssh/id_ed25519\n",
                ".ssh/id_ed25519": "private-key-fixture",
                ".ssh/id_ed25519.pub": "ssh-ed25519 AAAATEST t3code-pod@homelab",
                ".ssh/other_unlisted_key": "excluded-key-fixture",
                ".codex/state_5.sqlite": "not-a-real-database",
                ".t3/userdata/statev2.sqlite": "not-a-real-database",
                ".config/opencode/node_modules/dependency/index.js": "dependency",
                ".t3/runtime/bin/t3": "runtime",
                "projects/demo/main.py": "project",
            }
            for name, content in files.items():
                path = home / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            module.sync_configs(home, persist)
            copied = {str(p.relative_to(persist)) for p in persist.rglob("*") if p.is_file()}
            allowed = {
                ".codex/config.toml", ".codex/auth.json", ".t3/userdata/settings.json",
                ".t3/caches/antigravity.json",
                ".t3/userdata/secrets/cloud-cli-oauth-token.bin",
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/acp_token.json",
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/antigravity-oauth-token",
                ".gemini/config/mcp_config.json", ".gemini/antigravity-cli/settings.json",
                ".agents/skills/cloudflare/SKILL.md",
                ".config/opencode/opencode.json", ".config/gh/hosts.yml",
                ".config/gh/config.yml", ".gitconfig",
                ".ssh/known_hosts", ".ssh/config", ".ssh/id_ed25519", ".ssh/id_ed25519.pub",
            }
            self.assertEqual(copied, allowed)
            # Model an application's atomic replacement, not an in-place write.
            replacement = home / ".codex/config.new"
            replacement.write_text("model='changed'")
            replacement.replace(home / ".codex/config.toml")
            module.sync_configs(home, persist)
            self.assertEqual((persist / ".codex/config.toml").read_text(), "model='changed'")
            # Logout/removal must not resurrect an old credential at next boot.
            (home / ".codex/auth.json").unlink()
            module.sync_configs(home, persist)
            self.assertFalse((persist / ".codex/auth.json").exists())
            restored = root / "fresh-home"
            module.sync_configs(persist, restored)
            self.assertEqual((restored / ".codex/config.toml").read_text(), "model='changed'")
            self.assertFalse((restored / "projects").exists())
            for name in (".config/gh/hosts.yml", ".config/gh/config.yml", ".gitconfig", ".ssh/known_hosts", ".ssh/id_ed25519", ".ssh/config"):
                self.assertEqual((restored / name).read_text(), files[name])
                self.assertEqual((restored / name).stat().st_mode & 0o777, 0o600)
            self.assertFalse((restored / ".ssh/other_unlisted_key").exists())
            self.assertFalse((restored / ".t3/userdata/providers/antigravity/hash/antigravity-acp/brain").exists())
            # GitHub logout must also remove saved credentials.
            (home / ".config/gh/hosts.yml").unlink()
            module.sync_configs(home, persist)
            self.assertFalse((persist / ".config/gh/hosts.yml").exists())

    def test_state_sqlite_wal_and_conversations_roundtrip(self):
        import sqlite3

        spec = importlib.util.spec_from_file_location("settings_sync", HELPER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            home, state, restored = root / "home", root / "state", root / "fresh-home"

            # Create a live WAL-mode SQLite database with active uncheckpointed writes.
            db_path = home / ".t3/userdata/statev2.sqlite"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path))
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT)")
            conn.execute("INSERT INTO threads VALUES ('t1', 'Keep my work')")
            conn.commit()
            self.assertTrue(pathlib.Path(f"{db_path}-wal").exists())

            # Create thread attachments, Antigravity conversations/brain, and Codex sessions.
            state_files = {
                ".t3/userdata/attachments/img.png": "png-bytes",
                ".t3/userdata/providers/antigravity/abc/antigravity-acp/conversations/c1.pb": "conv-1",
                ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/c1/plan.md": "# Plan",
                ".codex/sessions/2026/s1.jsonl": '{"type":"session"}\n',
                ".codex/session_index.jsonl": '{"id":"s1"}\n',
            }
            for rel, content in state_files.items():
                p = home / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            # Ephemeral tool output dumps under .system_generated and scratch must be excluded.
            for excluded_rel in (
                ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/c1/.system_generated/tasks/t1.log",
                ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/c1/.system_generated/steps/1/output.txt",
                ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/c1/scratch/tmp.diff",
            ):
                p = home / excluded_rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("ephemeral-dump")

            db_sigs, file_sigs, known_dest = {}, {}, set()
            dbs, files = module.backup_state(home, state, db_sigs, file_sigs, known_dest)
            self.assertEqual(dbs, 1)
            self.assertEqual(files, len(state_files))
            self.assertFalse(
                (state / ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/c1/.system_generated").exists()
            )
            self.assertFalse(
                (state / ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/c1/scratch").exists()
            )

            # Unchanged DB and files are skipped on subsequent ticks.
            dbs2, files2 = module.backup_state(home, state, db_sigs, file_sigs, known_dest)
            self.assertEqual((dbs2, files2), (0, 0))

            # New WAL writes are captured on the next tick.
            conn.execute("INSERT INTO threads VALUES ('t2', 'Second thread')")
            conn.commit()
            dbs3, _ = module.backup_state(home, state, db_sigs, file_sigs, known_dest)
            self.assertEqual(dbs3, 1)
            conn.close()

            # Restore into a completely fresh ephemeral home.
            r_dbs, r_files = module.restore_state(state, restored)
            self.assertEqual(r_dbs, 1)
            self.assertEqual(r_files, len(state_files))
            self.assertFalse(pathlib.Path(f"{restored / '.t3/userdata/statev2.sqlite'}-wal").exists())

            verify_conn = sqlite3.connect(str(restored / ".t3/userdata/statev2.sqlite"))
            rows = verify_conn.execute("SELECT id, title FROM threads ORDER BY id").fetchall()
            verify_conn.close()
            self.assertEqual(rows, [("t1", "Keep my work"), ("t2", "Second thread")])
            for rel, content in state_files.items():
                self.assertEqual((restored / rel).read_text(), content)

    def _init_sample_repo(self, repo_path: pathlib.Path) -> None:
        import subprocess

        def git(*args):
            subprocess.run(
                ["git", "-C", str(repo_path), *args],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

        repo_path.mkdir(parents=True, exist_ok=True)
        git("init", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.com")
        (repo_path / ".gitignore").write_text("node_modules/\ndist/\n.env\n.env.local\n")
        (repo_path / "src").mkdir()
        (repo_path / "src/app.ts").write_text("export const v = 1;\n")
        (repo_path / "src/delete-me.ts").write_text("bye\n")
        (repo_path / "run.sh").write_text("#!/bin/sh\necho ok\n")
        (repo_path / "run.sh").chmod(0o755)
        git("add", ".")
        git("commit", "-m", "initial")

    def test_workspace_selective_sync_excludes_gitignored_and_preserves_worktrees(self):
        import subprocess

        spec = importlib.util.spec_from_file_location("settings_sync", HELPER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            home = root / "home"
            sync_root = root / "nfs/workspace-sync"
            restored = root / "fresh-home"

            repo = home / "Projects/demo"
            self._init_sample_repo(repo)
            # Create dirty working-tree state, staged change, deleted file, untracked file, .env, and gitignored junk.
            (repo / "src/app.ts").write_text("export const v = 2;\n")
            (repo / "src/staged.ts").write_text("export const s = 1;\n")
            subprocess.run(["git", "-C", str(repo), "add", "src/staged.ts"], check=True)
            (repo / "src/delete-me.ts").unlink()
            (repo / "src/untracked.ts").write_text("export const u = 1;\n")
            (repo / ".env").write_text("SECRET=keep-me\n")
            (repo / "node_modules/pkg").mkdir(parents=True)
            (repo / "node_modules/pkg/index.js").write_text("heavy-dep\n")
            (repo / "dist").mkdir()
            (repo / "dist/bundle.js").write_text("compiled\n")

            # Add two worktrees: one clean, one dirty with .env and node_modules.
            wt_clean = home / ".t3/worktrees/demo/wt-clean"
            wt_dirty = home / ".t3/worktrees/demo/wt-dirty"
            wt_clean.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "feat-clean", str(wt_clean)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "feat-dirty", str(wt_dirty)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            (wt_dirty / "src/app.ts").write_text("export const v = 99;\n")
            (wt_dirty / "notes.md").write_text("untracked worktree note\n")
            (wt_dirty / ".env").write_text("WT_SECRET=42\n")
            (wt_dirty / "node_modules/heavy").mkdir(parents=True)
            (wt_dirty / "node_modules/heavy/big.js").write_text("skip-me\n")

            cache = {}
            repos_synced, overlays_synced = module.backup_workspace(home, sync_root, cache)
            self.assertEqual(repos_synced, 1)
            self.assertGreaterEqual(overlays_synced, 2)
            # Gitignored artifacts must never be copied to NFS.
            self.assertEqual(list(sync_root.rglob("node_modules")), [])
            self.assertEqual(list(sync_root.rglob("bundle.js")), [])

            # Unchanged tick must do zero NFS syncs.
            self.assertEqual(module.backup_workspace(home, sync_root, cache), (0, 0))

            # Restore into a fresh ephemeral home.
            r_cache = {}
            r_repos, r_wts = module.restore_workspace(sync_root, restored, cache=r_cache)
            self.assertEqual((r_repos, r_wts), (1, 2))
            self.assertEqual(module.backup_workspace(restored, sync_root, r_cache), (0, 0))

            r_repo = restored / "Projects/demo"
            self.assertEqual((r_repo / "src/app.ts").read_text(), "export const v = 2;\n")
            self.assertEqual((r_repo / "src/staged.ts").read_text(), "export const s = 1;\n")
            self.assertFalse((r_repo / "src/delete-me.ts").exists())
            self.assertEqual((r_repo / "src/untracked.ts").read_text(), "export const u = 1;\n")
            self.assertEqual((r_repo / ".env").read_text(), "SECRET=keep-me\n")
            self.assertFalse((r_repo / "node_modules").exists())
            self.assertTrue((r_repo / "run.sh").stat().st_mode & 0o100)

            r_wt_clean = restored / ".t3/worktrees/demo/wt-clean"
            r_wt_dirty = restored / ".t3/worktrees/demo/wt-dirty"
            self.assertEqual((r_wt_clean / "src/app.ts").read_text(), "export const v = 1;\n")
            self.assertEqual((r_wt_dirty / "src/app.ts").read_text(), "export const v = 99;\n")
            self.assertEqual((r_wt_dirty / "notes.md").read_text(), "untracked worktree note\n")
            self.assertEqual((r_wt_dirty / ".env").read_text(), "WT_SECRET=42\n")
            self.assertFalse((r_wt_dirty / "node_modules").exists())
            # Git status inside restored worktrees must work natively.
            status = subprocess.run(
                ["git", "-C", str(r_wt_clean), "status", "--porcelain"],
                check=True,
                stdout=subprocess.PIPE,
                text=True,
            ).stdout
            self.assertEqual(status, "")

    def test_legacy_nfs_workspace_one_time_migration(self):
        import subprocess

        spec = importlib.util.spec_from_file_location("settings_sync", HELPER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            legacy = root / "legacy-workspace"
            sync_root = legacy / "workspace-sync"
            fresh_home = root / "fresh-home"

            legacy_repo = legacy / "projects/app"
            self._init_sample_repo(legacy_repo)
            (legacy_repo / ".env").write_text("DB_URL=local\n")
            (legacy_repo / "node_modules/a").mkdir(parents=True)
            (legacy_repo / "node_modules/a/index.js").write_text("junk\n")

            legacy_wt = legacy / "worktrees/app/feat-1"
            legacy_wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(legacy_repo), "worktree", "add", "-b", "feat-1", str(legacy_wt)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            (legacy_wt / "src/app.ts").write_text("export const v = 7;\n")
            (legacy_wt / "backend").mkdir()
            (legacy_wt / "backend/.env.test").write_text("TEST=1\n")
            (legacy_wt / "node_modules/b").mkdir(parents=True)
            (legacy_wt / "node_modules/b/index.js").write_text("junk\n")
            (legacy / "worktrees/.pnpm-store").mkdir(parents=True)
            (legacy / "worktrees/.pnpm-store/blob").write_text("junk\n")

            repos, wts = module.restore_workspace(sync_root, fresh_home, legacy_workspace=legacy)
            self.assertEqual((repos, wts), (1, 1))
            self.assertTrue((sync_root / ".migrated").is_file())
            self.assertEqual((fresh_home / "Projects/app/.env").read_text(), "DB_URL=local\n")
            self.assertFalse((fresh_home / "Projects/app/node_modules").exists())
            self.assertEqual((fresh_home / ".t3/worktrees/app/feat-1/src/app.ts").read_text(), "export const v = 7;\n")
            self.assertEqual((fresh_home / ".t3/worktrees/app/feat-1/backend/.env.test").read_text(), "TEST=1\n")
            self.assertFalse((fresh_home / ".t3/worktrees/app/feat-1/node_modules").exists())
            self.assertFalse((fresh_home / ".t3/worktrees/.pnpm-store").exists())
            self.assertEqual(list(sync_root.rglob("node_modules")), [])


if __name__ == "__main__":
    unittest.main()
