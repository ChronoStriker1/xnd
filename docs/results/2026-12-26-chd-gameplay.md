# 2026-12-26: gameplay from the converted `.chd` library

## Result

PASS for all 15 games tried. Each one reached gameplay that responded to the controller. The other 906 games in the library were not tested.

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

Returning to the dashboard took about 13 seconds more. With that included the mean was 178 seconds per game, so the remaining 906 games would take about 45 hours at this pace.

## Interpretation

- **007: Agent Under Fire** lost its picture only on the JetKVM. The same image showed its intro, menus and first mission on the NanoKVM-USB. A switch to 480i would explain it, but the video mode was not measured.
- **Marvel vs. Capcom 2 and Street Hoops** need or contain empty folders. Both played, so the rebuilt images kept what they need.
- **Ninja Gaiden Black** took about 80 seconds for its first load, at roughly 1 MB/s. Reads that needed a new block were answered in about 3 ms, and unpacking a block took about 1 ms on the server. The pauses of about 47 ms came after a block had already arrived, so they were on the console. The game copying data to the hard drive would explain that, but it was not checked.
- **One freeze:** quitting Soulcalibur II with the controller left a black screen, and the console needed a power cycle. All its reads had succeeded. The other 16 quits worked. The cause is not known, and quitting that game was not repeated.
