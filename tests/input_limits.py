#!/usr/bin/env python3
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support as s


class BadTracker:
    def __init__(self, port):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.stop_flag = False
        self.requests = []
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        while not self.stop_flag:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.2)
                data = conn.recv(4096)
                self.requests.append(data)
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                    + b"f" * 40
                    + b"\r\n"
                )
            except OSError:
                pass
            finally:
                conn.close()

    def close(self):
        self.stop_flag = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


def health_ok(sock_path, api_port, daemon):
    if daemon.proc.poll() is not None:
        return False
    try:
        code, raw = s.control_request(
            sock_path, api_port, "GET", "/api/v1/health", timeout=1.0
        )
        return code == 200 and json.loads(raw).get("status") == "ok"
    except Exception:
        return False


def require_health(sock_path, api_port, daemon, label):
    if not health_ok(sock_path, api_port, daemon):
        raise RuntimeError("daemon stopped answering after %s" % label)


def rss_kb(pid):
    try:
        text = Path("/proc/%d/status" % pid).read_text()
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0


def peak_rss_kb(pid):
    try:
        text = Path("/proc/%d/status" % pid).read_text()
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    return 0


def require_low_memory(daemon, label):
    kb = rss_kb(daemon.proc.pid)
    if kb > 120 * 1024:
        raise RuntimeError("memory too high after %s: %d KiB" % (label, kb))


def require_mem_delta(daemon, baseline_kb, limit_kb, label):
    now = peak_rss_kb(daemon.proc.pid)
    if now - baseline_kb > limit_kb:
        raise RuntimeError("memory grew too much after %s: +%d KiB" % (label, now - baseline_kb))


def open_peer(port, info_hash_hex, ext=True):
    sock = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    sock.settimeout(0.5)
    reserved = bytearray(8)
    if ext:
        reserved[5] = 0x10
    hs = (
        b"\x13BitTorrent protocol"
        + bytes(reserved)
        + bytes.fromhex(info_hash_hex)
        + b"-TEST01-123456789012"
    )
    sock.sendall(hs)
    time.sleep(0.05)
    try:
        sock.recv(4096)
    except socket.timeout:
        pass
    return sock


def msg(msg_id, payload=b""):
    return struct.pack(">I", 1 + len(payload)) + bytes([msg_id]) + payload


def ext_msg(ext_id, payload):
    return msg(20, bytes([ext_id]) + payload)


def raw_control(sock_path, api_port, body, timeout=5.0):
    return s.control_request(
        sock_path,
        api_port,
        "POST",
        "/api/v1/torrents",
        body=body,
        headers={"Content-Type": "application/x-bittorrent"},
        timeout=timeout,
    )


class SlidingTracker:
    def __init__(self, host, mode):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.host, self.port = self.sock.getsockname()
        self.mode = mode
        self.requests = []
        self.conns = []
        self.stop_flag = False
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        while not self.stop_flag:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.conns.append(conn)
            if self.mode == "silent":
                continue
            try:
                conn.settimeout(0.2)
                data = conn.recv(4096)
                self.requests.append(data)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 200\r\nConnection: close\r\n\r\n")
                while not self.stop_flag:
                    try:
                        conn.sendall(b"x")
                    except OSError:
                        break
                    time.sleep(0.05)
            except OSError:
                pass

    def close(self):
        self.stop_flag = True
        for c in self.conns:
            try:
                c.close()
            except OSError:
                pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


class ReplyTracker:
    def __init__(self, host):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.host, self.port = self.sock.getsockname()
        self.requests = []
        self.lock = threading.Lock()
        self.stop_flag = False
        self.body = b"d8:intervali60e5:peers0:e"
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        while not self.stop_flag:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.2)
                data = conn.recv(4096)
                with self.lock:
                    self.requests.append(data)
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: "
                    + str(len(self.body)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + self.body
                )
            except OSError:
                pass
            finally:
                conn.close()

    def count(self):
        with self.lock:
            return len(self.requests)

    def close(self):
        self.stop_flag = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


