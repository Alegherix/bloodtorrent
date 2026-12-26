#!/bin/sh
set -eu
prefix=$(realpath -m -- "${1:-$HOME/.local}")
cd "$(dirname "$(readlink -f "$0")")/.."
nl='
'
case "$prefix" in
    *"$nl"*)
        echo "invalid install prefix" >&2
        exit 1
        ;;
esac
if [ ! -x out/bloodtorrent ] || [ ! -x out/bloodtorrent-gui ] || [ ! -f out/libwgpu_native.so ] || [ ! -d out/assets ]; then
    sh linux/build.sh
fi
mkdir -p "$prefix/opt" "$prefix/bin" "$prefix/share/applications" "$prefix/share/icons/hicolor/scalable/apps"
new=$(mktemp -d "$prefix/opt/.bloodtorrent-XXXXXX")
tmpdesk=$(mktemp "$prefix/share/applications/.bloodtorrent.XXXXXX")
tmpicon=$(mktemp "$prefix/share/icons/hicolor/scalable/apps/.bloodtorrent.svg.XXXXXX")
tmppng=""
trap 'rm -rf -- "$new" "$tmpdesk" "$tmpicon" ${tmppng:+"$tmppng"}' EXIT
chmod 755 "$new"
cp out/bloodtorrent out/bloodtorrent-gui out/libwgpu_native.so "$new/"
install -m 755 linux/bloodtorrent-app "$new/bloodtorrent-app"
cp -r out/assets "$new/assets"
mkdir "$new/licences"
cp licences/* "$new/licences/"
cp pkg/LICENSE "$new/licences/Blood-LICENSE"
cp LICENSE "$new/licences/BloodTorrent-LICENSE"
target="$prefix/opt/bloodtorrent"
if [ -e "$target" ] || [ -L "$target" ]; then
    mv -T --exchange "$new" "$target"
else
    mv -T "$new" "$target"
fi
ln -sfn ../opt/bloodtorrent/bloodtorrent "$prefix/bin/bloodtorrent"
ln -sfn ../opt/bloodtorrent/bloodtorrent-gui "$prefix/bin/bloodtorrent-gui"
ln -sfn ../opt/bloodtorrent/bloodtorrent-app "$prefix/bin/bloodtorrent-app"
cp linux/bloodtorrent.svg "$tmpicon"
chmod 644 "$tmpicon"
mv -f "$tmpicon" "$prefix/share/icons/hicolor/scalable/apps/bloodtorrent.svg"
for size in 16 24 32 48 64 128 256 512; do
    icondir="$prefix/share/icons/hicolor/${size}x${size}/apps"
    mkdir -p "$icondir"
    tmppng=$(mktemp "$icondir/.bloodtorrent.png.XXXXXX")
    if command -v magick >/dev/null 2>&1 && [ -f macos/AppIcon.png ]; then
        magick macos/AppIcon.png -resize "${size}x${size}" png:- > "$tmppng"
    elif command -v rsvg-convert >/dev/null 2>&1; then
        rsvg-convert -w "$size" -h "$size" -f png linux/bloodtorrent.svg > "$tmppng"
    else
        rm -f "$tmppng"
        tmppng=""
        break
    fi
    chmod 644 "$tmppng"
    mv -f "$tmppng" "$icondir/bloodtorrent.png"
    tmppng=""
done
BT_PREFIX="$prefix" awk '
function esc_desktop_str(s,   i, c, out) {
    out = ""
    for (i = 1; i <= length(s); i++) {
        c = substr(s, i, 1)
        if (c == "\\") out = out "\\\\"
        else out = out c
    }
    return out
}
function esc_exec_quoted(s,   i, c, out) {
    out = ""
    for (i = 1; i <= length(s); i++) {
        c = substr(s, i, 1)
        if (c == "\\") out = out "\\\\\\\\"
        else if (c == "\"" || c == "$" || c == "`") out = out "\\\\" c
        else if (c == "%") out = out "%%"
        else out = out c
    }
    return out
}
BEGIN {
    p = ENVIRON["BT_PREFIX"]
    exec_line = "Exec=\"" esc_exec_quoted(p "/opt/bloodtorrent/bloodtorrent-app") "\" %U"
    icon_line = "Icon=" esc_desktop_str(p "/share/icons/hicolor/scalable/apps/bloodtorrent.svg")
}
/^Exec=/ { print exec_line; next }
/^Icon=/ { print icon_line; next }
{ print }
' linux/bloodtorrent.desktop > "$tmpdesk"
chmod 644 "$tmpdesk"
mv -f "$tmpdesk" "$prefix/share/applications/bloodtorrent.desktop"
gtk-update-icon-cache -f -t "$prefix/share/icons/hicolor" >/dev/null 2>&1 || true
update-desktop-database "$prefix/share/applications" >/dev/null 2>&1 || true
echo "installed $prefix/bin/bloodtorrent-app"
echo "installed $prefix/bin/bloodtorrent-gui"
echo "installed $prefix/share/applications/bloodtorrent.desktop"
