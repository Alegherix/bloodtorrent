#!/usr/bin/env python3
import hashlib
import json
import os
import random
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote


REPO = Path(__file__).resolve().parent.parent
HIDDEN = REPO / "tests" / "session" / "hidden"
BINARY = Path(os.environ.get("BLOODTORRENT_BIN", REPO / "out" / "bloodtorrent"))
GUI = BINARY.with_name("bloodtorrent-gui")
SESSION = "window-e2e"


def python_path():
    preferred = os.environ.get("BT_PYTHON", "")
    if preferred and Path(preferred).is_file():
        return preferred
    local = REPO / "tests" / "session" / ".venv" / "bin" / "python"
    if local.is_file():
        return str(local)
    return sys.executable


def run(command, **kwargs):
    return subprocess.run(command, **kwargs)


def process_lines():
    try:
        out = subprocess.check_output(["ps", "-eo", "pid=,args="], text=True)
    except Exception:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def copy_proof(source):
    target = Path(os.environ.get("WINDOW_E2E_SHOTS", "")).expanduser()
    if not os.environ.get("WINDOW_E2E_SHOTS"):
        target = Path(tempfile.mkdtemp(prefix="bloodtorrent-window-shots-"))
    target.mkdir(parents=True, exist_ok=True)
    shots = source / "shots"
    if shots.is_dir():
        for item in sorted(shots.iterdir()):
            if item.is_file():
                shutil.copy2(item, target / item.name)
    for name in ("results.json", "steps.log"):
        item = source / name
        if item.is_file():
            shutil.copy2(item, target / name)
    return target


def decode_desktop_string(raw):
    out = []
    i = 0
    while i < len(raw):
        if raw[i] == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt == "\\":
                out.append("\\")
            elif nxt == "s":
                out.append(" ")
            elif nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "r":
                out.append("\r")
            else:
                out.append("\\" + nxt)
            i += 2
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)


def decode_desktop_exec_first_arg(exec_value):
    val = decode_desktop_string(exec_value)
    if not val.startswith('"'):
        raise RuntimeError("Exec is not quoted: %r" % exec_value)
    out = []
    i = 1
    while i < len(val):
        ch = val[i]
        if ch == "\\":
            if i + 1 >= len(val):
                raise RuntimeError("unterminated escape in Exec: %r" % exec_value)
            out.append(val[i + 1])
            i += 2
        elif ch == '"':
            rest = val[i + 1:]
            return "".join(out).replace("%%", "%"), rest
        else:
            out.append(ch)
            i += 1
    raise RuntimeError("unterminated quote in Exec: %r" % exec_value)


def read_png_size(path):
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise RuntimeError("invalid PNG file: %s" % path)
    return struct.unpack(">II", data[16:24])


def write_exec(path, content):
    path.write_text(content)
    path.chmod(0o755)


