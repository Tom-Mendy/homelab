#!/usr/bin/env bash
set -euo pipefail

export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$HOME/.local/bin:$HOME/.opencode/bin:$PATH"
# Chromium's user-namespace sandbox is blocked by the container security policy.
# Keep Kubernetes confinement and use T3's supported container browser mode.
export T3CODE_SERVER_BROWSER_SANDBOX=0

# Only downloadable binaries use disposable storage; userdata stays on NFS via settings-sync.
python3 /opt/t3code-runtime/prepare-runtime.py
bash /opt/t3code-runtime/install-tools.sh

if ! command -v bun >/dev/null 2>&1; then
  curl -fsSL https://bun.sh/install | bash
fi

fj_version='0.6.0'
if ! command -v fj >/dev/null 2>&1 || [ "$(fj version 2>/dev/null | head -1)" != "fj v$fj_version" ]; then
  fj_tmp="$(mktemp -d)"
  curl -fsSL "https://codeberg.org/forgejo-contrib/forgejo-cli/releases/download/v$fj_version/forgejo-cli-x86_64-linux.tar.gz" -o "$fj_tmp/fj.tar.gz"
  printf '%s  %s\n' 'ea559da5449b6dd7e0dd9f7ea51c906b575696f782edd606b52adcf773602742' "$fj_tmp/fj.tar.gz" | sha256sum -c -
  tar -xzf "$fj_tmp/fj.tar.gz" -C "$fj_tmp" fj
  install -m 0755 "$fj_tmp/fj" "$HOME/.local/bin/fj"
  rm -rf "$fj_tmp"
fi

agy_version='1.5.21'
if ! command -v agy >/dev/null 2>&1 || [ "$(agy --version 2>/dev/null | head -1)" != "$agy_version" ]; then
  agy_tmp="$(mktemp -d)"
  curl -fsSL "https://storage.googleapis.com/antigravity-public/antigravity-cli/${agy_version}-5949881047711744/linux-x64/cli_linux_x64.tar.gz" -o "$agy_tmp/agy.tar.gz"
  printf '%s  %s\n' 'fb3f4e4c55caf698fa86d57c18ecf200d0dcfe677187401e1755490ff5af522f864f281b66a7247a8851be8f0c9d7ff6a7e1942747b16df5e50856df078a7844' "$agy_tmp/agy.tar.gz" | sha512sum -c -
  tar -xzf "$agy_tmp/agy.tar.gz" -C "$agy_tmp" antigravity
  install -m 0755 "$agy_tmp/antigravity" "$HOME/.local/bin/agy"
  ln -sfn agy "$HOME/.local/bin/antigravity"
  rm -rf "$agy_tmp"
fi

prom_mcp_version='0.18.0'
if [ ! -x "$HOME/.local/bin/prometheus-mcp-server" ]; then
  prom_tmp="$(mktemp -d)"
  curl -fsSL "https://github.com/prometheus/prometheus-mcp/releases/download/v${prom_mcp_version}/prometheus-mcp-server_${prom_mcp_version}_linux_amd64.tar.gz" -o "$prom_tmp/prometheus-mcp-server.tar.gz"
  printf '%s  %s\n' '50030346594a4b8d89294f3a2cb9e253caa0bd75e69fefbd9add289cafd6c27c' "$prom_tmp/prometheus-mcp-server.tar.gz" | sha256sum -c -
  tar -xzf "$prom_tmp/prometheus-mcp-server.tar.gz" -C "$prom_tmp" prometheus-mcp-server
  install -m 0755 "$prom_tmp/prometheus-mcp-server" "$HOME/.local/bin/prometheus-mcp-server"
  rm -rf "$prom_tmp"
fi

