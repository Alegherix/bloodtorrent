#!/bin/bash
until [ -e "$XDG_RUNTIME_DIR/go" ]; do sleep 0.05; done
here=$(dirname "$0")
PY=${BT_PYTHON:-}
if [ -z "$PY" ] && [ -x "$here/.venv/bin/python" ]; then PY="$here/.venv/bin/python"; fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then PY=python3; fi
"$PY" "$here/mouse.py" hold &
wtype -s 86400000 &
unset WLR_BACKENDS WLR_LIBINPUT_NO_DEVICES WLR_RENDER_DRM_DEVICE LIBSEAT_BACKEND SEATD_SOCK
case $HIDDEN_MODE in
  x11) unset WAYLAND_DISPLAY; export GDK_BACKEND=x11 XDG_SESSION_TYPE=x11 ;;
  wayland) unset DISPLAY; export GDK_BACKEND=wayland ;;
esac
dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY GDK_BACKEND 2>/dev/null
standin_pid=""
if [ "${BT_STANDIN:-real}" != "real" ]; then
  python3 "$here/../standin_engine.py" --state "$BT_STANDIN" &
  standin_pid=$!
  sock="$HOME/.local/state/torr/torr.sock"
  for _ in $(seq 1 100); do [ -S "$sock" ] && break; sleep 0.05; done
fi
"$@"
code=$?
echo "program exited with $code"
if [ -n "$standin_pid" ]; then kill "$standin_pid" 2>/dev/null || true; wait "$standin_pid" 2>/dev/null || true; fi
kill $(jobs -p) 2>/dev/null || true
exit "$code"
