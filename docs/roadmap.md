# Prototype roadmap

The first result is a real softmodded Xbox reading remote disc sectors after a title launch. Kernel integration takes priority over dashboard browsing.

## Current state

Stages 1 to 4 pass on the development console (kernel 5838, NKP-V11_U04, 64 MiB). All seven test images (including XDK 5849 / Xbox Live-aware titles OutRun 2 and Metal Wolf Chaos) boot and run from `.zar` images served over UDP by `host/nlserve.py`, with in-game reset returning cleanly to the dashboard. See `docs/results/2026-11-29-network-games.md` and `docs/results/2026-11-30-failures-and-picker.md`.

The working design: `xbox/netlaunch` loads `xbox/netdisk` into persistent memory, chains it into NKPatcher's CD-ROM creation hook, and attaches `\Device\NetDisk0` as NKPatcher's image slice. The module serves read IRPs asynchronously from a kernel worker thread driving the NIC by polling (speaking NLU2), keeps XDK 5849+ titles from lowering `CS.limit` below the resident module, and reports the Ethernet cable as unplugged to title `XNet` stacks while `netdisk` owns the NIC.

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

Check cable loss, server restart, short replies, image changes, concurrent reads, cancellation, secondary executables, game self-relaunch, in-game reset, and return to the dashboard.

Every outstanding read must complete with verified bytes or an explicit error. Release DMA buffers only after the hardware stops using them.

Broaden the console, kernel, and game matrix after these checks pass. Direct SMB2 access, compression, and concurrent online play are later work.

## Later features

- Serve `.ZAR` compressed Xbox images once uncompressed images are solid (requested 2026-11-29).

## Decisions still open

- Whether NKPatcher integration provides a maintainable resident runtime or an integrated BFM kernel is preferable.
- The minimum memory footprint and the cache size that retail games tolerate.
- How to recognize and handle title network-library variants.
- The protocol for sustained image reads. A small range protocol over TCP is the initial candidate. A UDP probe can test the hardware earlier.
- Whether the new OXOS kernel offers a practical alternative after its software-only boot and compatibility limits are understood.

## Record each hardware experiment

Keep private run output under `local/`. Commit a sanitized result that names the build commit, console revision, RAM, kernel, softmod, launch path, requested operation, observed bytes or checksums, completion signal, errors, and pass criterion.

Do not record a pass from elapsed time, an FTP banner, a successful upload, or a screenshot of the launcher.
