#!/usr/bin/env python3
import hashlib
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support as s


class RawTracker:
    def __init__(self, bind_host, port):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((bind_host, port))
        self.sock.listen(16)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self.lock = threading.Lock()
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
            try:
                conn.settimeout(0.2)
                data = b""
                while b"\r\n\r\n" not in data and len(data) < 65536:
                    part = conn.recv(4096)
                    if not part:
                        break
                    data += part
                with self.lock:
                    self.requests.append(data)
                body = b"d8:intervali60e5:peers0:e"
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: "
                    + str(len(body)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + body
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


def make_torrent(announce, salt):
    data = (b"x" * 100) + bytes([salt % 256])
    piece = hashlib.sha1(data).digest()
    info = {
        "length": len(data),
        "name": "f%d.bin" % salt,
        "piece length": 16384,
        "pieces": piece,
    }
    info_enc = s.bencode(info)
    info_hash = hashlib.sha1(info_enc).hexdigest()
    torrent = b"d8:announce" + s.bencode(announce) + b"4:info" + info_enc + b"e"
    return torrent, info_hash


def run_inner(root):
    if not s.check_inner_env(root):
        return 2
    binary = s.binary()
    if not binary.is_file():
        print("FAIL: missing binary %s" % binary, file=sys.stderr)
        return 2
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    tracker1 = RawTracker("127.0.0.1", 0)
    tracker2 = RawTracker("0.0.0.0", 0)
    daemons = []
    try:
        api1 = s.free_port()
        cfg1 = work / "loopback.toml"
        s.write_config(cfg1, work / "dl1", api_port=api1)
        env1, sock1 = s.daemon_env(root, "loopback")
        d1 = s.Daemon("loopback", binary, cfg1, sock1, work / "loopback.log", env1, api1, extra_args=["--loopback"])
        daemons.append(d1)
        s.wait_health(d1)
        url_crlf = "http://127.0.0.1:%d/announce\r\nX-Test: 1" % tracker1.port
        m1 = s.make_magnet("11" * 20, trackers=[quote(url_crlf, safe="")])
        st, _ = s.control_request(sock1, api1, "POST", "/api/v1/torrents", body={"magnet": m1}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("magnet add status %d" % st)
        time.sleep(0.8)
        if tracker1.count() != 0:
            raise RuntimeError("tracker received a request for a rejected URL")
        url_space = "http://127.0.0.1:%d/announce x" % tracker1.port
        m2 = s.make_magnet("22" * 20, trackers=[quote(url_space, safe="")])
        st, _ = s.control_request(sock1, api1, "POST", "/api/v1/torrents", body={"magnet": m2}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("magnet add status %d" % st)
        time.sleep(0.8)
        if tracker1.count() != 0:
            raise RuntimeError("tracker received a request for a URL with a space")
        announce_bad = "http://127.0.0.1:%d/announce\r\nX-Test: 1" % tracker1.port
        tbytes, _ = make_torrent(announce_bad, 3)
        tpath = work / "bad.torrent"
        tpath.write_bytes(tbytes)
        st, _ = s.control_request(sock1, api1, "POST", "/api/v1/torrents", body={"source": str(tpath)}, headers={"Content-Type": "application/json"})
        if st not in (200, 202):
            raise RuntimeError("torrent add status %d" % st)
        time.sleep(0.8)
        if tracker1.count() != 0:
            raise RuntimeError("tracker received a request for a torrent URL")
        d1.stop()

        subprocess.run(["ip", "addr", "add", "10.9.8.1/32", "dev", "lo"], check=True)
        subprocess.run(["ip", "addr", "add", "169.254.1.1/32", "dev", "lo"], check=True)
        api2 = s.free_port()
        cfg2 = work / "normal.toml"
        s.write_config(cfg2, work / "dl2", api_port=api2)
        env2, sock2 = s.daemon_env(root, "normal")
        d2 = s.Daemon("normal", binary, cfg2, sock2, work / "normal.log", env2, api2)
        daemons.append(d2)
        s.wait_health(d2)
        hosts = ["127.0.0.1", "localhost", "10.9.8.1", "169.254.1.1"]
        for i, host in enumerate(hosts):
            url = "http://%s:%d/announce" % (host, tracker2.port)
            m = s.make_magnet(("%02x" % (0x30 + i)) * 20, trackers=[quote(url, safe="")])
            st, _ = s.control_request(sock2, api2, "POST", "/api/v1/torrents", body={"magnet": m}, headers={"Content-Type": "application/json"})
            if st not in (200, 202):
                raise RuntimeError("magnet add status %d" % st)
        time.sleep(1.5)
        if tracker2.count() != 0:
            raise RuntimeError("tracker at %d was contacted %d time(s)" % (tracker2.port, tracker2.count()))
        print("address checks passed: rejected tracker requests %d" % (tracker1.count() + tracker2.count()))
        return 0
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
        tracker1.close()
        tracker2.close()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--inner":
        sys.exit(run_inner(Path(sys.argv[2])))
    sys.exit(s.run_sandbox(Path(__file__), "bloodtorrent-address-"))
