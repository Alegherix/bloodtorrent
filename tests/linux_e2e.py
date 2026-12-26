#!/usr/bin/env python3
import hashlib
import http.client
import json
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


REPO = Path(__file__).resolve().parent.parent
BINARY = Path(os.environ.get("BLOODTORRENT_BIN", REPO / "out" / "bloodtorrent"))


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


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def unix_request(sock_path, method, path, body=None, timeout=5.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        data = b""
        headers = "%s %s HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n" % (
            method,
            path,
        )
        if body is not None:
            data = json.dumps(body).encode()
            headers += "Content-Type: application/json\r\nContent-Length: %d\r\n" % len(data)
        headers += "\r\n"
        s.sendall(headers.encode() + data)
        chunks = []
        while True:
            try:
                piece = s.recv(65536)
            except socket.timeout:
                break
            if not piece:
                break
            chunks.append(piece)
    finally:
        s.close()
    raw = b"".join(chunks)
    sep = raw.find(b"\r\n\r\n")
    if sep < 0:
        raise RuntimeError("bad HTTP response")
    status_line = raw[:sep].split(b"\r\n", 1)[0].decode("latin1")
    status = int(status_line.split()[1])
    return status, raw[sep + 4 :]


def daemon_env(root, name):
    home = root / ("home-%s" % name)
    env = os.environ.copy()
    for sub in (
        "home",
        "xdg-config",
        "xdg-data",
        "xdg-state",
        "xdg-cache",
        "xdg-runtime",
    ):
        d = home / sub
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    env["HOME"] = str(home / "home")
    env["XDG_CONFIG_HOME"] = str(home / "xdg-config")
    env["XDG_DATA_HOME"] = str(home / "xdg-data")
    env["XDG_STATE_HOME"] = str(home / "xdg-state")
    env["XDG_CACHE_HOME"] = str(home / "xdg-cache")
    env["XDG_RUNTIME_DIR"] = str(home / "xdg-runtime")
    return env, home / "home" / ".local" / "state" / "torr" / "torr.sock"


class TrackerState:
    def __init__(self):
        self.lock = threading.Lock()
        self.peer_port = 0
        self.announces = 0


def make_tracker_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if not self.path.startswith("/announce"):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            with state.lock:
                state.announces += 1
                peer_port = state.peer_port
            peer = socket.inet_aton("127.0.0.1") + struct.pack(">H", peer_port)
            body = b"d8:intervali60e5:peers6:" + peer + b"e"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    return Handler


class Daemon:
    def __init__(self, name, binary, config_path, sock_path, log_path, env):
        self.name = name
        self.sock_path = sock_path
        self.log_path = log_path
        self.log_file = open(log_path, "wb")
        self.proc = subprocess.Popen(
            [str(binary), "--config", str(config_path), "daemon", "--loopback"],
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
                unix_request(self.sock_path, "POST", "/api/v1/shutdown", timeout=2.0)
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
            data = Path(self.log_path).read_bytes()
        except OSError:
            return ""
        return data[-4000:].decode("utf-8", "replace")


def write_config(path, download_dir, api_port):
    text = "\n".join(
        [
            "download_dir = " + json.dumps(str(download_dir)),
            'api_bind = "127.0.0.1:%d"' % api_port,
            "listen_port = 0",
            "enable_tcp = true",
            "enable_utp = false",
            "enable_dht = false",
            "enable_lsd = false",
            "enable_upnp = false",
            "auto_inject_trackers = false",
            "worker_threads = 1",
        ]
    ) + "\n"
    path.write_text(text)


def wait_health(daemon, timeout=10.0):
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if daemon.proc.poll() is not None:
            raise RuntimeError(
                "%s exited early with code %s" % (daemon.name, daemon.proc.returncode)
            )
        try:
            status, raw = unix_request(daemon.sock_path, "GET", "/api/v1/health", timeout=1.0)
            if status == 200:
                health = json.loads(raw)
                if health.get("status") == "ok":
                    return health
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.05)
    raise TimeoutError("%s health timeout: %s" % (daemon.name, last_error))


class ControlClient:
    def __init__(self, sock_path, timeout=5.0):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect(str(sock_path))
        self.buf = b""

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def request(self, method, path, body=None, timeout=5.0):
        self.sock.settimeout(timeout)
        data = b""
        headers = "%s %s HTTP/1.1\r\nHost: localhost\r\nConnection: keep-alive\r\n" % (
            method,
            path,
        )
        if body is not None:
            data = json.dumps(body).encode()
            headers += "Content-Type: application/json\r\nContent-Length: %d\r\n" % len(data)
        headers += "\r\n"
        self.sock.sendall(headers.encode() + data)
        while b"\r\n\r\n" not in self.buf:
            part = self.sock.recv(65536)
            if not part:
                raise RuntimeError("control connection closed")
            self.buf += part
        sep = self.buf.find(b"\r\n\r\n")
        lines = self.buf[:sep].decode("latin1").split("\r\n")
        status = int(lines[0].split()[1])
        length = 0
        for line in lines[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        end = sep + 4 + length
        while len(self.buf) < end:
            part = self.sock.recv(65536)
            if not part:
                raise RuntimeError("control connection closed")
            self.buf += part
        payload = self.buf[sep + 4 : end]
        self.buf = self.buf[end:]
        return status, payload


def fd_count(pid):
    return len(os.listdir("/proc/%d/fd" % pid))


def single_torrent_bytes(name, size, piece_length, pieces, announce=None):
    info = {
        "length": size,
        "name": name,
        "piece length": piece_length,
        "pieces": pieces,
        "private": 1,
    }
    info_encoded = bencode(info)
    body = b"d"
    if announce is not None:
        body += b"8:announce" + bencode(announce)
    body += b"4:info" + info_encoded + b"e"
    return body, hashlib.sha1(info_encoded).hexdigest()


def case_fd_open(root, binary):
    work = root / "fd-open"
    downloads = work / "downloads"
    work.mkdir(parents=True, exist_ok=True)
    api = free_port()
    cfg = work / "config.toml"
    write_config(cfg, downloads, api)
    env, sock_path = daemon_env(root, "fd-open")
    daemon = Daemon("fd-open", binary, cfg, sock_path, work / "daemon.log", env)
    try:
        wait_health(daemon)
        client = ControlClient(sock_path)
        try:
            dummy_bytes, dummy_hash = single_torrent_bytes(
                "ok", 10, 16384, hashlib.sha1(b"\0" * 10).digest()
            )
            dummy_path = work / "dummy.torrent"
            dummy_path.write_bytes(dummy_bytes)
            status, raw = client.request(
                "POST", "/api/v1/torrents", {"source": str(dummy_path), "private": True}
            )
            if status != 200:
                raise RuntimeError("dummy add failed: %d %s" % (status, raw[:200]))
            status, _ = client.request(
                "DELETE", "/api/v1/torrents/%s?delete_files=true" % dummy_hash
            )
            if status != 200:
                raise RuntimeError("dummy delete failed: %d" % status)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                status, _ = client.request("GET", "/api/v1/torrents/%s" % dummy_hash)
                if status == 404:
                    break
                time.sleep(0.02)
            time.sleep(0.1)
            baseline = fd_count(daemon.proc.pid)

            files = []
            for i in range(49):
                files.append({"length": 10, "path": ["f%d" % i]})
            files.append({"length": 10, "path": ["f0", "sub"]})
            bad_info = bencode(
                {
                    "files": files,
                    "name": "fdcollide",
                    "piece length": 16384,
                    "pieces": hashlib.sha1(b"\0" * 500).digest(),
                    "private": 1,
                }
            )
            bad_hash = hashlib.sha1(bad_info).hexdigest()
            bad_path = work / "bad.torrent"
            bad_path.write_bytes(b"d4:info" + bad_info + b"e")
            status, raw = client.request(
                "POST", "/api/v1/torrents", {"source": str(bad_path), "private": True}, timeout=8.0
            )
            if status != 200:
                raise RuntimeError("bad add failed: %d %s" % (status, raw[:200]))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                status, raw = client.request("GET", "/api/v1/torrents/%s" % bad_hash)
                if status == 200:
                    snap = json.loads(raw)
                    if snap.get("error"):
                        break
                time.sleep(0.02)
            time.sleep(0.05)
            status, _ = client.request(
                "DELETE", "/api/v1/torrents/%s?delete_files=true" % bad_hash
            )
            if status != 200:
                raise RuntimeError("bad delete failed: %d" % status)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                status, _ = client.request("GET", "/api/v1/torrents/%s" % bad_hash)
                if status == 404:
                    break
                time.sleep(0.02)
            deadline = time.monotonic() + 1.0
            current = fd_count(daemon.proc.pid)
            while time.monotonic() < deadline and current != baseline:
                time.sleep(0.05)
                current = fd_count(daemon.proc.pid)
            if current != baseline:
                raise RuntimeError(
                    "extra file descriptors left open after failed open: %d != %d"
                    % (current, baseline)
                )
            print("failed open descriptor check passed: baseline %d" % baseline)
            return 0
        finally:
            client.close()
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        tail = daemon.log_tail()
        if tail:
            print("--- fd-open log tail ---\n%s" % tail, file=sys.stderr)
        return 1
    finally:
        daemon.stop()


class HoldPeer:
    def __init__(self, info_hash_hex, payload, piece_length, num_pieces):
        self.info_hash = bytes.fromhex(info_hash_hex)
        self.payload = payload
        self.piece_length = piece_length
        self.num_pieces = num_pieces
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.ready = threading.Event()
        self.release = threading.Event()
        self.sent = threading.Event()
        self.stop_event = threading.Event()
        self.conn = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _send_msgs(self, data):
        self.conn.sendall(data)

    def _run(self):
        try:
            while not self.stop_event.is_set():
                try:
                    conn, _ = self.sock.accept()
                    self.conn = conn
                    break
                except socket.timeout:
                    continue
                except OSError:
                    return
            if self.conn is None:
                return
            self.conn.settimeout(0.1)
            handshake = b""
            while len(handshake) < 68 and not self.stop_event.is_set():
                try:
                    part = self.conn.recv(68 - len(handshake))
                except socket.timeout:
                    continue
                if not part:
                    return
                handshake += part
            if len(handshake) < 68:
                return
            if handshake[28:48] != self.info_hash:
                return
            reply = (
                b"\x13BitTorrent protocol"
                + b"\0" * 8
                + self.info_hash
                + b"-TEST01-123456789012"
            )
            bf = bytearray((self.num_pieces + 7) // 8)
            for p in range(self.num_pieces):
                bf[p // 8] |= 0x80 >> (p % 8)
            out = bytearray()
            out += reply
            out += struct.pack(">IB", 1 + len(bf), 5) + bytes(bf)
            out += struct.pack(">IB", 1, 1)
            self._send_msgs(bytes(out))
            buf = bytearray()
            held = {}
            pending = bytearray()
            holding = False
            while not self.stop_event.is_set():
                try:
                    part = self.conn.recv(65536)
                except socket.timeout:
                    part = None
                except OSError:
                    break
                if part == b"":
                    break
                if part:
                    buf += part
                while len(buf) >= 4:
                    length = struct.unpack(">I", buf[:4])[0]
                    if length == 0:
                        del buf[:4]
                        continue
                    if len(buf) < 4 + length:
                        break
                    msg = bytes(buf[4 : 4 + length])
                    del buf[: 4 + length]
                    if len(msg) < 1:
                        continue
                    if msg[0] == 6 and len(msg) == 13:
                        piece, begin, req_len = struct.unpack(">III", msg[1:13])
                        end = begin + req_len
                        if end >= self.piece_length and piece not in held:
                            held[piece] = (piece, begin, req_len)
                            if len(held) == self.num_pieces and not self.ready.is_set():
                                if pending:
                                    self._send_msgs(bytes(pending))
                                    pending.clear()
                                self.ready.set()
                                holding = True
                        else:
                            off = piece * self.piece_length + begin
                            block = self.payload[off : off + req_len]
                            pending += struct.pack(">IB", 9 + len(block), 7)
                            pending += struct.pack(">II", piece, begin)
                            pending += block
                            if len(pending) >= 2 * 1024 * 1024:
                                self._send_msgs(bytes(pending))
                                pending.clear()
                if pending:
                    self._send_msgs(bytes(pending))
                    pending.clear()
                if holding:
                    if not self.release.wait(timeout=2.0) or self.stop_event.is_set():
                        break
                    held_bytes = bytearray()
                    for _, (piece, begin, req_len) in sorted(held.items()):
                        off = piece * self.piece_length + begin
                        block = self.payload[off : off + req_len]
                        held_bytes += struct.pack(">IB", 9 + len(block), 7)
                        held_bytes += struct.pack(">II", piece, begin)
                        held_bytes += block
                    self._send_msgs(bytes(held_bytes))
                    held.clear()
                    self.sent.set()
                    holding = False
        except OSError:
            pass
        finally:
            if self.conn is not None:
                try:
                    self.conn.close()
                except OSError:
                    pass

    def stop(self):
        self.stop_event.set()
        try:
            self.sock.close()
        except OSError:
            pass
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.thread.join(timeout=1.0)


def wait_torrent_gone(client, info_hash, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, _ = client.request("GET", "/api/v1/torrents/%s" % info_hash)
        if status == 404:
            return True
        time.sleep(0.01)
    return False


def case_file_remove(root, binary):
    work = root / "file-remove"
    downloads = work / "downloads"
    work.mkdir(parents=True, exist_ok=True)
    piece_length = 8 * 1024 * 1024
    num_pieces = 8
    total_size = piece_length * num_pieces
    payload = random.Random(0x51A7E).randbytes(total_size)
    pieces = b"".join(
        hashlib.sha1(payload[i : i + piece_length]).digest()
        for i in range(0, len(payload), piece_length)
    )
    tracker_port = free_port()
    announce_url = "http://127.0.0.1:%d/announce" % tracker_port
    target_bytes, target_hash = single_torrent_bytes(
        "hold.bin", total_size, piece_length, pieces, announce_url
    )
    target_path = work / "target.torrent"
    target_path.write_bytes(target_bytes)
    sentinel = b"\x5a" * 4096
    other_bytes, other_hash = single_torrent_bytes(
        "other", len(sentinel), 16384, hashlib.sha1(b"\0" * len(sentinel)).digest()
    )
    other_path = work / "other.torrent"
    other_path.write_bytes(other_bytes)
    other_file = downloads / ("other-%s" % other_hash[:8]) / "other"

    api = free_port()
    cfg = work / "config.toml"
    write_config(cfg, downloads, api)
    env, sock_path = daemon_env(root, "file-remove")
    daemon = Daemon("file-remove", binary, cfg, sock_path, work / "daemon.log", env)
    tracker_state = TrackerState()
    tracker_server = None
    tracker_thread = None
    peer = None
    client = None
    try:
        wait_health(daemon)
        client = ControlClient(sock_path)
        tracker_server = ThreadingHTTPServer(
            ("127.0.0.1", tracker_port), make_tracker_handler(tracker_state)
        )
        tracker_server.daemon_threads = True
        tracker_thread = threading.Thread(
            target=tracker_server.serve_forever, daemon=True
        )
        tracker_thread.start()
        rounds = 25
        for round_index in range(rounds):
            other_file.parent.mkdir(parents=True, exist_ok=True)
            other_file.write_bytes(sentinel)
            peer = HoldPeer(target_hash, payload, piece_length, num_pieces)
            with tracker_state.lock:
                tracker_state.peer_port = peer.port
            status, raw = client.request(
                "POST", "/api/v1/torrents", {"source": str(target_path), "private": True}
            )
            if status != 200:
                raise RuntimeError("target add failed: %d %s" % (status, raw[:200]))
            if not peer.ready.wait(timeout=10.0):
                raise RuntimeError("peer did not receive final block requests in round %d" % round_index)
            peer.release.set()
            if not peer.sent.wait(timeout=2.0):
                raise RuntimeError("peer did not release final blocks in round %d" % round_index)
            time.sleep(0.002)
            status, raw = client.request(
                "DELETE", "/api/v1/torrents/%s?delete_files=true" % target_hash
            )
            if status != 200:
                raise RuntimeError("target delete failed: %d %s" % (status, raw[:200]))
            status, raw = client.request(
                "POST",
                "/api/v1/torrents",
                {"source": str(other_path), "paused": True, "private": True},
            )
            if status != 200:
                raise RuntimeError("other add failed: %d %s" % (status, raw[:200]))
            if not wait_torrent_gone(client, target_hash):
                raise RuntimeError("target removal did not finish in round %d" % round_index)
            time.sleep(0.05)
            actual = other_file.read_bytes()
            if actual != sentinel:
                raise RuntimeError(
                    "unrelated file changed after remove in round %d (size %d)"
                    % (round_index, len(actual))
                )
            status, _ = client.request(
                "DELETE", "/api/v1/torrents/%s?delete_files=false" % other_hash
            )
            if status != 200:
                raise RuntimeError("other delete failed: %d" % status)
            if not wait_torrent_gone(client, other_hash):
                raise RuntimeError("other removal did not finish in round %d" % round_index)
            peer.stop()
            peer = None
        print("remove during verification passed: %d rounds" % rounds)
        return 0
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        tail = daemon.log_tail()
        if tail:
            print("--- file-remove log tail ---\n%s" % tail, file=sys.stderr)
        return 1
    finally:
        if peer is not None:
            peer.stop()
        if client is not None:
            client.close()
        daemon.stop()
        if tracker_server is not None:
            tracker_server.shutdown()
            tracker_server.server_close()
        if tracker_thread is not None:
            tracker_thread.join(timeout=2.0)


def run_inner(root):
    if os.environ.get("BLOODTORRENT_E2E_SANDBOX") != "1":
        print("FAIL: inner mode must run inside the sandbox", file=sys.stderr)
        return 2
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
            return 2
    binary = Path(os.environ.get("BLOODTORRENT_BIN", str(BINARY)))
    if not binary.is_file():
        print("FAIL: missing binary %s (run linux/build.sh)" % binary, file=sys.stderr)
        return 2
    case = os.environ.get("BLOODTORRENT_CASE", "")
    dispatch = {"fd_open": case_fd_open, "file_remove": case_file_remove}
    if case in dispatch:
        return dispatch[case](root, binary)

    generated_dir = root / "generated"
    generated_dir.mkdir(parents=True, exist_ok=True)
    size = 3 * 1024 * 1024 + 12345
    payload = random.Random(0xB10D).randbytes(size)
    expected_sha256 = hashlib.sha256(payload).hexdigest()
    piece_length = 262144
    pieces = b"".join(
        hashlib.sha1(payload[i : i + piece_length]).digest()
        for i in range(0, len(payload), piece_length)
    )
    name = "payload.bin"
    info = {
        "length": len(payload),
        "name": name,
        "piece length": piece_length,
        "pieces": pieces,
        "private": 1,
    }
    info_encoded = bencode(info)
    info_hash = hashlib.sha1(info_encoded).hexdigest()

    tracker_port = free_port()
    announce_url = "http://127.0.0.1:%d/announce" % tracker_port
    torrent_bytes = (
        b"d8:announce"
        + bencode(announce_url)
        + b"4:info"
        + info_encoded
        + b"e"
    )
    torrent_path = generated_dir / "payload.torrent"
    torrent_path.write_bytes(torrent_bytes)

    seeder_dir = root / "seeder"
    downloader_dir = root / "downloader"
    slug = "payload-bin"
    seeded_file = seeder_dir / ("%s-%s" % (slug, info_hash[:8])) / name
    seeded_file.parent.mkdir(parents=True, exist_ok=True)
    seeded_file.write_bytes(payload)

    seeder_api = free_port()
    downloader_api = free_port()
    while downloader_api in (seeder_api, tracker_port):
        downloader_api = free_port()

    seeder_config = root / "seeder.toml"
    downloader_config = root / "downloader.toml"
    write_config(seeder_config, seeder_dir, seeder_api)
    write_config(downloader_config, downloader_dir, downloader_api)

    daemons = []
    tracker_server = None
    tracker_thread = None
    rc = 1
    try:
        seeder_env, seeder_sock = daemon_env(root, "seeder")
        seeder = Daemon(
            "seeder",
            binary,
            seeder_config,
            seeder_sock,
            root / "seeder.log",
            seeder_env,
        )
        daemons.append(seeder)
        wait_health(seeder)
        status, raw = unix_request(
            seeder.sock_path,
            "POST",
            "/api/v1/torrents",
            {"source": str(torrent_path), "private": True},
        )
        if status != 200:
            raise RuntimeError("seeder add failed: %d %s" % (status, raw[:300]))
        seeder_torrent = json.loads(raw)
        if seeder_torrent.get("info_hash") != info_hash:
            raise RuntimeError("seeder info hash mismatch")
        if not seeder_torrent.get("finished") or seeder_torrent.get("state") != "seeding":
            raise RuntimeError("seeder did not verify existing file: %s" % raw[:300])
        status, raw = unix_request(seeder.sock_path, "GET", "/api/v1/stats")
        if status != 200:
            raise RuntimeError("seeder stats failed: %d" % status)
        stats = json.loads(raw)
        seeder_port = int(stats["network"]["listen_port"])
        if seeder_port <= 0:
            raise RuntimeError("seeder has no listening peer port")

        tracker_state = TrackerState()
        with tracker_state.lock:
            tracker_state.peer_port = seeder_port
        tracker_server = ThreadingHTTPServer(
            ("127.0.0.1", tracker_port), make_tracker_handler(tracker_state)
        )
        tracker_server.daemon_threads = True
        tracker_thread = threading.Thread(
            target=tracker_server.serve_forever, daemon=True
        )
        tracker_thread.start()

        downloader_env, downloader_sock = daemon_env(root, "downloader")
        downloader = Daemon(
            "downloader",
            binary,
            downloader_config,
            downloader_sock,
            root / "downloader.log",
            downloader_env,
        )
        daemons.append(downloader)
        wait_health(downloader)
        status, raw = unix_request(
            downloader.sock_path,
            "POST",
            "/api/v1/torrents",
            {"source": str(torrent_path), "private": True},
        )
        if status != 200:
            raise RuntimeError("downloader add failed: %d %s" % (status, raw[:300]))
        status, raw = unix_request(
            downloader.sock_path, "GET", "/api/v1/torrents/%s" % info_hash
        )
        if status != 200:
            raise RuntimeError("downloader status failed: %d %s" % (status, raw[:300]))

        deadline = time.monotonic() + 45.0
        last = None
        finished = False
        while time.monotonic() < deadline:
            if downloader.proc.poll() is not None:
                raise RuntimeError(
                    "downloader exited early with code %s" % downloader.proc.returncode
                )
            try:
                status, raw = unix_request(
                    downloader.sock_path,
                    "GET",
                    "/api/v1/torrents/%s" % info_hash,
                    timeout=2.0,
                )
                if status == 200:
                    last = json.loads(raw)
                    if last.get("error"):
                        raise RuntimeError("downloader error: %s" % last["error"])
                    if last.get("finished") and last.get("state") == "seeding":
                        finished = True
                        break
            except RuntimeError:
                raise
            except Exception:
                pass
            time.sleep(0.1)
        if not finished:
            raise TimeoutError("transfer did not finish: %s" % last)

        download_path = (
            downloader_dir / ("%s-%s" % (slug, info_hash[:8])) / name
        )
        if not download_path.is_file():
            raise RuntimeError("downloaded file missing: %s" % download_path)
        downloaded = download_path.read_bytes()
        if len(downloaded) != len(payload):
            raise RuntimeError(
                "downloaded size %d != %d" % (len(downloaded), len(payload))
            )
        got_sha256 = hashlib.sha256(downloaded).hexdigest()
        if got_sha256 != expected_sha256:
            raise RuntimeError(
                "sha256 mismatch: got %s expected %s"
                % (got_sha256, expected_sha256)
            )

        first = 1048577
        last_byte = 2222222
        expected_range = payload[first : last_byte + 1]
        stream_url = last.get("stream_url") or ""
        parts = urlsplit(stream_url)
        if parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port:
            raise RuntimeError("bad media url: %r" % stream_url)
        media_path = parts.path + "/0"
        conn = http.client.HTTPConnection("127.0.0.1", parts.port, timeout=10.0)
        try:
            conn.request(
                "GET",
                media_path,
                headers={"Range": "bytes=%d-%d" % (first, last_byte)},
            )
            resp = conn.getresponse()
            range_body = resp.read()
            range_status = resp.status
            range_headers = {k.lower(): v for k, v in resp.getheaders()}
        finally:
            conn.close()
        if range_status != 206:
            raise RuntimeError("range status %d" % range_status)
        expected_content_range = "bytes %d-%d/%d" % (
            first,
            last_byte,
            len(payload),
        )
        if range_headers.get("content-range") != expected_content_range:
            raise RuntimeError(
                "content-range %r != %r"
                % (range_headers.get("content-range"), expected_content_range)
            )
        if range_headers.get("content-length") != str(len(expected_range)):
            raise RuntimeError(
                "content-length %r != %d"
                % (range_headers.get("content-length"), len(expected_range))
            )
        if range_body != expected_range:
            raise RuntimeError("range body does not match generated bytes")
        if tracker_state.announces < 1:
            raise RuntimeError("tracker received no announce")

        print("generated file: %d bytes sha256 %s" % (size, expected_sha256))
        print(
            "transfer complete: state=%s downloaded=%s peers=%s tracker_announces=%d"
            % (
                last.get("state"),
                last.get("downloaded_bytes"),
                last.get("peers", {}).get("live"),
                tracker_state.announces,
            )
        )
        print("sha256 match: %s" % got_sha256)
        print(
            "range match: bytes=%d-%d status=%d bytes=%d"
            % (first, last_byte, range_status, len(range_body))
        )
        rc = 0
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        for daemon in daemons:
            tail = daemon.log_tail()
            if tail:
                print("--- %s log tail ---\n%s" % (daemon.name, tail), file=sys.stderr)
        rc = 1
    finally:
        for daemon in reversed(daemons):
            daemon.stop()
        if tracker_server is not None:
            tracker_server.shutdown()
            tracker_server.server_close()
        if tracker_thread is not None:
            tracker_thread.join(timeout=2.0)
    if rc != 0:
        return rc
    for fn in (case_fd_open, case_file_remove):
        rc = fn(root, binary)
        if rc != 0:
            return rc
    return 0


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--inner":
        if len(sys.argv) != 3:
            print("usage: linux_e2e.py --inner DIR", file=sys.stderr)
            return 2
        return run_inner(Path(sys.argv[2]))

    bin_path = Path(os.environ.get("BLOODTORRENT_BIN", str(BINARY)))
    if not bin_path.is_file():
        print(
            "FAIL: missing binary %s (run linux/build.sh first)" % bin_path,
            file=sys.stderr,
        )
        return 2
    temp_root = Path(tempfile.mkdtemp(prefix="bloodtorrent-linux-e2e-"))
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
                "BLOODTORRENT_BIN": str(bin_path),
                "BLOODTORRENT_E2E_SANDBOX": "1",
            }
        )
        script = str(Path(__file__).resolve())
        cmd = [
            "unshare",
            "-rn",
            "sh",
            "-c",
            'ip link set lo up && exec python3 "$1" --inner "$2"',
            "sh",
            script,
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


if __name__ == "__main__":
    sys.exit(main())