def make_seed_torrent(workspace, name, data, piece_len):
    pieces = b"".join(
        hashlib.sha1(data[i : i + piece_len]).digest()
        for i in range(0, len(data), piece_len)
    )
    info = {"length": len(data), "name": name, "piece length": piece_len, "pieces": pieces}
    info_enc = s.bencode(info)
    info_hash = hashlib.sha1(info_enc).hexdigest()
    torrent = b"d4:info" + info_enc + b"e"
    path = workspace / (name + ".torrent")
    path.write_bytes(torrent)
    return path, info_hash


def start_daemon(root, name, api_port, extra_args=None, config_text=None):
    work = root / ("work-" + name)
    work.mkdir(parents=True, exist_ok=True)
    cfg = work / "config.toml"
    if config_text is None:
        s.write_config(cfg, work / "downloads", api_port=api_port)
    else:
        cfg.write_text(config_text)
    env, sock = s.daemon_env(root, name)
    daemon = s.Daemon(name, s.binary(), cfg, sock, work / "daemon.log", env, api_port, extra_args=extra_args, prlimit=True)
    return daemon, work, sock


def case_outbox(root):
    work = root / "work-outbox"
    work.mkdir(parents=True, exist_ok=True)
    download_dir = work / "downloads"
    data_small = bytes((i * 13 + 5) % 256 for i in range(262144))
    path_a, hash_a = make_seed_torrent(work, "seed.bin", data_small, 262144)
    seed_a = download_dir / ("seed-bin-" + hash_a[:8]) / "seed.bin"
    seed_a.parent.mkdir(parents=True, exist_ok=True)
    seed_a.write_bytes(data_small)
    digest = hashlib.sha1(b"\x00" * 16384).digest()
    pieces = digest * 800
    info_meta = {"length": 800 * 16384, "name": "meta.bin", "piece length": 16384, "pieces": pieces}
    info_meta_enc = s.bencode(info_meta)
    hash_meta = hashlib.sha1(info_meta_enc).hexdigest()
    path_meta = work / "meta.torrent"
    path_meta.write_bytes(b"d4:info" + info_meta_enc + b"e")
    seed_meta = download_dir / ("meta-bin-" + hash_meta[:8]) / "meta.bin"
    seed_meta.parent.mkdir(parents=True, exist_ok=True)
    seed_meta.write_bytes(b"\x00" * (800 * 16384))
    api = s.free_port()
    daemon, workd, sock = start_daemon(root, "outbox", api, extra_args=["--loopback"])
    peers = []
    try:
        s.wait_health(daemon)
        for path in (path_a, path_meta):
            st, raw = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"source": str(path)}, headers={"Content-Type": "application/json"})
            if st != 200:
                raise RuntimeError("torrent add status %d" % st)
        st, raw = s.control_request(sock, api, "GET", "/api/v1/stats")
        listen_port = int(json.loads(raw)["network"]["listen_port"])
        baseline = peak_rss_kb(daemon.proc.pid)
        peer = open_peer(listen_port, hash_a)
        peers.append(peer)
        frame = msg(6, struct.pack(">III", 0, 0, 131072))
        peer.sendall(frame * 1500)
        time.sleep(0.8)
        require_health(sock, api, daemon, "outbox requests")
        require_mem_delta(daemon, baseline, 40 * 1024, "outbox requests")
        peer.settimeout(0.2)
        closed = False
        drain_deadline = time.monotonic() + 2.0
        while time.monotonic() < drain_deadline:
            try:
                part = peer.recv(65536)
                if not part:
                    closed = True
                    break
            except OSError:
                closed = True
                break
            except socket.timeout:
                continue
        if not closed:
            raise RuntimeError("stalled request peer stayed open")
        peer.close()
        ok_peer = open_peer(listen_port, hash_a)
        peers.append(ok_peer)
        ok_peer.sendall(msg(6, struct.pack(">III", 0, 0, 16384)))
        ok_peer.settimeout(1.0)
        got_piece = False
        buf = bytearray()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not got_piece:
            try:
                chunk = ok_peer.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 4:
                mlen = struct.unpack(">I", buf[:4])[0]
                if mlen == 0:
                    del buf[:4]
                    continue
                if len(buf) < 4 + mlen:
                    break
                if buf[4] == 7 and mlen == 9 + 16384:
                    got_piece = True
                    break
                del buf[: 4 + mlen]
        if not got_piece:
            raise RuntimeError("healthy peer did not receive piece reply")
        ok_peer.close()
        baseline = peak_rss_kb(daemon.proc.pid)
        peer = open_peer(listen_port, hash_meta)
        peers.append(peer)
        peer.sendall(ext_msg(0, s.bencode({"m": {"ut_metadata": 1}})))
        time.sleep(0.05)
        one = ext_msg(1, s.bencode({"msg_type": 0, "piece": 0}))
        peer.sendall(one * 4000)
        time.sleep(0.8)
        require_health(sock, api, daemon, "outbox metadata")
        require_mem_delta(daemon, baseline, 40 * 1024, "outbox metadata")
        peer.settimeout(0.2)
        closed = False
        drain_deadline = time.monotonic() + 2.0
        while time.monotonic() < drain_deadline:
            try:
                part = peer.recv(65536)
                if not part:
                    closed = True
                    break
            except OSError:
                closed = True
                break
            except socket.timeout:
                continue
        if not closed:
            raise RuntimeError("stalled metadata peer stayed open")
        print("outbox limit passed: hwm %d KiB" % peak_rss_kb(daemon.proc.pid))
        return 0
    finally:
        for p in peers:
            try:
                p.close()
            except OSError:
                pass
        daemon.stop()


