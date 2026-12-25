# XND (Xbox Network Disc)

XND (Xbox Network Disc) is a resident network virtual DVD drive and Virtual NIC multiplexer for a softmodded original Xbox — no modchip or RAM upgrade required. A stock 64 MB console mounts and streams retail Xbox game images (`.iso`, `.xiso`, compressed `.chd`, Cerbios `.cci` including split `.1.cci`/`.2.cci`, and extracted game folders) live over Ethernet from a host server while games run normally with local saves, cache partitions, and concurrent Xbox networking / System Link via Virtual NIC multiplexing.

On the development console (Xbox v1.6, kernel `5838`, Rocky5 softmod `v1.2.1` with NKPatcher `NKP-V11_U04`, 64 MiB RAM), over 15 retail titles — including XDK 5849 / Xbox Live-enabled games (*Halo 2* with live System Link UDP `3074` LAN traffic, *Call of Duty 3*, *Midnight Club 3: DUB Edition REMIX*, *Capcom vs. SNK 2 EO*, *OutRun 2*, *OutRun 2006: Coast 2 Coast*, *Metal Wolf Chaos*) and heavy offline/DVD-9 titles (*Metal Gear Solid 2: Substance*, *Silent Hill 4: The Room*, *Star Wars: KOTOR II*, *Halo CE*, *Burnout 2*, *Tomb Raider: Legend*) — boot and run into live gameplay over UDP NLU2, with clean in-game reset and clean module unload back to the dashboard. See [docs/results/](docs/results/). Multi-kernel NKPatcher hook sites for retail kernels `3944`, `4034`, `4817`, `5101`, `5530`, `5713`, and `5838` are built in (hardware-verified on `5838`).

## Start here

- Read the [research brief](docs/research.html) for source evidence and implementation alternatives.
- Read the [prototype roadmap](docs/roadmap.md) for the next experiment and its pass criteria.
- Read the [remote access notes](docs/remote-access.md) for console control and test limitations.
- Read the [NLR1 protocol](docs/protocol.md) and the [hardware results](docs/results/).
- Inspect [source provenance](research/source-manifest.json) before reusing third-party code.

## Check the project

Python 3.10 or newer is sufficient. There are no third-party Python dependencies.

```sh
make check
```

This runs the server tests, then verifies each research file against its recorded SHA-256 hash. The snapshot check covers local integrity only. It does not authenticate upstream code.

## Run the server in Docker

The server image needs only Python, `ffmpeg` and `chdman`. On the host that holds the games:

1. Copy `.env.example` to `.env` next to `compose.yaml` and set the library folders, the cache folder and the IGDB client ID and secret. `.env` is ignored by Git; never commit it.
2. From a checkout, run `tools/deploy_compose.sh <ssh host> <folder>`. It copies the tracked server files to the folder and runs `docker compose -p xnd up -d --build`.

