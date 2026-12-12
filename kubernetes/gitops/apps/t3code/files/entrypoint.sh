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
for forgejo_host in forgejo.home.tom-mendy.com forgejo.tom-mendy.com; do
  ssh-keyscan -T 5 -H "$forgejo_host" >>"$HOME/.ssh/known_hosts" 2>/dev/null || true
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
