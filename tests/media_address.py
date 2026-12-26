#!/usr/bin/env python3
import hashlib
import http.client
import json
import os
import socket
import stat
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support as s


def run_inner(root):
    if not s.check_inner_env(root):
        return 2
    binary = s.binary()
    if not binary.is_file():
        print("FAIL: missing binary %s" % binary, file=sys.stderr)
        return 2
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    download_dir = work / "downloads"
    data = bytes((i * 17 + 3) % 256 for i in range(200))
    name = "clip.bin"
    piece_len = 16384
    pieces = b"".join(
        hashlib.sha1(data[i : i + piece_len]).digest()
        for i in range(0, len(data), piece_len)
    )
    info = {
        "length": len(data),
        "name": name,
        "piece length": piece_len,
        "pieces": pieces,
    }
    info_enc = s.bencode(info)
    info_hash = hashlib.sha1(info_enc).hexdigest()
    torrent = b"d8:announce" + s.bencode("http://127.0.0.1:1/announce") + b"4:info" + info_enc + b"e"
    torrent_path = work / "clip.torrent"
    torrent_path.write_bytes(torrent)
    seeded = download_dir / ("clip-bin-" + info_hash[:8]) / name
    seeded.parent.mkdir(parents=True, exist_ok=True)
    seeded.write_bytes(data)

    api_port = s.free_port()
    cfg = work / "config.toml"
    s.write_config(cfg, download_dir, api_port=api_port)
    env, sock_path = s.daemon_env(root, "media")
    daemon = s.Daemon(
        "media",
        binary,
        cfg,
        sock_path,
        work / "daemon.log",
        env,
        api_port,
        extra_args=["--http"],
    )
    media_port = 0
    try:
        s.wait_health(daemon)
        sock_dir = Path(sock_path).parent
        dir_mode = stat.S_IMODE(os.stat(sock_dir).st_mode)
        if dir_mode != 0o700:
            raise RuntimeError("control directory mode %o" % dir_mode)
        sock_mode = stat.S_IMODE(os.stat(sock_path).st_mode)
        if sock_mode != 0o600:
            raise RuntimeError("control socket mode %o" % sock_mode)
        try:
            c = socket.create_connection(("127.0.0.1", api_port), timeout=0.5)
            c.close()
            raise RuntimeError("api_bind accepted a TCP connection")
        except OSError:
            pass
        status, raw = s.control_request(
            sock_path,
            api_port,
            "POST",
            "/api/v1/torrents",
            body={"source": str(torrent_path)},
            headers={"Content-Type": "application/json"},
        )
        if status != 200:
            raise RuntimeError("add torrent status %d %s" % (status, raw[:200]))
        torrent_json = json.loads(raw)
        stream_url = torrent_json.get("stream_url") or ""
        parts = urlsplit(stream_url)
        segs = [p for p in parts.path.split("/") if p]
        if parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port:
            raise RuntimeError("unexpected stream address %r" % stream_url)
        if len(segs) < 6 or len(segs[0]) < 32 or not all(ch in "0123456789abcdef" for ch in segs[0]):
            raise RuntimeError("stream path lacks a 128-bit token segment: %r" % parts.path)
        if segs[1:4] != ["api", "v1", "torrents"] or segs[4] != info_hash:
            raise RuntimeError("unexpected stream path %r" % parts.path)
        media_port = int(parts.port)
        if media_port == api_port:
            raise RuntimeError("media listener uses api_bind port")
        media_path = parts.path + "/0"
        conn = http.client.HTTPConnection("127.0.0.1", media_port, timeout=5.0)
        try:
            conn.request("GET", media_path, headers={"Range": "bytes=0-9"})
            resp = conn.getresponse()
            body = resp.read()
            code = resp.status
            headers = {k.lower(): v for k, v in resp.getheaders()}
        finally:
            conn.close()
        if code != 206 or body != data[:10]:
            raise RuntimeError("media Range response %d %r" % (code, body[:20]))
        if headers.get("content-range") != "bytes 0-9/%d" % len(data):
            raise RuntimeError("unexpected content-range %r" % headers.get("content-range"))
        for path in ("/api/v1/health", "/api/v1/torrents", "/", "/" + segs[0] + "/api/v1/health"):
            code, _ = s.tcp_request(media_port, "GET", path)
            if code == 200:
                raise RuntimeError("media listener served %r" % path)
        code, _ = s.tcp_request(
            media_port,
            "POST",
            "/" + segs[0] + "/api/v1/torrents/" + info_hash + "/pause",
        )
        if code == 200:
            raise RuntimeError("media listener accepted POST")
        code, _ = s.tcp_request(media_port, "GET", "/" + "0" * 64 + "/api/v1/torrents/" + info_hash + "/stream/0")
        if code == 200:
            raise RuntimeError("media listener accepted a bad token")
        deadline = time.monotonic() + 6.0
        closed = False
        while time.monotonic() < deadline:
            try:
                c = socket.create_connection(("127.0.0.1", media_port), timeout=0.2)
                c.close()
                time.sleep(0.1)
            except OSError:
                closed = True
                break
        if not closed:
            raise RuntimeError("media listener stayed open while idle")
        print("media address checks passed: token length %d bytes %d" % (len(segs[0]), len(body)))
        return 0
    except Exception as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        tail = daemon.log_tail()
        if tail:
            print("--- daemon log tail ---\n%s" % tail, file=sys.stderr)
        return 1
    finally:
        daemon.stop()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--inner":
        sys.exit(run_inner(Path(sys.argv[2])))
    sys.exit(s.run_sandbox(Path(__file__), "bloodtorrent-media-"))
