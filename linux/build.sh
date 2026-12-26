#!/bin/sh
set -eu
cd "$(dirname "$(readlink -f "$0")")/.."
export BLOOD_CC="$PWD/wgpu-cc"

if [ ! -e wgpu/lib/libwgpu_native.so ]; then
    zip=$(mktemp)
    trap 'rm -f "$zip"' EXIT
    curl -fL -o "$zip" https://github.com/gfx-rs/wgpu-native/releases/download/v29.0.1.1/wgpu-linux-x86_64-release.zip
    echo "95a4d90c071005a98d03eab348beaa6b07e16eb00d1dcdb9f8348f75eb97ec5a  $zip" | sha256sum -c -
    mkdir -p wgpu
    bsdtar -xf "$zip" -C wgpu
    rm -f "$zip"
    trap - EXIT
fi

mkdir -p out
cp --remove-destination wgpu/lib/libwgpu_native.so out/
rm -rf out/assets
cp -r assets out/assets
"${BLOOD:-blood}" build --release torr.main -o out/bloodtorrent
"${BLOOD:-blood}" build --release torr_app.main -o out/bloodtorrent-gui
