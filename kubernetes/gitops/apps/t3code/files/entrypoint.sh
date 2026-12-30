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

# Use Google's release installer on fresh pods and the native updater on restarts.
agy_bin="$HOME/.local/bin/agy"
if ! (
  if [ -x "$agy_bin" ]; then
    timeout 180 "$agy_bin" update
  else
    set -o pipefail
    curl -fsSL --connect-timeout 10 --max-time 30 https://antigravity.google/cli/install.sh |
      timeout 180 bash -s -- --dir "$HOME/.local/bin"
  fi
); then
  echo "Warning: Antigravity CLI install or update failed. Continuing T3 Code startup." >&2
fi
if [ -x "$agy_bin" ]; then
  ln -sfn agy "$HOME/.local/bin/antigravity"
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

# Remove the retired Flux MCP registrations restored from persisted settings.
python3 - <<'PYTHON'
import json
import os
import pathlib
import re
import tempfile

home = pathlib.Path.home()

def atomic_write(path, text):
    fd, tmp = tempfile.mkstemp(prefix=".mcp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

agy = home / ".gemini/config/mcp_config.json"
try:
    data = json.loads(agy.read_text())
except (FileNotFoundError, json.JSONDecodeError):
    data = None
servers = data.get("mcpServers") if isinstance(data, dict) else None
if isinstance(servers, dict) and "flux-operator-mcp" in servers:
    del servers["flux-operator-mcp"]
    atomic_write(agy, json.dumps(data, indent=2) + "\n")

codex = home / ".codex/config.toml"
if codex.is_file():
    text = codex.read_text()
    binary = home / ".local/bin/flux-operator-mcp"
    generated_block = (
        '[mcp_servers.flux-operator-mcp]\n'
        f'command = "{binary}"\n'
        'args = ["serve", "--read-only=true"]\n'
    )
    updated = re.sub(r"^" + re.escape(generated_block), "", text, flags=re.MULTILINE)
    if updated != text:
        atomic_write(codex, updated)
PYTHON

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

t3 environment name "$NODE_NAME"
# Repository availability must never block T3 Connect or the interactive UI.
(
  project="$HOME/Projects/sumfeet"
  export GIT_TERMINAL_PROMPT=0
  until [[ -d "$project/.git" ]]; do
    stage=$(mktemp -d "$HOME/.sumfeet-XXXXXXXX")
    if timeout 300 git clone --single-branch git@github.com:MrAmarok/sumfeet.git "$stage/repo" ||
       timeout 300 git -c credential.helper='!gh auth git-credential' clone --single-branch \
         https://github.com/MrAmarok/sumfeet.git "$stage/https"; then
      if [[ -d "$stage/https/.git" ]]; then
        gh auth setup-git --hostname github.com
        mv -T "$stage/https" "$project" || true
      else
        mv -T "$stage/repo" "$project" || true
      fi
    fi
    rm -rf "$stage"
    [[ -d "$project/.git" ]] || sleep 60
  done
  until t3 thread list --project "$project" --json >/dev/null 2>&1; do
    t3 project add "$project" && break
    sleep 10
  done
) &

/usr/sbin/sshd -f /dev/null -p 2222 -h "$HOME/.ssh/pool_host" \
  -o PidFile=/tmp/pool-sshd.pid -o AuthenticationMethods=publickey \
  -o AuthorizedKeysFile=.ssh/pool_authorized_keys -o StrictModes=no \
  -o DisableForwarding=yes -o PermitTTY=no -o AllowUsers=coder \
  -o "ForceCommand=/usr/bin/python3 /opt/t3code-runtime/remote.py" \
  -o "SetEnv=PATH=$PATH"
exec t3 serve
