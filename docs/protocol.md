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

## NLU1 over UDP

The resident network disk uses NLU1. It runs on the same port as NLR1, over UDP, because the resident driver has no TCP stack. Each request is one datagram with the NLR1 request layout and magic `NLU1`. Only `INFO` and `READ` exist, and a `READ` asks for 1 to 32768 bytes.

Each reply datagram starts with a 20-byte header:

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `NLU1` |
| 4 | 4 | request ID |
| 8 | 4 | status, as in NLR1 |
| 12 | 4 | offset of this chunk within the requested range |
| 16 | 4 | requested length |

A successful `READ` is answered with one datagram per 1024-byte chunk, the last one possibly shorter. An error is one datagram with no payload. The `INFO` reply is one datagram carrying the 16-byte `INFO` payload.

The client tracks which chunks arrived. If the range is incomplete after a timeout, it repeats the request under a new ID and discards late replies to the old one. The server keeps no state, so a repeated request is harmless. A read succeeds only when every chunk has arrived. It fails with an error after 30 seconds without completion.
