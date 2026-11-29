# 2026-11-29: two retail games run from a network image

## Result

PASS for roadmap stages 1 to 4 on one console. Two retail games booted and played with every disc sector read over the network from a Linux host, on a stock 64 MiB softmodded console. Both images were English fan translations of Japanese releases. The console's disc tray was empty, and no copy of the network-served image was on the console.

Not yet covered: other kernels, title network-library conflicts, cable loss, server restarts, game self-relaunch, and the return to the dashboard (see "Open problems").

## Setup

| Item | Value |
|---|---|
| Console | Xbox v1.6, NTSC-M, 64 MiB, kernel 1.0.5838.1 |
| Softmod | Rocky5 softmod v1.2.1, NKPatcher `NKP-V11_U04` with the virtual DVD drive |
| Toolchain | nxdk `fafbe41`, clang 23.1.5 |
| Launcher | `build/netlaunch/default.xbe`, sha256 `bc9e2a0c98117f1025022c8ad09ff76eeb3b7892bd7293377874fc62c8cea643` |
| Resident module | `build/netdisk/netdisk.dll` (embedded in the launcher), sha256 `cbd3a6385613aa090190e9f5579cb618a7de5776453ec25f6dd707425ad28482` |
| Server | `host/nlserve.py --image <xiso> --trace`, wired host on the console's subnet |
| Launch | `host/xbox_deploy.py --launch netlaunch/default.xbe` with `mode=launch` |

## Stage 1: local image through NKPatcher

`xbox/attach` sent NKPatcher's attach IOCTL (`0x1EE7CD01` on `\Device\CdRom1`) with a local XISO of Touge R on `E:` and launched `\Device\CdRom0\default.xbe`. The game booted, accepted controller input, and returned to the dashboard through NKPatcher's in-game reset.

## Stages 2 and 3: resident network disk survives title launches

The launcher installs a module in persistent contiguous memory, chains it into NKPatcher's hook on the kernel's CD-ROM device creation (`0x80026919` on kernel 5838), and creates `\Device\NetDisk0`. With the 134217728-byte test pattern served:

| Check | Launcher run | After relaunching as a new title |
|---|---|---|
| Size query through the device | 134217728 | 134217728 |
| 16 MiB sequential read, every byte checked | 3419 ms | 3158 ms |
| 128 random sector-aligned reads | verified | verified |
| Retransmissions | 0 | 0 |
| Boot hook count / NIC re-initialisations | 0 / 1 | 1 / 1 |

The relaunch shows the module, its rings and the NIC configuration surviving a quick reboot, and the hook recreating the device during kernel boot.

## Stage 4: games

The launcher attached `\Device\NetDisk0` as NKPatcher's only slice and launched `\Device\CdRom0;default.xbe`.

| Game | Image | Observed on screen | Reads served | Bytes |
|---|---|---|---|---|
| Touge R (Japan) [T-En v1.0] | 733741056 bytes | Title screen, menus, Time Trial on Mini Circuit, driving at 71 km/h, pause menu | 2730 | 80836608 |
| Thousand Land (Japan) [T-En v0.992b] | 1098186752 bytes | Intro FMV, new game, name entry, main menu, a match with the land view and Master Core panel | 2825 | 75581440 |

During the Touge R race the game kept reading about 270 KB every 1 to 2 seconds while driving. Thousand Land's intro video read about 600 KB/s with no visible stalls, and gameplay actions in the match produced further reads. The server logged no protocol errors and the module reported no retransmissions, rejected reads or failed reads. Earlier runs that hung (below) are included in the Touge R counts.

## Defects found and fixed on hardware

Each of these hung the console and needed a power cycle:

1. A zero-length array in the transfer state, sized by integer division, overwrote the stack on the first reply.
2. A 64-bit field in the I/O stack location definition pushed the parameters four bytes off, so reads saw a zero length and queries a wrong class.
3. The kernel reads disc data into file-cache pages that are mapped read-only, because real drives fill them by DMA. The module now clears CR0.WP around each copy, with interrupts disabled.
4. Writing through the `0x80000000` physical alias instead faulted, because that alias only maps memory allocated as contiguous.

`NtReadFile` on the raw device is refused with `STATUS_ACCESS_DENIED` before reaching the driver. NKPatcher sends its IRPs directly, so the game path is unaffected; the launcher's self-test also builds IRPs directly.

## Open problems

- In-game reset after a network game hung the dashboard boot, with NKPatcher still attached to `\Device\NetDisk0`. The module now creates the device only when the launch path is `\Device\CdRom0`, so other boots fall back to the real drive. That fix is built and deployed but the return to the dashboard has not been retested.
- The module trusts that no title initialises the NIC. A title that does will reset it, and the module will take it back on the next read.
- Only kernel 5838 and NKP-V11_U04 are supported. The hook address is hard-coded and checked before patching.
- The client IP is static configuration; the console's DHCP lease is not renewed while the module owns the NIC.
