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
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/acp_token.json": '{"token":"test"}',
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
                ".t3/userdata/providers/antigravity/hash/antigravity-acp/acp_token.json",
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


if __name__ == "__main__":
    unittest.main()
