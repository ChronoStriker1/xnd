# NLR1 range protocol

NLR1 is the first candidate protocol for reading a disc image over TCP. It is read-only. The server holds one image. A client asks for its size and reads byte ranges. This version serves the network probe. It is not a commitment for the resident loader.

All integers are little-endian.

## Request

Each request is a 24-byte header, optionally followed by a payload.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `NLR1` |
| 4 | 4 | operation |
| 8 | 4 | request ID, echoed in the response |
| 12 | 4 | length |
| 16 | 8 | offset |

| Operation | Value | Length | Offset | Payload |
|---|---|---|---|---|
| `INFO` | 1 | 0 | 0 | none |
| `READ` | 2 | 1 to 65536 bytes to read | first byte | none |
| `LOG` | 3 | 1 to 4096 bytes of UTF-8 text | 0 | the text |

## Response

Each response is a 16-byte header followed by `length` payload bytes.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `NLR1` |
| 4 | 4 | request ID |
| 8 | 4 | status |
| 12 | 4 | payload length |

| Status | Value | Meaning |
|---|---|---|
| `OK` | 0 | The payload is the complete result. |
| `BAD_REQUEST` | 1 | Unknown operation, wrong magic, or a length outside its bounds. |
| `OUT_OF_RANGE` | 2 | The range extends past the end of the image. |
| `IO_ERROR` | 3 | The server could not read the full range. |

An error response has no payload. A `READ` either returns exactly `length` bytes or fails. The server never returns a short read or fills missing bytes. A bad magic closes the connection after the error response, because the stream can no longer be trusted.

The `INFO` payload is 16 bytes: the image size (8 bytes), the image kind (4 bytes, 0 for the test pattern and 1 for a file), and the CRC-32 of the whole image (4 bytes, zlib polynomial). `LOG` returns `OK` with no payload.

## Test pattern

The test pattern lets a client check every byte without a copy of the image. The image is a sequence of 2048-byte sectors. Sector `s` holds 512 little-endian 32-bit words from xorshift32:

```
x = (s * 0x9E3779B1 + 0x6D2B79F5) mod 2^32, or 1 if that is 0
repeat 512 times:
    x ^= x << 13;  x ^= x >> 17;  x ^= x << 5   (all mod 2^32)
    emit x
```

An image whose size is not a multiple of 2048 ends with a truncated sector.

## NLU2 over UDP

The resident network disk uses NLU2. It runs on the same port as NLR1, over UDP, because the resident driver has no TCP stack. Each request is one datagram of 28 bytes: the NLR1 request layout with magic `NLU2`, followed by a 4-byte volume number. `INFO` (1), `READ` (2, 1 to 32768 bytes), `LOG` (3, carries trace text after the 28-byte header with no reply), `SET_PATCH` (4, selects a 32-bit cheat/patch bitmask in the `offset` field for `volume` and returns the 16-byte `INFO` payload), and `DISCOVER` (5, broadcast to `255.255.255.255:port` for LAN server auto-discovery; answered with a 16-byte `<IIII` payload carrying protocol version `2`, game count, and two reserved zeros) are supported.

| Volume | Contents |
|---|---|
| 0 to N-1 | game partition of each image in the library, sorted by file name; with `--image` or `--pattern`, volume 0 is that image |
| `0xFFFFFFFF` | the game catalog (`NLC1`) |
| `0x80000000` + n | cover of game n, if it has one |
| `0x40000000` + n | binary cheats/patches catalog (`XCH1`) for game n |

Each reply datagram starts with a 20-byte header:

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `NLU2` |
| 4 | 4 | request ID |
| 8 | 4 | status, as in NLR1; an unknown volume is `BAD_REQUEST` |
| 12 | 4 | offset of this chunk within the requested range |
| 16 | 4 | requested length |

A successful `READ` is answered with one datagram per 1024-byte chunk, the last one possibly shorter. An error is one datagram with no payload. The `INFO` reply is one datagram carrying the 16-byte `INFO` payload.

The client tracks which chunks arrived. If the range is incomplete after a timeout, it repeats the request under a new ID and discards late replies to the old one. The server keeps no state, so a repeated request is harmless. When a successful `READ` was repeated while the server read the image, the server may answer only the newest repeat. A failed `READ` is answered under its own ID, and a repeat gets a fresh attempt. A read succeeds only when every chunk has arrived. It fails with an error after 30 seconds without completion.

## Catalog

The catalog volume starts with a 16-byte header: magic `NLC1`, game count (4 bytes), record size (4 bytes, 1544), and cover width and height (2 bytes each, 192 and 272). One record per game follows:

| Size | Field |
|---|---|
| 4 | volume number |
| 4 | title ID from the XBE certificate |
| 8 | game partition size |
| 4 | flags: bits 0–2 XBE region mask, bits 3–30 cover art tag (0 if absent), bit 31 has-cheats |
| 4 | cover size in bytes, or 0 |
| 16 | serial, such as `AT-001` |
| 128 | title |
| 48 | region |
| 16 | release date, `YYYY-MM-DD` |
| 64 | developer |
| 64 | publisher |
| 64 | genres |
| 96 | image file name |
| 1024 | summary |

Text fields are UTF-8, zero-padded, and never split a character. A cover is 192 x 272 pixels of 32-bit BGRA, top row first.

## Cheats catalog (`XCH1`)

Volume `0x40000000 | n` serves the cheats and patches available for game `n`. It begins with a 16-byte header: magic `XCH1`, cheat count (4 bytes, up to 32), record size (4 bytes, 256), and total memory-op count (4 bytes). `count` 256-byte cheat records follow (`uint32 flags` where bit 0 = static XBE patch and bit 1 = live memory cheat, `uint16 mem_op_offset`, `uint16 mem_op_count`, `char name[64]`, `char description[184]`), followed by `op_count` 16-byte memory ops (`uint8 op`, 3 pad bytes, `uint32 addr`, `uint32 value`, `uint32 extra`). Before launching a game, the launcher stages enabled memory ops into `netdisk_t` and sends `NLU2_OP_SET_PATCH` with the enabled 32-bit bitmask in `offset` so the server overlays any static `default.xbe` patches in RAM without modifying the underlying image.
