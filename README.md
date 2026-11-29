# Xbox Netloader

Xbox Netloader investigates an OPL-style network disc loader for a softmodded original Xbox. The target is a stock 64 MB console that reads game sectors from a server while a retail game runs.

The project contains research, a staged prototype plan, a read-only image server, and a network probe XBE. The probe has read and verified a remote test image on the real console while running as an ordinary title. There is no resident loader yet. No retail game has run through this project.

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
