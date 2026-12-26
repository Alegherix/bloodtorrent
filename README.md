<p align="center">
  <a href="https://bloodtorrent.com">
    <img src="docs/social-preview.png" alt="BloodTorrent: Native macOS BitTorrent client, Metal GPU app, CastV2 TV streamer, and 1,057 MiB/s M5 Max benchmark" width="100%" />
  </a>
</p>

<h1 align="center">BloodTorrent</h1>

<p align="center">
  <strong>Drop a magnet. Stream or download.</strong><br/>
  Native BitTorrent client, instant video &amp; audio streamer, zero-copy CastV2 TV player, interactive TUI, CLI, single-tool MCP server, and pure-Blood Metal GPU macOS app written from scratch in <a href="https://blood-lang.org">Blood</a>.
</p>

<p align="center">
  <a href="https://bloodtorrent.com"><img src="https://img.shields.io/badge/site-bloodtorrent.com-e5283b?style=flat-square" alt="bloodtorrent.com" /></a>
  <a href="https://github.com/Illyism/bloodtorrent/releases/latest"><img src="https://img.shields.io/badge/release-v0.2.0-1f1f27?style=flat-square" alt="Release v0.2.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-1f1f27?style=flat-square" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/engine-1.7%20MB%20Blood-1f1f27?style=flat-square" alt="1.7 MB Blood engine" />
  <img src="https://img.shields.io/badge/platform-macOS%20Apple%20Silicon-1f1f27?style=flat-square" alt="macOS Apple Silicon" />
  <img src="https://img.shields.io/badge/idle%20ports-0%20(0600%20Unix%20socket)-30c888?style=flat-square" alt="0 open ports at idle" />
</p>

<p align="center">
  <strong>Zero open network ports at idle. Zero Swift. Zero Electron. Zero WebView.</strong>
</p>

---

## Highlights

- **Single `1.7 MB` pure-Blood engine + `5.2 MB` Metal GPU macOS app (`/Applications/BloodTorrent.app`):** zero third-party Blood packages, zero Python/Node runtimes. All control traffic runs over an owner-only Unix domain socket (`~/.local/state/torr/torr.sock`, mode `0600`). BitTorrent TCP listening binds lazily on first transfer, local loopback streaming (`127.0.0.1:0`) binds only for unfinished torrents, and the tokenized LAN Cast HTTP server (`0.0.0.0:0` + CORS) opens only while casting and closes immediately on `stop`.
- **Zero-blocking Metal GPU desktop app (`app/main.blood`, `2.2 MB`):** built directly with Blood's first-party `pkg/ui` + `ui.app`. Dual background threads (`ActionWorker` + change-detecting `LivePoller`) wake macOS `CFRunLoop` in `<50us` via self-pipe + `Shell.fd` (`0.0%` main-thread blocking, `0.0%` steady-state CPU), featuring unified macOS titlebar, frosted-glass TV popover, draggable GPU timeline scrubber, native `NSOpenPanel`, and `<0.05ms` `NSPasteboard` paste.
- **Automatic multi-format content detection (`metainfo.blood` + `catalog.blood`):** byte-weighted classification detects `video`, `audio` (selecting Track 01 in album order), `book` (`EPUB`, `PDF`, `MOBI`, `AZW3`, `DJVU`), `comic` (`CBZ`, `CBR`, `CB7`, or multi-image collections), and `files` (`ISO`, `DMG`, `ZIP`, archives). Videos stream immediately in IINA/VLC or on TV, audio streams or casts without transcoding, books open cleanly in Apple Books or Preview, and comics/archives reveal in Finder.
- **Native CastV2 TV streaming (`cast.blood` + `cast_tls.c`):** passive macOS `mDNSResponder` discovery (`_googlecast._tcp`, zero probe traffic to TVs), native CastV2 Protobuf over Apple `Network.framework` TLS (tested on Chromecast with Google TV and Samsung Crystal UHD Tizen TVs), zero-copy `sendfile` for compatible MP4 and lossless `FLAC`/`MP3` audio, instant-start HLS Event (`-c:v copy -tag:v hvc1` for 10-bit HEVC + Apple hardware `aac_at` `256k` stereo) for MKV / 5.1 / live torrents, single-pass WebVTT subtitle extraction, and per-file resume memory.
- **Lock-free `kqueue` BitTorrent reactor (`engine.blood`):** pooled `1 MiB` piece buffers, 4-worker parallel `std.crypto.sha1` + lockless `pwrite`, multiplexed nonblocking UDP trackers + Kademlia XOR-sorted DHT, BEP 9 `ut_metadata`, BEP 11 PEX, and strict streaming priority (`urgent > head > tail > readahead > bulk`) with instant `Cancel` preemption on seek.
- **Interactive terminal UI (`tui.blood`):** run `bt` (or `bloodtorrent`) for a flicker-free 24-bit truecolor dashboard with live telemetry, LAN TV status, and 1-key controls.
- **One unified MCP tool (`bloodtorrent`):** `bloodtorrent mcp` exposes a single compact `bloodtorrent` tool over stdio -> Unix socket, dispatching 16 actions (`add`, `stream`, `list`, `status`, `open`, `pause`, `resume`, `recheck`, `remove`, `library`, `devices`, `cast`, `cast_status`, `cast_control`, `diagnose`, `config`) without polluting agent context.

