#!/usr/bin/env bash
set -euo pipefail

export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$HOME/.local/bin:/opt/hermes/bin:/opt/hermes/.venv/bin:$PATH"

if ! command -v bun >/dev/null 2>&1; then
  curl -fsSL https://bun.sh/install | bash
fi

if ! command -v uv >/dev/null 2>&1; then
  uv_installer="$(curl -fsSL https://astral.sh/uv/0.13.10/install.sh)"
  UV_UNMANAGED_INSTALL="$HOME/.local/bin" sh -c "$uv_installer"
fi

constraints="$(UV_CONSTRAINT= uv pip freeze --exclude-editable --python /opt/hermes/.venv/bin/python3)"
printf '%s\n' "$constraints" >"$UV_CONSTRAINT"

[ ! -f "$HOME/.profile" ] || sed -i '\|runtime-venv-v2026.9.24|d' "$HOME/.profile"
profile_line='export BUN_INSTALL="$HOME/.bun"; export PATH="$BUN_INSTALL/bin:/opt/hermes/bin:/opt/hermes/.venv/bin:$HOME/.local/bin:$PATH"'
grep -qxF "$profile_line" "$HOME/.profile" 2>/dev/null || printf '\n%s\n' "$profile_line" >>"$HOME/.profile"

mkdir -p "$HERMES_HOME/logs" "$HERMES_HOME/skills/homelab-cluster"
cp /opt/hermes-runtime/bootstrap-cluster.py "$HERMES_HOME/bootstrap-cluster.py"
cp /opt/hermes-runtime/launch-gateway.py "$HERMES_HOME/launch-gateway.py"
cp /opt/hermes-runtime/cluster-operations.md "$HERMES_HOME/skills/homelab-cluster/SKILL.md"

/opt/hermes/.venv/bin/python3 "$HERMES_HOME/bootstrap-cluster.py"

if [ -f "$HERMES_HOME/config.yaml" ]; then
  while true; do
    /opt/hermes/.venv/bin/python3 "$HERMES_HOME/launch-gateway.py" || true
    sleep 10
  done
else
  echo "Run 'hermes model' and 'hermes memory setup' once, then restart the pod." >&2
  exec sleep infinity
fi
