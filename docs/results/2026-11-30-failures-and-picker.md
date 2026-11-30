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

## OutRun 2 and Metal Wolf Chaos (XDK 5849)

Both games previously hung immediately after `XeLoadImage` finished loading `default.xbe` (before clearing the screen or enumerating USB). Tracing kernel exports showed `default.xbe` reached `_mainCRTStartup` and spawned its main thread via `PsCreateSystemThreadEx`, then froze inside `XAPILIB:5849` startup.

Root cause: `XAPILIB:5849` includes an anti-exploit check that locates the kernel's `INIT` PE section header (`0x80010000`) and lowers the x86 GDT `CS` segment limit to the `INIT` section's address (~`0x8006xxxx`), causing an immediate `#GP` fault on the next instruction executed from resident code allocated above the kernel (`netdisk` at `0x80fxxxxx`). Earlier XDK builds tested (`4134`, `4831`, `4928`, `5233`) do not lower `CS.limit`.

Fixes in `xbox/netdisk/module.c` (`netdisk.dll` sha256 `4f0c19443a7f5d8dd54f6de48b1af27879306f17acdb327208c352ce1a103c2a`, `default.xbe` sha256 `0b58eec508193d9abd27c564bc31619ca1d2a4aa6f207325b98514c090892641`):

- Rename the already-discarded kernel `INIT` section header to `INIX` during disc launches so `XAPILIB:5849` skips lowering `CS.limit`, and restore `INIT` on non-disc boots and module uninstall.
- Hook `PhyInitialize` (return `STATUS_SUCCESS` without resetting the PHY) and `PhyGetLinkState` (return `0`, cable unplugged) during disc launches so title `XNet` stacks do not run background DHCP or Xbox Live sign-in against the NIC while `netdisk` owns it. Restored on non-disc boots and uninstall.
- Serve read IRPs asynchronously (`STATUS_PENDING`) from a kernel worker thread, write target pages via `MmMapIoSpace` instead of clearing `CR0.WP`, skip PHY re-init when reclaiming the NIC after a title's `XNetStartup`, and compile `module.c` with `-mgeneral-regs-only`.
- Fix in-place module replacement in `xbox/netlaunch/main.c` when `MmAllocateContiguousMemoryEx` returns the same base address as the uninstalled module.

Observed results on the same stock 64 MiB v1.6 console (all seven `.zar` images now boot and play):

| Game | Format | Observed on screen | Post-launch reads | IGR to dashboard |
|---|---|---|---|---|
| OutRun 2 (Japan) [T-En by Justin Gibbins v1.0] | `.zar` | Title screen, local profile creation, OutRun Arcade menus, Dino 246 GTS driving down Palm Beach at 95 km/h (score 518) | 9,000+ across boot, menus, loading, and driving; verified reboot on final build (1,217 reads to title screen) | Verified (6–8 s) |
| Metal Wolf Chaos (Japan) [T-En by NemsMole v1.0] | `.zar` | Intro FMV, title screen (Xbox Live cleanly offline), local save to slot 1, opening cutscenes, Mission 1 White House lawn gameplay | 2,600+ across FMV, menus, cutscenes, and Mission 1 load/gameplay | Verified (8 s) |

## ZArchive images

All seven T-En images were converted on TOWER with `host/zar_convert.py` (2 min 33 s in total, 9 to 55 percent smaller) and every file in each archive was compared with the ISO through the virtual disc: all identical. From `.zar`, Touge R reached a race, OutRun 2 reached Palm Beach gameplay, Metal Wolf Chaos reached Mission 1 gameplay, and Drihoo, Kikou Heidan J-Phoenix +, Thousand Land, and The Wild Rings reached their title screens or intro videos. The `.iso` and `.zip` files of the first five were deleted; OutRun 2 and Metal Wolf Chaos originals remain until Jeff decides to remove them. The Wild Rings' bundled save data was kept in an `extras` folder and the translation readmes remain in the collection's Docs zip.