def run_installer_checks(checks):
    tmp = Path(tempfile.mkdtemp(prefix="bt-install-check-"))
    try:
        xdg_cfg = tmp / "xdg-config"
        xdg_data = tmp / "xdg-data"
        xdg_cfg.mkdir(parents=True)
        xdg_data.mkdir(parents=True)
        sentinel_mime = "[Default Applications]\nx-scheme-handler/magnet=keep.desktop\n"
        cfg_mime = xdg_cfg / "mimeapps.list"
        cfg_mime.write_text(sentinel_mime)
        install_env = os.environ.copy()
        install_env["XDG_CONFIG_HOME"] = str(xdg_cfg)
        install_env["XDG_DATA_HOME"] = str(xdg_data)

        prefixes = [
            "plain",
            "with spaces",
            "100%test",
            "has$dollar",
            'has"quote',
            "has`tick",
            "has\\slash",
            "-dashprefix",
        ]
        icon_sizes = (16, 24, 32, 48, 64, 128, 256, 512)
        for name in prefixes:
            prefix = tmp / name
            apps_dir = prefix / "share/applications"
            apps_dir.mkdir(parents=True, exist_ok=True)
            prefix_mime = apps_dir / "mimeapps.list"
            prefix_mime.write_text(sentinel_mime)
            if name.startswith("-"):
                res = run(
                    ["sh", str(REPO / "linux/install.sh"), name],
                    cwd=str(tmp),
                    env=install_env,
                    capture_output=True,
                    text=True,
                )
            else:
                res = run(
                    ["sh", str(REPO / "linux/install.sh"), str(prefix)],
                    cwd=str(REPO),
                    env=install_env,
                    capture_output=True,
                    text=True,
                )
            if res.returncode != 0:
                raise RuntimeError("install.sh failed for %r: %s%s" % (name, res.stdout, res.stderr))
            if cfg_mime.read_text() != sentinel_mime or prefix_mime.read_text() != sentinel_mime:
                raise RuntimeError("install.sh modified mimeapps.list for %r" % name)
            desk = prefix / "share/applications/bloodtorrent.desktop"
            if not desk.is_file():
                raise RuntimeError("desktop file missing for %r at %s" % (name, desk))
            desk_text = desk.read_text()
            if "StartupNotify=false" not in desk_text:
                raise RuntimeError("StartupNotify=false missing in %s" % desk)
            exec_lines = [ln[5:] for ln in desk_text.splitlines() if ln.startswith("Exec=")]
            icon_lines = [ln[5:] for ln in desk_text.splitlines() if ln.startswith("Icon=")]
            if len(exec_lines) != 1 or len(icon_lines) != 1:
                raise RuntimeError("expected single Exec= and Icon= in %s" % desk)
            exec_bin, exec_rest = decode_desktop_exec_first_arg(exec_lines[0])
            expected_app = str(prefix / "opt/bloodtorrent/bloodtorrent-app")
            if exec_bin != expected_app or exec_rest != " %U":
                raise RuntimeError(
                    "unexpected Exec for %r: got (%r, %r), expected (%r, ' %%U')"
                    % (name, exec_bin, exec_rest, expected_app)
                )
            expected_icon = str(prefix / "share/icons/hicolor/scalable/apps/bloodtorrent.svg")
            if decode_desktop_string(icon_lines[0]) != expected_icon:
                raise RuntimeError("unexpected Icon for %r: %r" % (name, icon_lines[0]))
            val = run(["desktop-file-validate", str(desk)], capture_output=True, text=True)
            if val.returncode != 0:
                raise RuntimeError(
                    "desktop-file-validate failed for %r: %s%s\n%s"
                    % (name, val.stdout, val.stderr, desk_text)
                )
            if not (prefix / "bin/bloodtorrent-gui").is_symlink():
                raise RuntimeError("missing gui symlink for %r" % name)
            if not (prefix / "bin/bloodtorrent-app").is_symlink():
                raise RuntimeError("missing app symlink for %r" % name)
            if not os.access(prefix / "opt/bloodtorrent/bloodtorrent-app", os.X_OK):
                raise RuntimeError("bloodtorrent-app not executable for %r" % name)
            if not (prefix / "opt/bloodtorrent/libwgpu_native.so").is_file():
                raise RuntimeError("missing libwgpu_native.so for %r" % name)
            svg_path = prefix / "share/icons/hicolor/scalable/apps/bloodtorrent.svg"
            svg_text = svg_path.read_text()
            if 'viewBox="0 0 64 64"' not in svg_text or "#0c090a" not in svg_text:
                raise RuntimeError("unexpected svg content for %r" % name)
            for size in icon_sizes:
                png_path = prefix / ("share/icons/hicolor/%dx%d/apps/bloodtorrent.png" % (size, size))
                if not png_path.is_file() or png_path.is_symlink():
                    raise RuntimeError("missing png icon %dx%d for %r" % (size, size, name))
                if read_png_size(png_path) != (size, size):
                    raise RuntimeError("wrong png dimensions for %s" % png_path)

        dangling = tmp / "dangling"
        (dangling / "opt").mkdir(parents=True)
        (dangling / "opt/bloodtorrent").symlink_to("/nonexistent/dangling-target")
        icon_dir = dangling / "share/icons/hicolor/scalable/apps"
        icon_dir.mkdir(parents=True)
        icon_victim = tmp / "icon-victim.txt"
        icon_victim.write_text("keep")
        (icon_dir / "bloodtorrent.svg").symlink_to(icon_victim)
        png_dir = dangling / "share/icons/hicolor/256x256/apps"
        png_dir.mkdir(parents=True)
        png_victim = tmp / "png-victim.txt"
        png_victim.write_text("keep-png")
        (png_dir / "bloodtorrent.png").symlink_to(png_victim)
        res = run(
            ["sh", str(REPO / "linux/install.sh"), str(dangling)],
            cwd=str(REPO),
            env=install_env,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError("dangling symlink install failed: %s%s" % (res.stdout, res.stderr))
        if not (dangling / "opt/bloodtorrent").is_dir() or (dangling / "opt/bloodtorrent").is_symlink():
            raise RuntimeError("dangling symlink target was not replaced with directory")
        if (icon_dir / "bloodtorrent.svg").is_symlink() or icon_victim.read_text() != "keep":
            raise RuntimeError("icon install did not replace svg symlink atomically")
        if (png_dir / "bloodtorrent.png").is_symlink() or png_victim.read_text() != "keep-png":
            raise RuntimeError("icon install did not replace png symlink atomically")
        checks.append(
            "install.sh special prefixes, bloodtorrent-app Exec, SVG+PNG icons, untouched mimeapps, atomic symlinks, desktop-file-validate"
        )

        run_launcher_checks(tmp, tmp / "plain", checks)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_launcher_checks(tmp, installed_prefix, checks):
    fakebin = tmp / "fakebin"
    fakebin.mkdir()
    write_exec(
        fakebin / "hyprctl",
        """#!/usr/bin/env bash
set -eu
if [[ "${1:-}" == "clients" && "${2:-}" == "-j" ]]; then
    printf '%s\\n' "${FAKE_HYPR_CLIENTS:-[]}"
    exit 0
fi
if [[ "${1:-}" == "dispatch" ]]; then
    printf '%s\\n' "$*" >> "${FAKE_HYPR_LOG}"
    if [[ "${FAKE_HYPR_FAIL_LUA:-0}" == "1" && "${2:-}" == hl.dsp.focus* ]]; then
        printf 'Invalid dispatcher\\n'
        exit 0
    fi
    printf 'ok\\n'
    exit 0
fi
exit 1
""",
    )
    write_exec(
        fakebin / "notify-send",
        """#!/usr/bin/env bash
set -eu
python3 -c 'import json, os, sys; open(os.environ["FAKE_NOTIFY_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\\n")' "$@"
""",
    )

    sandbox = tmp / "launcher-sandbox"
    (sandbox / "opt/bloodtorrent").mkdir(parents=True)
    (sandbox / "bin").mkdir(parents=True)
    (sandbox / "share/icons/hicolor/scalable/apps").mkdir(parents=True)
    shutil.copy2(
        installed_prefix / "opt/bloodtorrent/bloodtorrent-app",
        sandbox / "opt/bloodtorrent/bloodtorrent-app",
    )
    shutil.copy2(
        installed_prefix / "share/icons/hicolor/scalable/apps/bloodtorrent.svg",
        sandbox / "share/icons/hicolor/scalable/apps/bloodtorrent.svg",
    )
    (sandbox / "bin/bloodtorrent-app").symlink_to("../opt/bloodtorrent/bloodtorrent-app")
    write_exec(
        sandbox / "opt/bloodtorrent/bloodtorrent-gui",
        """#!/usr/bin/env bash
set -eu
python3 -c 'import json, os, sys; open(os.environ["FAKE_GUI_LOG"], "a").write(json.dumps({"exe": sys.argv[1], "args": sys.argv[2:], "cwd": os.getcwd(), "path": os.environ.get("PATH", "")}) + "\\n")' "$0" "$@"
if [[ -n "${FAKE_GUI_OUT:-}" ]]; then
    printf '%b' "$FAKE_GUI_OUT" >&2
fi
exit "${FAKE_GUI_EXIT:-0}"
""",
    )

    home = tmp / "launcher-home"
    rt = tmp / "launcher-rt"
    home.mkdir(mode=0o700)
    rt.mkdir(mode=0o700)

    gui_log = tmp / "gui-min.log"
    res = run(
        [str(sandbox / "bin/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "DISPLAY": ":99",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_GUI_LOG": str(gui_log),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res.returncode != 0 or not gui_log.is_file():
        raise RuntimeError("minimal env launcher failed: rc=%d %s%s" % (res.returncode, res.stdout, res.stderr))
    min_rec = json.loads(gui_log.read_text().splitlines()[0])
    if min_rec["exe"] != str(sandbox / "opt/bloodtorrent/bloodtorrent-gui") or min_rec["cwd"] != "/":
        raise RuntimeError("unexpected minimal env invocation: %r" % min_rec)
    if list(rt.glob("bloodtorrent-app.*")):
        raise RuntimeError("temp log file leaked after minimal env run")

    wl_sock_path = rt / "wayland-test"
    wl_srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        wl_srv.bind(str(wl_sock_path))
        wl_srv.listen(1)
        gui_wl_log = tmp / "gui-wl.log"
        res_wl = run(
            [str(sandbox / "opt/bloodtorrent/bloodtorrent-app")],
            cwd="/",
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(home),
                "XDG_RUNTIME_DIR": str(rt),
                "WAYLAND_DISPLAY": "wayland-test",
                "DBUS_SESSION_BUS_ADDRESS": "disabled:",
                "FAKE_GUI_LOG": str(gui_wl_log),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res_wl.returncode != 0 or not gui_wl_log.is_file():
            raise RuntimeError("wayland socket launcher failed: rc=%d %s" % (res_wl.returncode, res_wl.stderr))
    finally:
        wl_srv.close()
        wl_sock_path.unlink(missing_ok=True)
    checks.append("bloodtorrent-app works under minimal PATH=/usr/bin:/bin and cwd=/")

    hypr_log = tmp / "hypr.log"
    notify_log = tmp / "notify-hypr.log"
    gui_hypr_log = tmp / "gui-hypr.log"
    res_focus = run(
        [str(sandbox / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "HYPRLAND_INSTANCE_SIGNATURE": "test-instance",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_HYPR_CLIENTS": json.dumps([{"class": "bloodtorrent", "address": "0xdeadbeef"}]),
            "FAKE_HYPR_LOG": str(hypr_log),
            "FAKE_NOTIFY_LOG": str(notify_log),
            "FAKE_GUI_LOG": str(gui_hypr_log),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_focus.returncode != 0:
        raise RuntimeError("focus_existing failed: rc=%d %s" % (res_focus.returncode, res_focus.stderr))
    if gui_hypr_log.exists():
        raise RuntimeError("second start launched GUI instead of focusing existing window")
    if notify_log.exists():
        raise RuntimeError("unexpected notify-send on focus_existing")
    hypr_lines = hypr_log.read_text().splitlines()
    if not any("address:0xdeadbeef" in ln for ln in hypr_lines):
        raise RuntimeError("hyprctl dispatch did not focus address:0xdeadbeef: %r" % hypr_lines)

    hypr_fb_log = tmp / "hypr-fb.log"
    res_fb = run(
        [str(sandbox / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "HYPRLAND_INSTANCE_SIGNATURE": "test-instance",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_HYPR_CLIENTS": json.dumps([{"class": "", "initialClass": "bloodtorrent", "address": "0xfeedface"}]),
            "FAKE_HYPR_FAIL_LUA": "1",
            "FAKE_HYPR_LOG": str(hypr_fb_log),
            "FAKE_NOTIFY_LOG": str(notify_log),
            "FAKE_GUI_LOG": str(gui_hypr_log),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_fb.returncode != 0 or gui_hypr_log.exists():
        raise RuntimeError("focus_existing fallback failed: rc=%d %s" % (res_fb.returncode, res_fb.stderr))
    fb_lines = hypr_fb_log.read_text().splitlines()
    if not any("focuswindow address:0xfeedface" in ln for ln in fb_lines):
        raise RuntimeError("focus_existing did not fall back to focuswindow: %r" % fb_lines)

    hypr_arg_log = tmp / "hypr-arg.log"
    gui_arg_log = tmp / "gui-arg.log"
    magnet = "magnet:?xt=urn:btih:" + ("b" * 40)
    res_arg = run(
        [str(sandbox / "opt/bloodtorrent/bloodtorrent-app"), magnet],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "HYPRLAND_INSTANCE_SIGNATURE": "test-instance",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_HYPR_CLIENTS": json.dumps([{"class": "bloodtorrent", "address": "0xdeadbeef"}]),
            "FAKE_HYPR_LOG": str(hypr_arg_log),
            "FAKE_NOTIFY_LOG": str(notify_log),
            "FAKE_GUI_LOG": str(gui_arg_log),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_arg.returncode != 0 or not gui_arg_log.is_file():
        raise RuntimeError("launcher with arg did not forward to gui: rc=%d %s" % (res_arg.returncode, res_arg.stderr))
    arg_rec = json.loads(gui_arg_log.read_text().splitlines()[0])
    if arg_rec["args"] != [magnet]:
        raise RuntimeError("launcher did not pass magnet verbatim: %r" % arg_rec)
    if not any("address:0xdeadbeef" in ln for ln in hypr_arg_log.read_text().splitlines()):
        raise RuntimeError("launcher with arg did not focus window after forwarding")
    checks.append("bloodtorrent-app focuses existing Hyprland window (including fallback and magnet forward)")

    notify_nodisp = tmp / "notify-nodisp.log"
    res_nodisp = run(
        [str(installed_prefix / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_NOTIFY_LOG": str(notify_nodisp),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_nodisp.returncode != 1 or not res_nodisp.stderr.strip():
        raise RuntimeError("expected rc=1 and stderr without display, got %d %r" % (res_nodisp.returncode, res_nodisp.stderr))
    nodisp_args = json.loads(notify_nodisp.read_text().splitlines()[0])
    expected_plain_icon = str(installed_prefix / "share/icons/hicolor/scalable/apps/bloodtorrent.svg")
    if nodisp_args[:6] != ["-a", "BloodTorrent", "-i", expected_plain_icon, "--", "BloodTorrent could not start"]:
        raise RuntimeError("unexpected no-display notify-send args: %r" % nodisp_args)

    notify_stale = tmp / "notify-stale.log"
    res_stale = run(
        [str(installed_prefix / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "WAYLAND_DISPLAY": "wayland-missing",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_NOTIFY_LOG": str(notify_stale),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_stale.returncode != 1 or "BloodTorrent could not start" not in notify_stale.read_text():
        raise RuntimeError("stale WAYLAND_DISPLAY did not trigger failed-start notice")

    notify_fail = tmp / "notify-fail.log"
    gui_fail_log = tmp / "gui-fail.log"
    res_fail = run(
        [str(sandbox / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "DISPLAY": ":99",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_NOTIFY_LOG": str(notify_fail),
            "FAKE_GUI_LOG": str(gui_fail_log),
            "FAKE_GUI_EXIT": "2",
            "FAKE_GUI_OUT": "line1\n\nline2\nline3\n   \nline4\nline5\n",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_fail.returncode != 2:
        raise RuntimeError("expected rc=2 on gui failure, got %d" % res_fail.returncode)
    fail_args = json.loads(notify_fail.read_text().splitlines()[0])
    if fail_args[-2:] != ["BloodTorrent could not start", "line3\nline4\nline5"]:
        raise RuntimeError("unexpected non-zero exit notice: %r" % fail_args)
    if "line3\nline4\nline5" not in res_fail.stderr or "line1" in res_fail.stderr:
        raise RuntimeError("unexpected stderr on gui failure: %r" % res_fail.stderr)
    if list(rt.glob("bloodtorrent-app.*")):
        raise RuntimeError("temp log file leaked after gui failure")

    notify_empty = tmp / "notify-empty.log"
    res_empty = run(
        [str(sandbox / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "DISPLAY": ":99",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_NOTIFY_LOG": str(notify_empty),
            "FAKE_GUI_LOG": str(gui_fail_log),
            "FAKE_GUI_EXIT": "2",
            "FAKE_GUI_OUT": "",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_empty.returncode != 2:
        raise RuntimeError("expected rc=2 on empty gui failure, got %d" % res_empty.returncode)
    empty_args = json.loads(notify_empty.read_text().splitlines()[0])
    if empty_args[-2:] != ["BloodTorrent could not start", "Exited with code 2"]:
        raise RuntimeError("unexpected empty failure notice: %r" % empty_args)

    (sandbox / "opt/bloodtorrent/bloodtorrent-gui").unlink()
    notify_missing = tmp / "notify-missing.log"
    res_missing = run(
        [str(sandbox / "opt/bloodtorrent/bloodtorrent-app")],
        cwd="/",
        env={
            "PATH": "%s:/usr/bin:/bin" % fakebin,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(rt),
            "DISPLAY": ":99",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "FAKE_NOTIFY_LOG": str(notify_missing),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res_missing.returncode != 1 or "BloodTorrent could not start" not in notify_missing.read_text():
        raise RuntimeError("missing binary did not trigger failed-start notice")
    checks.append("bloodtorrent-app notifies on no-display, missing binary, and non-zero exit without leaking temp logs")


def run_runtime_guard_checks(checks):
    tmp = Path(tempfile.mkdtemp(prefix="bt-guard-check-"))
    try:
        script = r"""
import os, stat, subprocess, sys
from pathlib import Path

gui = Path(sys.argv[1])
tmp = Path(sys.argv[2])

def base_env():
    return {
        "PATH": "/usr/local/bin:/usr/bin",
        "LANG": "C.UTF-8",
        "TMPDIR": str(tmp),
    }

r1 = subprocess.run([str(gui)], env=base_env(), capture_output=True, text=True, timeout=10)
assert r1.returncode == 1, f"expected 1 when HOME & XDG unset, got {r1.returncode}"
assert r1.stderr.strip(), "expected stderr when runtime dir unavailable"
assert not Path("/tmp/bloodtorrent").exists(), "/tmp/bloodtorrent must not be created"
assert not Path("/tmp/torr.sock").exists(), "/tmp/torr.sock must not be created"

home2 = tmp / "home-only"
home2.mkdir(mode=0o700)
env2 = base_env()
env2["HOME"] = str(home2)
old_umask = os.umask(0o022)
try:
    r2 = subprocess.run([str(gui)], env=env2, capture_output=True, text=True, timeout=10)
finally:
    os.umask(old_umask)
assert r2.returncode == 2, f"expected 2 without display, got {r2.returncode}: {r2.stderr}"
bt_dir = home2 / ".local/state/torr/bloodtorrent"
q_dir = bt_dir / "incoming.d"
assert bt_dir.is_dir(), "expected private runtime dir under HOME"
assert stat.S_IMODE(bt_dir.stat().st_mode) == 0o700, f"expected 0700, got {oct(stat.S_IMODE(bt_dir.stat().st_mode))}"
assert stat.S_IMODE(q_dir.stat().st_mode) == 0o700, f"expected 0700 on incoming.d"
assert not (home2 / ".local/state/torr/torr.sock").exists(), "daemon should not start when window fails to open"

home3 = tmp / "home-sym"
rt3 = tmp / "rt-sym"
home3.mkdir(mode=0o700)
rt3.mkdir(mode=0o700)
(rt3 / "bloodtorrent").mkdir(mode=0o700)
victim = tmp / "lock-victim"
(rt3 / "bloodtorrent/gui.lock").symlink_to(victim)
env3 = base_env()
env3["HOME"] = str(home3)
env3["XDG_RUNTIME_DIR"] = str(rt3)
r3 = subprocess.run([str(gui)], env=env3, capture_output=True, text=True, timeout=10)
assert r3.returncode == 1, f"expected 1 on symlink gui.lock, got {r3.returncode}"
assert r3.stderr.strip(), "expected stderr on symlink gui.lock"
assert not victim.exists(), "gui.lock followed symlink"

env4 = base_env()
env4["HOME"] = str(home3)
env4["XDG_RUNTIME_DIR"] = "/proc/1/nonexistent_ro_dir"
r4 = subprocess.run([str(gui)], env=env4, capture_output=True, text=True, timeout=10)
assert r4.returncode == 1, f"expected 1 on unwritable XDG_RUNTIME_DIR, got {r4.returncode}"
assert r4.stderr.strip(), "expected stderr on unwritable XDG_RUNTIME_DIR"

home5 = tmp / "home-nodisp"
rt5 = tmp / "rt-nodisp"
home5.mkdir(mode=0o700)
rt5.mkdir(mode=0o700)
env5 = base_env()
env5["HOME"] = str(home5)
env5["XDG_RUNTIME_DIR"] = str(rt5)
r5 = subprocess.run([str(gui), "magnet:?xt=urn:btih:" + "a" * 40], env=env5, capture_output=True, text=True, timeout=10)
assert r5.returncode == 2, f"expected 2 on no-display launch with source, got {r5.returncode}"
assert not (home5 / ".local/state/torr/torr.sock").exists(), "no daemon socket should exist after window open failure"
"""
        res = run(
            [
                "unshare",
                "-rn",
                "sh",
                "-c",
                'ip link set lo up && exec python3 -c "$1" "$2" "$3"',
                "sh",
                script,
                str(GUI),
                str(tmp),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0:
            raise RuntimeError("runtime guard checks failed:\n%s\n%s" % (res.stdout, res.stderr))
        checks.append("runtime dir private permissions, no /tmp fallback, symlink lock refused, unwritable runtime exit 1, no-display spawns no daemon")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_remote_url_checks(checks):
    tmp = Path(tempfile.mkdtemp(prefix="bt-remote-check-"))
    try:
        res = run(
            [
                "unshare",
                "-rn",
                "sh",
                "-c",
                'ip link set lo up && ip addr add 93.184.216.34/32 dev lo && ip link add btnet0 type dummy && ip link set btnet0 up && ip addr add 93.184.216.35/32 dev btnet0 && exec python3 "$1" --remote-inner "$2"',
                "sh",
                str(Path(__file__).resolve()),
                str(tmp),
            ],
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=90,
        )
        if res.returncode != 0:
            raise RuntimeError("remote URL checks failed:\n%s\n%s" % (res.stdout, res.stderr))
        for line in res.stdout.splitlines():
            if line.startswith("CHECK: "):
                checks.append(line[7:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def remote_inner_main(tmp_dir):
    sys.path.insert(0, str(REPO / "tests"))
    import support

    root = Path(tmp_dir)
    home = root / "home"
    rt = root / "rt"
    home.mkdir(mode=0o700)
    rt.mkdir(mode=0o700)

    def make_torrent(name, salt):
        payload = (b"torrent-data-" * 32) + bytes([salt % 256])
        piece = hashlib.sha1(payload).digest()
        info = {
            "length": len(payload),
            "name": name,
            "piece length": 16384,
            "pieces": piece,
            "private": 1,
        }
        info_raw = support.bencode(info)
        info_hash = hashlib.sha1(info_raw).hexdigest()
        tbytes = b"d8:announce24:http://127.0.0.1:9/annou4:info" + info_raw + b"e"
        return tbytes, info_hash

    t_ok, ih_ok = make_torrent("Remote.OK.mkv", 1)
    t_redir, ih_redir = make_torrent("Remote.Redir.mkv", 2)
    t_glob, ih_glob = make_torrent("Remote.Glob.mkv", 3)
    t_iface, ih_iface = make_torrent("Remote.Iface.mkv", 4)
    t_blocked, ih_blocked = make_torrent("Remote.Blocked.mkv", 5)

    local_hits = []
    pub_paths = []
    if_paths = []
    lock = threading.Lock()

    class LocalHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                local_hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(t_blocked)))
            self.end_headers()
            self.wfile.write(t_blocked)

        def log_message(self, *args):
            pass

    local_srv = ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler)
    local_srv.daemon_threads = True
    local_port = local_srv.server_address[1]
    threading.Thread(target=local_srv.serve_forever, daemon=True).start()

    class PubHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                pub_paths.append(self.path)
            if self.path == "/ok.torrent":
                self.send_response(200)
                self.send_header("Content-Length", str(len(t_ok)))
                self.end_headers()
                self.wfile.write(t_ok)
            elif self.path == "/ok2.torrent":
                self.send_response(200)
                self.send_header("Content-Length", str(len(t_redir)))
                self.end_headers()
                self.wfile.write(t_redir)
            elif self.path == "/redir-ok":
                self.send_response(302)
                self.send_header("Location", "/ok2.torrent")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/redir-local":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%d/secret.torrent" % local_port)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/redir-ftp":
                self.send_response(302)
                self.send_header("Location", "ftp://93.184.216.34:9/x.torrent")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path.startswith("/redir-loop/"):
                hop = int(self.path.rsplit("/", 1)[1])
                self.send_response(302)
                self.send_header("Location", "/redir-loop/%d" % (hop + 1))
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/[1-5].torrent":
                self.send_response(200)
                self.send_header("Content-Length", str(len(t_glob)))
                self.end_headers()
                self.wfile.write(t_glob)
            elif self.path == "/oversize.torrent":
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                chunk = b"a" * 65536
                header = ("%x\r\n" % len(chunk)).encode()
                try:
                    for _ in range(280):
                        self.wfile.write(header + chunk + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    pass
            elif self.path in ("/if-missing.torrent", "/if-bad.torrent", "/if-wrong.torrent"):
                self.send_response(200)
                self.send_header("Content-Length", str(len(t_blocked)))
                self.end_headers()
                self.wfile.write(t_blocked)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, *args):
            pass

    pub_srv = ThreadingHTTPServer(("93.184.216.34", 0), PubHandler)
    pub_srv.daemon_threads = True
    pub_port = pub_srv.server_address[1]
    threading.Thread(target=pub_srv.serve_forever, daemon=True).start()

    class IfHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                if_paths.append(self.path)
            if self.path == "/iface.torrent":
                self.send_response(200)
                self.send_header("Content-Length", str(len(t_iface)))
                self.end_headers()
                self.wfile.write(t_iface)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, *args):
            pass

    if_srv = ThreadingHTTPServer(("93.184.216.35", 0), IfHandler)
    if_srv.daemon_threads = True
    if_port = if_srv.server_address[1]
    threading.Thread(target=if_srv.serve_forever, daemon=True).start()

    cfg = home / ".config/torr/config.toml"
    cfg.parent.mkdir(parents=True)
    dl = home / "Downloads/torr"
    support.write_config(cfg, dl, support.free_port())
    sock = home / ".local/state/torr/torr.sock"
    base_env = {
        "PATH": "/usr/local/bin:/usr/bin",
        "HOME": str(home),
        "USER": os.environ.get("USER", "user"),
        "LANG": "C.UTF-8",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_RUNTIME_DIR": str(rt),
        "NO_AT_BRIDGE": "1",
        "SDL_AUDIODRIVER": "dummy",
        "WLR_BACKENDS": "headless",
        "WLR_LIBINPUT_NO_DEVICES": "1",
        "WLR_RENDER_DRM_DEVICE": "/dev/dri/renderD128",
        "LIBSEAT_BACKEND": "seatd",
        "SEATD_SOCK": "/nonexistent",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
    }
    daemon = support.Daemon(
        "remote-daemon",
        str(BINARY),
        cfg,
        sock,
        root / "daemon.log",
        base_env,
        support.free_port(),
    )
    cage_proc = None
    try:
        support.wait_health(daemon)
        cage_log = open(root / "cage.log", "wb")
        bwrap_cmd = [
            "bwrap",
            "--as-pid-1",
            "--unshare-pid",
            "--unshare-ipc",
            "--ro-bind", "/", "/",
            "--dev", "/dev",
        ]
        for dev_pattern in ("/dev/nvidia*", "/dev/dri/renderD*"):
            for dev_path in sorted(Path("/").glob(dev_pattern.lstrip("/"))):
                bwrap_cmd.extend(["--dev-bind", str(dev_path), str(dev_path)])
        if Path("/usr/share/xdg-desktop-portal/portals/hyprland.portal").exists():
            bwrap_cmd.extend(["--ro-bind", "/dev/null", "/usr/share/xdg-desktop-portal/portals/hyprland.portal"])
        bwrap_cmd.extend([
            "--proc", "/proc",
            "--tmpfs", "/tmp",
            "--bind", str(root), str(root),
        ])
        if str(GUI.parent).startswith("/tmp/"):
            bwrap_cmd.extend(["--ro-bind", str(GUI.parent), str(GUI.parent)])
        bwrap_cmd.extend([
            "--chdir", str(home),
            "/usr/bin/cage", "--", str(GUI),
        ])
        cage_proc = subprocess.Popen(
            bwrap_cmd,
            env=base_env,
            stdin=subprocess.DEVNULL,
            stdout=cage_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        lock_file = rt / "bloodtorrent/gui.lock"
        q_dir = rt / "bloodtorrent/incoming.d"
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if lock_file.exists() and q_dir.is_dir():
                break
            if cage_proc.poll() is not None:
                raise RuntimeError("cage exited early: %s" % (root / "cage.log").read_text(errors="replace"))
            time.sleep(0.05)
        time.sleep(0.6)

        def forward(url):
            r = run([str(GUI), url], env=base_env, capture_output=True, text=True, timeout=5)
            if r.returncode != 0:
                raise RuntimeError("forward failed for %s: rc=%d %s" % (url, r.returncode, r.stderr))

        def torrent_hashes():
            code, raw = support.unix_request(sock, "GET", "/api/v1/torrents")
            assert code == 200
            return {t["info_hash"] for t in json.loads(raw)["torrents"]}

        def wait_hash(ih, timeout=8.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if ih in torrent_hashes():
                    return
                time.sleep(0.1)
            raise TimeoutError("timed out waiting for %s; have %s" % (ih, torrent_hashes()))

        def wait_queue_empty(timeout=5.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if not list(q_dir.glob("*.item")):
                    return
                time.sleep(0.05)
            raise TimeoutError("queue did not drain")

        for bad_url in (
            "http://127.0.0.1:%d/secret.torrent" % local_port,
            "http://localhost:%d/secret.torrent" % local_port,
            "http://10.9.8.1:9/x.torrent",
            "http://169.254.1.1:9/x.torrent",
            "http://100.64.0.1:9/x.torrent",
            "http://[::1]:9/x.torrent",
            "http://user@93.184.216.34:%d/ok.torrent" % pub_port,
            "http://93.184.216.34:%d/ok.torrent extra" % pub_port,
            "http://93.184.216.34:%d/redir-local" % pub_port,
            "http://93.184.216.34:%d/redir-ftp" % pub_port,
            "http://93.184.216.34:%d/redir-loop/0" % pub_port,
            "http://93.184.216.34:%d/oversize.torrent" % pub_port,
        ):
            forward(bad_url)
        wait_queue_empty(10.0)
        time.sleep(1.5)
        assert torrent_hashes() == set(), "rejected URLs added torrents: %s" % torrent_hashes()
        assert local_hits == [], "loopback server received hits: %s" % local_hits
        loop_hops = [p for p in pub_paths if p.startswith("/redir-loop/")]
        assert len(loop_hops) <= 6, "redirect loop exceeded 5 redirects: %s" % loop_hops
        assert list((rt / "bloodtorrent").glob("*.torrent")) == [], "unexpected temp torrent file in runtime dir"
        print("CHECK: remote URL non-public, userinfo, unsafe redirect, redirect-loop, and >16MiB rejections", flush=True)

        forward("http://93.184.216.34:%d/[1-5].torrent" % pub_port)
        wait_hash(ih_glob)
        glob_reqs = [p for p in pub_paths if p == "/[1-5].torrent" or re.match(r"^/[1-5]\.torrent$", p)]
        assert glob_reqs == ["/[1-5].torrent"], "globbing occurred: %s" % glob_reqs
        print("CHECK: remote URL bracket path fetched literally without globbing", flush=True)

        forward("HTTP://93.184.216.34:%d/ok.torrent" % pub_port)
        wait_hash(ih_ok)
        forward("http://93.184.216.34:%d/redir-ok" % pub_port)
        wait_hash(ih_redir)
        assert list((rt / "bloodtorrent").glob("*.torrent")) == [], "remote fetch wrote temp torrent file"
        print("CHECK: remote URL valid 200 and public 302 fetched in-memory with 0 temp files", flush=True)

        code, _ = support.unix_request(sock, "PATCH", "/api/v1/config", {"bind_interface": "no-such-if0"})
        assert code == 400, "expected 400 for missing bind_interface, got %d" % code

        code, _ = support.unix_request(sock, "PATCH", "/api/v1/config", {"bind_interface": "-bad"})
        assert code == 400, "expected 400 for invalid bind_interface, got %d" % code

        code, _ = support.unix_request(sock, "PATCH", "/api/v1/config", {"bind_interface": "btnet0"})
        assert code == 200, "expected 200 for btnet0 bind_interface, got %d" % code
        forward("http://93.184.216.35:%d/iface.torrent" % if_port)
        wait_hash(ih_iface)
        assert "/iface.torrent" in if_paths

        subprocess.run(["ip", "link", "del", "btnet0"], check=True)
        forward("http://93.184.216.34:%d/if-missing.torrent" % pub_port)
        wait_queue_empty()
        time.sleep(0.8)
        assert "/if-missing.torrent" not in pub_paths, "removed bind_interface did not fail closed"
        assert ih_blocked not in torrent_hashes()
        print("CHECK: remote URL honors bind_interface and fails closed when interface vanishes", flush=True)
        return 0
    finally:
        if cage_proc is not None and cage_proc.poll() is None:
            try:
                os.killpg(cage_proc.pid, signal.SIGTERM)
                cage_proc.wait(timeout=3)
            except Exception:
                try:
                    os.killpg(cage_proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        daemon.stop()
        local_srv.shutdown()
        pub_srv.shutdown()
        if_srv.shutdown()


def current_user_unit():
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            part = line.rsplit("/", 1)[-1]
            if part.endswith(".scope"):
                return part
    except Exception:
        pass
    return ""


def check_coredumps(since):
    unit = current_user_unit()
    queries = (
        [
            ["coredumpctl", "list", "--since", since, "_SYSTEMD_USER_UNIT=" + unit],
            ["coredumpctl", "list", "--since", since, "bloodtorrent", "bloodtorrent-gui"],
        ]
        if unit
        else [["coredumpctl", "list", "--since", since]]
    )
    for cmd in queries:
        core = run(cmd, text=True, capture_output=True)
        core_text = (core.stdout + core.stderr).strip()
        if "No coredumps found" not in core_text:
            return core_text
    return ""


def outer_main():
    if not BINARY.is_file() or not GUI.is_file():
        print("FAIL: missing binaries %s / %s (run linux/build.sh)" % (BINARY, GUI), file=sys.stderr)
        return 2
    meta = REPO / "tests" / ".tmp" / SESSION
    if meta.exists():
        run([str(HIDDEN), "stop", SESSION], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    py = python_path()
    env = os.environ.copy()
    env["BT_PYTHON"] = py
    env["BLOODTORRENT_BIN"] = str(BINARY)
    before = set(process_lines())
    since = time.strftime("%Y-%m-%d %H:%M:%S")
    outer_checks = []
    try:
        run_installer_checks(outer_checks)
        run_runtime_guard_checks(outer_checks)
        run_remote_url_checks(outer_checks)
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        return 1

    started = run(
        [
            str(HIDDEN),
            "start",
            SESSION,
            "--wayland",
            "--standin",
            "real",
            "--size",
            "1824x1240",
            "--",
            py,
            str(Path(__file__).resolve()),
            "--inner",
        ],
        env=env,
        text=True,
        capture_output=True,
    )
    if started.returncode != 0:
        print("FAIL: hidden start failed: %s%s" % (started.stdout, started.stderr), file=sys.stderr)
        return 1
    base = Path(meta.read_text().strip())
    outdir = base / "home" / "window-e2e"
    finished = outdir / "finished.json"
    results = outdir / "results.json"
    err = outdir / "error.txt"
    result = None
    error_text = ""
    deadline = time.monotonic() + 240.0
    try:
        while time.monotonic() < deadline:
            if finished.is_file():
                try:
                    state = json.loads(finished.read_text())
                except Exception:
                    state = {"status": "error"}
                if state.get("status") == "ok" and results.is_file():
                    result = json.loads(results.read_text())
                else:
                    error_text = err.read_text() if err.is_file() else "inner failed"
                break
            if not base.exists():
                error_text = "session base disappeared"
                break
            time.sleep(0.1)
        if result is not None:
            copied = copy_proof(outdir)
            print("shots copied: %s" % copied)
        elif not error_text:
            error_text = "timeout waiting for inner window_e2e"
    finally:
        if result is None and outdir.is_dir():
            try:
                copied = copy_proof(outdir)
                print("failure artifacts copied: %s" % copied, file=sys.stderr)
                log = outdir / "steps.log"
                if log.is_file():
                    print(log.read_text(), file=sys.stderr)
            except Exception as exc:
                print("copy failure artifacts failed: %s" % exc, file=sys.stderr)
        stopped = run([str(HIDDEN), "stop", SESSION], text=True, capture_output=True)
        if stopped.returncode != 0:
            error_text += "\nhidden stop failed: " + stopped.stdout + stopped.stderr
    if error_text:
        print("FAIL: %s" % error_text, file=sys.stderr)
        return 1
    if result.get("status") != "ok":
        print("FAIL: %s" % json.dumps(result)[:2000], file=sys.stderr)
        return 1
    if base.exists() or meta.exists():
        print("FAIL: session folder or meta remained: %s %s" % (base, meta), file=sys.stderr)
        return 1
    after = set(process_lines()) - before
    our_tokens = (str(BINARY), str(GUI), str(HIDDEN))
    leftovers = [line for line in after if any(token in line for token in our_tokens)]
    if leftovers:
        print("FAIL: leftover processes: %s" % leftovers, file=sys.stderr)
        return 1
    core_text = check_coredumps(since)
    if core_text:
        print("FAIL: coredumps found:\n%s" % core_text, file=sys.stderr)
        return 1
    checks = outer_checks + result.get("checks", [])
    print("window_e2e PASS: %d checks" % len(checks))
    for name in checks:
        print("  ok  %s" % name)
    for entry in result.get("evidence", []):
        print("  evidence  %s" % entry)
    print("coredumps: none since %s" % since)
    print("leftover processes: none")
    return 0


def inner_main():
    sys.path.insert(0, str(REPO / "tests"))
    import support

    home = Path(os.environ["HOME"])
    root = home / "window-e2e"
    logs = root / "logs"
    shots = root / "shots"
    fixtures_dir = root / "fixtures"
    for directory in (root, logs, shots, fixtures_dir):
        directory.mkdir(parents=True, exist_ok=True)
    py = python_path()
    scale = 2.0
    bwrap_home = Path("/run/bt/home")
    if home != bwrap_home:
        raise RuntimeError("unexpected HOME %s" % home)
    checks = []
    evidence = []

    def log(message):
        line = "%s %s" % (time.strftime("%H:%M:%S"), message)
        print(line, flush=True)
        with open(root / "steps.log", "a") as handle:
            handle.write(line + "\n")

    def check(name, condition, detail=""):
        if not condition:
            raise RuntimeError("check failed: %s %s" % (name, detail))
        checks.append(name)
        log("PASS %s %s" % (name, detail))

    def run_shell(command, **kwargs):
        return subprocess.run(command, text=True, capture_output=True, **kwargs)

    def mouse(*args):
        result = run_shell([py, str(REPO / "tests/session/mouse.py"), *args], env=os.environ.copy())
        if result.returncode != 0:
            raise RuntimeError("mouse failed: %s %s" % (result.stdout, result.stderr))

    def click(x, y):
        px = int(round(x * scale + 0.5))
        py_coord = int(round(y * scale + 0.5))
        mouse("move", str(px), str(py_coord), "click")
        time.sleep(0.16)

    def key(*args):
        result = run_shell(["wtype", *args], env=os.environ.copy())
        if result.returncode != 0:
            raise RuntimeError("wtype failed: %s %s" % (result.stdout, result.stderr))
        time.sleep(0.12)

    def type_text(text):
        result = run_shell(["wtype", "--", text], env=os.environ.copy())
        if result.returncode != 0:
            raise RuntimeError("wtype text failed: %s %s" % (result.stdout, result.stderr))
        time.sleep(0.15)

    def ctrl(*keys):
        key("-M", "ctrl", *keys, "-m", "ctrl")

    def shot(name):
        path = shots / (name + ".png")
        result = run_shell(["grim", str(path)], env=os.environ.copy())
        if result.returncode != 0:
            raise RuntimeError("grim failed: %s %s" % (result.stdout, result.stderr))
        log("shot %s" % name)
        return path

    def wait_until(predicate, timeout, interval=0.08, label="condition"):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                value = predicate()
            except Exception as exc:
                value = None
                last = exc
            if value:
                return value
            time.sleep(interval)
        raise TimeoutError("timed out waiting for %s (%s)" % (label, last))

    standin_source = """#!/usr/bin/python3
import json, os, sys, time
from pathlib import Path
name = Path(sys.argv[0]).name
root = Path(os.environ["HOME"]) / "window-e2e"
logs = root / "logs"
logs.mkdir(parents=True, exist_ok=True)
record = {"argv": sys.argv, "pid": os.getpid(), "t": time.time()}
with open(logs / (name + ".jsonl"), "a") as handle:
    handle.write(json.dumps(record) + "\\n")
if name == "wl-paste":
    clip = root / "clipboard.txt"
    if clip.exists():
        sys.stdout.write(clip.read_text())
elif name == "zenity":
    control = root / "zenity.json"
    if control.exists():
        data = json.loads(control.read_text())
        time.sleep(float(data.get("sleep", 0)))
        if data.get("out") is not None:
            sys.stdout.write(str(data["out"]) + "\\n")
        sys.exit(int(data.get("rc", 0)))
    sys.exit(1)
"""

    def setup_standins():
        bin_dir = home / "bin"
        bin_dir.mkdir(exist_ok=True)
        for name in ("mpv", "xdg-open", "zenity", "wl-paste"):
            path = bin_dir / name
            path.write_text(standin_source)
            path.chmod(0o755)
        curl_link = bin_dir / "curl"
        if curl_link.exists() or curl_link.is_symlink():
            curl_link.unlink()
        curl_link.symlink_to("/usr/bin/curl")
        return bin_dir

    def read_log(name):
        path = logs / (name + ".jsonl")
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def clear_log(name):
        path = logs / (name + ".jsonl")
        if path.exists():
            path.unlink()

    def write_zenity(rc=0, out="", sleep=0.0):
        (root / "zenity.json").write_text(json.dumps({"rc": rc, "out": out, "sleep": sleep}))

    def slug_name(name):
        out = []
        prev_dash = True
        for ch in name:
            lower = ch.lower() if "A" <= ch <= "Z" else ch
            if ("a" <= lower <= "z") or ("0" <= lower <= "9"):
                out.append(lower)
                prev_dash = False
            elif not prev_dash:
                out.append("-")
                prev_dash = True
        slug = "".join(out).strip("-")
        return slug or "torrent"

    def setup_fixtures(tracker_port, seeder_download_dir):
        fixtures = {}

        def make(key, name, size):
            payload = random.Random(key).randbytes(size)
            piece_len = 262144
            pieces = b"".join(
                hashlib.sha1(payload[i : i + piece_len]).digest()
                for i in range(0, len(payload), piece_len)
            )
            info = {
                "length": len(payload),
                "name": name,
                "piece length": piece_len,
                "pieces": pieces,
                "private": 1,
            }
            info_raw = support.bencode(info)
            info_hash = hashlib.sha1(info_raw).hexdigest()
            announce = "http://127.0.0.1:%d/announce" % tracker_port
            torrent_bytes = (
                b"d8:announce" + support.bencode(announce) + b"4:info" + info_raw + b"e"
            )
            slug = slug_name(name)
            folder = "%s-%s" % (slug, info_hash[:8])
            seeded = seeder_download_dir / folder / name
            seeded.parent.mkdir(parents=True, exist_ok=True)
            seeded.write_bytes(payload)
            torrent_path = fixtures_dir / (key + ".torrent")
            torrent_path.write_bytes(torrent_bytes)
            expected = home / "Downloads" / "torr" / folder / name
            item = {
                "key": key,
                "name": name,
                "size": size,
                "payload": payload,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "info_hash": info_hash,
                "torrent_bytes": torrent_bytes,
                "torrent_path": torrent_path,
                "folder": folder,
                "expected_path": expected,
                "slug": slug,
            }
            fixtures[key] = item
            return item

        make("film", "Film.InProgress.mkv", 4 * 1024 * 1024)
        make("magnet", "Magnet.Clip.mkv", 2 * 1024 * 1024)
        make("upper", "Upper.Magnet.mkv", 512 * 1024)
        make("audio", "Audio Track & Tone.mp3", 2 * 1024 * 1024)
        make("book", "Book.Novel.epub", 600 * 1024)
        make("files", "Files.Remote.iso", 1024 * 1024)
        make("hold", "Hold.Film.mkv", 8 * 1024 * 1024)
        make("cli", "CLI.Start.mkv", 512 * 1024)
        make("local", "Local.Path.mkv", 512 * 1024)
        make("rel", "Rel.Subdir.mkv", 256 * 1024)
        make("multi1", "Multi.First.mkv", 256 * 1024)
        make("multi2", "Multi.Second.mkv", 256 * 1024)
        return fixtures

    def tracker_handler(state):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/fixtures/"):
                    with state["lock"]:
                        state["fixture_hits"].append(self.path)
                    name = self.path.split("/fixtures/", 1)[1].split("?", 1)[0]
                    data = state["served"].get(name)
                    if data is None:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-bittorrent")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if not self.path.startswith("/announce"):
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                with state["lock"]:
                    port = state["peer_port"]
                if port:
                    peers = socket.inet_aton("127.0.0.1") + struct.pack(">H", port)
                else:
                    peers = b""
                body = b"d8:intervali1e5:peers" + str(len(peers)).encode() + b":" + peers + b"e"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        return Handler

    def unix_call(sock, method, path, body=None, timeout=5.0):
        raw = support.unix_request(sock, method, path, body=body, timeout=timeout)
        return raw[0], raw[1]

    def parse_json(raw):
        return json.loads(raw[1])

    def health(sock):
        return parse_json(unix_call(sock, "GET", "/api/v1/health"))

    def torrent_list(sock):
        return parse_json(unix_call(sock, "GET", "/api/v1/torrents"))["torrents"]

    def catalog(sock):
        return parse_json(unix_call(sock, "GET", "/api/v1/catalog"))["entries"]

    def find_torrent(sock, info_hash):
        for item in torrent_list(sock):
            if item.get("info_hash") == info_hash:
                return item
        return None

    def wait_torrent(sock, info_hash, predicate, timeout, label):
        def probe():
            item = find_torrent(sock, info_hash)
            if item is not None and predicate(item):
                return item
            return None

        return wait_until(probe, timeout, 0.08, label)

    def row_index(sock, info_hash):
        for idx, item in enumerate(torrent_list(sock)):
            if item.get("info_hash") == info_hash:
                return idx
        return None

    def transfer_y(idx):
        return 57.0 + idx * 64.0 + 32.0

    def library_y(idx):
        return 57.0 + idx * 85.0 + 42.5

    def menu_top(idx, item_count=3, row_h=64.0, vh=620.0, scroll_y=0.0):
        panel_h = 16.0 + item_count * 36.25
        btn_top = 57.0 + idx * row_h + (row_h - 30.0) / 2.0 - scroll_y
        below_top = btn_top + 30.0 + 6.0
        above_top = btn_top - 6.0 - panel_h
        min_top = 63.0
        bottom_limit = vh - 12.0
        max_top = max(min_top, bottom_limit - panel_h)
        if below_top >= min_top and below_top + panel_h <= bottom_limit:
            return below_top
        if above_top >= min_top and above_top + panel_h <= bottom_limit:
            return above_top
        return max_top if below_top > max_top else min_top

    def menu_item_y(idx, item_index, item_count=3, row_h=64.0, vh=620.0, scroll_y=0.0):
        return menu_top(idx, item_count=item_count, row_h=row_h, vh=vh, scroll_y=scroll_y) + 8.0 + item_index * 36.25 + 18.125

    def verify_download(item):
        path = item["expected_path"]
        wait_until(lambda: path.is_file() and path.stat().st_size == item["size"], 20.0, 0.08, "file " + item["name"])
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        check(
            "sha256 %s" % item["name"],
            digest == item["sha256"],
            "%s bytes=%d" % (digest, path.stat().st_size),
        )

    def wait_ui_poll():
        time.sleep(1.1)

    def launch_gui(env, log_name, args=None, cwd=None):
        handle = open(root / log_name, "wb")
        proc = subprocess.Popen(
            [str(GUI)] + list(args or []),
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=cwd,
        )
        return proc, handle

    def clear_field():
        click(400.0, 338.0)
        ctrl("k", "a")
        key("-k", "BackSpace")

    def dismiss_toast():
        click(456.0, 585.0)
        time.sleep(0.15)

    state = {
        "lock": threading.Lock(),
        "peer_port": 0,
        "served": {},
        "fixture_hits": [],
    }
    tracker = None
    tracker_thread = None
    seeder = None
    downloader = None
    gui = None
    gui_handle = None
    gui2 = None
    gui2_handle = None
    wl_copy_started = False
    wl_copy_proc = None
    old_pid = None
    new_pid = None
    seeder_stopped = False
    outcome = {"status": "error"}
    try:
        mouse("resize", "1824", "1240", "2")
        bin_dir = setup_standins()
        gui_env = os.environ.copy()
        gui_env["PATH"] = str(bin_dir)
        tracker = ThreadingHTTPServer(("127.0.0.1", 0), tracker_handler(state))
        tracker.daemon_threads = True
        tracker_thread = threading.Thread(target=tracker.serve_forever, daemon=True)
        tracker_thread.start()
        tracker_port = tracker.server_address[1]
        seeder_root = root / "seeder"
        seeder_out = seeder_root / "out"
        seeder_out.mkdir(parents=True, exist_ok=True)
        fixtures = setup_fixtures(tracker_port, seeder_out)
        state["served"]["Files.Remote.torrent"] = fixtures["files"]["torrent_bytes"]

        seeder_env, seeder_sock = support.daemon_env(seeder_root, "seeder")
        seeder_cfg = seeder_root / "seeder.toml"
        support.write_config(seeder_cfg, seeder_out, support.free_port())
        seeder = support.Daemon(
            "seeder",
            str(BINARY),
            seeder_cfg,
            seeder_sock,
            seeder_root / "seeder.log",
            seeder_env,
            support.free_port(),
            extra_args=["--loopback"],
        )
        support.wait_health(seeder)
        seeder_pid = health(seeder_sock)["pid"]
        for item in fixtures.values():
            code, raw = support.unix_request(
                seeder_sock,
                "POST",
                "/api/v1/torrents",
                {"source": str(item["torrent_path"]), "private": True},
            )
            if code != 200:
                raise RuntimeError("seeder add failed %s: %s" % (item["key"], raw[:200]))
        wait_until(
            lambda: len(torrent_list(seeder_sock)) == len(fixtures)
            and all(t.get("finished") for t in torrent_list(seeder_sock)),
            15.0,
            0.1,
            "seeder fixtures ready",
        )
        seeder_stats = parse_json(support.unix_request(seeder_sock, "GET", "/api/v1/stats"))
        peer_port = int(seeder_stats["network"]["listen_port"])
        check("two real engines", peer_port > 0 and seeder_pid > 0, "seeder pid=%d port=%d" % (seeder_pid, peer_port))
        state["peer_port"] = peer_port

        default_cfg = home / ".config" / "torr" / "config.toml"
        default_cfg.parent.mkdir(parents=True, exist_ok=True)
        download_dir = home / "Downloads" / "torr"
        support.write_config(default_cfg, download_dir, support.free_port())
        with open(default_cfg, "a") as handle:
            handle.write("peer_connect_timeout_ms = 20000\npeer_read_write_timeout_ms = 30000\n")
        dl_api = support.free_port()
        downloader_sock = home / ".local/state/torr/torr.sock"
        downloader = support.Daemon(
            "downloader",
            str(BINARY),
            default_cfg,
            downloader_sock,
            root / "downloader.log",
            os.environ.copy(),
            dl_api,
            extra_args=["--loopback"],
        )
        support.wait_health(downloader)
        initial_health = health(downloader_sock)
        old_pid = int(initial_health["pid"])
        check(
            "downloader engine loopback real",
            old_pid != seeder_pid and initial_health.get("loopback_only") is True,
            "pid=%d" % old_pid,
        )

        gui, gui_handle = launch_gui(gui_env, "gui-first.log")
        time.sleep(2.4)
        check("window process alive", gui.poll() is None)
        shot("01-empty-real-engine")

        click(840.0, 28.0)
        time.sleep(0.25)
        click(790.0, 140.0)
        time.sleep(0.45)
        shot("01b-linux-cast-toast")
        check("linux cast scan handled without crash", gui.poll() is None)
        click(450.0, 450.0)
        dismiss_toast()

        film = fixtures["film"]
        code, raw = unix_call(
            downloader_sock,
            "POST",
            "/api/v1/torrents",
            {"source": str(film["torrent_path"]), "paused": True, "private": True},
        )
        if code != 200:
            raise RuntimeError("paused add failed: %s" % raw[:200])
        film_paused = wait_torrent(downloader_sock, film["info_hash"], lambda t: t.get("paused"), 3.0, "film paused")
        check("preloaded download not finished", not film_paused.get("finished"), "progress=%s" % film_paused.get("progress_pct"))
        time.sleep(2.6)
        shot("02-inprogress-paused")

        before_watch = torrent_list(downloader_sock)
        film_row = row_index(downloader_sock, film["info_hash"])
        check("in-progress row visible data", film_row == 0)
        click(810.0, transfer_y(film_row))
        entry = wait_until(
            lambda: (read_log("mpv") or [None])[-1] if read_log("mpv") else None,
            4.0,
            0.1,
            "watch while downloading mpv",
        )
        argv = entry["argv"]
        expected_fragment = "/api/v1/torrents/%s/stream/0/%s" % (film["info_hash"], film["name"])
        check(
            "watch while downloading stream url",
            len(argv) == 3 and argv[1] == "--" and re.match(r"^http://127\.0\.0\.1:\d+/[0-9a-f]{64}/api/v1/", argv[2]) is not None and argv[2].endswith(expected_fragment),
            argv[2],
        )
        check("watch while downloading was unfinished", not before_watch[film_row].get("finished"))
        shot("03-watch-while-downloading")
        wait_torrent(downloader_sock, film["info_hash"], lambda t: t.get("finished") and t.get("state") == "seeding", 15.0, "film finished")
        verify_download(film)

        click(876.0, transfer_y(0))
        time.sleep(0.25)
        shot("04-row-menu")
        click(820.0, menu_item_y(0, 1))
        wait_torrent(downloader_sock, film["info_hash"], lambda t: t.get("paused") is True, 4.0, "pause")
        time.sleep(0.35)
        shot("05-paused-menu")
        click(450.0, 450.0)
        time.sleep(0.2)

        extra_dirs = [
            download_dir / "backup-00000001",
            download_dir / "c",
            download_dir / "old-download",
            download_dir / "new-download",
        ]
        (extra_dirs[0]).mkdir(parents=True, exist_ok=True)
        (extra_dirs[0] / "note.txt").write_text("unrelated-1")
        (extra_dirs[1]).mkdir(parents=True, exist_ok=True)
        (extra_dirs[1] / "note.txt").write_text("unrelated-c")
        (extra_dirs[2]).mkdir(parents=True, exist_ok=True)
        (extra_dirs[2] / "old.mkv").write_bytes(b"old-mkv")
        (extra_dirs[3]).mkdir(parents=True, exist_ok=True)
        (extra_dirs[3] / "new.mkv").write_bytes(b"new-mkv")

        click(508.0, 28.0)
        time.sleep(1.2)
        lib_entries = catalog(downloader_sock)
        idx_by_dir = {entry["dir"]: idx for idx, entry in enumerate(lib_entries)}
        check(
            "library scanned active and unrelated folders",
            str(extra_dirs[0]) in idx_by_dir
            and str(extra_dirs[1]) in idx_by_dir
            and str(extra_dirs[2]) in idx_by_dir
            and str(extra_dirs[3]) in idx_by_dir
            and str(film["expected_path"].parent) in idx_by_dir,
            str(list(idx_by_dir.keys())),
        )

        unrel_idx = idx_by_dir[str(extra_dirs[0])]
        clear_log("xdg-open")
        click(876.0, library_y(unrel_idx))
        time.sleep(0.25)
        shot("05b-library-unmanaged-menu")
        click(820.0, menu_item_y(unrel_idx, 2, item_count=3, row_h=85.0))
        time.sleep(0.3)
        check(
            "unmanaged library folder cannot trigger remove or delete active torrent",
            find_torrent(downloader_sock, film["info_hash"]) is not None and film["expected_path"].is_file(),
        )
        click(876.0, library_y(unrel_idx))
        time.sleep(0.25)
        click(820.0, menu_item_y(unrel_idx, 0, item_count=1, row_h=85.0))
        unrel_open = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "unmanaged open folder")
        check("unmanaged library open folder targets own dir", unrel_open["argv"][1:] == [str(extra_dirs[0])])

        old_idx = idx_by_dir[str(extra_dirs[2])]
        new_idx = idx_by_dir[str(extra_dirs[3])]
        clear_log("xdg-open")
        click(876.0, library_y(old_idx))
        time.sleep(0.25)
        click(820.0, menu_item_y(old_idx, 0, item_count=1, row_h=85.0))
        old_open = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "old-download open")
        clear_log("xdg-open")
        click(876.0, library_y(new_idx))
        time.sleep(0.25)
        click(820.0, menu_item_y(new_idx, 0, item_count=1, row_h=85.0))
        new_open = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "new-download open")
        check(
            "duplicate suffix library folders open distinct paths",
            old_open["argv"][1:] == [str(extra_dirs[2])] and new_open["argv"][1:] == [str(extra_dirs[3])],
            "%s vs %s" % (old_open["argv"], new_open["argv"]),
        )

        film_lib_idx = idx_by_dir[str(film["expected_path"].parent)]
        click(876.0, library_y(film_lib_idx))
        time.sleep(0.25)
        shot("05c-library-paused-active-menu")
        click(820.0, menu_item_y(film_lib_idx, 1, item_count=3, row_h=85.0))
        wait_torrent(downloader_sock, film["info_hash"], lambda t: t.get("paused") is False, 4.0, "library resume")
        check("library menu resumed paused active transfer", True)
        click(450.0, 450.0)
        time.sleep(0.2)
        for d in extra_dirs:
            shutil.rmtree(d, ignore_errors=True)
        click(420.0, 28.0)
        time.sleep(0.35)
        shot("06-resumed")

        click(328.0, 28.0)
        time.sleep(0.3)
        clear_log("mpv")
        clear_log("xdg-open")
        click(400.0, 338.0)
        type_text("; touch shell-hit")
        key("-k", "Return")
        time.sleep(0.55)
        check(
            "nonsense adds nothing and launches nothing",
            len(torrent_list(downloader_sock)) == 1
            and not (home / "shell-hit").exists()
            and len(read_log("mpv")) == 0
            and len(read_log("xdg-open")) == 0,
        )
        shot("07-nonsense-error")
        dismiss_toast()
        clear_field()
        type_text("magnet:?xt=urn:btih:bad")
        key("-k", "Return")
        time.sleep(0.55)
        check(
            "bad magnet adds nothing and launches nothing",
            len(torrent_list(downloader_sock)) == 1
            and len(read_log("mpv")) == 0
            and len(read_log("xdg-open")) == 0,
        )
        shot("07b-invalid-magnet-error")
        dismiss_toast()
        clear_field()

        for blocked_name in ("script.sh", "launcher.desktop", "index.html"):
            blocked = home / blocked_name
            blocked.write_text("#!/bin/sh\necho blocked\n")
            clear_log("xdg-open")
            clear_log("mpv")
            type_text(str(blocked))
            key("-k", "Return")
            time.sleep(0.45)
            check(
                "unsupported local file rejected %s" % blocked_name,
                len(read_log("xdg-open")) == 0 and len(read_log("mpv")) == 0,
            )
            dismiss_toast()
            clear_field()

        mailto_book = home / "mailto:book.epub"
        mailto_book.write_bytes(b"mailto-epub")
        clear_log("xdg-open")
        type_text("mailto:book.epub")
        key("-k", "Return")
        mailto_entry = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "mailto epub xdg")
        check(
            "colon filename prefixed with ./ for xdg-open",
            mailto_entry["argv"][1:] == ["./mailto:book.epub"],
            str(mailto_entry["argv"]),
        )
        clear_field()

        (root / "clipboard.txt").write_text(str(home / "script.sh"))
        clear_log("xdg-open")
        clear_log("mpv")
        click(200.0, 28.0)
        time.sleep(0.15)
        ctrl("k", "v")
        time.sleep(0.55)
        check(
            "unfocused ctrl+v does not auto-launch arbitrary local files",
            len(read_log("xdg-open")) == 0 and len(read_log("mpv")) == 0,
        )
        dismiss_toast()
        clear_field()

        upper_item = fixtures["upper"]
        upper_magnet = "MAGNET:?xt=urn:btih:%s&dn=%s&tr=%s&x.pe=127.0.0.1:%d" % (
            upper_item["info_hash"],
            quote(upper_item["name"]),
            quote("http://127.0.0.1:%d/announce" % tracker_port, safe=""),
            peer_port,
        )
        type_text(upper_magnet)
        key("-k", "Return")
        wait_torrent(downloader_sock, upper_item["info_hash"], lambda t: t.get("finished"), 15.0, "uppercase magnet finished")
        verify_download(upper_item)
        check("uppercase MAGNET scheme accepted", find_torrent(downloader_sock, upper_item["info_hash"]) is not None)

        click(328.0, 28.0)
        time.sleep(0.3)
        magnet_fixture = fixtures["magnet"]
        magnet = "magnet:?xt=urn:btih:%s&dn=%s&tr=%s&x.pe=127.0.0.1:%d" % (
            magnet_fixture["info_hash"],
            quote(magnet_fixture["name"]),
            quote("http://127.0.0.1:%d/announce" % tracker_port, safe=""),
            peer_port,
        )
        (root / "clipboard.txt").write_text(magnet)
        clear_log("wl-paste")
        click(400.0, 338.0)
        ctrl("k", "v")
        paste_entry = wait_until(lambda: read_log("wl-paste")[-1] if read_log("wl-paste") else None, 3.0, 0.08, "wl-paste fallback")
        check(
            "ctrl+v uses wl-paste fallback args",
            paste_entry["argv"][1:] == ["--no-newline", "--type", "text"],
            str(paste_entry["argv"]),
        )
        check("ctrl+v pasted into field without adding", len(torrent_list(downloader_sock)) == 2)
        time.sleep(0.25)
        shot("08-ctrl-v-pasted")
        key("-k", "Return")
        wait_torrent(downloader_sock, magnet_fixture["info_hash"], lambda t: True, 8.0, "magnet added")
        wait_torrent(downloader_sock, magnet_fixture["info_hash"], lambda t: t.get("finished"), 18.0, "magnet finished")
        wait_ui_poll()
        shot("09-magnet-added")
        verify_download(magnet_fixture)

        audio = fixtures["audio"]
        click(328.0, 28.0)
        time.sleep(0.3)
        write_zenity(0, str(audio["torrent_path"]), 3.5)
        clear_log("zenity")
        t_zen_start = time.monotonic()
        click(545.0, 385.0)
        time.sleep(0.2)
        click(545.0, 385.0)
        time.sleep(0.15)
        click(420.0, 28.0)
        time.sleep(0.2)
        film_idx_now = row_index(downloader_sock, film["info_hash"])
        click(876.0, transfer_y(film_idx_now))
        time.sleep(0.2)
        click(820.0, menu_item_y(film_idx_now, 1))
        wait_torrent(downloader_sock, film["info_hash"], lambda t: t.get("paused") is True, 1.5, "pause while zenity open")
        pause_elapsed = time.monotonic() - t_zen_start
        click(820.0, menu_item_y(film_idx_now, 1))
        wait_torrent(downloader_sock, film["info_hash"], lambda t: t.get("paused") is False, 1.5, "resume while zenity open")
        click(450.0, 450.0)
        shot("10-zenity-picker-background")
        picker_entries = read_log("zenity")
        check("duplicate zenity click ignored while open", len(picker_entries) == 1, "count=%d" % len(picker_entries))
        check("worker actions stay responsive while zenity open", pause_elapsed < 2.5, "elapsed=%.2fs" % pause_elapsed)
        picker_argv = picker_entries[0]["argv"][1:]
        check(
            "zenity picker argv filter",
            picker_argv[0] == "--file-selection"
            and any(arg.startswith("--title=") for arg in picker_argv)
            and any(arg.startswith("--file-filter=") and ".torrent" in arg for arg in picker_argv),
            str(picker_argv),
        )
        wait_torrent(downloader_sock, audio["info_hash"], lambda t: t.get("finished"), 15.0, "audio finished")
        wait_ui_poll()
        shot("11-zenity-added-audio")
        verify_download(audio)
        audio_row = row_index(downloader_sock, audio["info_hash"])
        clear_log("mpv")
        click(810.0, transfer_y(audio_row))
        listen_entry = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 4.0, 0.08, "listen mpv")
        listen_argv = listen_entry["argv"]
        encoded_audio = "Audio%20Track%20%26%20Tone.mp3"
        check(
            "listen spawns mpv stream url with encoded name",
            len(listen_argv) == 3
            and listen_argv[1] == "--"
            and listen_argv[2].endswith("/api/v1/torrents/%s/stream/0/%s" % (audio["info_hash"], encoded_audio)),
            listen_argv[2],
        )

        count_before = len(torrent_list(downloader_sock))
        click(328.0, 28.0)
        time.sleep(0.25)
        clear_log("mpv")
        clear_log("xdg-open")
        write_zenity(1, "", 0.0)
        click(545.0, 385.0)
        time.sleep(0.5)
        check(
            "zenity cancel harmless",
            len(torrent_list(downloader_sock)) == count_before
            and len(read_log("mpv")) == 0
            and len(read_log("xdg-open")) == 0,
        )
        shot("12-zenity-cancel")
        zenity_path = bin_dir / "zenity"
        zenity_off = bin_dir / "zenity.off"
        zenity_path.rename(zenity_off)
        try:
            click(545.0, 385.0)
            time.sleep(0.55)
            check(
                "zenity missing adds nothing",
                len(torrent_list(downloader_sock)) == count_before
                and len(read_log("mpv")) == 0
                and len(read_log("xdg-open")) == 0,
            )
            shot("13-zenity-missing")
        finally:
            zenity_off.rename(zenity_path)
        dismiss_toast()

        spaced_clip = home / " leading space clip.mp4"
        spaced_clip.write_bytes(b"spaced-video")
        write_zenity(0, str(spaced_clip), 0.0)
        clear_log("mpv")
        click(545.0, 385.0)
        spaced_entry = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 3.0, 0.08, "spaced zenity mpv")
        check("zenity preserves leading space in filename", spaced_entry["argv"][1:] == ["--", str(spaced_clip)], str(spaced_entry["argv"]))

        weird = home / "Odd; touch shell-hit.epub"
        weird.write_bytes(b"weird-book")
        write_zenity(0, str(weird), 0.0)
        clear_log("xdg-open")
        click(545.0, 385.0)
        weird_entry = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "xdg open weird")
        check(
            "no shell with spaced semicolon path",
            not (home / "shell-hit.epub").exists()
            and weird_entry["argv"][1:] == [str(weird)],
            str(weird_entry["argv"]),
        )
        shot("14-path-safety-open")

        dash_video = home / "-dash clip.mp4"
        dash_video.write_bytes(b"dash-video")
        clear_log("mpv")
        clear_field()
        type_text("-dash clip.mp4")
        key("-k", "Return")
        dash_entry = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 3.0, 0.08, "dash mpv")
        check(
            "dash path mpv after -- one argv",
            dash_entry["argv"][1:] == ["--", "-dash clip.mp4"],
            str(dash_entry["argv"]),
        )
        shot("15-dash-local-media")

        dash_book = home / "-dash.epub"
        dash_book.write_bytes(b"dash-book")
        clear_log("xdg-open")
        clear_field()
        type_text("-dash.epub")
        key("-k", "Return")
        dash_book_entry = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "dash xdg")
        check(
            "dash path xdg-open prefixed",
            dash_book_entry["argv"][1:] == ["./-dash.epub"],
            str(dash_book_entry["argv"]),
        )

        local_item = fixtures["local"]
        clear_field()
        type_text("~/window-e2e/fixtures/local.torrent")
        key("-k", "Return")
        wait_torrent(downloader_sock, local_item["info_hash"], lambda t: t.get("finished"), 15.0, "home tilde torrent finished")
        wait_ui_poll()
        verify_download(local_item)
        check("tilde local torrent path added", row_index(downloader_sock, local_item["info_hash"]) is not None)
        shot("15b-home-tilde-torrent")

        swedish_video = home / "My Video åäö.mp4"
        swedish_video.write_bytes(b"sv-video")
        plain_video = home / "plain.mp4"
        plain_video.write_bytes(b"plain-video")
        clear_log("mpv")
        click(328.0, 28.0)
        time.sleep(0.25)
        clear_field()
        type_text("file:///run/bt/home/My%20Video%20%C3%A5%C3%A4%C3%B6.mp4")
        key("-k", "Return")
        sv_entry = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 3.0, 0.08, "file uri utf8 mpv")
        check("file:// URI percent-decodes spaces and Swedish UTF-8", sv_entry["argv"][1:] == ["--", str(swedish_video)], str(sv_entry["argv"]))

        clear_log("mpv")
        clear_field()
        type_text("FILE://LOCALHOST/run/bt/home/plain.mp4")
        key("-k", "Return")
        lh_entry = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 3.0, 0.08, "file localhost mpv")
        check("FILE://LOCALHOST/ URI accepted case-insensitively", lh_entry["argv"][1:] == ["--", str(plain_video)], str(lh_entry["argv"]))

        clear_log("mpv")
        clear_log("xdg-open")
        for bad_uri in (
            "file://otherhost/run/bt/home/plain.mp4",
            "file:///run/bt/home/bad%00.mp4",
            "file:///run/bt/home/bad%ZZ.mp4",
        ):
            clear_field()
            type_text(bad_uri)
            key("-k", "Return")
            time.sleep(0.35)
            dismiss_toast()
        check("invalid file:// URIs rejected", len(read_log("mpv")) == 0 and len(read_log("xdg-open")) == 0)

        book = fixtures["book"]
        (root / "clipboard.txt").write_text(str(book["torrent_path"]))
        wl_copy_proc = subprocess.Popen(
            ["wl-copy", "--foreground", str(book["torrent_path"])],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=os.environ.copy(),
        )
        wl_copy_started = True
        time.sleep(0.35)
        clear_log("wl-paste")
        click(368.0, 385.0)
        wait_torrent(downloader_sock, book["info_hash"], lambda t: t.get("finished"), 15.0, "book finished")
        wait_ui_poll()
        check("paste button used ui clipboard before wl-paste", len(read_log("wl-paste")) == 0)
        shot("16-paste-button-book")
        verify_download(book)
        book_row = row_index(downloader_sock, book["info_hash"])
        clear_log("xdg-open")
        click(810.0, transfer_y(book_row))
        read_entry = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "read xdg")
        check(
            "read uses xdg-open own path",
            read_entry["argv"][1:] == [str(book["expected_path"])],
            str(read_entry["argv"]),
        )
        if wl_copy_started:
            try:
                wl_copy_proc.terminate()
                wl_copy_proc.wait(timeout=2)
            except Exception:
                pass
            wl_copy_started = False

        files_item = fixtures["files"]
        click(328.0, 28.0)
        time.sleep(0.25)
        clear_field()
        type_text("http://127.0.0.1:%d/fixtures/Files.Remote.torrent" % tracker_port)
        click(716.0, 338.0)
        time.sleep(0.8)
        check(
            "loopback remote torrent URL rejected",
            find_torrent(downloader_sock, files_item["info_hash"]) is None and state["fixture_hits"] == [],
            str(state["fixture_hits"]),
        )
        dismiss_toast()

        clear_field()
        type_text(str(files_item["torrent_path"]))
        click(716.0, 338.0)
        wait_torrent(downloader_sock, files_item["info_hash"], lambda t: t.get("finished"), 15.0, "files torrent finished")
        wait_ui_poll()
        verify_download(files_item)
        files_row = row_index(downloader_sock, files_item["info_hash"])
        clear_log("xdg-open")
        click(810.0, transfer_y(files_row))
        folder_entry = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "open folder")
        check(
            "open folder uses xdg-open folder",
            folder_entry["argv"][1:] == [str(files_item["expected_path"].parent)],
            str(folder_entry["argv"]),
        )

        rows_now = torrent_list(downloader_sock)
        check("at least 6 rows for small-window menu check", len(rows_now) >= 6, "count=%d" % len(rows_now))
        mouse("resize", "1520", "960", "2")
        time.sleep(0.5)
        row5 = rows_now[5]
        clear_log("xdg-open")
        click(725.0, transfer_y(5))
        time.sleep(0.3)
        shot("17-small-window-row5-menu")
        click(668.0, menu_item_y(5, 0, item_count=3, row_h=64.0, vh=480.0))
        row5_open = wait_until(lambda: read_log("xdg-open")[-1] if read_log("xdg-open") else None, 3.0, 0.08, "small window row5 open")
        check("small-window 760x480 row 5 menu opens on-screen and clicks", row5_open["argv"][1:] == [row5["output_folder"]], str(row5_open["argv"]))
        mouse("resize", "1824", "1240", "2")
        time.sleep(0.4)

        sentinel = download_dir / "keep-me.txt"
        sentinel.write_text("unrelated\n")
        magnet_row = row_index(downloader_sock, magnet_fixture["info_hash"])
        click(876.0, transfer_y(magnet_row))
        time.sleep(0.25)
        click(820.0, menu_item_y(magnet_row, 2))
        time.sleep(0.3)
        shot("18-confirm-remove")
        click(820.0, menu_item_y(magnet_row, 0))
        wait_until(lambda: find_torrent(downloader_sock, magnet_fixture["info_hash"]) is None, 4.0, 0.08, "keep remove")
        check("remove keep keeps own files", magnet_fixture["expected_path"].is_file())
        time.sleep(0.5)
        shot("19-removed-keep")

        files_row = row_index(downloader_sock, files_item["info_hash"])
        files_folder = files_item["expected_path"].parent
        click(876.0, transfer_y(files_row))
        time.sleep(0.25)
        click(820.0, menu_item_y(files_row, 2))
        time.sleep(0.3)
        shot("20-confirm-delete")
        click(820.0, menu_item_y(files_row, 1))
        wait_until(lambda: find_torrent(downloader_sock, files_item["info_hash"]) is None, 4.0, 0.08, "delete remove")
        wait_until(lambda: not files_folder.exists(), 4.0, 0.08, "own folder deleted")
        check("delete keeps unrelated and siblings", sentinel.is_file() and film["expected_path"].is_file())
        time.sleep(0.5)
        shot("21-removed-delete")
        dismiss_toast()

        rel_dir = root / "rel-subdir"
        rel_dir.mkdir(exist_ok=True)
        shutil.copy2(fixtures["rel"]["torrent_path"], rel_dir / "sample.torrent")
        rel_res = run(
            [str(GUI), "sample.torrent"],
            cwd=str(rel_dir),
            env=gui_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        check("relative .torrent second instance exits zero", rel_res.returncode == 0)
        wait_torrent(downloader_sock, fixtures["rel"]["info_hash"], lambda t: t.get("finished"), 15.0, "relative torrent finished")
        verify_download(fixtures["rel"])

        multi_res = run(
            [str(GUI), "--", str(fixtures["multi1"]["torrent_path"]), str(fixtures["multi2"]["torrent_path"])],
            env=gui_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        check("multi-arg %U second instance exits zero", multi_res.returncode == 0)
        wait_torrent(downloader_sock, fixtures["multi1"]["info_hash"], lambda t: t.get("finished"), 15.0, "multi1 finished")
        wait_torrent(downloader_sock, fixtures["multi2"]["info_hash"], lambda t: t.get("finished"), 15.0, "multi2 finished")
        check("multi-arg %U added all arguments", True)
        for key_done in ("rel", "multi1", "multi2"):
            code, _ = unix_call(
                downloader_sock,
                "DELETE",
                "/api/v1/torrents/%s?delete_files=false" % fixtures[key_done]["info_hash"],
            )
            assert code == 200, "cleanup keep-files failed for %s: %d" % (key_done, code)

        conc_dir = root / "conc-media"
        conc_dir.mkdir(exist_ok=True)
        conc_files = []
        for idx in range(12):
            p = conc_dir / ("conc-%02d.mp4" % idx)
            p.write_bytes(b"mp4-data")
            conc_files.append(p)
        clear_log("mpv")
        procs = [
            subprocess.Popen(
                [str(GUI), str(p)],
                env=gui_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for p in conc_files
        ]
        for proc in procs:
            assert proc.wait(timeout=8) == 0
        expected_set = {str(p) for p in conc_files}
        wait_until(
            lambda: expected_set.issubset({e["argv"][2] for e in read_log("mpv") if len(e["argv"]) == 3}),
            12.0,
            0.1,
            "all 12 concurrent queued items",
        )
        check("12 concurrent second-instance writers lose 0 items", True)

        hold = fixtures["hold"]
        os.kill(seeder.proc.pid, signal.SIGSTOP)
        seeder_stopped = True
        gui_count_before = len([line for line in process_lines() if str(GUI) in line])
        seconds = run(
            [str(GUI), str(hold["torrent_path"])],
            env=gui_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        check("second instance exits zero", seconds.returncode == 0)
        forwarded = wait_torrent(downloader_sock, hold["info_hash"], lambda t: True, 8.0, "forwarded hold torrent")
        check("forwarded while unfinished", not forwarded.get("finished"), "progress=%s" % forwarded.get("progress_pct"))
        check("no second gui", len([line for line in process_lines() if str(GUI) in line]) == gui_count_before)
        check("no second engine", len([line for line in process_lines() if str(BINARY) in line and " daemon " in line]) == 2)
        check("same downloader pid after forward", int(health(downloader_sock)["pid"]) == old_pid)
        wait_ui_poll()
        shot("22-cli-forwarded-downloading")

        check("first gui still alive before close", gui.poll() is None)
        write_zenity(0, "", 10.0)
        clear_log("zenity")
        ctrl("k", "o")
        zen_open_entry = wait_until(lambda: read_log("zenity")[-1] if read_log("zenity") else None, 3.0, 0.05, "zenity started before quit")
        zen_pid = int(zen_open_entry["pid"])
        t_quit = time.monotonic()
        ctrl("q")
        code = gui.wait(timeout=2.0)
        quit_s = time.monotonic() - t_quit
        check("window quits promptly while zenity open", code == 0 and quit_s < 1.5, "rc=%d %.2fs" % (code, quit_s))
        wait_until(lambda: not Path("/proc/%d" % zen_pid).exists(), 2.0, 0.05, "zenity terminated on quit")
        check("zenity child terminated on window close", True)
        check("engine alive after window close", int(health(downloader_sock)["pid"]) == old_pid)
        held_after = find_torrent(downloader_sock, hold["info_hash"])
        check("download survives window close", held_after is not None and not held_after.get("finished"))
        os.kill(seeder.proc.pid, signal.SIGCONT)
        seeder_stopped = False
        wait_torrent(downloader_sock, hold["info_hash"], lambda t: t.get("finished") and t.get("state") == "seeding", 15.0, "hold finished after close")
        verify_download(hold)
        after_close = find_torrent(downloader_sock, hold["info_hash"])
        check("seeding alive after window close", after_close.get("state") == "seeding" and after_close.get("finished"))
        evidence.append("download finished after window closed; daemon pid=%d still seeding" % old_pid)

        cli_item = fixtures["cli"]
        cli_magnet = "magnet:?xt=urn:btih:%s&dn=%s&tr=%s&x.pe=127.0.0.1:%d" % (
            cli_item["info_hash"],
            quote(cli_item["name"]),
            quote("http://127.0.0.1:%d/announce" % tracker_port, safe=""),
            peer_port,
        )
        gui2, gui2_handle = launch_gui(gui_env, "gui-restart.log", [cli_magnet])
        wait_torrent(downloader_sock, cli_item["info_hash"], lambda t: t.get("finished"), 18.0, "cli magnet finished")
        check("restart window alive immediately after zenity quit", gui2.poll() is None)
        check("restart reuses daemon", int(health(downloader_sock)["pid"]) == old_pid)
        check("first instance cli magnet adds", find_torrent(downloader_sock, cli_item["info_hash"]) is not None)
        verify_download(cli_item)
        wait_ui_poll()
        shot("23-restart-downloads")
        click(508.0, 28.0)
        time.sleep(1.2)
        shot("24-restart-library")
        entries = catalog(downloader_sock)
        engine_folders = {item["output_folder"]: item for item in torrent_list(downloader_sock)}
        chosen = None
        chosen_idx = None
        for idx, entry in enumerate(entries[:5]):
            if entry.get("content_kind") != "video":
                continue
            if entry.get("dir") in engine_folders:
                chosen = entry
                chosen_idx = idx
                break
        check("library has finished video", chosen is not None, "%d entries" % len(entries))
        clear_log("mpv")
        click(810.0, library_y(chosen_idx))
        restart_watch = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 4.0, 0.08, "library watch")
        matched_hash = engine_folders[chosen["dir"]]["info_hash"]
        check(
            "library watch uses engine stream url",
            len(restart_watch["argv"]) == 3
            and restart_watch["argv"][1] == "--"
            and restart_watch["argv"][2].startswith("http://127.0.0.1:")
            and ("/api/v1/torrents/%s/stream/" % matched_hash) in restart_watch["argv"][2],
            restart_watch["argv"][2],
        )

        os.kill(old_pid, signal.SIGTERM)
        try:
            downloader.proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            raise RuntimeError("downloader did not stop on SIGTERM")
        time.sleep(2.7)
        shot("25-dead-engine-toast")
        dismiss_toast()
        local_restart = home / "local-restart.mp4"
        local_restart.write_bytes(b"local-video")
        clear_log("mpv")
        click(328.0, 28.0)
        time.sleep(0.3)
        clear_field()
        type_text(str(local_restart))
        key("-k", "Return")
        new_health = wait_until(
            lambda: (lambda h: h if h.get("pid") != old_pid and h.get("status") == "ok" else None)(health(downloader_sock)) if downloader_sock.exists() else None,
            8.0,
            0.12,
            "daemon restarted",
        )
        check(
            "dead engine restarted on next action",
            int(new_health["pid"]) != old_pid and new_health.get("loopback_only") is False,
            "new pid=%s" % new_health["pid"],
        )
        new_pid = int(new_health["pid"])
        restart_entry = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 4.0, 0.08, "restart action mpv")
        check(
            "restart action played local path",
            restart_entry["argv"][1:] == ["--", str(local_restart)],
            str(restart_entry["argv"]),
        )
        shot("26-after-dead-engine-restart")
        click(508.0, 28.0)
        time.sleep(1.2)
        shot("27-restarted-engine-library")
        entries_after = catalog(downloader_sock)
        check("library rescanned after engine restart", len(entries_after) >= 3, "%d entries" % len(entries_after))
        fallback_entry = None
        fallback_idx = None
        for idx, entry in enumerate(entries_after[:5]):
            if entry.get("content_kind") == "video" and entry.get("main_file_path"):
                fallback_entry = entry
                fallback_idx = idx
                break
        check("library has fallback video", fallback_entry is not None)
        clear_log("mpv")
        click(810.0, library_y(fallback_idx))
        fallback_mpv = wait_until(lambda: read_log("mpv")[-1] if read_log("mpv") else None, 4.0, 0.08, "library fallback mpv")
        check(
            "library playback fallback after engine restart",
            len(fallback_mpv["argv"]) == 3
            and fallback_mpv["argv"][1] == "--"
            and fallback_mpv["argv"][2] == fallback_entry["main_file_path"],
            fallback_mpv["argv"][2],
        )
        ctrl("q")
        code2 = gui2.wait(timeout=5)
        check("restarted window closes zero", code2 == 0)
        result = {
            "status": "ok",
            "checks": checks,
            "evidence": evidence,
            "new_pid": new_pid,
            "sha256": {item["name"]: item["sha256"] for item in fixtures.values()},
        }
        (root / "results.json").write_text(json.dumps(result, indent=2))
        outcome["status"] = "ok"
        return 0
    except Exception:
        error = traceback.format_exc()
        (root / "error.txt").write_text(error)
        print(error, flush=True)
        return 1
    finally:
        for proc in (gui, gui2):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        for handle in (gui_handle, gui2_handle):
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass
        if wl_copy_started and wl_copy_proc is not None and wl_copy_proc.poll() is None:
            wl_copy_proc.terminate()
            try:
                wl_copy_proc.wait(timeout=2)
            except Exception:
                wl_copy_proc.kill()
        try:
            if downloader_sock.exists():
                unix_call(downloader_sock, "POST", "/api/v1/shutdown")
        except Exception:
            pass
        deadline = time.monotonic() + 3.0
        while new_pid is not None and Path("/proc/%d" % new_pid).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        try:
            if downloader is not None and downloader.proc.poll() is None:
                downloader.proc.terminate()
                try:
                    downloader.proc.wait(timeout=2)
                except Exception:
                    downloader.proc.kill()
        except Exception:
            pass
        if seeder_stopped and seeder is not None:
            try:
                os.kill(seeder.proc.pid, signal.SIGCONT)
            except Exception:
                pass
        try:
            if seeder is not None:
                seeder.stop()
        except Exception:
            pass
        if tracker is not None:
            try:
                tracker.shutdown()
                tracker.server_close()
            except Exception:
                pass
        if tracker_thread is not None:
            tracker_thread.join(timeout=1.0)
        (root / "finished.json").write_text(json.dumps(outcome))


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--inner":
        return inner_main()
    if len(sys.argv) >= 3 and sys.argv[1] == "--remote-inner":
        return remote_inner_main(sys.argv[2])
    return outer_main()


if __name__ == "__main__":
    sys.exit(main())