def case_tracker_timeout(root):
    work = root / "work-tracker"
    work.mkdir(parents=True, exist_ok=True)
    silent = SlidingTracker("127.0.0.1", "silent")
    trickle = SlidingTracker("127.0.0.1", "trickle")
    working = ReplyTracker("127.0.0.1")
    api = s.free_port()
    daemon, workd, sock = start_daemon(root, "tracker", api, extra_args=["--loopback"])
    try:
        s.wait_health(daemon)
        for i, port in enumerate((silent.port, trickle.port)):
            url = "http://127.0.0.1:%d/announce" % port
            magnet = s.make_magnet(("%02x" % (0x41 + i)) * 20, trackers=[quote(url, safe="")])
            st, _ = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"magnet": magnet}, headers={"Content-Type": "application/json"})
            if st not in (200, 202):
                raise RuntimeError("magnet add status %d" % st)
            time.sleep(0.1)
        url = "http://127.0.0.1:%d/announce" % working.port
        magnet = s.make_magnet("43" * 20, trackers=[quote(url, safe="")])
        st, _ = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"magnet": magnet}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("magnet add status %d" % st)
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and working.count() < 1:
            time.sleep(0.05)
        if working.count() < 1:
            raise RuntimeError("tracker calls did not complete within total limit")
        url_hang = "http://127.0.0.1:%d/announce" % silent.port
        magnet_hang = s.make_magnet("44" * 20, trackers=[quote(url_hang, safe="")])
        st, _ = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"magnet": magnet_hang}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("hang magnet status %d" % st)
        time.sleep(0.15)
        started = time.monotonic()
        st, _ = s.control_request(sock, api, "POST", "/api/v1/shutdown", timeout=2.0)
        if st != 200:
            raise RuntimeError("shutdown status %d" % st)
        daemon.proc.wait(timeout=3.0)
        elapsed = time.monotonic() - started
        if elapsed > 3.0:
            raise RuntimeError("shutdown took %.1fs" % elapsed)
        print("tracker timeouts passed: shutdown %.2fs" % elapsed)
        return 0
    finally:
        daemon.stop()
        silent.close()
        trickle.close()
        working.close()


