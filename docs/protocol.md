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

The resident network disk uses NLU2. It runs on the same port as NLR1, over UDP, because the resident driver has no TCP stack. Each request is one datagram of 28 bytes: the NLR1 request layout with magic `NLU2`, followed by a 4-byte volume number. Only `INFO` and `READ` exist, and a `READ` asks for 1 to 32768 bytes. A `LOG` datagram carries trace text after the 28-byte header and gets no reply.

| Volume | Contents |
|---|---|
| 0 to N-1 | game partition of each image in the library, sorted by file name; with `--image` or `--pattern`, volume 0 is that image |
| `0xFFFFFFFF` | the game catalog |
| `0x80000000` + n | cover of game n, if it has one |

Each reply datagram starts with a 20-byte header:

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `NLU2` |
| 4 | 4 | request ID |
| 8 | 4 | status, as in NLR1; an unknown volume is `BAD_REQUEST` |
| 12 | 4 | offset of this chunk within the requested range |
| 16 | 4 | requested length |

A successful `READ` is answered with one datagram per 1024-byte chunk, the last one possibly shorter. An error is one datagram with no payload. The `INFO` reply is one datagram carrying the 16-byte `INFO` payload.

The client tracks which chunks arrived. If the range is incomplete after a timeout, it repeats the request under a new ID and discards late replies to the old one. The server keeps no state, so a repeated request is harmless. A read succeeds only when every chunk has arrived. It fails with an error after 30 seconds without completion.

## Catalog

The catalog volume starts with a 16-byte header: magic `NLC1`, game count (4 bytes), record size (4 bytes, 1544), and cover width and height (2 bytes each, 192 and 272). One record per game follows:

| Size | Field |
|---|---|
| 4 | volume number |
| 4 | title ID from the XBE certificate |
| 8 | game partition size |
| 4 | XBE region mask |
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
