# BloodTorrent

**Drop a magnet. Stream or download.**

[bloodtorrent.com](https://bloodtorrent.com)

Native BitTorrent client, instant video & audio streamer, zero-copy Chromecast / TV player, interactive TUI, CLI, single-tool MCP server, and pure-Blood Metal GPU macOS app written from scratch in [Blood](https://blood-lang.org) (`v0.0.23`).

**Zero open network ports at idle. Zero Swift. Zero Electron. Zero WebView.**

## Architecture

- **Engine binary (`1.6 MB` PGO):** zero third-party Blood packages, zero Python/Node runtime dependencies. Controls everything over an owner-only Unix domain socket (`~/.local/state/torr/torr.sock`, mode `0600`). BitTorrent TCP listening binds lazily on first transfer, local loopback streaming (`127.0.0.1:0`) binds only for unfinished torrents (finished files open directly from disk), and the LAN Cast HTTP server (`0.0.0.0:0` with 128-bit session token + CORS) opens only while casting and closes immediately on `stop`.
- **Native Metal GPU macOS app (`2.0 MB`, `/Applications/BloodTorrent.app`):** built directly with Blood's first-party `pkg/ui` + `ui.app` (`app/main.blood`, `4.9 MB` entire `.app` bundle including CLI engine + icon). Features native macOS SF Symbols, 1-click clipboard paste, native `NSOpenPanel` file picker, and an AirPlay-style `This Mac` / TV output switcher.
- **Zero-lock `kqueue` BitTorrent reactor (`engine.blood`):** pooled `1 MiB` piece buffers, 4-worker parallel `std.crypto.sha1` + lockless `pwrite`, multiplexed nonblocking UDP trackers + Kademlia XOR-sorted streaming DHT, BEP 9 `ut_metadata`, BEP 11 PEX, and strict streaming priority (`urgent > head > tail > readahead > bulk`) with instant `Cancel` preemption on seek.
- **Native Chromecast / Google TV casting (`cast.blood` + `cast_tls.c`):**
  - Passive mDNS device discovery via macOS `mDNSResponder` (`_googlecast._tcp`, zero probe packets sent to idle or busy TVs).
  - Native CastV2 Protobuf framing over Apple `Network.framework` TLS (no `pychromecast`, no OpenSSL).
  - Smart `ffprobe` inspection: zero-copy streaming for compatible MP4s and lossless audio (`FLAC`, `MP3`, `M4A`, `WAV`), instant-start HLS Event (`-c:v copy` with `-tag:v hvc1` for 10-bit HEVC) + Apple hardware `aac_at` (`256k` stereo) for MKV / 5.1 audio and live downloading torrents, automatic embedded + sidecar `.srt`/`.vtt` WebVTT subtitles, and per-file resume timestamp memory.
- **Automatic content-type detection (`metainfo.blood` + `catalog.blood`):** detects `video`, `audio`, `book` (`EPUB`, `PDF`, `MOBI`, `AZW3`, `DJVU`), `comic` (`CBZ`, `CBR`, multi-image), and `files` (`ISO`, `DMG`, `ZIP`, archives), routing each to the right native macOS action (player, Cast TV, Books/Preview, or Finder).
- **Interactive terminal UI (`tui.blood`):** run `bt` (or `bloodtorrent`) for a flicker-free 24-bit truecolor terminal dashboard with live telemetry, LAN TV status, and 1-key controls.
- **Single unified MCP tool (`bloodtorrent`)** over stdio -> Unix socket (`bloodtorrent mcp`), dispatching `add`, `stream`, `list`, `status`, `open`, `pause`, `resume`, `recheck`, `remove`, `library`, `devices`, `cast`, `cast_status`, `cast_control`, `diagnose`, and `config` through one compact schema.

## Benchmarks (M5 Max, 4-client head-to-head)

All 4 clients downloaded the exact same `128 MiB` and `512 MiB` payloads from the exact same `mmap` C BEP 3/6/10 seeder (`reqq=2048`), 3-run medians, 100% SHA-256 verified. Wire throughput measures first block request to last piece sent (excluding Transmission's 10s idle rechoke startup timer).

### 512 MiB x 4 seeders

| Client | Language | Wire MiB/s | Wire Time | Wall MiB/s | CPU s/GiB | Peak RSS |
|---|---|---:|---:|---:|---:|---:|
| **BloodTorrent 0.2** | **Blood** | **`1,057`** | **`484 ms`** | **`951`** | **`1.22`** | `32.3 MiB` |
| **librqbit 9.1** | Rust | `835` | `613 ms` | `726` | `2.36` | `27.9 MiB` |
| **aria2 1.37** | C++ | `137` | `3,745 ms` | `65` | `4.86` | `18.1 MiB` |
| **Transmission 4.1.5** | C++ | `119` | `4,301 ms` | `35` | `2.30` | `23.8 MiB` |

### 128 MiB x 1 seeder

| Client | Language | Wire MiB/s | Wire Time | Wall MiB/s | CPU s/GiB | Peak RSS |
|---|---|---:|---:|---:|---:|---:|
| **BloodTorrent 0.2** | **Blood** | **`1,019`** | **`126 ms`** | **`821`** | **`1.28`** | `16.4 MiB` |
| **librqbit 9.1** | Rust | `360` | `356 ms` | `315` | `2.80` | `19.6 MiB` |
| **aria2 1.37** | C++ | `178` | `720 ms` | `27` | `4.48` | `14.9 MiB` |
| **Transmission 4.1.5** | C++ | `42` | `3,017 ms` | `10` | `2.48` | `21.6 MiB` |

### Live Streaming & Footprint

| Metric | BloodTorrent (Blood) | Rust (`librqbit 9.1`) | Transmission `4.1.5` | aria2 `1.37` |
|---|---:|---:|---:|---:|
| Engine binary size | **`1.6 MB`** (`4.9 MB` `.app`) | `15.0 MB` | `2.9 MB` (`19 MB` cellar) | `3.2 MB` (`5.7 MB` cellar) |
| Idle open TCP/UDP ports | **`0`** (`0600` Unix socket) | `1+` (HTTP + BT) | `2+` (RPC + BT) | On run |
| Live MP4 stream (`8 MiB/s`, `moov` at end) | **`127 ms` PLAY · `1%` CPU · `9 MiB` RSS** | `135 ms` PLAY · `54%` CPU · `24 MiB` RSS | n/a | n/a |

## Build & Install (macOS)

Requires [Blood](https://blood-lang.org) (`v0.0.23+`) and Xcode Command Line Tools (`ffmpeg` optional for MKV/HEVC remuxing and WebVTT extraction):

```bash
git clone https://github.com/Illyism/bloodtorrent.git
cd bloodtorrent
./macos/build-app.sh
```

Installs `/Applications/BloodTorrent.app` and `~/.local/bin/bloodtorrent` (plus `bt` CLI alias).

## Usage

```bash
bt                                                  # Interactive TUI (in TTY)
bt app                                              # Open native BloodTorrent.app (Metal GPU)
bt stream "magnet:?xt=urn:btih:..."                 # Stream immediately in default player
bt stream "magnet:..." --cast "Living Room"         # Stream directly to Chromecast
bt cast devices                                     # Discover Cast TVs passively via mDNS
bt cast ~/Movies/movie.mkv --device "Living Room" --start 37:51
bt cast pause | resume | seek 42:00 | volume 60 | sub 1 | stop
bt daemon --status --json                           # Daemon health (0 open ports at idle)
bt daemon --http                                    # Opt-in localhost web control if needed
```

## License

MIT License. See [LICENSE](LICENSE).
