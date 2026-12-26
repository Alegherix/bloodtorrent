#!/usr/bin/env python3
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


class RawTracker:
    def __init__(self, host, peer=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.sock.listen(16)
        self.sock.settimeout(0.1)
        self.host, self.port = self.sock.getsockname()
        self.requests = []
        self.lock = threading.Lock()
        self.stop_flag = False
        if peer is None:
            self.body = b"d8:intervali60e5:peers0:e"
        else:
            self.body = b"d8:intervali60e5:peers" + str(len(peer)).encode() + b":" + peer + b"e"
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        while not self.stop_flag:
            try:
                conn, addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.2)
                data = b""
                while b"\r\n\r\n" not in data and len(data) < 65536:
                    part = conn.recv(4096)
                    if not part:
                        break
                    data += part
                with self.lock:
                    self.requests.append((addr, data))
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


class PeerSink:
    def __init__(self, host):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.host, self.port = self.sock.getsockname()
        self.count = 0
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
            self.count += 1
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self.stop_flag = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


def add_magnet(sock_path, api_port, info_hash, tracker_url):
    magnet = s.make_magnet(info_hash, trackers=[quote(tracker_url, safe="")])
    st, raw = s.control_request(
        sock_path,
        api_port,
        "POST",
        "/api/v1/torrents",
        body={"magnet": magnet},
        headers={"Content-Type": "application/json"},
    )
    if st not in (200, 202):
        raise RuntimeError("magnet add status %d %s" % (st, raw[:120]))


def wait_count(fn, minimum, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn() >= minimum:
            return True
        time.sleep(0.05)
    return fn() >= minimum


def connect_device(dev, ip, port, timeout=0.8):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, (dev + "\0").encode())
    try:
        sock.connect((ip, port))
        return sock
    except OSError:
        sock.close()
        return None


