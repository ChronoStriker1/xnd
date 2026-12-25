# 2026-12-25: a retail game streams from a `.chd` image

## Result

PASS for OutRun 2: it booted from a `.chd`, reached its menus and was driven in OutRun mode. 007: Agent Under Fire booted and played its intro, but the capture device then lost the picture, so its menus and gameplay are not verified.

## Setup

| Item | Value |
|---|---|
| Console | Xbox v1.6, NTSC-M, stock 64 MiB RAM, Rocky5 softmod v1.2.1 |
| Client | The picker, `netlaunch` and `netdisk` already in use, copied to a separate test folder |
| Server | Commit `6412c71` in the project's Docker image, on a second port beside the live server |
| OutRun 2 image | Made from a `.zar` with `chdman createdvd -hs 65536 -c zstd` |
| 007 image | Made from a `.zar` with `chdman createdvd -hs 65536 -c lzma` |

## Observed

| Check | OutRun 2 | 007: Agent Under Fire |
|---|---|---|
| Furthest point seen on screen | Driving, with the timer, score and speed advancing | Intro video |
| Reads served | 2,625 (85.8 MB) | At least 1,564 |
| Server errors | 0 | 0 |
| Resends | 1 | 12 |
| Quit to dashboard with the controller | Worked | Worked |

The server's disk was busy converting other images during both runs.

## Interpretation

The 007 signal dropped again after the intro on a second run, this time from the live server and with the capture device otherwise working. With no picture, pressing A still made the game read about 680 more blocks, and the dashboard picture returned after quitting. The game therefore keeps running, and the capture device probably cannot show the video mode it switches to. That is not proven. The second run had 75 resends and no errors by 1,859 reads; the cause of the resends was not established.
