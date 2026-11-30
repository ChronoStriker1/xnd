# Virtual NIC, live gameplay sweep, and zero-config hardware results

Date: 2026-11-30  
Console: Retail original Xbox v1.6 (NTSC-M, 64 MiB stock RAM, kernel `1.0.5838.1`, Rocky5 softmod v1.2.1 / NKPatcher `NKP-V11_U04`)  
Launch path: `E:\Applications\XND\default.xbe` (software-only, no modchip or RAM upgrade)

## 1. Untested 6-game live-gameplay sweep (`b4183ba`, Virtual NIC enabled)

Every title was launched over UDP NLU2 from `.iso` images on the LAN server and played past menus into live interactive gameplay, followed by in-game reset (`LT+RT+Back+Black`) back to UnleashX:

| Title | Type | Virtual NIC observed | Streaming reads / errors | Live gameplay evidence | IGR |
|---|---|---|---|---|---|
| *Call of Duty 3* | Xbox Live | `active 0x10a`, `connected` (`traps 0x3a`, `tx 3` / `rx 3`) | `2,015+` / 0 errors | Saved profile, streamed Mission 1 briefing + intro into live 3D FPS gameplay | Pass |
| *Midnight Club 3: DUB Edition REMIX* | Xbox Live | `active 0x10a`, `connected` (`traps 0x3a`, `tx 4` / `rx 8`) | `888+` / 0 errors | Created profile, entered San Diego Cruise live 3D street driving | Pass |
| *Capcom vs. SNK 2 EO* | Xbox Live | `active 0x10a`, `connected` (`traps 0x3a`, `tx 2` / `rx 2`) | `3,241` / 0 errors | Character/ratio select into live fight round (Ryu vs. Yun), live movement/blocking + streaming BGM | Pass |
| *Metal Gear Solid 2: Substance* | Offline (DVD-9) | Idle | `1,674` (incl. >5.7 GB dual-layer offsets) / 0 errors | Tanker intro + Codec into live rainy Aft Deck gameplay with Snake movement | Pass |
| *Silent Hill 4: The Room* | Offline | Idle | `1,552` / 0 errors | Intro FMV + narrative into live first-person nightmare Room 302 exploration | Pass |
| *Star Wars: KOTOR II – The Sith Lords* | Offline (Live DLC) | `active 0x10a` | `11,588` / 0 errors | Quick Character (`Vorn Bogen`), crawl + intro into live 3D Ebon Hawk gameplay controlling T3-M4 | Pass |

## 2. Zero-config networking, System Link LAN capture, picker upgrades, and clean unload

Verified on the upgraded `NETDISK_ABI 7` build (`241,664` bytes resident at `0x83FA5000`, `E:\Applications\XND\default.xbe`):

- **DHCP (`ip=auto`) & LAN discovery (`server=auto`)**: Negotiated a DHCP lease with subnet mask and default gateway from the LAN router, broadcast `NLU2_OP_DISCOVER` (`op=5`), discovered the XND server on UDP port `37100`, and loaded the catalog (`149`–`154` games).
- **Local cover cache (`D:\covers\*.bgr`)**: Confirmed `208,896`-byte BGRA cover files persisted on `E:\Applications\XND\covers\` and reloaded locally on subsequent launches.
- **On-screen keyword search & options UI**: Typed `"HALO"` via the 10×4 on-screen keyboard (`2 / 149` matches), verified scrollable Options overlay with live console/server IP header, per-game Virtual NIC toggle, and genre/cheat filters.
- **Hardware bugs caught & fixed during testing**:
  1. **NKPatcher `cdrom_image_attach` / `IoDeleteDevice` return value**: NKPatcher tests `EAX < 0` after calling `VOID IoDeleteDevice(\Device\CdRom0)`, which can leave a `0xD002xxxx` kernel pool pointer in `EAX` when `CdRom0`'s reference count hits 0. Fixed in `xbox/netlaunch/main.c` by holding a temporary `ObReferenceObjectByName(\Device\CdRom0)` reference across `IOCTL_VIRTUAL_CDROM_ATTACH`, then releasing it.
  2. **64 KiB small-read cache coherency**: Populating `g_rcache` through `MmMapIoSpace` without flushing L1/L2 caused stale bytes to be copied into 4 KiB kernel XBE section reads. Fixed in `xbox/netdisk/module.c` by writing directly (`memcpy`) into `g_rcache` kernel buffers (`direct_dst = true`).
- **Concurrent System Link + disc streaming (*Halo 2*)**:
  - Entered *Halo 2* → System Link → Available Games → Create New Game → live Slayer match on Ivory Tower.
  - Captured **5 authentic Xbox System Link UDP `3074` broadcast packets** (`0.0.0.1:3074`, 41 bytes) on another LAN host while streaming **741.7 MB (`22,649` reads, 0 errors)** from the server.
  - Live Web UI `/api/status` telemetry reported `playing: true`, `reads: 22649`, `bytes_served: 741748736`, `errors: 0`, and `vnic: {state: "connected", traps: 58, tx: 42, rx: 3612}`.
- **Clean unload (`Unload XND & Exit`)**: Selected from Start → Options; `netlaunch.log` confirmed `unloading resident module at 83fa5000...`, NKPatcher hook restored, resident memory unpersisted/freed, and console rebooted cleanly to UnleashX.

Note: Multi-kernel hook sites for builds `3944`, `4034`, `4817`, `5101`, `5530`, and `5713` are sourced from `research/sources/nkpatcher.asm` and compiled, but hardware-verified only on kernel `5838` (v1.6). Real Insignia server login was not tested because this console does not have an Insignia account registered.
