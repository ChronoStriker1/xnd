# 2026-12-26: gameplay from the converted `.chd` library

## Result

PASS for all 29 games tried. Each one reached gameplay that responded to the controller. Two needed a fix in netdisk: TimeSplitters: Future Perfect (textures) and Soulcalibur II (froze on quit). The other 892 games in the library were not tested.

## Setup

| Item | Value |
|---|---|
| Console | Xbox v1.6, NTSC-M, stock 64 MiB RAM, Rocky5 softmod v1.2.1 |
| Client | The installed picker, launched from the dashboard; games found with its search, no cheats |
| Server | The live `xnd` container, 921 `.chd` games after a rescan |
| Images | XISOs rebuilt from `.zar`, `chdman createdvd -hs 65536 -c lzma` |
| Picture | JetKVM for the first five games in the table, NanoKVM-USB for the rest |

## Observed

Seconds run from opening the picker to recording the result. The server reported 0 errors for every game.

| Game | GB | Gameplay seen | Seconds | Reads | Resends |
|---|---|---|---|---|---|
| Smashing Drive | 0.09 | Driving level 1 with timer, speed and damage changing | 126 | 1,386 | 1 |
| Street Hoops | 5.43 | Quick Start game: tip-off, match clock counting down | 88 | 5,555 | 1 |
| Metal Gear Solid 2: Substance | 6.89 | VR Mission Sneaking Level 01: moved Raiden, guard patrolling, mission timer running | 182 | 721 | 2 |
| OutRun 2006: Coast 2 Coast | 0.87 | OutRun mode: driving, speed, timer and score advancing | 141 | 2,798 | 3 |
| Soulcalibur II | 1.38 | Arcade stage 1: fighting Cassandra, round timer counting down | 71 | 1,143 | 1 |
| 007: Agent Under Fire | 1.72 | Mission 1: walked and fired, ammo dropped 6 to 3 | 164 | 1,660 | 1 |
| Marvel vs. Capcom 2: New Age of Heroes | 0.25 | Arcade fight: Cable vs Tron Bonne, round timer running | 91 | 1,368 | 0 |
| Jet Set Radio Future | 2.50 | New game: skating around the Garage under control | 174 | 4,353 | 1 |
| Burnout 3: Takedown | 2.48 | Silver Lake race: driving at 109 mph, lap 1 of 2, positions changing | 259 | 3,916 | 2 |
| Nakajima Tetsuya no Othello Seminar | 0.05 | Match vs computer: played d3, computer replied c3 | 67 | 733 | 2 |
| RalliSport Challenge 2 | 6.66 | Cooper Hill I stage: race clock running, car pulling away | 167 | 9,320 | 1 |
| Ninja Gaiden Black | 6.34 | Chapter 1: running and jumping with full life bar | 307 | 11,024 | 5 |
| Halo: Combat Evolved | 3.63 | Pillar of Autumn: first-person look tutorial, view turned with the stick | 147 | 6,164 | 2 |
| Grand Theft Auto: Vice City | 1.38 | New game: running through the street outside Ken's office, clock and map moving | 105 | 2,757 | 1 |
| Splinter Cell: Chaos Theory | 5.76 | Lighthouse mission: walking the beach, HUD and ammo shown | 392 | 15,961 | 4 |
| Metal Wolf Chaos (English patch) | 2.01 | Mission 1: walked the mech under fire | 166 | 2,206 | 2 |
| Burnout 2: Point of Impact | 3.07 | Lesson One: drove at 90 mph, countdown running | 156 | 1,854 | 3 |
| Halo 2 | 4.72 | The Armory: view follows the stick | 259 | 31,544 | 5 |
| TimeSplitters: Future Perfect, with the fix | 4.05 | Level 1: walked, turned and fired, ammo dropped 16 to 14 | 141 | 5,725 | 4 |
| Midnight Club 3: DUB Edition Remix, with the memory fix | 4.84 | Arcade San Diego cruise: drove and hit traffic, past the legal screen where it used to hang | 140 | 1,676 | 1 |
| OutRun 2 (Japan, English patch), with the memory fix | 1.10 | OutRun Arcade: 151 km/h, timer and score running | 91 | 1,613 | 1 |
| The Elder Scrolls III: Morrowind GOTY, with both fixes | 1.02 | New game: prison ship, view follows the stick | 222 | 15,678 | 6 |
| Doom 3 Limited Collector's Edition, with both fixes | 3.03 | Mars City: walked and turned; Classic Doom: walked and fired, ammo 50 to 49 | 353 | 22,093 | 4 |
| Capcom Classics Collection Vol. 2, with both fixes | 2.59 | Captain Commando stage 1: walked and attacked | 140 | 1,426 | 1 |
| Jade Empire, with both fixes | 6.59 | Existing save: walked and turned the camera | 109 | 8,200 | 2 |
| Call of Duty 3, with both fixes | 4.25 | Saint-Lô training camp: walked and turned | 242 | 4,042 | 1 |
| Capcom vs. SNK 2 EO, with both fixes | 0.41 | Single match, Ryu vs Ken: walked and attacked, timer running | 135 | 961 | 1 |
| Silent Hill 4: The Room, with both fixes | 3.24 | New game: walked and turned in Room 302 | 121 | 1,088 | 2 |
| Star Wars: KOTOR II, with both fixes | 4.11 | Ebon Hawk prologue: moved T3-M4 and turned the camera | 311 | 3,360 | 1 |

