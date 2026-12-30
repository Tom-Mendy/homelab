#!/usr/bin/env bash
set -euo pipefail
umask 077
runtime=/opt/t3code-runtime
seed=/pool/seed
until [[ -d "$seed" ]]; do sleep 3; done
export PATH="$HOME/.local/bin:$PATH"
mkdir -p "$HOME/.ssh" "$HOME/.config/gh" "$HOME/Projects/sumfeet"
install -m 600 "$seed/.config/gh/hosts.yml" "$HOME/.config/gh/"
install -m 600 "$seed/.ssh/"{id_ed25519,known_hosts} "$seed/client" "$HOME/.ssh/"
if (( SERVER_COUNT == 0 )); then exec sleep infinity; fi
export T3_SSH_SERVERS=""
for ((i=0; i<SERVER_COUNT; i++)); do
  T3_SSH_SERVERS+="${T3_SSH_SERVERS:+ }t3code-$i.t3code-pods"
done
printf 'export T3_SSH_SERVERS="%s"\n' "$T3_SSH_SERVERS" > /tmp/servers.env
cat >"$HOME/.ssh/config" <<'CONFIG'
Host t3code-*.t3code-pods
  KnownHostsCommand /bin/cat /pool/hosts/%h
  User coder
  Port 2222
  IdentityFile ~/.ssh/client
  IdentitiesOnly yes
  StrictHostKeyChecking yes
  ConnectTimeout 5
CONFIG

# Only repository metadata is local. The selected server owns the checkout.
git init -q "$HOME/Projects/sumfeet"
git -C "$HOME/Projects/sumfeet" remote add origin git@github.com:MrAmarok/sumfeet.git
bash "$runtime/install-tools.sh" uv
dir=/tmp/t3-pr-automation
revision=$(cat "$runtime/automation-revision")
git init -q "$dir"
timeout 45s git -C "$dir" fetch --quiet --depth=1 \
  git@forgejo.tom-mendy.com:Tom-Mendy/t3-pr-automation.git "$revision"
test "$(git -C "$dir" rev-parse FETCH_HEAD)" = "$revision"
git -C "$dir" checkout --quiet --detach "$revision"
timeout 180s uv sync --project "$dir" --locked --no-dev
python3 "$runtime/migrate-servers.py"
export PYTHONUNBUFFERED=1
exec "$dir/.venv/bin/t3-pr-automation" run --config "$runtime/automation.toml" --state /pool/state.json
