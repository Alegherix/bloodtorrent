#!/usr/bin/env python3
import argparse
import json
import os
import signal
import socket
import threading


def num(v):
    return int(round(v))


GIB = 1024 ** 3
MIB = 1024 ** 2
SPEED = num(8.4 * MIB)

BIG_BUCK = {
    "info_hash": "1111111111111111111111111111111111111111",
    "name": "Big.Buck.Bunny.2160p.HEVC.mkv",
    "state": "seeding",
    "content_kind": "video",
    "format_label": "MKV",
    "output_folder": "/library/Big.Buck.Bunny.2160p.HEVC.mkv",
    "file_count": 1,
    "paused": False,
    "progress_pct": 100.0,
    "download_bps": 0,
    "total_bytes": num(3.9 * GIB),
    "eta_secs": 0,
}

SYMPHONY = {
    "info_hash": "2222222222222222222222222222222222222222",
    "name": "Open.Symphony.No9.FLAC",
    "state": "seeding",
    "content_kind": "audio",
    "format_label": "FLAC",
    "output_folder": "/library/Open.Symphony.No9.FLAC",
    "file_count": 12,
    "paused": False,
    "progress_pct": 100.0,
    "download_bps": 0,
    "total_bytes": num(402 * MIB),
    "eta_secs": 0,
}

MOBY = {
    "info_hash": "3333333333333333333333333333333333333333",
    "name": "Moby-Dick.epub",
    "state": "seeding",
    "content_kind": "book",
    "format_label": "EPUB",
    "output_folder": "/library/Moby-Dick.epub",
    "file_count": 1,
    "paused": False,
    "progress_pct": 100.0,
    "download_bps": 0,
    "total_bytes": num(1.1 * MIB),
    "eta_secs": 0,
}

UBUNTU = {
    "info_hash": "4444444444444444444444444444444444444444",
    "name": "ubuntu-26.04-arm64.iso",
    "state": "downloading",
    "content_kind": "files",
    "format_label": "ISO",
    "output_folder": "/library/ubuntu-26.04-arm64.iso",
    "file_count": 1,
    "paused": False,
    "progress_pct": 63.4,
    "download_bps": SPEED,
    "total_bytes": num(5.8 * GIB),
    "eta_secs": 259,
}

DEVICES = [
    {
        "name": "Living Room TV",
        "ip": "192.168.1.40",
        "port": 8009,
        "status": "Ready",
        "busy": False,
    },
    {
        "name": "Bedroom TV",
        "ip": "192.168.1.41",
        "port": 8009,
        "status": "Ready",
        "busy": False,
    },
]

CAST = {
    "active": True,
    "device": "Living Room TV",
    "device_ip": "192.168.1.40",
    "title": "Big.Buck.Bunny.2160p.HEVC.mkv",
    "source_kind": "torrent",
    "state": "PLAYING",
    "current_time": 252.0,
    "duration": 596.0,
    "volume": 1.0,
    "muted": False,
    "remuxing": False,
    "video_codec": "hevc",
    "subtitles": [{"id": 1, "name": "English", "language": "en"}],
    "active_subtitle": None,
}


def library_entry(t):
    return {
        "info_hash": t["info_hash"],
        "name": t["name"],
        "dir": t["output_folder"],
        "main_file_path": f'{t["output_folder"]}/{t["name"]}',
        "content_kind": t["content_kind"],
        "format_label": t["format_label"],
        "file_count": t["file_count"],
        "total_bytes": t["total_bytes"],
        "downloaded_bytes": t["total_bytes"],
        "completed": True,
    }


def long_name_item():
    t = dict(BIG_BUCK)
    t["info_hash"] = "5555555555555555555555555555555555555555"
    t["name"] = (
        "The.Extraordinarily.Long.Final.Directors.Cut.Anniversary.Edition."
        "2160p.HDR.Dolby.Vision.TrueHD.Atmos.mkv"
    )
    t["state"] = "downloading"
    t["progress_pct"] = 41.7
    t["download_bps"] = SPEED
    t["eta_secs"] = 590
    t["output_folder"] = "/library/" + t["name"]
    return t


