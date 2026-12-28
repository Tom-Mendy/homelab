#!/bin/sh
set -eu

backend=none
if [ -c /dev/nvidia0 ]; then
    backend=nvenc
elif [ -r /dev/dri/renderD128 ] && [ -w /dev/dri/renderD128 ]; then
    backend=vaapi
fi

mkdir -p /config/config
settings=/config/config/encoding.xml
temporary="$(mktemp "${settings}.XXXXXX")"
trap 'rm -f "$temporary"' EXIT

if [ -f "$settings" ]; then
    sed "s|<HardwareAccelerationType>[^<]*</HardwareAccelerationType>|<HardwareAccelerationType>$backend</HardwareAccelerationType>|"         "$settings" > "$temporary"
else
    cat > "$temporary" <<XML
<?xml version="1.0" encoding="utf-8"?>
<EncodingOptions>
  <HardwareAccelerationType>$backend</HardwareAccelerationType>
  <VaapiDevice>/dev/dri/renderD128</VaapiDevice>
</EncodingOptions>
XML
fi

if ! cmp -s "$temporary" "$settings"; then
    mv "$temporary" "$settings"
fi
rm -f "$temporary"
trap - EXIT

printf 'Jellyfin transcoding backend: %s\n' "$backend"
exec /jellyfin/jellyfin "$@"