def case_metadata_check(root):
    work = root / "work-meta"
    work.mkdir(parents=True, exist_ok=True)
    bad_info = b"l" + b"0:" * 2097151 + b"e"
    if len(bad_info) != 4194304:
        raise RuntimeError("bad metadata fixture size")
    good_hash = "ef" * 20
    matching_hash = hashlib.sha1(bad_info).hexdigest()
    api = s.free_port()
    daemon, workd, sock = start_daemon(root, "metadata", api, extra_args=["--loopback"])
    peers = []
    try:
        s.wait_health(daemon)
        def add_magnet(info_hash):
            magnet = s.make_magnet(info_hash)
            st, _ = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"magnet": magnet}, headers={"Content-Type": "application/json"})
            if st not in (200, 202):
                raise RuntimeError("magnet add status %d" % st)
            st, raw = s.control_request(sock, api, "GET", "/api/v1/stats")
            return int(json.loads(raw)["network"]["listen_port"])
        for label, info_hash in (("wrong hash", good_hash), ("matching hash", matching_hash)):
            port = add_magnet(info_hash)
            baseline = peak_rss_kb(daemon.proc.pid)
            peer = open_peer(port, info_hash, ext=True)
            peers.append(peer)
            peer.sendall(ext_msg(0, s.bencode({"m": {"ut_metadata": 1}, "metadata_size": 4194304, "reqq": 250})))
            time.sleep(0.05)
            frames = []
            for i in range(256):
                chunk = bad_info[i * 16384 : (i + 1) * 16384]
                hdr = s.bencode({"msg_type": 1, "piece": i, "total_size": 4194304})
                frames.append(ext_msg(1, hdr + chunk))
            peer.sendall(b"".join(frames))
            time.sleep(0.5)
            require_health(sock, api, daemon, "metadata " + label)
            require_mem_delta(daemon, baseline, 40 * 1024, "metadata " + label)
            peer.close()
        port = add_magnet("dd" * 20)
        peer = open_peer(port, "dd" * 20, ext=True)
        peers.append(peer)
        peer.sendall(ext_msg(0, s.bencode({"m": {"ut_metadata": 1}, "metadata_size": 8388608, "reqq": 250})))
        peer.settimeout(0.3)
        collected = b""
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            try:
                part = peer.recv(65536)
                if not part:
                    break
                collected += part
            except socket.timeout:
                break
        if b"5:piece" in collected:
            raise RuntimeError("announced metadata size above cap was accepted")
        print("metadata checks passed: hwm %d KiB" % peak_rss_kb(daemon.proc.pid))
        return 0
    finally:
        for p in peers:
            try:
                p.close()
            except OSError:
                pass
        daemon.stop()


BURST_SCRIPT = """
import ctypes, socket, struct, sys
class Iovec(ctypes.Structure):
    _fields_ = [("iov_base", ctypes.c_void_p), ("iov_len", ctypes.c_size_t)]
class SockaddrIn(ctypes.Structure):
    _fields_ = [("sin_family", ctypes.c_ushort), ("sin_port", ctypes.c_ushort), ("sin_addr", ctypes.c_uint32), ("sin_zero", ctypes.c_char * 8)]
class Msghdr(ctypes.Structure):
    _fields_ = [("msg_name", ctypes.c_void_p), ("msg_namelen", ctypes.c_uint32), ("msg_iov", ctypes.c_void_p), ("msg_iovlen", ctypes.c_size_t), ("msg_control", ctypes.c_void_p), ("msg_controllen", ctypes.c_size_t), ("msg_flags", ctypes.c_int)]
class Mmsghdr(ctypes.Structure):
    _fields_ = [("msg_hdr", Msghdr), ("msg_len", ctypes.c_uint)]
libc = ctypes.CDLL(None, use_errno=True)
libc.sendmmsg.argtypes = [ctypes.c_int, ctypes.POINTER(Mmsghdr), ctypes.c_uint, ctypes.c_int]
libc.sendmmsg.restype = ctypes.c_int
payload = ctypes.create_string_buffer(struct.pack(">II", 1, 0x11223344))
iov = Iovec(ctypes.cast(payload, ctypes.c_void_p), 8)
batch = 512
arr = (Mmsghdr * batch)()
for i in range(batch):
    arr[i].msg_hdr.msg_iov = ctypes.cast(ctypes.pointer(iov), ctypes.c_void_p)
    arr[i].msg_hdr.msg_iovlen = 1
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.setblocking(False)
print("ready", flush=True)
line = sys.stdin.readline().split()
ip, port = line[0], int(line[1])
sa = SockaddrIn()
sa.sin_family = socket.AF_INET
sa.sin_port = socket.htons(port)
sa.sin_addr = struct.unpack("=I", socket.inet_aton(ip))[0]
for i in range(batch):
    arr[i].msg_hdr.msg_name = ctypes.cast(ctypes.pointer(sa), ctypes.c_void_p)
    arr[i].msg_hdr.msg_namelen = ctypes.sizeof(sa)
fd = sock.fileno()
while True:
    libc.sendmmsg(fd, arr, batch, 0)
"""


