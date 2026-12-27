# Prototype roadmap

The first result is a real softmodded Xbox reading remote disc sectors after a title launch. Kernel integration takes priority over dashboard browsing.

## Current state

Stages 1 to 5 pass on the development console (Xbox v1.6, kernel `5838`, `NKP-V11_U04`, 64 MiB stock RAM). Over 15 retail titles — including Xbox Live-enabled titles (*Halo 2* with concurrent System Link UDP `3074` LAN traffic, *Call of Duty 3*, *Midnight Club 3: DUB Edition REMIX*, *Capcom vs. SNK 2 EO*, *OutRun 2*, *OutRun 2006: Coast 2 Coast*, *Metal Wolf Chaos*) and heavy offline/DVD-9 titles (*Metal Gear Solid 2: Substance*, *Silent Hill 4: The Room*, *KOTOR II*) — boot into live gameplay over UDP NLU2 with clean IGR and clean resident unload back to UnleashX. See `docs/results/2026-11-29-network-games.md`, `docs/results/2026-11-30-failures-and-picker.md`, and `docs/results/2026-11-30-vnic-and-features.md`.

The working design: `xbox/netlaunch` loads `xbox/netdisk` (~236 KiB) into persistent high RAM above `0x03F00000`, chains it into NKPatcher's CD-ROM creation hook (with hook sites wired for retail kernels `3944`–`5838`, hardware-verified on `5838`), and attaches `\Device\NetDisk0` as NKPatcher's image slice. The module serves read IRPs asynchronously from a kernel worker thread with a 64 KiB cache-coherent small-read cache, supports zero-config DHCP (`ip=auto`), UDP broadcast server discovery (`server=auto`), and cross-subnet gateway routing, keeps XDK 5849+ titles from lowering `CS.limit`, and multiplexes the physical NIC + IRQ 4 via a `#PF` MMIO Virtual NIC (`xbox/netdisk/vnic.h`) with a per-game Shield fallback toggle. The host server serves `.iso`/`.xiso`, `.chd`, `.cci` (including split `.1.cci`/`.2.cci`), and extracted game folders alongside a Web UI with live telemetry, cheat/patch management, and verified `.iso` → `.chd` conversion.

## 1. Establish a reproducible local-disc baseline

Identify the console revision, RAM size, retail kernel version, softmod version, and available recovery path. Record only non-sensitive results in the project.

Build the relevant NKPatcher source and confirm that an authorized local XISO works. Preserve the working softmod and dashboard. Use separate test artifacts.

Pass when the exact build, console configuration, launch path, and local-disc read results are recorded. A downloaded binary alone does not establish a reproducible build.

## 2. Preserve a backend across title launches

Install a minimal resident backend that serves deterministic sectors. Launch a separate test executable and verify sector checksums. Relaunch the executable and repeat the reads.

Record allocated memory, recreated objects, device state, and errors. Keep code and state that must persist separate from objects that must be recreated.

Pass when reads succeed after each launch and return the expected bytes. A mount that works only in the dashboard fails this stage.

## 3. Prove remote reads and NIC ownership

Add a bounded remote-read probe and a host-side read-only responder. Run the launched test executable without network initialization. Repeat with deliberate network initialization in a separate run.

Record the server's requests, consumer checksums, NIC resets, interrupt ownership, DMA state, and memory use. Determine how to suppress or coordinate title networking before broader compatibility work.

Pass when remote reads complete after a quick reboot on the stock console. Report network initialization conflicts explicitly.

## 4. Launch one retail game from a remote image

Preserve XDVDFS and the existing virtual-disc controls. Replace the local backing reads with remote range reads. Start with one uncompressed XISO and one server.

Verify post-launch requests for uncached sectors through server logs and consumer behavior. Exercise gameplay and a level transition. Keep saves and normal cache writes local.

Pass when the game consumes remote sectors during gameplay on a stock 64 MB console. Reaching the title screen is insufficient.

## 5. Exercise failures and lifecycle changes

Check cable loss, server restart, short replies, image changes, concurrent reads, cancellation, secondary executables, game self-relaunch, in-game reset, and return to the dashboard. Secondary executables, in-game reset and return to the dashboard [worked on the console](results/2026-12-26-chd-gameplay.md#games-made-of-several-programs).

Every outstanding read must complete with verified bytes or an explicit error. Release DMA buffers only after the hardware stops using them.

Broaden the console, kernel, and game matrix after these checks pass. Direct SMB2 access, compression, and concurrent online play are later work.

## Later features

- Test more of the `.chd` library on the console. [29 games reached gameplay](results/2026-12-26-chd-gameplay.md); hardware results recorded before 2026-12-25 used `.zar` and `.iso` images.

## Decisions still open

- Whether NKPatcher integration provides a maintainable resident runtime or an integrated BFM kernel is preferable.
- The minimum memory footprint and the cache size that retail games tolerate.
- How to recognize and handle title network-library variants.
- The protocol for sustained image reads. A small range protocol over TCP is the initial candidate. A UDP probe can test the hardware earlier.
- Whether the new OXOS kernel offers a practical alternative after its software-only boot and compatibility limits are understood.

## Record each hardware experiment

Keep private run output under `local/`. Commit a sanitized result that names the build commit, console revision, RAM, kernel, softmod, launch path, requested operation, observed bytes or checksums, completion signal, errors, and pass criterion.

Do not record a pass from elapsed time, an FTP banner, a successful upload, or a screenshot of the launcher.