Returning to the dashboard took about 13 seconds more. For the first 15 games the mean was 178 seconds with that included. At this pace the 900 games then remaining would take about 45 hours.

## Interpretation

- **007: Agent Under Fire** lost its picture only on the JetKVM. The same image showed its intro, menus and first mission on the NanoKVM-USB. A switch to 480i would explain it, but the video mode was not measured.
- **Marvel vs. Capcom 2 and Street Hoops** need or contain empty folders. Both played, so the rebuilt images kept what they need.
- **Ninja Gaiden Black** took about 80 seconds for its first load, at roughly 1 MB/s. Reads that needed a new block were answered in about 3 ms, and unpacking a block took about 1 ms on the server. The pauses of about 47 ms came after a block had already arrived, so they were on the console. The game copying data to the hard drive would explain that, but it was not checked.
- **One freeze:** quitting Soulcalibur II during a fight locked up the console. It is fixed; see below.

## TimeSplitters: Future Perfect

- **Symptom:** white boxes for the title logo and menu frame, a flat blue menu background, and a nearly black first level. It was the same from the ISO on 2026-11-30.
- **Cause:** the game allocates its 44.9 MiB pool without clearing it. It then reads a 2,048-entry texture table at the start of that pool (`0x18130` and `0x180E0` in `default.xbe`). A RAM dump taken during the fault showed that table filled with `0xFF2A2929`, which are pixels left by an earlier program. Those values have the "free" bit clear, so the game saw no free slots and textures did not get one.
- **Fix:** `clear_free_memory` in `xbox/netdisk/module.c` zeroes all free memory while the console boots into a disc title. Memory that is already allocated is not touched.
- **Check:** with no power cycle in between, the old build showed the fault and the fixed build showed complete menus. The fixed build also worked from the installed picker.
- **Retests with the fix:** Burnout 2, Halo 2, Metal Wolf Chaos, Halo: Combat Evolved, Marvel vs. Capcom 2 and Soulcalibur II reached gameplay again. The other 12 games were not repeated with it.
- **Debugging note:** the console hung right after a diagnostic build read PGRAPH registers at `0xFD400000` while the game was running. It needed a power cycle.

## Soulcalibur II: freeze on quit

- **Symptom:** the in-game reset during a fight left a black screen and needed a power cycle, 4 times out of 4. Quitting from the menu worked.
- **Where it stops:** a diagnostic build logged each shutdown callback. The USB and two sound callbacks returned. The game's Direct3D callback (`0x156f30` in `default.xbe`) never did, and a higher-priority thread and a timer DPC went silent too, so the whole CPU had stalled.
- **Likely cause:** that callback removes the GPU's tile regions one at a time (`0x157ea4`) and restarts the command queue between them. If a frame is still queued, the GPU keeps drawing while its memory layout changes. At one mid-fight quit, 766 KB of commands were still queued. The exact register access that stalls was not identified.
- **Fix:** `drain_gpu` in `xbox/netdisk/module.c` is registered as the first shutdown callback of a disc title. It waits up to 500 ms for the command queue to empty, then 50 ms more.
- **Check:** with the wait, 4 of 4 mid-fight quits returned to the dashboard in about 13 seconds: one with the diagnostic build, one with the final build, and two from the installed picker. With the final build the queue emptied in about 25 ms. Halo 2 and OutRun 2 still started and quit normally from their opening screens.

## Games made of several programs

Some discs quick-reboot into a second XBE. netdisk has to survive that, and both fixes run during it. For each switch the server log showed the shutdown wait finishing with no GPU commands left, the disc device being recreated, and free memory being cleared.

| Game | Switches seen |
|---|---|
| Morrowind | Starter program to the main game |
| Doom 3 | Extras menu to Classic Doom |
| Capcom Classics Collection Vol. 2 | Menu to Captain Commando, back to the menu, and into Captain Commando again |

A scan of the first 280 images found about 55 with more than one XBE. The other 641 images were not scanned.

## Black captures

From 21:35 many captures of the NanoKVM-USB window were black. The video link was fine: the picture stayed up for the person watching the window. The Rift window manager on the MacBook had slid the window past the edge of the screen, where captures of it came out black. With the window at X=1511 on a 1512-point-wide screen, 3 of 3 captures were black. With it fully or partly on screen, 24 of 24 showed the picture. Window positions were not recorded for the earlier black captures.