The container uses host networking so the console can reach UDP and TCP port 37100 directly. It mounts both library folders read-only and runs as `PUID:PGID` (99:100, Unraid's `nobody:users`, by default). Images can be uncompressed XISO/Redump `.iso` files or CHD `.chd` files; unpack ZIP archives first.

On Unraid with the Compose Manager plugin, register the folder as an indirect project so it appears in the Docker tab and starts with the array: create `/boot/config/plugins/compose.manager/projects/xnd/` containing `indirect` (the folder path), `indirect_mode` (`folder`), `name` and `project_name` (`xnd`), and `autostart` (`true`).

## Pick a game from the network

Put XISO, Redump `.iso`, CHD `.chd`, Cerbios `.cci` (single or split `.1.cci`/`.2.cci`), or extracted game folders (containing `default.xbe`) in one or more folders and serve them. When a folder holds both `name.iso` and `name.chd`, only the `.chd` is served.

`.chd` files are MAME CHD version 5 DVD images of an XISO or Redump image, made with `chdman createdvd`. The server reads them itself, with any of the `lzma`, `zlib`, `huff`, `flac` and `zstd` codecs. It refuses images made with `createcd`, uncompressed CHDs and CHDs that need a parent. For an extracted folder it builds an XDVDFS disc on the fly. `.cci` images are decoded sector-by-sector with a built-in pure-Python LZ4 block decompressor (no third-party packages). Convert and check an image with:

```sh
python3 host/chd_convert.py convert game.iso          # writes and verifies game.chd
python3 host/chd_convert.py verify game.iso game.chd  # compares every byte
```

Conversion needs `chdman` 0.262 or newer (package `mame-tools`) and uses zstd with 64 KiB hunks, which reads much faster than `chdman`'s default settings. The original image is kept. Reading `.chd` files needs Python 3.14 or newer for `compression.zstd`; the Docker image has both. To convert on the server, run them in the container or use the built-in Web UI's one-click **Convert ISO → CHD** button.

```sh
python3 host/nlserve.py --library ~/xbox-games --igdb-credentials ~/.config/xnd/igdb \
  --trace --log local/runs/server.jsonl
```

The server reads each image's `default.xbe` certificate for its title ID, turns that into a serial such as `AT-001`, and looks the game up in [xemu's xdb](https://github.com/xemu-project/xdb) (name, region, cover), [GameDB-XBOX](https://github.com/niemasd/GameDB-XBOX) (release date) and, with credentials, [IGDB](https://api-docs.igdb.com/) (genres, developer, publisher, summary, box art). Downloads are cached under `~/.cache/xnd/metadata`; `--offline` uses only the cache. The same folder holds `images.idx`, what the last scan learned from each `.chd`, so a restart opens only new or changed archives; delete it to force a full scan. The IGDB credentials file holds a Twitch client ID and secret on separate lines and must stay out of the repository. Covers are scaled with `ffmpeg` when it is installed.

Enable the built-in web UI with `--web-port 37180` (enabled by default in `compose.yaml` via `WEB_PORT=37180`) to:
- Monitor **live console telemetry** (`/api/status`: active game, reads, MB streamed, throughput, Virtual NIC TX/RX & state, resends/errors, and live traces)
- Search IGDB, fix mismatched titles or multi-disc games sharing a Title ID, edit metadata fields, upload custom covers, and view format (`ISO`/`CHD`/`CCI`/`FOLDER`) and multi-disc badges
- Manage **cheats & patches** per Title ID (upload `.ips`/`.bps` patches or edit JSON cheat packs directly in the browser, saved to a writable `<cache>/cheats` overlay even when `/cheats` is mounted read-only)
- Run verified background **`.iso` → `.chd` conversions** (`--chd-out` or alongside source when writable)

To put the picker on the dashboard, copy `build/netlaunch/default.xbe`, the two DejaVu fonts and a `netlaunch.txt` to `E:\Applications\XND` (`host/xbox_deploy.py --root /E/Applications/XND`). The Rocky5 dashboard lists it under Applications.

`netlaunch.txt` supports zero-config networking: set `ip=auto` (or omit `ip=`) for DHCP and `server=auto` (or omit `server=`) for UDP LAN broadcast discovery (`NLU2_OP_DISCOVER`). Static `ip=`, `netmask=`, `gateway=` (for cross-subnet servers), `server=`, `port=`, `vnic=off`, and `read_timeout=` (default 60s, 0 retries forever) are also supported.

On the console, `mode=menu` (the default) opens the XND picker with four views (**List**, **Grid**, **Carousel**, and **Compact**), persistent local cover caching (`D:\covers\`), on-screen keyword search, accelerating scroll, and persistent preferences (`xnd_state.txt`). Adding or removing images on the server is picked up automatically when opening XND or selecting **Reload Game List**.

Picker controls:
- **D-pad / Left Stick**: navigate (accelerates while held; **Left/Right** pages in List/Compact)
- **LT / RT**: fast letter / group jump with overlay badge
- **LS (Left Stick click)**: open on-screen keyword Search
- **A**: launch game
- **Y**: cycle view (`List` → `Grid` → `Carousel` → `Compact`)
- **X**: toggle Favorite
- **White**: full Game Info modal (scrollable summary, serial, title ID, VNIC status; press **Y** here for Cheats & Patches)
- **Black**: cycle list filter (`All` → `Favorites` → `Recent` → `With Cheats`)
- **Start**: scrollable Options menu (Search, Game Cheats/Patches, per-game Virtual NIC On/Shield toggle, view, sort, filters by list/region/genre/letter, read timeout, LAN Rediscover Server, Reload Game List, Reset Filters, **Unload XND & Exit**, Return to Dashboard)
- **Back**: close overlay or return to the dashboard

## Cheats and patches

XND supports per-game static XBE patches (served in RAM without modifying your `.iso`/`.chd` images on disk) and live kernel memory cheats (applied every 50 ms from `netdisk`'s worker thread via `MmMapIoSpace`).

Point `CHEATS_DIR` in `.env` (or `--cheats <dir>` on `host/nlserve.py`) to a folder of cheat/patch files organized by 8-character hex Title ID (shown in the Game Info and Cheats modals):

- Standalone `.ips` or `.bps` patches for `default.xbe`: `<TitleID> - <Name>.ips` (or placed inside `<cheats>/<TitleID>/<Name>.ips`).
- JSON cheat packs (`<TitleID>.json` or `<cheats>/<TitleID>/cheats.json`) supporting both static `xbe_patches` (`ips`, `bps`, `offset`/`bytes`, `find`/`replace`) and live `memory` ops (`write8`, `write16`, `write32`, `if_eq32`, `if_ne32`, `if_lt32`, `if_gt32`, `ptr_load`, `ptr_write8`, `ptr_write16`, `ptr_write32`):

```json
{
  "title_id": "53450036",
  "cheats": [
    {
      "name": "Widescreen Patch",
      "description": "16:9 aspect ratio patch for default.xbe",
      "xbe_patches": [
        { "find": "39 8E E3 3F", "replace": "AB AA AA 3F" }
      ]
    },
    {
      "name": "Freeze Timer",
      "description": "Keeps the stage timer locked at 99",
      "memory": [
        { "op": "if_eq32", "addr": "0x00010000", "value": "0x48454258" },
        { "op": "write32", "addr": "0x002A1234", "value": "99" }
      ]
    }
  ]
}
```

On the console, press **Start → Game Cheats / Patches** (or **White → Y** from Game Info) to toggle cheats with **A** or clear them with **X**. Selections are saved per Title ID in `xnd_state.txt` and apply automatically on the next launch. Adding new cheat files on the server is picked up via **Start → Reload Game List**.

Deploy the two DejaVu font files from `build/netlaunch` next to `default.xbe`.

## Launch a game from the network

```sh
python3 host/nlserve.py --image game.iso --trace --log local/runs/server.jsonl
make xbe
printf 'ip=<console ip>\r\nserver=<server ip>\r\nmode=menu\r\n' > local/netlaunch.txt
XBOX_FTP_USER=... XBOX_FTP_PASSWORD=... python3 host/xbox_deploy.py --host <console ip> \
  build/netlaunch/default.xbe=netlaunch/default.xbe local/netlaunch.txt=netlaunch/netlaunch.txt \
  --launch netlaunch/default.xbe
python3 host/trace_view.py local/runs/server.jsonl
```

The launcher looks up NKPatcher's virtual DVD hook for retail kernels `3944`, `4034`, `4817`, `5101`, `5530`, `5713`, and `5838` (hardware-verified on `5838`). `mode=launch` with `volume=<n>` skips the menu. `mode=test` with `relaunch-verify` runs the pattern self-test (serve `--pattern 134217728`) instead of launching. The module sends its traces to the server log.

## Run the network probe

The probe needs an [nxdk](https://github.com/XboxDev/nxdk) checkout, by default at `~/Projects/nxdk`. Set `NXDK_DIR` to use another.

```sh
python3 host/nlserve.py --pattern 33554435 --log local/runs/server.jsonl
PATH="$NXDK_DIR/bin:$PATH" make -C xbox/netprobe NLR1_SERVER=<server address>
XBOX_FTP_USER=... XBOX_FTP_PASSWORD=... \
  python3 host/xbox_deploy.py --host <xbox address> \
  build/netprobe/default.xbe=netprobe/default.xbe --launch netprobe/default.xbe
```

The deploy tool writes only under `E:\XND` (or an allowed `--root`), reads the file back before launching, and launches through the dashboard FTP server's `SITE EXEC`. The probe prints its result on screen and sends it to the server log, stops the NIC, and returns to the dashboard after 20 seconds. `--image FILE` serves a real image instead of the test pattern.

## Architecture and roadmap

XND chains a resident kernel module (`xbox/netdisk`, ~236 KiB allocated above `0x03F00000`) into NKPatcher's virtual DVD path, backed by a polling nvnet driver adapted from nxdk speaking NLU2 over UDP with a 64 KiB cache-coherent small-read cache. Saves and normal cache partitions stay on the internal hard drive. A private-PTE + `#PF` MMIO trap Virtual NIC (`xbox/netdisk/vnic.h`) multiplexes the physical Ethernet NIC and virtualizes IRQ 4 so games can use System Link and Xbox Live / Insignia concurrently with remote disc streaming (with a per-game Shield fallback toggle in the picker).

Original XND project code is licensed under the [MIT License](LICENSE). Third-party research copies under `research/sources/` retain their upstream notices.