def stress_torrents():
    rows = [long_name_item()]
    for i in range(2, 31):
        t = dict(BIG_BUCK)
        t["info_hash"] = f"{i:040d}"[-40:]
        t["name"] = f"Archive.Item.{i:02d}.2026.1080p.WEB-DL.mkv"
        t["state"] = "seeding" if i % 3 else "downloading"
        t["progress_pct"] = 100.0 if i % 3 else 12.5 + i
        t["download_bps"] = 0 if i % 3 else SPEED
        t["eta_secs"] = 0 if i % 3 else 320
        t["output_folder"] = "/library/" + t["name"]
        rows.append(t)
    return rows


def payloads(state):
    if state in ("empty", "nothing"):
        return {
            "/api/v1/stats": {"download_bps": 0, "upload_bps": 0},
            "/api/v1/torrents": {"torrents": []},
            "/api/v1/catalog": {
                "library": "/library",
                "total_bytes": 0,
                "catalog_revision": state,
                "entries": [],
            },
            "/api/v1/cast/devices": {"devices": [] if state == "nothing" else DEVICES},
            "/api/v1/cast/status": {"active": False},
        }
    if state == "stress":
        rows = stress_torrents()
        return {
            "/api/v1/stats": {"download_bps": SPEED, "upload_bps": 0},
            "/api/v1/torrents": {"torrents": rows},
            "/api/v1/catalog": {
                "library": "/library",
                "total_bytes": sum(t["total_bytes"] for t in rows[:3]),
                "catalog_revision": "stress",
                "entries": [library_entry(t) for t in rows[:3]],
            },
            "/api/v1/cast/devices": {"devices": DEVICES},
            "/api/v1/cast/status": {"active": False},
        }
    entries = [library_entry(t) for t in (BIG_BUCK, SYMPHONY, MOBY)]
    return {
        "/api/v1/stats": {"download_bps": SPEED, "upload_bps": 0},
        "/api/v1/torrents": {"torrents": [BIG_BUCK, SYMPHONY, MOBY, UBUNTU]},
        "/api/v1/catalog": {
            "library": "/library",
            "total_bytes": sum(e["total_bytes"] for e in entries),
            "catalog_revision": "standin",
            "entries": entries,
        },
        "/api/v1/cast/devices": {"devices": DEVICES},
        "/api/v1/cast/status": CAST if state == "playing" else {"active": False},
    }


def reply(conn, status, body):
    raw = json.dumps(body).encode()
    head = (
        f"HTTP/1.1 {status} OK\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode()
    conn.sendall(head + raw)


def handle(conn, data):
    try:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = conn.recv(65536)
            if not chunk:
                return
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        method = parts[0]
        path = parts[1].split("?", 1)[0] if len(parts) > 1 else "/"
        length = 0
        for line in lines[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        while len(rest) < length:
            chunk = conn.recv(65536)
            if not chunk:
                break
            rest += chunk
        if method == "GET" and path in data:
            reply(conn, 200, data[path])
        elif method == "POST" and path == "/api/v1/catalog/scan":
            reply(conn, 200, data["/api/v1/catalog"])
        elif method == "POST" and path == "/api/v1/cast/control":
            reply(conn, 200, data["/api/v1/cast/status"])
        else:
            reply(conn, 404, {"error": {"message": "not found"}})
    except Exception:
        pass
    finally:
        conn.close()


def serve(sock_path, data):
    parent = os.path.dirname(sock_path)
    os.makedirs(parent, exist_ok=True)
    try:
        os.unlink(sock_path)
    except FileNotFoundError:
        pass
    old = os.umask(0o177)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    os.umask(old)
    srv.bind(sock_path)
    srv.listen(64)
    stop = threading.Event()

    def close(_sig, _frame):
        stop.set()
        try:
            srv.close()
        except OSError:
            pass

    signal.signal(signal.SIGTERM, close)
    signal.signal(signal.SIGINT, close)
    try:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            threading.Thread(target=handle, args=(conn, data), daemon=True).start()
    finally:
        try:
            srv.close()
        except OSError:
            pass
        try:
            os.unlink(sock_path)
        except FileNotFoundError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", choices=["populated", "empty", "nothing", "playing", "stress"], default="populated")
    ap.add_argument("--sock", default="")
    args = ap.parse_args()
    home = os.environ.get("HOME", "")
    sock = args.sock or os.path.join(home, ".local", "state", "torr", "torr.sock")
    serve(sock, payloads(args.state))


if __name__ == "__main__":
    main()
