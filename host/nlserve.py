"""Serve one read-only image over the NLR1 range protocol (docs/protocol.md)."""

import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
import socketserver
import struct
import sys
import threading
import time
import zlib

MAGIC = b"NLR1"
REQUEST = struct.Struct("<4sIIIQ")
RESPONSE = struct.Struct("<4sIiI")
INFO_PAYLOAD = struct.Struct("<QII")

OP_INFO, OP_READ, OP_LOG = 1, 2, 3
OK, BAD_REQUEST, OUT_OF_RANGE, IO_ERROR = 0, 1, 2, 3
MAX_READ = 65536
MAX_LOG = 4096
SECTOR = 2048
KIND_PATTERN, KIND_FILE = 0, 1


@lru_cache(maxsize=4096)
def pattern_sector(sector):
    x = (sector * 0x9E3779B1 + 0x6D2B79F5) & 0xFFFFFFFF or 1
    words = []
    for _ in range(SECTOR // 4):
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
        words.append(x)
    return struct.pack("<512I", *words)


class PatternImage:
    kind = KIND_PATTERN

    def __init__(self, size):
        self.size = size
        self.crc32 = 0
        for offset in range(0, size, MAX_READ):
            self.crc32 = zlib.crc32(self.read(offset, min(MAX_READ, size - offset)), self.crc32)

    def read(self, offset, length):
        first, last = offset // SECTOR, (offset + length - 1) // SECTOR
        data = b"".join(pattern_sector(s) for s in range(first, last + 1))
        start = offset - first * SECTOR
        return data[start:start + length]


class FileImage:
    kind = KIND_FILE

    def __init__(self, path):
        self.path = path
        self.size = path.stat().st_size
        self.crc32 = 0
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                self.crc32 = zlib.crc32(chunk, self.crc32)

    def read(self, offset, length):
        with self.path.open("rb") as handle:
            data = os.pread(handle.fileno(), length, offset)
        if len(data) != length:
            raise OSError(f"short read: {len(data)} of {length} bytes")
        return data


def handle_request(image, op, length, offset, payload):
    """Return (status, response payload, log text) for one request."""
    if op == OP_INFO:
        if length or offset:
            return BAD_REQUEST, b"", None
        return OK, INFO_PAYLOAD.pack(image.size, image.kind, image.crc32), None
    if op == OP_READ:
        if not 0 < length <= MAX_READ:
            return BAD_REQUEST, b"", None
        if offset + length > image.size:
            return OUT_OF_RANGE, b"", None
        try:
            return OK, image.read(offset, length), None
        except OSError:
            return IO_ERROR, b"", None
    if op == OP_LOG:
        if offset or not 0 < length <= MAX_LOG:
            return BAD_REQUEST, b"", None
        return OK, b"", payload.decode("utf-8", "replace")
    return BAD_REQUEST, b"", None


def recv_exact(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            return None
        data += chunk
    return bytes(data)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        server = self.server
        peer = self.client_address[0]
        server.log({"event": "connect", "peer": peer})
        self.request.settimeout(server.idle_timeout)
        stats = {"requests": 0, "bytes": 0, "errors": 0}
        try:
            while header := recv_exact(self.request, REQUEST.size):
                magic, op, request_id, length, offset = REQUEST.unpack(header)
                if magic != MAGIC:
                    self.request.sendall(RESPONSE.pack(MAGIC, request_id, BAD_REQUEST, 0))
                    server.log({"event": "bad-magic", "peer": peer})
                    return
                payload = b""
                if op == OP_LOG and 0 < length <= MAX_LOG and offset == 0:
                    payload = recv_exact(self.request, length)
                    if payload is None:
                        return
                status, body, text = handle_request(server.image, op, length, offset, payload)
                self.request.sendall(RESPONSE.pack(MAGIC, request_id, status, len(body)) + body)
                stats["requests"] += 1
                stats["bytes"] += len(body)
                if status != OK:
                    stats["errors"] += 1
                    server.log({"event": "error", "peer": peer, "op": op, "id": request_id,
                                "offset": offset, "length": length, "status": status})
                elif text is not None:
                    server.log({"event": "log", "peer": peer, "text": text})
                elif server.trace:
                    server.log({"event": "request", "peer": peer, "op": op, "id": request_id,
                                "offset": offset, "length": length})
        except (TimeoutError, ConnectionError) as error:
            server.log({"event": "connection-error", "peer": peer, "error": str(error)})
        finally:
            server.log({"event": "disconnect", "peer": peer, **stats})


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, image, log_path, trace, idle_timeout=120):
        super().__init__(address, Handler)
        self.image = image
        self.trace = trace
        self.idle_timeout = idle_timeout
        self.log_lock = threading.Lock()
        self.log_file = log_path.open("a") if log_path else None

    def log(self, record):
        line = json.dumps({"time": round(time.time(), 3), **record})
        with self.log_lock:
            print(line, flush=True)
            if self.log_file:
                self.log_file.write(line + "\n")
                self.log_file.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="serve this file read-only")
    source.add_argument("--pattern", type=int, metavar="BYTES", help="serve the test pattern")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=37100)
    parser.add_argument("--log", type=Path, help="also append JSON lines to this file")
    parser.add_argument("--trace", action="store_true", help="log every successful request")
    args = parser.parse_args(argv)

    image = FileImage(args.image) if args.image else PatternImage(args.pattern)
    with Server((args.bind, args.port), image, args.log, args.trace) as server:
        server.log({"event": "listening", "port": server.server_address[1], "size": image.size,
                    "kind": image.kind, "crc32": f"{image.crc32:08x}"})
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
