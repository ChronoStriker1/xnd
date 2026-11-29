# 2026-11-29: dashboard entry, server outages, and OutRun 2

Same console and softmod as `2026-11-29-network-games.md`. Server: the `xbox-netloader` Docker stack on TOWER serving seven images.

## Dashboard entry

The Rocky5 dashboard lists every folder in `E:\Applications`. Installing the launcher, its fonts and `netlaunch.txt` in `E:\Applications\Netloader` added a "Netloader" entry after the dashboard reloaded. No dashboard file was edited. Selecting it with the controller opened the picker with all seven games. The launcher's XBE now carries its own title ID, `0x4E4C0001`, because every nxdk program defaults to `0xFFFF0002`.

## Server outages

| Test | Result |
|---|---|
| Checksum of 128 MiB of Drihoo through the device while the container was stopped for 15 s | Resent until the server returned, finished, CRC-32 `99bfdb0f` matched TOWER |
| Same with `read_timeout=10` and a 25 s outage | Read failed after 10 s with `STATUS_IO_DEVICE_ERROR`, as a dirty disc would |
| Thousand Land intro video while the container was stopped for 15 s | Video paused and resumed; 146 reads in the 9 s after restart |

Before these fixes the console stopped sending as soon as the server went quiet. The module timed retries with `KeQueryPerformanceCounter` assuming a 733 MHz counter; on this console it measured 3,375,000 ticks per second against `KeTickCount`, so a 20 ms retry took several seconds and the 500 ms backoff over a minute. Retries now use `KeTickCount`. Game reads retry for `read_timeout` seconds (default 60, 0 for forever) and then fail like an unreadable disc; the launcher and picker use a 10 s limit. Reads run at `HIGH_PRIORITY` so game threads cannot starve a retry.

## OutRun 2 (Japan) [T-En by Justin Gibbins v1.0]

Hangs after the kernel loads its 3 MB `default.xbe` over the network, before the game reads anything else; the screen goes black and the controller stops being polled. Established:

- The same image boots to its attract screen through NKPatcher from a local copy, both without the module and with the module installed and hooked but not serving reads.
- The 3,158,016 bytes of `default.xbe` read through the device have the same CRC-32 as on TOWER (`987c3fb0`).
- Every traced read is a linear buffer at PASSIVE_LEVEL and completes with success.
- Not the cause: leaving the NIC running, stopping it before launch, resetting it after every read, the module's position in memory, or a `wbinvd` after each read.

The difference is therefore in how reads are served, not the data. Untested ideas: completing reads asynchronously (`STATUS_PENDING` plus a DPC, as the IDE driver does), and writing cache pages without clearing CR0.WP. OutRun 2 is the only one of the seven images that is region-locked to Japan and the only one with Xbox Live code.

## ZArchive images

All seven T-En images were converted on TOWER with `host/zar_convert.py` (2 min 33 s in total, 9 to 55 percent smaller) and every file in each archive was compared with the ISO through the virtual disc: all identical. From `.zar`, Touge R reached a race, and Drihoo, Kikou Heidan J-Phoenix +, Thousand Land and The Wild Rings reached their title screens or intro videos. The `.iso` and `.zip` of those five were then deleted; The Wild Rings' bundled save data was kept in an `extras` folder and the translation readmes remain in the collection's Docs zip.

Metal Wolf Chaos hangs exactly like OutRun 2, from its `.iso` as well as its `.zar`: 124 reads load its XBE and then the console stops. Their original `.iso` and `.zip` files are kept until they work.
