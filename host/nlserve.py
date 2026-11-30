"""Serve read-only Xbox disc images over the NLR1 (TCP) and NLU2 (UDP) range protocols (docs/protocol.md)."""

import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import sys
import threading
import time
import zlib

MAGIC = b"NLR1"
UDP_MAGIC = b"NLU2"
UDP_REQUEST = struct.Struct("<4sIIIQI")
CATALOG_VOLUME = 0xFFFFFFFF
COVER_VOLUME = 0x80000000
UDP_HEADER = struct.Struct("<4sIiII")
UDP_MAX_READ = 32768
UDP_CHUNK = 1024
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

    def __init__(self, path, offset=0, size=None, checksum=True):
        self.path = path
        self.offset = offset
        self.size = path.stat().st_size - offset if size is None else size
        self.crc32 = 0
        if checksum:
            for at in range(0, self.size, 1 << 20):
                self.crc32 = zlib.crc32(self.read(at, min(1 << 20, self.size - at)), self.crc32)

    def read(self, offset, length):
        with self.path.open("rb") as handle:
            data = os.pread(handle.fileno(), length, self.offset + offset)
        if len(data) != length:
            raise OSError(f"short read: {len(data)} of {length} bytes")
        return data


class BytesImage:
    kind = KIND_FILE

    def __init__(self, data):
        self.data = data
        self.size = len(data)
        self.crc32 = zlib.crc32(data)

    def read(self, offset, length):
        return self.data[offset:offset + length]


def single_volume(image):
    return {0: image}


def library_volumes(games, catalog_bytes):
    volumes = {CATALOG_VOLUME: BytesImage(catalog_bytes)}
    for index, game in enumerate(games):
        volumes[index] = game.disc
        if game.cover:
            volumes[COVER_VOLUME | index] = BytesImage(game.cover)
    return volumes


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


def udp_replies(volumes, data):
    """Return the datagrams answering one NLU2 request, or None to ignore it."""
    if len(data) != UDP_REQUEST.size:
        return None
    magic, op, request_id, length, offset, volume = UDP_REQUEST.unpack(data)
    if magic != UDP_MAGIC:
        return None
    image = volumes.get(volume)
    if image is None:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
    if op == OP_INFO:
        body = INFO_PAYLOAD.pack(image.size, image.kind, image.crc32)
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, OK, 0, len(body)) + body]
    if op != OP_READ or not 0 < length <= UDP_MAX_READ:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
    if offset + length > image.size:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, OUT_OF_RANGE, 0, length)]
    try:
        body = image.read(offset, length)
    except OSError:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, IO_ERROR, 0, length)]
    return [UDP_HEADER.pack(UDP_MAGIC, request_id, OK, at, length) + body[at:at + UDP_CHUNK]
            for at in range(0, length, UDP_CHUNK)]


def serve_udp(sock, volumes, log, trace, refresh=None):
    while True:
        data, peer = sock.recvfrom(2048)
        if len(data) > UDP_REQUEST.size and data[:4] == UDP_MAGIC and UDP_REQUEST.unpack_from(data)[1] == OP_LOG:
            value = UDP_REQUEST.unpack_from(data)[2]
            log({"event": "xbox-trace", "peer": peer[0],
                 "text": data[UDP_REQUEST.size:].decode("utf-8", "replace"), "value": f"{value:08x}"})
            continue
        if refresh and len(data) == UDP_REQUEST.size and data[:4] == UDP_MAGIC:
            _, op, _, _, _, volume = UDP_REQUEST.unpack(data)
            if op == OP_INFO and volume == CATALOG_VOLUME:
                refresh(volumes)
        replies = udp_replies(volumes, data)
        if replies is None:
            log({"event": "udp-ignored", "peer": peer[0], "bytes": len(data)})
            continue
        for reply in replies:
            sock.sendto(reply, peer)
        _, op, request_id, length, offset, volume = UDP_REQUEST.unpack(data)
        status = UDP_HEADER.unpack_from(replies[0])[2]
        if status != OK:
            log({"event": "udp-error", "peer": peer[0], "op": op, "id": request_id, "volume": volume,
                 "offset": offset, "length": length, "status": status})
        elif trace:
            log({"event": "udp-request", "peer": peer[0], "op": op, "id": request_id, "volume": volume,
                 "offset": offset, "length": length})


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


def igdb_credentials(path):
    if path and path.exists():
        lines = path.read_text().split()
        if len(lines) >= 2:
            return lines[0], lines[1]
    client_id, secret = os.environ.get("IGDB_CLIENT_ID"), os.environ.get("IGDB_CLIENT_SECRET")
    return (client_id, secret) if client_id and secret else None


def library_signature(folders, image_files_fn):
    sig = []
    for path in image_files_fn(folders):
        try:
            st = path.stat()
        except OSError:
            continue
        sig.append((str(path), st.st_mtime_ns, st.st_size))
    return sig


def make_library_refresher(folders, metadata, log, initial_sig):
    import library
    state = {"sig": initial_sig}

    def refresh(volumes):
        sig = library_signature(folders, library.image_files)
        if sig == state["sig"]:
            return False
        games = library.scan(folders, metadata, log)
        volumes.clear()
        volumes.update(library_volumes(games, library.catalog(games)))
        state["sig"] = sig
        log({"event": "library-reloaded", "games": len(games)})
        return True

    return refresh


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="serve this file read-only as volume 0")
    source.add_argument("--pattern", type=int, metavar="BYTES", help="serve the test pattern as volume 0")
    source.add_argument("--library", type=Path, action="append",
                        help="serve every image under this folder (repeatable), with a game catalog")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=37100)
    parser.add_argument("--log", type=Path, help="also append JSON lines to this file")
    parser.add_argument("--trace", action="store_true", help="log every successful request")
    parser.add_argument("--metadata-cache", type=Path, help="game information cache (default: XDG cache)")
    parser.add_argument("--igdb-credentials", type=Path,
                        help="file with an IGDB (Twitch) client ID and secret on separate lines")
    parser.add_argument("--offline", action="store_true", help="use only cached game information")
    args = parser.parse_args(argv)

    with Server((args.bind, args.port), None, args.log, args.trace) as server:
        refresh = None
        if args.library:
            import library
            metadata = library.Metadata(args.metadata_cache or library.default_cache_dir(),
                                        igdb_credentials(args.igdb_credentials), args.offline)
            sig = library_signature(args.library, library.image_files)
            games = library.scan(args.library, metadata, server.log)
            volumes = library_volumes(games, library.catalog(games))
            server.image = volumes.get(0) or BytesImage(b"")
            refresh = make_library_refresher(args.library, metadata, server.log, sig)
            summary = {"games": len(games)}
        else:
            server.image = FileImage(args.image) if args.image else PatternImage(args.pattern)
            volumes = single_volume(server.image)
            summary = {"size": server.image.size, "kind": server.image.kind, "crc32": f"{server.image.crc32:08x}"}
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
        udp.bind((args.bind, args.port))
        threading.Thread(target=serve_udp, args=(udp, volumes, server.log, args.trace, refresh), daemon=True).start()
        server.log({"event": "listening", "port": server.server_address[1], **summary})
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