mkdir -p "$HOME/.gemini/config" "$HOME/.gemini/antigravity-cli" "$HOME/.agents/skills" "$HOME/.gemini/config/skills"
if [ ! -f "$HOME/.gemini/config/mcp_config.json" ]; then
  cat >"$HOME/.gemini/config/mcp_config.json" <<'EOF'
{
  "mcpServers": {
    "cloudflare": {
      "disabled": false,
      "serverUrl": "https://mcp.cloudflare.com/mcp"
    },
    "figma": {
      "serverUrl": "https://mcp.figma.com/mcp"
    },
    "prometheus": {
      "args": [
        "--prometheus.url=https://prometheus.home.tom-mendy.com",
        "--web.listen-address=127.0.0.1:0"
      ],
      "command": "/home/coder/.local/bin/prometheus-mcp-server"
    }
  }
}
EOF
  chmod 600 "$HOME/.gemini/config/mcp_config.json"
fi

if [ ! -f "$HOME/.gemini/antigravity-cli/settings.json" ]; then
  cat >"$HOME/.gemini/antigravity-cli/settings.json" <<'EOF'
{
  "model": "Gemini 4 Neon (Medium)",
  "trustedWorkspaces": [
    "/home/coder",
    "/home/coder/Projects"
  ]
}
EOF
  chmod 600 "$HOME/.gemini/antigravity-cli/settings.json"
fi

# Re-link persisted ~/.agents/skills entries into ~/.gemini/config/skills (settings-sync skips symlinks).
find "$HOME/.gemini/config/skills" -maxdepth 1 -type l ! -exec test -e {} \; -delete
for skill_dir in "$HOME/.agents/skills"/*; do
  [ -d "$skill_dir" ] || continue
  skill_name="$(basename "$skill_dir")"
  if [ ! -e "$HOME/.gemini/config/skills/$skill_name" ]; then
    ln -s "$skill_dir" "$HOME/.gemini/config/skills/$skill_name"
  fi
done

# Ensure Antigravity provider is enabled in T3 Code settings without overwriting user preferences.
python3 - <<'PY'
import json, os, pathlib, tempfile
path = pathlib.Path.home() / ".t3/userdata/settings.json"
path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if path.is_file():
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        data = {}
providers = data.setdefault("providerInstances", {})
if "antigravity" not in providers:
    providers["antigravity"] = {"driver": "antigravity", "enabled": True}
    fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
PY

git config --global user.name "t3code"
git config --global user.email "home@tom-mendy.com"
git config --global pull.rebase false
# Remove legacy Coder gitssh hook if persisted in ~/.gitconfig.
if [ "$(git config --global --get core.sshCommand 2>/dev/null || true)" = "coder gitssh" ]; then
  git config --global --unset core.sshCommand || true
fi

profile_line='export BUN_INSTALL="$HOME/.bun"; export PATH="$BUN_INSTALL/bin:$HOME/.local/bin:$PATH"'
if ! grep -Fqx "$profile_line" "$HOME/.profile" 2>/dev/null; then
  printf '%s\n' "$profile_line" >>"$HOME/.profile"
fi

mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
if [ ! -f "$HOME/.ssh/id_ed25519" ]; then
  ssh-keygen -q -t ed25519 -N "" -C "t3code-pod@homelab" -f "$HOME/.ssh/id_ed25519"
fi
chmod 600 "$HOME/.ssh/id_ed25519"
[ -f "$HOME/.ssh/id_ed25519.pub" ] && chmod 644 "$HOME/.ssh/id_ed25519.pub"

if [ ! -f "$HOME/.ssh/config" ]; then
  cat >"$HOME/.ssh/config" <<'EOF'
Host forgejo.home.tom-mendy.com forgejo.tom-mendy.com github.com
  User git
  IdentityFile ~/.ssh/id_ed25519
  IdentitiesOnly yes
EOF
  chmod 600 "$HOME/.ssh/config"
fi

for git_host in forgejo.home.tom-mendy.com forgejo.tom-mendy.com github.com; do
  ssh-keyscan -T 5 -H "$git_host" >>"$HOME/.ssh/known_hosts" 2>/dev/null || true
done
sort -u "$HOME/.ssh/known_hosts" -o "$HOME/.ssh/known_hosts"
chmod 600 "$HOME/.ssh/known_hosts"

mkdir -p "$HOME/.local/share/t3"
if [ -f "$HOME/.t3/service.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$HOME/.t3/service.env"
  set +a
fi
exec t3 serve
