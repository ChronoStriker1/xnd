# Xbox Netloader

Xbox Netloader investigates an OPL-style network disc loader for a softmodded original Xbox. The target is a stock 64 MB console that reads game sectors from a server while a retail game runs.

The project runs retail games from disc images on a Linux host. On the development console (kernel 5838, Rocky5 softmod with NKPatcher 11 U04, 64 MiB), Touge R and Thousand Land booted and played with every sector read over the network. Results are in `docs/results/`. Failure handling, other kernels and title networking are not done yet.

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
2. From a checkout, run `tools/deploy_compose.sh <ssh host> <folder>`. It copies the tracked server files to the folder and runs `docker compose -p xbox-netloader up -d --build`.

The container uses host networking so the console can reach UDP and TCP port 37100 directly. It mounts both library folders read-only and runs as `PUID:PGID` (99:100, Unraid's `nobody:users`, by default). Images must be uncompressed XISO or Redump ISO files; unpack ZIP archives first.

On Unraid with the Compose Manager plugin, register the folder as an indirect project so it appears in the Docker tab and starts with the array: create `/boot/config/plugins/compose.manager/projects/xbox-netloader/` containing `indirect` (the folder path), `indirect_mode` (`folder`), `name` and `project_name` (`xbox-netloader`), and `autostart` (`true`).

## Pick a game from the network

Put XISO, Redump or ZArchive (`.zar`) images (or links to them) in one or more folders and serve them. When a folder holds both `name.iso` and `name.zar`, only the `.zar` is served.

`.zar` files are [ZArchive](https://github.com/Exzap/ZArchive) archives: the game's files compressed with zstd. The server builds an XDVDFS disc from the archive on the fly, keeping the files in their original disc order. Convert and check an image with:

```sh
python3 host/zar_convert.py convert game.iso          # writes game.zar
python3 host/zar_convert.py verify game.iso game.zar  # compares every file
```

Both need Python 3.14 or newer for `compression.zstd`; the Docker image uses 3.14. To convert on the server, run them in the container with the library mounted somewhere other than `/lib`.

```sh
python3 host/nlserve.py --library ~/xbox-games --igdb-credentials ~/.config/xbox-netloader/igdb \
  --trace --log local/runs/server.jsonl
```

The server reads each image's `default.xbe` certificate for its title ID, turns that into a serial such as `AT-001`, and looks the game up in [xemu's xdb](https://github.com/xemu-project/xdb) (name, region, cover), [GameDB-XBOX](https://github.com/niemasd/GameDB-XBOX) (release date) and, with credentials, [IGDB](https://api-docs.igdb.com/) (genres, developer, publisher, summary, box art). Downloads are cached under `~/.cache/xbox-netloader/metadata`; `--offline` uses only the cache. The IGDB credentials file holds a Twitch client ID and secret on separate lines and must stay out of the repository. Covers are scaled with `ffmpeg` when it is installed.

To put the picker on the dashboard, copy `build/netlaunch/default.xbe`, the two DejaVu fonts and a `netlaunch.txt` to `E:\Applications\Netloader` (`host/xbox_deploy.py --root /E/Applications/Netloader`). The Rocky5 dashboard lists it under Applications.

`netlaunch.txt` takes `ip=`, `netmask=`, `server=`, `port=` and `read_timeout=` (seconds a game read keeps retrying while the server is unreachable before failing like an unreadable disc; default 60, 0 retries forever).

On the console, `mode=menu` (the default) shows the list with cover, release date, region, genres, developer, publisher and summary. Up and down move, left and right page, A or Start plays, and Back returns to the dashboard. Deploy the two DejaVu font files from `build/netlaunch` next to the XBE.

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

The deploy tool writes only under `E:\Netloader`, reads the file back before launching, and launches through the dashboard FTP server's `SITE EXEC`. The probe prints its result on screen and sends it to the server log, stops the NIC, and returns to the dashboard after 20 seconds. `--image FILE` serves a real image instead of the test pattern.

## Proposed first implementation

Extend NKPatcher's virtual DVD path and adapt nxdk's Ethernet code to a resident execution model. Begin with one uncompressed XISO and a read-only range server. Add direct SMB2 access after proving title-launch persistence, Ethernet ownership, and memory use on real hardware.

Keep the softmod, dashboard, saves, and normal cache partitions on the internal drive. Initial compatibility excludes simultaneous game networking. Offline selection does not guarantee that a title never initializes its network driver.

Kernel integration and protocol choices remain provisional until the hardware experiments pass. A dashboard browser is not evidence that remote disc reads work after launch.

## Repository scope

This is a local development project. No GitHub remote or publication has been configured. Third-party research copies retain their upstream notices. A license for new project code has not been selected.