def ensure_dummy_links(include_long=False):
    links = [
        ("dummy-a", "198.51.100.1/24"),
        ("dummy-b", "203.0.113.1/24"),
    ]
    if include_long:
        links.append(("d12345678901234", None))
    for dev, cidr in links:
        chk = subprocess.run(["ip", "link", "show", "dev", dev], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if chk.returncode != 0:
            subprocess.run(["ip", "link", "add", "dev", dev, "type", "dummy"], check=True)
        if cidr:
            subprocess.run(["ip", "addr", "replace", cidr, "dev", dev], check=True)
            subprocess.run(["ip", "link", "set", dev, "up"], check=True)


def connect_from(src_ip, dst_ip, port, timeout=1.0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.bind((src_ip, 0))
    sock.connect((dst_ip, port))
    return sock


def socket_is_open(sock):
    sock.settimeout(0.08)
    try:
        data = sock.recv(1)
        return data != b""
    except socket.timeout:
        return True
    except OSError:
        return False


def case_peer_slots(root):
    work = root / "peer-slots"
    work.mkdir(parents=True, exist_ok=True)
    cfg = work / "config.toml"
    api = s.free_port()
    s.write_config(cfg, work / "downloads", api_port=api)
    cfg.write_text(
        cfg.read_text()
        + "max_peers_total = 5\npeer_connect_timeout_ms = 300\npeer_read_write_timeout_ms = 300\n"
    )
    env, sock_path = s.daemon_env(root, "peer-slots")
    daemon = s.Daemon("peer-slots", s.binary(), cfg, sock_path, work / "daemon.log", env, api, extra_args=["--loopback"])
    sockets = []
    daemon2 = None
    daemon3 = None
    outbound_listener = None
    try:
        s.wait_health(daemon)
        info_hash = "a4" * 20
        st, _ = s.control_request(sock_path, api, "POST", "/api/v1/torrents", body={"magnet": s.make_magnet(info_hash)}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("magnet status %d" % st)
        st, raw = s.control_request(sock_path, api, "GET", "/api/v1/stats")
        port = int(json.loads(raw)["network"]["listen_port"])
        for i in range(5):
            try:
                c = connect_from("127.0.0.%d" % (2 + i), "127.0.0.1", port, timeout=1.0)
                sockets.append(c)
            except OSError:
                sockets.append(None)
        time.sleep(1.2)
        open_sockets = sum(1 for c in sockets if c is not None and socket_is_open(c))
        if open_sockets != 0:
            raise RuntimeError("%d silent sockets still open" % open_sockets)
        p = socket.create_connection(("127.0.0.1", port), timeout=1.0)
        sockets.append(p)
        reserved = bytearray(8)
        reserved[5] = 0x10
        hs = b"\x13BitTorrent protocol" + bytes(reserved) + bytes.fromhex(info_hash) + b"-TEST01-123456789012"
        p.sendall(hs)
        p.settimeout(1.0)
        got = b""
        while len(got) < 68:
            chunk = p.recv(68 - len(got))
            if not chunk:
                break
            got += chunk
        if len(got) < 68 or not got.startswith(b"\x13BitTorrent protocol"):
            raise RuntimeError("handshake reply missing after silent slots")
        time.sleep(0.7)
        silent_closed = False
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            p.settimeout(max(0.05, deadline - time.monotonic()))
            try:
                chunk = p.recv(4096)
            except OSError:
                silent_closed = True
                break
            except socket.timeout:
                break
            if chunk == b"":
                silent_closed = True
                break
        if not silent_closed:
            raise RuntimeError("post-handshake silent peer stayed open")
        daemon.stop()

        api2 = s.free_port()
        cfg2 = work / "reserve.toml"
        s.write_config(cfg2, work / "downloads2", api_port=api2)
        cfg2.write_text(
            cfg2.read_text()
            + "max_peers_total = 6\npeer_connect_timeout_ms = 2500\npeer_read_write_timeout_ms = 2500\n"
        )
        env2, sock2 = s.daemon_env(root, "peer-reserve")
        daemon2 = s.Daemon("peer-reserve", s.binary(), cfg2, sock2, work / "reserve.log", env2, api2, extra_args=["--loopback"])
        s.wait_health(daemon2)
        ih_a = "b5" * 20
        st, _ = s.control_request(sock2, api2, "POST", "/api/v1/torrents", body={"magnet": s.make_magnet(ih_a)}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("reserve magnet status %d" % st)
        st, raw = s.control_request(sock2, api2, "GET", "/api/v1/stats")
        port2 = int(json.loads(raw)["network"]["listen_port"])
        held = []
        for i in range(6):
            try:
                c = connect_from("127.0.0.%d" % (10 + i), "127.0.0.1", port2, timeout=1.0)
                sockets.append(c)
                held.append(c)
            except OSError:
                pass
        time.sleep(0.1)
        outbound_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        outbound_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        outbound_listener.bind(("127.0.0.1", 0))
        outbound_listener.listen(4)
        outbound_listener.settimeout(1.5)
        out_port = outbound_listener.getsockname()[1]
        ih_b = "b6" * 20
        st, _ = s.control_request(
            sock2,
            api2,
            "POST",
            "/api/v1/torrents",
            body={"magnet": s.make_magnet(ih_b, peers=["127.0.0.1:%d" % out_port])},
            headers={"Content-Type": "application/json"},
        )
        if st not in (200, 202):
            raise RuntimeError("outbound magnet status %d" % st)
        try:
            out_conn, _ = outbound_listener.accept()
            sockets.append(out_conn)
            out_conn.settimeout(1.0)
            out_hs = b""
            while len(out_hs) < 68:
                part = out_conn.recv(68 - len(out_hs))
                if not part:
                    break
                out_hs += part
            if len(out_hs) < 68 or out_hs[28:48] != bytes.fromhex(ih_b):
                raise RuntimeError("outgoing handshake missing while incoming slots full")
        except OSError as exc:
            raise RuntimeError("incoming connections exhausted outgoing peer slots: %s" % exc)
        daemon2.stop()

        api3 = s.free_port()
        cfg3 = work / "peraddr.toml"
        s.write_config(cfg3, work / "downloads3", api_port=api3)
        cfg3.write_text(
            cfg3.read_text()
            + "max_peers_total = 20\npeer_connect_timeout_ms = 2500\npeer_read_write_timeout_ms = 2500\n"
        )
        env3, sock3 = s.daemon_env(root, "peer-peraddr")
        daemon3 = s.Daemon("peer-peraddr", s.binary(), cfg3, sock3, work / "peraddr.log", env3, api3, extra_args=["--loopback"])
        s.wait_health(daemon3)
        st, _ = s.control_request(sock3, api3, "POST", "/api/v1/torrents", body={"magnet": s.make_magnet("c7" * 20)}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("peraddr magnet status %d" % st)
        st, raw = s.control_request(sock3, api3, "GET", "/api/v1/stats")
        port3 = int(json.loads(raw)["network"]["listen_port"])
        same_addr_conns = []
        for _ in range(7):
            try:
                c = connect_from("127.0.0.42", "127.0.0.1", port3, timeout=1.0)
                sockets.append(c)
                same_addr_conns.append(c)
            except OSError:
                pass
        time.sleep(0.15)
        still_open = sum(1 for c in same_addr_conns if socket_is_open(c))
        if still_open > 4:
            raise RuntimeError("per-address cap exceeded: %d open" % still_open)
        daemon3.stop()
        print("peer slot checks passed: per-address open %d" % still_open)
        return 0
    finally:
        if outbound_listener is not None:
            try:
                outbound_listener.close()
            except OSError:
                pass
        for c in sockets:
            if c is not None:
                try:
                    c.close()
                except OSError:
                    pass
        if daemon3 is not None:
            daemon3.stop()
        if daemon2 is not None:
            daemon2.stop()
        daemon.stop()


def case_bind_config(root):
    ensure_dummy_links(include_long=True)
    work = root / "bind-config"
    work.mkdir(parents=True, exist_ok=True)
    api = s.free_port()
    cfg = work / "config.toml"
    s.write_config(cfg, work / "downloads", api_port=api, bind_interface="dummy-b")
    env, sock_path = s.daemon_env(root, "bind-config")
    daemon = s.Daemon("bind-config", s.binary(), cfg, sock_path, work / "daemon.log", env, api)
    peers = []
    try:
        s.wait_health(daemon)
        info_hash = "7b" * 20
        st, _ = s.control_request(sock_path, api, "POST", "/api/v1/torrents", body={"magnet": s.make_magnet(info_hash)}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("magnet status %d" % st)
        st, raw = s.control_request(sock_path, api, "GET", "/api/v1/stats")
        old_port = int(json.loads(raw)["network"]["listen_port"])
        for bad in ("\u0000missing", "d12345678901234XXX", "missingif0", "   ", 123):
            st, _ = s.control_request(sock_path, api, "PATCH", "/api/v1/config", body={"bind_interface": bad}, headers={"Content-Type": "application/json"})
            if st == 200:
                raise RuntimeError("invalid bind_interface accepted: %r" % (bad,))
            st, raw = s.control_request(sock_path, api, "GET", "/api/v1/config")
            current = json.loads(raw)["config"]["bind_interface"]
            if current != "dummy-b":
                raise RuntimeError("bind_interface changed to %r" % current)
        peer = connect_device("dummy-b", "203.0.113.1", old_port, timeout=1.0)
        if peer is None:
            raise RuntimeError("listener not reachable on dummy-b")
        peer.settimeout(0.5)
        peers.append(peer)
        st, _ = s.control_request(sock_path, api, "PATCH", "/api/v1/config", body={"bind_interface": "dummy-a"}, headers={"Content-Type": "application/json"})
        if st != 200:
            raise RuntimeError("valid bind_interface rejected: %d" % st)
        closed = False
        try:
            closed = peer.recv(1) == b""
        except OSError:
            closed = True
        except socket.timeout:
            closed = False
        if not closed:
            raise RuntimeError("existing peer stayed open after interface change")
        deadline = time.monotonic() + 2.0
        new_port = 0
        while time.monotonic() < deadline:
            try:
                st, raw = s.control_request(sock_path, api, "GET", "/api/v1/stats", timeout=0.5)
                new_port = int(json.loads(raw)["network"]["listen_port"])
            except Exception:
                new_port = 0
            if new_port > 0:
                probe = connect_device("dummy-a", "198.51.100.1", new_port, timeout=0.3)
                if probe is not None:
                    peers.append(probe)
                    break
            time.sleep(0.05)
        else:
            raise RuntimeError("listener did not rebind to dummy-a")
        wrong = connect_device("dummy-b", "198.51.100.1", new_port, timeout=0.4)
        if wrong is not None:
            peers.append(wrong)
            raise RuntimeError("listener still reachable on old interface")
        st, raw = s.control_request(sock_path, api, "GET", "/api/v1/config")
        if st != 200:
            raise RuntimeError("config get status %d" % st)
        cfg_resp = json.loads(raw)
        bi_fields = [f for f in cfg_resp.get("fields", []) if f.get("key") == "bind_interface"]
        if not bi_fields or "DNS" not in bi_fields[0].get("schema", {}).get("description", ""):
            raise RuntimeError("bind_interface setting description does not mention DNS")
        daemon.stop()

        bad_cfg = work / "bad.toml"
        s.write_config(bad_cfg, work / "downloads2", api_port=s.free_port(), bind_interface="d12345678901234XXX")
        env2, sock2 = s.daemon_env(root, "bind-bad")
        bad = s.Daemon("bind-bad", s.binary(), bad_cfg, sock2, work / "bad.log", env2, s.free_port())
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and bad.proc.poll() is None:
            time.sleep(0.05)
        if bad.proc.poll() is None:
            raise RuntimeError("long interface name accepted at startup")
        log = bad.log_tail()
        if "bind_interface" not in log:
            raise RuntimeError("long interface error not reported")
        bad.stop()
        print("bind config checks passed")
        return 0
    finally:
        for p in peers:
            try:
                p.close()
            except OSError:
                pass
        daemon.stop()



def run_inner(root):
    if not s.check_inner_env(root):
        return 2
    binary = s.binary()
    if not binary.is_file():
        print("FAIL: missing binary %s" % binary, file=sys.stderr)
        return 2
    case = os.environ.get("BLOODTORRENT_CASE", "")
    dispatch = {"peer_slots": case_peer_slots, "bind_config": case_bind_config}
    if case in dispatch:
        try:
            return dispatch[case](root)
        except Exception as exc:
            print("FAIL: %s" % exc, file=sys.stderr)
            return 1
    ensure_dummy_links(include_long=False)
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)

    tracker_b = RawTracker("203.0.113.1")
    daemons = []
    trackers = []
    peer_sinks = []
    try:
        api = s.free_port()
        cfg = work / "allowed.toml"
        s.write_config(cfg, work / "dl-allowed", api_port=api, bind_interface="dummy-b")
        env, sock = s.daemon_env(root, "allowed")
        d = s.Daemon("allowed", binary, cfg, sock, work / "allowed.log", env, api)
        daemons.append(d)
        s.wait_health(d)
        add_magnet(
            sock,
            api,
            "a1" * 20,
            "http://203.0.113.1:%d/announce" % tracker_b.port,
        )
        if not wait_count(tracker_b.count, 1, 2.5):
            raise RuntimeError("tracker on dummy-b received no request")
        st, raw = s.control_request(sock, api, "GET", "/api/v1/stats")
        listen_port = int(json.loads(raw)["network"]["listen_port"])
        try:
            c = socket.create_connection(("127.0.0.1", listen_port), timeout=0.5)
            c.close()
            raise RuntimeError("listener accepted loopback connection on dummy-b")
        except OSError:
            pass
        src = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        src.settimeout(1.0)
        src.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"dummy-b\0")
        try:
            src.connect(("203.0.113.1", listen_port))
        except OSError as exc:
            raise RuntimeError("listener on dummy-b refused dummy-b connection: %s" % exc)
        finally:
            src.close()
        d.stop()

        tracker_before = tracker_b.count()
        api = s.free_port()
        cfg = work / "blocked.toml"
        s.write_config(cfg, work / "dl-blocked", api_port=api, bind_interface="dummy-a")
        env, sock = s.daemon_env(root, "blocked")
        d = s.Daemon("blocked", binary, cfg, sock, work / "blocked.log", env, api)
        daemons.append(d)
        s.wait_health(d)
        add_magnet(
            sock,
            api,
            "b2" * 20,
            "http://203.0.113.1:%d/announce" % tracker_b.port,
        )
        time.sleep(1.2)
        if tracker_b.count() != tracker_before:
            raise RuntimeError("tracker on dummy-b received a request through dummy-a")
        d.stop()

        peer_sink = PeerSink("203.0.113.1")
        peer_sinks.append(peer_sink)
        peer = socket.inet_aton("203.0.113.1") + struct.pack(">H", peer_sink.port)
        tracker_peer = RawTracker("198.51.100.1", peer=peer)
        trackers.append(tracker_peer)
        api = s.free_port()
        cfg = work / "peerblock.toml"
        s.write_config(cfg, work / "dl-peerblock", api_port=api, bind_interface="dummy-a")
        env, sock = s.daemon_env(root, "peerblock")
        d = s.Daemon("peerblock", binary, cfg, sock, work / "peerblock.log", env, api)
        daemons.append(d)
        s.wait_health(d)
        add_magnet(
            sock,
            api,
            "c3" * 20,
            "http://198.51.100.1:%d/announce" % tracker_peer.port,
        )
        if not wait_count(tracker_peer.count, 1, 2.0):
            raise RuntimeError("tracker on dummy-a received no request")
        time.sleep(1.0)
        if peer_sink.count != 0:
            raise RuntimeError("peer on dummy-b received a connection through dummy-a")
        d.stop()

        tracker_before = tracker_b.count()
        api = s.free_port()
        cfg = work / "missing.toml"
        s.write_config(cfg, work / "dl-missing", api_port=api, bind_interface="missingif0")
        env, sock = s.daemon_env(root, "missing")
        d = s.Daemon("missing", binary, cfg, sock, work / "missing.log", env, api)
        daemons.append(d)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and d.proc.poll() is None:
            time.sleep(0.05)
        if d.proc.poll() is None:
            raise RuntimeError("daemon stayed running with missing interface")
        log = d.log_tail()
        if "missingif0" not in log or "bind_interface" not in log:
            raise RuntimeError("missing interface error not reported: %r" % log[-200:])
        if tracker_b.count() != tracker_before:
            raise RuntimeError("traffic observed with missing interface")
        d.stop()
        print("socket setup checks passed: tracker hits %d peer hits %d" % (tracker_b.count(), peer_sink.count))
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        for d in daemons:
            tail = d.log_tail()
            if tail:
                print("--- %s log tail ---\n%s" % (d.name, tail), file=sys.stderr)
        return 1
    finally:
        for d in reversed(daemons):
            d.stop()
        tracker_b.close()
        for t in trackers:
            t.close()
        for p in peer_sinks:
            p.close()
    for name, fn in (("peer_slots", case_peer_slots), ("bind_config", case_bind_config)):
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
    sys.exit(s.run_sandbox(Path(__file__), "bloodtorrent-sockets-"))
