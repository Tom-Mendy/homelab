#!/bin/bash
# Reconstruct disposable tools at startup; explicit updates share the same lock.
set -euo pipefail
export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$PATH"
cache_root="${TMPDIR:-/tmp}/t3code-local"
mkdir -p "$cache_root" "$HOME/.local/bin"
exec 9>"$cache_root/tool-install.lock"
flock -w 600 9
update=false
if [[ ${1:-} == --update ]]; then
  update=true
  shift
fi
if [[ $# == 0 ]]; then
  set -- t3 codex opencode uv
fi
for tool in "$@"; do
  case "$tool" in
    t3) url=https://t3.codes/install.sh; install_command=(sh) ;;
    codex) url=https://chatgpt.com/codex/install.sh; install_command=(sh) ;;
    opencode) url=https://opencode.ai/v2/install; install_command=(bash) ;;
    uv)
      url=https://astral.sh/uv/install.sh
      install_command=(env UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh)
      ;;
    *) printf 'Unknown tool: %s\n' "$tool" >&2; exit 2 ;;
  esac
  if ! "$update" && timeout 15 "$tool" --version >/dev/null 2>&1; then
    continue
  fi
  installer=$(mktemp "${TMPDIR:-/tmp}/coder-install-XXXXXX")
  trap 'rm -f "$installer"' EXIT
  # Download fully before execution. A failed curl must never run a partial script.
  curl --fail --show-error --silent --location --connect-timeout 10 \
    --max-time 120 --retry 2 --retry-max-time 180 --retry-all-errors \
    --output "$installer" "$url"
  timeout 300 "${install_command[@]}" "$installer"
  rm -f "$installer"
  trap - EXIT
  if [[ "$tool" == opencode ]]; then
    ln -sfn "$HOME/.opencode/bin/opencode" "$HOME/.local/bin/opencode"
  fi
  timeout 15 "$tool" --version
 done
