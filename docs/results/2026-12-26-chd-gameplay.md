# 2026-12-26: gameplay from the converted `.chd` library

## Result

IN PROGRESS. Seven games were started from the live server. Five reached gameplay and two are unconfirmed. No game failed because of its image. The console then froze while returning to the dashboard, which stopped the run.

## Setup

| Item | Value |
|---|---|
| Console | Xbox v1.6, NTSC-M, stock 64 MiB RAM, Rocky5 softmod v1.2.1 |
| Client | The installed picker, launched from the dashboard; games found with its search |
| Server | The live `xnd` container, 921 `.chd` games after a rescan |
| Images | XISOs rebuilt from `.zar`, `chdman createdvd -hs 65536 -c lzma` |
| Picture | JetKVM |

## Observed

Seconds run from opening the picker to recording the result.

| Game | GB | Result | Furthest point seen | Seconds | Reads | Resends | Errors |
|---|---|---|---|---|---|---|---|
| Smashing Drive | 0.09 | Gameplay | Driving level 1, timer and speed changing | 126 | 1,386 | 1 | 0 |
| Street Hoops | 5.43 | Gameplay | Match tip-off, clock counting down | 88 | 5,555 | 1 | 0 |
| Metal Gear Solid 2: Substance | 6.89 | Gameplay | VR mission, moving, timer running | 182 | 721 | 2 | 0 |
| OutRun 2006: Coast 2 Coast | 0.87 | Gameplay | Driving, score and speed rising | 141 | 2,798 | 3 | 0 |
| Soulcalibur II | 1.38 | Gameplay | Arcade stage 1 fight | 71 | 1,143 | 1 | 0 |
| 007: Agent Under Fire | 1.72 | Unconfirmed | Black, then the JetKVM reported no HDMI signal while the game kept reading | 59 | 757 | 1 | 0 |
| Halo: Combat Evolved | 3.63 | Unconfirmed | Menus and multiplayer lobby; not taken into a level, to protect a campaign save | 240 | 2,225 | 1 | 0 |

## Interpretation

- The 007 signal loss matches the two runs on 2026-12-25. The other games ran at 480p or 720p. A switch to 480i would explain it, but the video mode was not measured.
- After Soulcalibur II was quit with the controller, the screen stayed black at 720p, the console stopped answering pings and it dropped the controller. All its reads had succeeded. The six earlier quits worked. The cause is not known.
- The other 914 games in the library are untested in this run.