class BurstUdp:
    def __init__(self, root, host):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.sock.settimeout(0.1)
        self.host, self.port = self.sock.getsockname()
        self.stop_flag = False
        self.received = 0
        self.senders = []
        self.script = root / "burst.py"
        self.script.write_text(BURST_SCRIPT)
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()
        for _ in range(6):
            proc = subprocess.Popen(
                [sys.executable, str(self.script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            if proc.stdout.readline().strip() != "ready":
                proc.kill()
                continue
            self.senders.append(proc)

    def loop(self):
        while not self.stop_flag:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            self.received += 1
            for proc in self.senders:
                if proc.stdin is not None:
                    try:
                        proc.stdin.write("%s %d\n" % (addr[0], addr[1]))
                        proc.stdin.flush()
                    except OSError:
                        pass
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                    proc.stdin = None

    def close(self):
        self.stop_flag = True
        for proc in self.senders:
            try:
                proc.terminate()
            except OSError:
                pass
        for proc in self.senders:
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            for f in (proc.stdin, proc.stdout):
                if f is not None:
                    try:
                        f.close()
                    except OSError:
                        pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


def case_discovery_limits(root):
    subprocess.run(["ip", "addr", "replace", "203.0.113.1/32", "dev", "lo"], check=True)
    udp = BurstUdp(root, "203.0.113.1")
    http = ReplyTracker("203.0.113.1")
    api = s.free_port()
    work = root / "work-discovery"
    work.mkdir(parents=True, exist_ok=True)
    cfg = work / "config.toml"
    s.write_config(cfg, work / "downloads", api_port=api)
    env, sock = s.daemon_env(root, "discovery")
    daemon = s.Daemon("discovery", s.binary(), cfg, sock, work / "daemon.log", env, api, prlimit=True)
    try:
        s.wait_health(daemon)
        m1 = s.make_magnet("51" * 20, trackers=[quote("udp://203.0.113.1:%d/announce" % udp.port, safe="")])
        st, _ = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"magnet": m1}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("udp magnet status %d" % st)
        wait_deadline = time.monotonic() + 1.5
        while time.monotonic() < wait_deadline and udp.received < 1:
            time.sleep(0.01)
        if udp.received < 1:
            raise RuntimeError("udp tracker received no connect packet")
        time.sleep(0.1)
        m2 = s.make_magnet("52" * 20, trackers=[quote("http://203.0.113.1:%d/announce" % http.port, safe="")])
        st, _ = s.control_request(sock, api, "POST", "/api/v1/torrents", body={"magnet": m2}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("http magnet status %d" % st)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and http.count() < 1:
            time.sleep(0.02)
        if http.count() < 1:
            raise RuntimeError("UDP tracker loop did not finish within limit")
        started = time.monotonic()
        st, _ = s.control_request(sock, api, "POST", "/api/v1/shutdown", timeout=2.0)
        if st != 200:
            raise RuntimeError("shutdown status %d" % st)
        daemon.proc.wait(timeout=3.0)
        print("discovery caps passed: shutdown %.2fs received %d" % (time.monotonic() - started, udp.received))
        return 0
    finally:
        daemon.stop()
        udp.close()
        http.close()


def run_inner(root):
    if not s.check_inner_env(root):
        return 2
    binary = s.binary()
    if not binary.is_file():
        print("FAIL: missing binary %s" % binary, file=sys.stderr)
        return 2
    case = os.environ.get("BLOODTORRENT_CASE", "")
    dispatch = {
        "outbox": case_outbox,
        "tracker_timeout": case_tracker_timeout,
        "metadata_check": case_metadata_check,
        "discovery_limits": case_discovery_limits,
    }
    if case in dispatch:
        try:
            return dispatch[case](root)
        except Exception as exc:
            print("FAIL: %s" % exc, file=sys.stderr)
            return 1
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    download_dir = work / "downloads"
    data = bytes((i * 29 + 7) % 256 for i in range(16384))
    piece_len = 16384
    pieces = hashlib.sha1(data).digest()
    info = {
        "length": len(data),
        "name": "seed.bin",
        "piece length": piece_len,
        "pieces": pieces,
    }
    info_enc = s.bencode(info)
    torrent_hash = hashlib.sha1(info_enc).hexdigest()
    torrent_bytes = b"d4:info" + info_enc + b"e"
    torrent_path = work / "seed.torrent"
    torrent_path.write_bytes(torrent_bytes)
    seeded = download_dir / ("seed-bin-" + torrent_hash[:8]) / "seed.bin"
    seeded.parent.mkdir(parents=True, exist_ok=True)
    seeded.write_bytes(data)

    tracker_port = s.free_port()
    api_port = s.free_port()
    cfg = work / "config.toml"
    s.write_config(cfg, download_dir, api_port=api_port)
    env, sock_path = s.daemon_env(root, "limits")
    daemon = s.Daemon(
        "limits",
        binary,
        cfg,
        sock_path,
        work / "daemon.log",
        env,
        api_port,
        extra_args=["--loopback"],
        prlimit=True,
    )
    tracker = BadTracker(tracker_port)
    peers = []
    try:
        s.wait_health(daemon)
        magnet_hash = "ab" * 20
        magnet = s.make_magnet(magnet_hash)
        st, _ = s.control_request(
            sock_path,
            api_port,
            "POST",
            "/api/v1/torrents",
            body={"magnet": magnet},
            headers={"Content-Type": "application/json"},
        )
        if st not in (200, 202):
            raise RuntimeError("magnet add status %d" % st)
        st, raw = s.control_request(sock_path, api_port, "GET", "/api/v1/stats")
        if st != 200:
            raise RuntimeError("stats status %d" % st)
        listen_port = int(json.loads(raw)["network"]["listen_port"])
        if listen_port <= 0:
            raise RuntimeError("no peer listener port")
        st, raw = s.control_request(
            sock_path,
            api_port,
            "POST",
            "/api/v1/torrents",
            body={"source": str(torrent_path)},
            headers={"Content-Type": "application/json"},
        )
        if st != 200:
            raise RuntimeError("torrent add status %d" % st)
        require_health(sock_path, api_port, daemon, "startup")

        p = open_peer(listen_port, magnet_hash)
        peers.append(p)
        p.sendall(msg(4, struct.pack(">I", 0)))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "have zero")
        p.sendall(msg(4, struct.pack(">I", 0xFFFFFFFF)))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "have max")
        p.sendall(msg(4, struct.pack(">I", 0xFFFFFFF0)))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "have large")
        require_low_memory(daemon, "have large")
        p.sendall(msg(5, b"\xff" * 4))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "bitfield small")
        p.sendall(struct.pack(">I", 262145) + bytes([5]))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "bitfield over limit")
        p.close()

        p = open_peer(listen_port, magnet_hash)
        peers.append(p)
        p.sendall(struct.pack(">I", 0xFFFFFFFF))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "frame max")
        p.close()

        p = open_peer(listen_port, magnet_hash)
        peers.append(p)
        meta_prefix = b"d1:md11:ut_metadatai1e6:ut_pexi2ee13:metadata_sizei"
        for label, size in (
            ("metadata zero", 0),
            ("metadata max", 33554432),
            ("metadata one past", 33554433),
            ("metadata int max", 9223372036854775807),
        ):
            payload = meta_prefix + str(size).encode() + b"e4:reqqi250ee"
            p.sendall(ext_msg(0, payload))
            time.sleep(0.05)
            require_health(sock_path, api_port, daemon, label)
            require_low_memory(daemon, label)
        p.sendall(ext_msg(0, b"d" * 80 + b"e" * 80))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "nested bencode")
        p.sendall(ext_msg(0, b"d1:mi-9223372036854775808ee"))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "int minimum")
        for piece in (0, 1, 4294967295, 9223372036854775807):
            payload = b"d8:msg_typei0e5:piecei" + str(piece).encode() + b"ee"
            p.sendall(ext_msg(1, payload))
            time.sleep(0.05)
            require_health(sock_path, api_port, daemon, "metadata request %d" % piece)
        p.sendall(ext_msg(1, b"d8:msg_typei1e5:piecei0e10:total_sizei33554432ee"))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "metadata data empty")
        pex_payload = b"d5:added" + str(6 * 12000).encode() + b":" + (b"\xcb\x00\x71\x01\x1f\x90" * 12000) + b"e"
        p.sendall(ext_msg(2, pex_payload))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "pex large")
        require_low_memory(daemon, "pex large")
        p.close()

        p = open_peer(listen_port, torrent_hash)
        peers.append(p)
        requests = [
            (0, 0xFFFFFFFF, 0),
            (0, 0xFFFFFFFF, 1),
            (0, 0, 0xFFFFFFFF),
            (0, 16383, 2),
            (1, 0, 1),
            (0xFFFFFFFF, 0, 1),
        ]
        for piece, begin, length in requests:
            p.sendall(msg(6, struct.pack(">III", piece, begin, length)))
            time.sleep(0.03)
            require_health(sock_path, api_port, daemon, "request %d %d %d" % (piece, begin, length))
        p.sendall(msg(7, struct.pack(">II", 0xFFFFFFFF, 0xFFFFFFFF) + b"x"))
        p.sendall(msg(7, struct.pack(">II", 0, 0)))
        time.sleep(0.05)
        require_health(sock_path, api_port, daemon, "piece numbers")
        require_low_memory(daemon, "piece numbers")
        p.close()

        bad_docs = [
            b"d4:infoi-9223372036854775808ee",
            b"d4:infod5:filesld6:lengthi9223372036854775807e4:pathl1:aeee4:name1:a12:piece lengthi16384e6:pieces20:" + (b"\x00" * 20) + b"ee",
            b"d4:info99999999999999999999:xe",
            b"d4:info" + b"l" * 100 + b"e" * 100 + b"e",
        ]
        for i, doc in enumerate(bad_docs):
            try:
                raw_control(sock_path, api_port, doc, timeout=2.0)
            except Exception:
                pass
            time.sleep(0.05)
            require_health(sock_path, api_port, daemon, "torrent document %d" % i)
            require_low_memory(daemon, "torrent document %d" % i)

        tracker_magnet = s.make_magnet(
            "cd" * 20, trackers=[quote("http://127.0.0.1:%d/announce" % tracker_port, safe="")]
        )
        st, _ = s.control_request(
            sock_path,
            api_port,
            "POST",
            "/api/v1/torrents",
            body={"magnet": tracker_magnet},
            headers={"Content-Type": "application/json"},
        )
        if st not in (200, 202):
            raise RuntimeError("tracker magnet add status %d" % st)
        time.sleep(0.5)
        if len(tracker.requests) < 1:
            raise RuntimeError("tracker request not observed")
        require_health(sock_path, api_port, daemon, "tracker answer")
        require_low_memory(daemon, "tracker answer")
        print("input limit checks passed: rss %d KiB requests %d" % (rss_kb(daemon.proc.pid), len(tracker.requests)))
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        tail = daemon.log_tail()
        if tail:
            print("--- daemon log tail ---\n%s" % tail, file=sys.stderr)
        return 1
    finally:
        for p in peers:
            try:
                p.close()
            except OSError:
                pass
        daemon.stop()
        tracker.close()
    for name, fn in (
        ("outbox", case_outbox),
        ("tracker_timeout", case_tracker_timeout),
        ("metadata_check", case_metadata_check),
        ("discovery_limits", case_discovery_limits),
    ):
        try:
            rc = fn(root)
            if rc != 0:
                return rc
        except Exception as exc:
            print("FAIL (%s): %s" % (name, exc), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--inner":
        sys.exit(run_inner(Path(sys.argv[2])))
    sys.exit(s.run_sandbox(Path(__file__), "bloodtorrent-limits-"))
