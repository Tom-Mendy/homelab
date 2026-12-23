#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 <new cache directory>" >&2
  exit 2
fi

output=$(realpath -m -- "$1")
cd "$(dirname "$0")/.."

harbor_images=$(jq -er '
  .spec.values | .. | objects |
  select(.repository? | strings | startswith("harbor.home.tom-mendy.com/")) |
  "\(.repository):\(.tag)"
' kubernetes/gitops/apps/harbor/release.json)

nfs_image=$(yq -er '.image | "\(.repository):\(.tag)"' \
  kubernetes/nfs-provisioner/values.yaml)

printf '%s\n' "$harbor_images" "$nfs_image" |
  talosctl image cache-create --layout flat --cosign-signatures=false \
    --image-cache-path "$output" --images=-
