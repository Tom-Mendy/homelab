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

            db_sigs, file_sigs = {}, {}
            dbs, files = module.backup_state(home, state, db_sigs, file_sigs)
            self.assertEqual(dbs, 1)
            self.assertEqual(files, len(state_files))

            # Unchanged DB and files are skipped on subsequent ticks.
            dbs2, files2 = module.backup_state(home, state, db_sigs, file_sigs)
            self.assertEqual((dbs2, files2), (0, 0))

            # New WAL writes are captured on the next tick.
            conn.execute("INSERT INTO threads VALUES ('t2', 'Second thread')")
            conn.commit()
            dbs3, _ = module.backup_state(home, state, db_sigs, file_sigs)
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


if __name__ == "__main__":
    unittest.main()
