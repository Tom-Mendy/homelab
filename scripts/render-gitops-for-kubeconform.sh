#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output_dir="${1:-${repo_root}/.forgejo-rendered-gitops}"

rm -rf "${output_dir}"
mkdir -p "${output_dir}"

render_dir() {
  local base_dir="$1"
  local prefix="$2"
  for kfile in "${base_dir}"/*/kustomization.yaml; do
    [ -f "${kfile}" ] || continue
    local dir
    dir="$(dirname "${kfile}")"
    local name
    name="$(basename "${dir}")"
    kubectl kustomize "${dir}" > "${output_dir}/${prefix}-${name}.yaml"
  done
}

render_dir "${repo_root}/kubernetes/gitops/platform" "platform"
render_dir "${repo_root}/kubernetes/gitops/apps" "apps"

echo "Rendered GitOps kustomizations to ${output_dir}"
