import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent


def bencode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, str):
        return bencode(value.encode())
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = sorted(
            (k.encode() if isinstance(k, str) else k, v) for k, v in value.items()
        )
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(type(value))


def binary():
    return Path(os.environ.get("BLOODTORRENT_BIN", REPO / "out" / "bloodtorrent"))


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def raw_http(sock, method, path, body=None, headers=None, timeout=5.0):
    sock.settimeout(timeout)
    hdr = "%s %s HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n" % (method, path)
    if headers:
        for k, v in headers.items():
            hdr += "%s: %s\r\n" % (k, v)
    data = b""
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            if not headers or "Content-Type" not in headers:
                hdr += "Content-Type: application/json\r\n"
        elif isinstance(body, str):
            data = body.encode()
        else:
            data = bytes(body)
        hdr += "Content-Length: %d\r\n" % len(data)
    hdr += "\r\n"
    sock.sendall(hdr.encode() + data)
    chunks = []
    while True:
        try:
            part = sock.recv(65536)
        except socket.timeout:
            break
        if not part:
            break
        chunks.append(part)
    raw = b"".join(chunks)
    sep = raw.find(b"\r\n\r\n")
    if sep < 0:
        raise RuntimeError("bad HTTP response")
    status_line = raw[:sep].split(b"\r\n", 1)[0].decode("latin1")
    code = int(status_line.split()[1])
    return code, raw[sep + 4 :]


def unix_request(sock_path, method, path, body=None, headers=None, timeout=5.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        return raw_http(s, method, path, body=body, headers=headers, timeout=timeout)
    finally:
        s.close()


def tcp_request(port, method, path, body=None, headers=None, timeout=5.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body).encode()
                if "Content-Type" not in hdrs:
                    hdrs["Content-Type"] = "application/json"
            elif isinstance(body, str):
                data = body.encode()
            else:
                data = bytes(body)
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def control_request(sock_path, api_port, method, path, body=None, headers=None, timeout=5.0):
    if sock_path and Path(sock_path).exists():
        try:
            return unix_request(
                sock_path, method, path, body=body, headers=headers, timeout=timeout
            )
        except OSError:
            pass
    return tcp_request(
        api_port, method, path, body=body, headers=headers, timeout=timeout
    )


def daemon_env(root, name):
    base = root / ("home-%s" % name)
    env = os.environ.copy()
    for sub in (
        "home",
        "xdg-config",
        "xdg-data",
        "xdg-state",
        "xdg-cache",
        "xdg-runtime",
    ):
        d = base / sub
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    env["HOME"] = str(base / "home")
    env["XDG_CONFIG_HOME"] = str(base / "xdg-config")
    env["XDG_DATA_HOME"] = str(base / "xdg-data")
    env["XDG_STATE_HOME"] = str(base / "xdg-state")
    env["XDG_CACHE_HOME"] = str(base / "xdg-cache")
    env["XDG_RUNTIME_DIR"] = str(base / "xdg-runtime")
    sock = base / "home" / ".local" / "state" / "torr" / "torr.sock"
    return env, sock


def write_config(path, download_dir, api_port=0, bind_interface=None, listen_port=0):
    lines = [
        "download_dir = " + json.dumps(str(download_dir)),
        'api_bind = "127.0.0.1:%d"' % api_port,
        "listen_port = %d" % listen_port,
        "enable_tcp = true",
        "enable_utp = false",
        "enable_dht = false",
        "enable_lsd = false",
        "enable_upnp = false",
        "auto_inject_trackers = false",
        "worker_threads = 1",
    ]
    if bind_interface is not None:
        lines.append("bind_interface = " + json.dumps(bind_interface))
    path.write_text("\n".join(lines) + "\n")


class Daemon:
    def __init__(
        self,
        name,
        binary_path,
        config_path,
        sock_path,
        log_path,
        env,
        api_port,
        extra_args=None,
        prlimit=False,
    ):
        self.name = name
        self.sock_path = sock_path
        self.api_port = api_port
        self.log_path = Path(log_path)
        self.log_file = open(log_path, "wb")
        cmd = []
        if prlimit:
            cmd.extend(["prlimit", "--core=1:1"])
        cmd.extend(
            [
                str(binary_path),
                "--config",
                str(config_path),
                "daemon",
                "--foreground",
            ]
        )
        if extra_args:
            cmd.extend(extra_args)
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
        self.stopped = False

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        if self.proc.poll() is None:
            try:
                control_request(
                    self.sock_path, self.api_port, "POST", "/api/v1/shutdown", timeout=2.0
                )
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    self.proc.wait(timeout=3.0)
        try:
            self.log_file.close()
        except Exception:
            pass

    def log_tail(self):
        try:
            data = self.log_path.read_bytes()
        except OSError:
            return ""
        return data[-4000:].decode("utf-8", "replace")


def wait_health(daemon, timeout=10.0):
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if daemon.proc.poll() is not None:
            raise RuntimeError(
                "%s exited early with code %s" % (daemon.name, daemon.proc.returncode)
            )
        try:
            status, raw = control_request(
                daemon.sock_path,
                daemon.api_port,
                "GET",
                "/api/v1/health",
                timeout=1.0,
            )
            if status == 200:
                health = json.loads(raw)
                if health.get("status") == "ok":
                    return health
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.05)
    raise TimeoutError("%s health timeout: %s" % (daemon.name, last_error))


def check_inner_env(root):
    if os.environ.get("BLOODTORRENT_SANDBOX") != "1":
        print("FAIL: inner mode must run inside the sandbox", file=sys.stderr)
        return False
    for key in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
    ):
        value = os.environ.get(key, "")
        if not value or not value.startswith(str(root)):
            print("FAIL: %s is not inside %s" % (key, root), file=sys.stderr)
            return False
    return True


def run_sandbox(script, prefix):
    temp_root = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        for sub in (
            "home",
            "xdg-config",
            "xdg-data",
            "xdg-state",
            "xdg-cache",
            "xdg-runtime",
        ):
            (temp_root / sub).mkdir(mode=0o700)
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("XDG_") or key.startswith("TORR_"):
                del env[key]
        env.update(
            {
                "HOME": str(temp_root / "home"),
                "XDG_CONFIG_HOME": str(temp_root / "xdg-config"),
                "XDG_DATA_HOME": str(temp_root / "xdg-data"),
                "XDG_STATE_HOME": str(temp_root / "xdg-state"),
                "XDG_CACHE_HOME": str(temp_root / "xdg-cache"),
                "XDG_RUNTIME_DIR": str(temp_root / "xdg-runtime"),
                "TMPDIR": str(temp_root),
                "BLOODTORRENT_SANDBOX": "1",
            }
        )
        cmd = [
            "unshare",
            "-rn",
            "sh",
            "-c",
            'ip link set lo up && exec python3 "$1" --inner "$2"',
            "sh",
            str(Path(script).resolve()),
            str(temp_root),
        ]
        completed = subprocess.run(cmd, env=env)
        rc = completed.returncode
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
    if temp_root.exists():
        print("FAIL: temp folder still exists: %s" % temp_root, file=sys.stderr)
        return 1
    if rc == 0:
        print("temp folder removed: %s" % temp_root)
    return rc


def make_magnet(info_hash_hex, trackers=None, peers=None):
    parts = ["magnet:?xt=urn:btih:%s" % info_hash_hex]
    for tracker in trackers or []:
        parts.append("tr=" + tracker)
    for peer in peers or []:
        parts.append("x.pe=" + peer)
    return "&".join(parts)
