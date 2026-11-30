# XND (Xbox Network Disc)

XND (Xbox Network Disc) is a resident network virtual DVD drive for a softmodded original Xbox — no modchip or RAM upgrade required. A stock 64 MB console mounts and streams retail Xbox game images (`.iso` and compressed `.zar`) live over Ethernet from a host server while games run normally with local saves and cache partitions.

On the development console (Xbox v1.6, kernel 5838, Rocky5 softmod v1.2.1 with NKPatcher 11 U04, 64 MiB RAM), all seven tested retail games — including XDK 5849 / Xbox Live-aware titles (*OutRun 2*, *Metal Wolf Chaos*, *Thousand Land*, *Touge R*, *Drihoo*, *Kikou Heidan J-Phoenix +*, and *The Wild Rings*) — boot and run from `.zar` images served over UDP, with in-game reset returning cleanly to the dashboard. See [docs/results/](docs/results/). Other kernel builds and simultaneous game networking / virtual NIC support are planned work.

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

The server image needs only Python and `ffmpeg`. On the host that holds the games:

1. Copy `.env.example` to `.env` next to `compose.yaml` and set the library folders, the cache folder and the IGDB client ID and secret. `.env` is ignored by Git; never commit it.
2. From a checkout, run `tools/deploy_compose.sh <ssh host> <folder>`. It copies the tracked server files to the folder and runs `docker compose -p xnd up -d --build`.

The container uses host networking so the console can reach UDP and TCP port 37100 directly. It mounts both library folders read-only and runs as `PUID:PGID` (99:100, Unraid's `nobody:users`, by default). Images can be uncompressed XISO/Redump `.iso` files or ZArchive `.zar` files; unpack ZIP archives first.

On Unraid with the Compose Manager plugin, register the folder as an indirect project so it appears in the Docker tab and starts with the array: create `/boot/config/plugins/compose.manager/projects/xnd/` containing `indirect` (the folder path), `indirect_mode` (`folder`), `name` and `project_name` (`xnd`), and `autostart` (`true`).

## Pick a game from the network

Put XISO, Redump or ZArchive (`.zar`) images (or links to them) in one or more folders and serve them. When a folder holds both `name.iso` and `name.zar`, only the `.zar` is served.

`.zar` files are [ZArchive](https://github.com/Exzap/ZArchive) archives: the game's files compressed with zstd. The server builds an XDVDFS disc from the archive on the fly, keeping the files in their original disc order. Convert and check an image with:

```sh
python3 host/zar_convert.py convert game.iso          # writes game.zar
python3 host/zar_convert.py verify game.iso game.zar  # compares every file
```

Both need Python 3.14 or newer for `compression.zstd`; the Docker image uses 3.14. To convert on the server, run them in the container with the library mounted somewhere other than `/lib`.

```sh
python3 host/nlserve.py --library ~/xbox-games --igdb-credentials ~/.config/xnd/igdb \
  --trace --log local/runs/server.jsonl
```

The server reads each image's `default.xbe` certificate for its title ID, turns that into a serial such as `AT-001`, and looks the game up in [xemu's xdb](https://github.com/xemu-project/xdb) (name, region, cover), [GameDB-XBOX](https://github.com/niemasd/GameDB-XBOX) (release date) and, with credentials, [IGDB](https://api-docs.igdb.com/) (genres, developer, publisher, summary, box art). Downloads are cached under `~/.cache/xnd/metadata`; `--offline` uses only the cache. The IGDB credentials file holds a Twitch client ID and secret on separate lines and must stay out of the repository. Covers are scaled with `ffmpeg` when it is installed.

To manually search IGDB, fix mismatched titles or multi-disc games sharing a Title ID, edit metadata fields, upload custom covers, or trigger a live rescan, enable the built-in web UI with `--web-port 37180` (enabled by default in `compose.yaml` via `WEB_PORT=37180`). Overrides are saved per filename in `<metadata-cache>/overrides.json` and take effect immediately when no game is actively running.

To put the picker on the dashboard, copy `build/netlaunch/default.xbe`, the two DejaVu fonts and a `netlaunch.txt` to `E:\Applications\XND` (`host/xbox_deploy.py --root /E/Applications/XND`). The Rocky5 dashboard lists it under Applications.

`netlaunch.txt` takes `ip=`, `netmask=`, `server=`, `port=` and `read_timeout=` (seconds a game read keeps retrying while the server is unreachable before failing like an unreadable disc; default 60, 0 retries forever).

On the console, `mode=menu` (the default) opens the XND picker with four views (**List**, **Grid**, **Carousel**, and **Compact**), debounced LRU cover caching, accelerating scroll, and persistent preferences (`xnd_state.txt`). Adding or removing images on the server is picked up automatically when opening XND or selecting **Reload Game List**.

Picker controls:
- **D-pad / Left Stick**: navigate (accelerates while held; **Left/Right** pages in List/Compact)
- **LT / RT**: fast letter / group jump with overlay badge
- **A**: launch game
- **Y**: cycle view (`List` → `Grid` → `Carousel` → `Compact`)
- **X**: toggle Favorite
- **White**: full Game Info modal (scrollable summary, serial, title ID, filename; press **Y** here for Cheats & Patches)
- **Black**: cycle list filter (`All` → `Favorites` → `Recent`)
- **Start**: Options menu (game cheats/patches, view, sort by title/date/region/genre/size, region & letter filters, read timeout, live reload, reset filters)
- **Back**: close overlay or return to the dashboard

## Cheats and patches

XND supports per-game static XBE patches (served in RAM without modifying your `.iso`/`.zar` images on disk) and live kernel memory cheats (applied every 50 ms from `netdisk`'s worker thread via `MmMapIoSpace`).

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

The launcher refuses to install unless it finds kernel 5838 and NKPatcher's virtual DVD hook. `mode=launch` with `volume=<n>` skips the menu. `mode=test` with `relaunch-verify` runs the pattern self-test (serve `--pattern 134217728`) instead of launching. The module sends its traces to the server log.

## Run the network probe

The probe needs an [nxdk](https://github.com/XboxDev/nxdk) checkout, by default at `~/Projects/nxdk`. Set `NXDK_DIR` to use another.

```sh
python3 host/nlserve.py --pattern 33554435 --log local/runs/server.jsonl
PATH="$NXDK_DIR/bin:$PATH" make -C xbox/netprobe NLR1_SERVER=<server address>
XBOX_FTP_USER=... XBOX_FTP_PASSWORD=... \
  python3 host/xbox_deploy.py build/netprobe/default.xbe --name netprobe --host <xbox address> --launch
```

The deploy tool writes only under `E:\XND` (or an allowed `--root`), reads the file back before launching, and launches through the dashboard FTP server's `SITE EXEC`. The probe prints its result on screen and sends it to the server log, stops the NIC, and returns to the dashboard after 20 seconds. `--image FILE` serves a real image instead of the test pattern.

## Architecture and roadmap

XND chains a resident kernel module (`xbox/netdisk`) into NKPatcher's virtual DVD path, backed by a polling nvnet driver adapted from nxdk speaking NLU2 over UDP. Saves and normal cache partitions stay on the internal hard drive. While `netdisk` owns the NIC for disc reads, title `XNet` stacks see the Ethernet cable as unplugged; virtual NIC multiplexing for concurrent System Link / Insignia play is planned future work.

Third-party research copies under `research/sources/` retain their upstream notices. A license for new project code has not yet been selected.