## Benchmarks (M5 Max, 4-Client Head-to-Head)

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
| Engine binary size | **`1.7 MB`** (`5.2 MB` `.app`) | `15.0 MB` | `2.9 MB` (`19 MB` cellar) | `3.2 MB` (`5.7 MB` cellar) |
| Idle open TCP/UDP ports | **`0`** (`0600` Unix socket) | `1+` (HTTP + BT) | `2+` (RPC + BT) | On run |
| Live MP4 stream (`8 MiB/s`, `moov` at end) | **`127 ms` PLAY · `1%` CPU · `9 MiB` RSS** | `135 ms` PLAY · `54%` CPU · `24 MiB` RSS | n/a | n/a |

## Build & Install (macOS)

Requires [Blood](https://blood-lang.org) (`v0.0.23+`) and Xcode Command Line Tools (`ffmpeg` optional for MKV/HEVC HLS remuxing and WebVTT subtitle extraction):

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
bt stream "magnet:?xt=urn:btih:..."                 # Stream video immediately in default player
bt stream "magnet:..." --cast "Living Room TV"      # Stream directly to Chromecast or Cast TV
bt add "magnet:?xt=urn:btih:..."                    # Download movies, FLAC albums, books, comics, ISOs
bt cast devices                                     # Discover Cast TVs passively via mDNS
bt cast ~/Movies/movie.mkv --device "Living Room" --start 37:51
bt cast ~/Music/01.track.flac --device "Living Room"
bt cast pause | resume | seek 42:00 | volume 60 | sub 1 | stop
bt daemon --status --json                           # Daemon health (0 open ports at idle)
bt daemon --http                                    # Opt-in localhost web control if needed
bt mcp                                              # Single-tool MCP server over stdio
```

### MCP Configuration (1 Unified Tool)

Point any MCP client (Claude Code, Cursor, T3 Code, OpenAI) at `bloodtorrent mcp`:

```json
{
  "mcpServers": {
    "bloodtorrent": {
      "command": "bloodtorrent",
      "args": ["mcp"]
    }
  }
}
```

It exposes one tool (`bloodtorrent`) with an `action` dispatcher:

```json
{ "action": "devices" }
{ "action": "cast", "file_path": "~/Movies/movie.mkv", "device": "Living Room TV" }
{ "action": "cast_control", "command": "seek", "value": 180 }
{ "action": "library" }
```

## License

MIT License. See [LICENSE](LICENSE).
