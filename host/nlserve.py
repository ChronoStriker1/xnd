"""Serve read-only Xbox disc images over the NLR1 (TCP) and NLU2 (UDP) range protocols (docs/protocol.md)."""

import argparse
from collections import deque
from functools import cached_property, lru_cache
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import sys
import threading
import time
import traceback
import zlib

MAGIC = b"NLR1"
UDP_MAGIC = b"NLU2"
UDP_REQUEST = struct.Struct("<4sIIIQI")
CATALOG_VOLUME = 0xFFFFFFFF
COVER_VOLUME = 0x80000000
CHEATS_VOLUME = 0x40000000
UDP_HEADER = struct.Struct("<4sIiII")
UDP_MAX_READ = 32768
UDP_CHUNK = 1024
REQUEST = struct.Struct("<4sIIIQ")
RESPONSE = struct.Struct("<4sIiI")
INFO_PAYLOAD = struct.Struct("<QII")

OP_INFO, OP_READ, OP_LOG, OP_SET_PATCH, OP_DISCOVER = 1, 2, 3, 4, 5
DISCOVER_PAYLOAD = struct.Struct("<IIII")
OK, BAD_REQUEST, OUT_OF_RANGE, IO_ERROR = 0, 1, 2, 3
MAX_READ = 65536
MAX_LOG = 4096
SECTOR = 2048
KIND_PATTERN, KIND_FILE = 0, 1
PLAYING_TIMEOUT = 120.0


def is_playing(activity, now=None):
    if not activity or not activity.get("playing"):
        return False
    last_seen = activity.get("last_seen")
    if last_seen is None:
        telemetry = activity.get("telemetry")
        if telemetry is not None and telemetry.last_seen:
            last_seen = telemetry.last_seen
    if last_seen is not None:
        if now is None:
            now = time.time()
        if now - last_seen >= PLAYING_TIMEOUT:
            activity["playing"] = False
            return False
    return True


class Telemetry:
    """Thread-safe live console & transfer telemetry for the web UI."""

    def __init__(self):
        self._lock = threading.Lock()
        self.peer = ""
        self.playing = False
        self.volume = None
        self.started_at = 0.0
        self.last_seen = 0.0
        self.reads = 0
        self.bytes_served = 0
        self.resends = 0
        self.errors = 0
        self.vnic = {"state": "idle", "traps": 0, "tx": 0, "rx": 0}
        self._samples = deque(maxlen=512)
        self._traces = deque(maxlen=40)

    def _reset_session(self, volume, peer):
        self.volume = volume
        self.peer = peer
        self.started_at = time.time()
        self.reads = 0
        self.bytes_served = 0
        self.resends = 0
        self.errors = 0
        self.vnic = {"state": "idle", "traps": 0, "tx": 0, "rx": 0}
        self._samples.clear()

    def record_request(self, peer, op, volume, length, status):
        now = time.time()
        with self._lock:
            self.peer = peer
            self.last_seen = now
            if op == OP_INFO and volume == CATALOG_VOLUME:
                self.playing = False
            elif volume < CHEATS_VOLUME and op in (OP_READ, OP_SET_PATCH):
                if not self.playing or self.volume != volume:
                    self._reset_session(volume, peer)
                self.playing = True
                if op == OP_READ and status == OK:
                    self.reads += 1
                    self.bytes_served += length
                    self._samples.append((now, length))
            if status != OK:
                self.errors += 1
                self._traces.append({"time": round(now, 2), "kind": "error", "peer": peer,
                                     "text": f"op={op} vol={volume} status={status}"})

    def record_trace(self, peer, text, value):
        now = time.time()
        with self._lock:
            self.peer = peer
            self.last_seen = now
            if text.startswith("resend:"):
                self.resends += 1
            elif text == "vnic: disabled":
                self.vnic["state"] = "disabled"
            elif text == "vnic: active":
                self.vnic["state"] = "active" if (value & 0xFF) else "idle"
            elif text == "vnic: connected, traps":
                self.vnic["state"] = "connected"
                self.vnic["traps"] = value
            elif text == "vnic: first tx":
                self.vnic["tx"] = max(self.vnic["tx"], value)
            elif text == "vnic: first rx":
                self.vnic["rx"] = max(self.vnic["rx"], value)
            elif text == "vnic: tx_rx":
                self.vnic["tx"] = (value >> 16) & 0xFFFF
                self.vnic["rx"] = value & 0xFFFF
            self._traces.append({"time": round(now, 2), "kind": "trace", "peer": peer,
                                 "text": text, "value": f"{value:08x}"})

    def snapshot(self, games_by_vol=None):
        now = time.time()
        with self._lock:
            cutoff = now - 3.0
            while self._samples and self._samples[0][0] < cutoff:
                self._samples.popleft()
            window_bytes = sum(n for _, n in self._samples)
            bps = int(window_bytes / 3.0) if self._samples else 0
            game = games_by_vol.get(self.volume) if (games_by_vol and self.volume is not None) else None
            active_game = None
            if game is not None:
                active_game = {
                    "volume": game.volume,
                    "title": game.info.title,
                    "title_id": f"{game.title_id:08X}",
                    "serial": game.serial,
                    "file": game.path.name,
                    "format": getattr(game, "format", "ISO"),
                    "has_cover": bool(game.cover),
                }
            idle_sec = round(now - self.last_seen, 1) if self.last_seen else None
            return {
                "connected": bool(self.last_seen and (now - self.last_seen) < 30.0),
                "playing": self.playing and bool(self.last_seen and (now - self.last_seen) < PLAYING_TIMEOUT),
                "peer": self.peer,
                "idle_sec": idle_sec,
                "started_at": self.started_at,
                "volume": self.volume,
                "game": active_game,
                "reads": self.reads,
                "bytes_served": self.bytes_served,
                "resends": self.resends,
                "errors": self.errors,
                "bps": bps,
                "vnic": dict(self.vnic),
                "traces": list(self._traces)[-25:],
            }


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

    @cached_property
    def crc32(self):
        return zlib.crc32(self.data[:])

    def read(self, offset, length):
        return self.data[offset:offset + length]


def single_volume(image):
    return {0: image}


def library_volumes(games, catalog_bytes, cheats_by_title=None):
    import cheats
    volumes = {CATALOG_VOLUME: BytesImage(catalog_bytes)}
    for game in games:
        volumes[game.volume] = game.disc
        if game.cover:
            volumes[COVER_VOLUME | game.volume] = BytesImage(game.cover)
        entries = (cheats_by_title or {}).get(getattr(game, "title_id", 0), ())
        volumes[CHEATS_VOLUME | game.volume] = BytesImage(cheats.serialize_cheats(entries))
    return volumes


def handle_request(image, op, length, offset, payload):
    """Return (status, response payload, log text) for one request."""
    if op == OP_INFO:
        if length or offset:
            return BAD_REQUEST, b"", None
        try:
            return OK, INFO_PAYLOAD.pack(image.size, image.kind, image.crc32), None
        except OSError as error:
            return IO_ERROR, b"", repr(error)
    if op == OP_READ:
        if not 0 < length <= MAX_READ:
            return BAD_REQUEST, b"", None
        if offset + length > image.size:
            return OUT_OF_RANGE, b"", None
        try:
            return OK, image.read(offset, length), None
        except Exception as error:
            return IO_ERROR, b"", repr(error)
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
                                "offset": offset, "length": length, "status": status, "error": text})
                elif text is not None:
                    server.log({"event": "log", "peer": peer, "text": text})
                elif server.trace:
                    server.log({"event": "request", "peer": peer, "op": op, "id": request_id,
                                "offset": offset, "length": length})
        except (TimeoutError, ConnectionError) as error:
            server.log({"event": "connection-error", "peer": peer, "error": str(error)})
        finally:
            server.log({"event": "disconnect", "peer": peer, **stats})


def udp_replies(volumes, data, patch_handler=None, log=None):
    """Return the datagrams answering one NLU2 request, or None to ignore it."""
    if len(data) != UDP_REQUEST.size:
        return None
    magic, op, request_id, length, offset, volume = UDP_REQUEST.unpack(data)
    if magic != UDP_MAGIC:
        return None
    if op == OP_DISCOVER:
        game_count = sum(1 for v in volumes if v < CHEATS_VOLUME)
        body = DISCOVER_PAYLOAD.pack(2, game_count, 0, 0)
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, OK, 0, len(body)) + body]
    if op == OP_SET_PATCH:
        if patch_handler is None:
            image = volumes.get(volume)
            if image is None or offset != 0:
                return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
        else:
            try:
                image = patch_handler(volumes, volume, offset & 0xFFFFFFFF)
            except (ValueError, OSError):
                return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
            if image is None:
                return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
        body = INFO_PAYLOAD.pack(image.size, image.kind, image.crc32)
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, OK, 0, len(body)) + body]
    image = volumes.get(volume)
    if image is None:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
    if op == OP_INFO:
        try:
            body = INFO_PAYLOAD.pack(image.size, image.kind, image.crc32)
        except OSError as error:
            if log:
                log({"event": "read-failed", "volume": volume, "error": repr(error)})
            return [UDP_HEADER.pack(UDP_MAGIC, request_id, IO_ERROR, 0, length)]
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, OK, 0, len(body)) + body]
    if op != OP_READ or not 0 < length <= UDP_MAX_READ:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, BAD_REQUEST, 0, length)]
    if offset + length > image.size:
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, OUT_OF_RANGE, 0, length)]
    try:
        body = image.read(offset, length)
    except Exception as error:
        if log:
            log({"event": "read-failed", "volume": volume, "offset": offset, "length": length, "error": repr(error)})
        return [UDP_HEADER.pack(UDP_MAGIC, request_id, IO_ERROR, 0, length)]
    return [UDP_HEADER.pack(UDP_MAGIC, request_id, OK, at, length) + body[at:at + UDP_CHUNK]
            for at in range(0, length, UDP_CHUNK)]


def is_read(data):
    return len(data) == UDP_REQUEST.size and data[:4] == UDP_MAGIC and UDP_REQUEST.unpack(data)[1] == OP_READ


def superseded_reads(batch):
    """Indexes of reads in a batch of (data, peer) that a later read from the same peer replaces.

    A console has one read outstanding and resends it with a new id, so only its newest queued read
    can still be answered usefully."""
    newest = {peer: i for i, (data, peer) in enumerate(batch) if is_read(data)}
    return {i for i, (data, peer) in enumerate(batch) if is_read(data) and newest[peer] != i}


def receive_waiting(sock, queue):
    while len(queue) < 1024:
        try:
            queue.append(sock.recvfrom(2048, socket.MSG_DONTWAIT))
        except BlockingIOError:
            return


def receive_batch(sock):
    batch = [sock.recvfrom(2048)]
    receive_waiting(sock, batch)
    return batch


def queued_resends(queue, data, peer):
    resends = []
    for item in queue:
        later, sender = item
        if len(later) == UDP_REQUEST.size and UDP_REQUEST.unpack(later)[1] in (OP_INFO, OP_SET_PATCH):
            break
        if sender == peer and later[:8] + later[12:] == data[:8] + data[12:]:
            resends.append(item)
    return resends


def serve_udp(sock, volumes, log, trace, refresh=None, patch_handler=None, activity=None):
    queue = []
    while True:
        queue = queue or receive_batch(sock)
        skip = superseded_reads(queue)
        queue = [item for index, item in enumerate(queue) if index not in skip]
        for _ in range(len(queue)):
            data, peer = queue.pop(0)
            try:
                serve_datagram(sock, data, peer, volumes, log, trace, refresh, patch_handler, activity, queue)
            except Exception:
                log({"event": "udp-failed", "peer": peer[0], "error": traceback.format_exc()})


def serve_datagram(sock, data, peer, volumes, log, trace, refresh, patch_handler, activity, queue):
    telemetry = activity.get("telemetry") if isinstance(activity, dict) else None
    if len(data) > UDP_REQUEST.size and data[:4] == UDP_MAGIC and UDP_REQUEST.unpack_from(data)[1] == OP_LOG:
        value = UDP_REQUEST.unpack_from(data)[2]
        text = data[UDP_REQUEST.size:].decode("utf-8", "replace")
        if isinstance(activity, dict):
            activity["last_seen"] = time.time()
        if telemetry is not None:
            telemetry.record_trace(peer[0], text, value)
        log({"event": "xbox-trace", "peer": peer[0], "text": text, "value": f"{value:08x}"})
        return
    if len(data) == UDP_REQUEST.size and data[:4] == UDP_MAGIC:
        _, op, _, _, _, volume = UDP_REQUEST.unpack(data)
        if activity is not None:
            activity["last_seen"] = time.time()
            if op == OP_INFO and volume == CATALOG_VOLUME:
                activity["playing"] = False
            elif volume < CHEATS_VOLUME and op in (OP_READ, OP_SET_PATCH):
                activity["playing"] = True
        if refresh and op == OP_INFO and volume == CATALOG_VOLUME:
            refresh(volumes)
    replies = udp_replies(volumes, data, patch_handler, log)
    if replies is None:
        log({"event": "udp-ignored", "peer": peer[0], "bytes": len(data)})
        return
    resends = []
    status = UDP_HEADER.unpack_from(replies[0])[2]
    if is_read(data) and status == OK:
        receive_waiting(sock, queue)
        resends = queued_resends(queue, data, peer)
    if resends:
        data = resends[-1][0]
        replies = [reply[:4] + data[8:12] + reply[8:] for reply in replies]
    _, op, request_id, length, offset, volume = UDP_REQUEST.unpack(data)
    for reply in replies:
        sock.sendto(reply, peer)
    for item in resends:
        queue.remove(item)
    if telemetry is not None:
        telemetry.record_request(peer[0], op, volume, length, status)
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


def library_signature(folders, image_files_fn, cheat_folders=(), overrides_path=None):
    sig = []
    for path in image_files_fn(folders):
        try:
            st = path.stat()
        except OSError:
            continue
        sig.append((str(path), st.st_mtime_ns, st.st_ctime_ns, st.st_size))
    for root in cheat_folders:
        root = Path(root)
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix.lower() in (".json", ".ips", ".bps"):
                try:
                    st = path.stat()
                except OSError:
                    continue
                sig.append(("cheat", str(path), st.st_mtime_ns, st.st_size))
    if overrides_path is not None and overrides_path.is_file():
        try:
            st = overrides_path.stat()
            sig.append(("overrides", str(overrides_path), st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    return sig


def make_library_controllers(folders, metadata, log, cheat_folders=(), min_refresh_interval=0.0, activity=None):
    import cheats
    import library

    lock = threading.Lock()
    overrides_path = getattr(metadata, "overrides_path", None)
    state = {
        "sig": None,
        "games": [],
        "base_discs": {},
        "game_cheats": {},
        "patch_cache": {},
        "launched": None,
        "game_cache": {},
        "last_check": 0.0,
    }

    def load_into(volumes):
        with lock:
            sig = library_signature(folders, library.image_files, cheat_folders, overrides_path)
            games = library.scan(folders, metadata, log, previous=state["game_cache"])
            by_title = cheats.scan_cheats(cheat_folders, log) if cheat_folders else {}
            if is_playing(activity):
                log({"event": "library-reload-deferred", "reason": "game-active"})
                return None
            cache = getattr(metadata, "cache", None)
            library.assign_volumes(games, cache / "volumes.json" if cache else None)
            new_vols = library_volumes(games, library.catalog(games, by_title), by_title)
            stale = [k for k in list(volumes.keys()) if k not in new_vols]
            volumes.update(new_vols)
            for k in stale:
                volumes.pop(k, None)
            state["games"] = list(games)
            state["base_discs"] = {g.volume: g.disc for g in games}
            state["game_cheats"] = {g.volume: by_title.get(g.title_id, []) for g in games}
            state["cheats_by_title"] = by_title
            state["patch_cache"] = {}
            state["sig"] = sig
            state["last_check"] = time.monotonic()
            return games

    def refresh(volumes):
        if is_playing(activity):
            return False
        now = time.monotonic()
        if min_refresh_interval and now - state["last_check"] < min_refresh_interval:
            return False
        sig = library_signature(folders, library.image_files, cheat_folders, overrides_path)
        state["last_check"] = time.monotonic()
        if sig == state["sig"]:
            return False
        games = load_into(volumes)
        if games is None:
            return False
        log({"event": "library-reloaded", "games": len(games)})
        return True

    def patch_handler(volumes, volume, mask):
        base = state["base_discs"].get(volume)
        if base is None:
            return None
        if state["launched"] is not base and isinstance(state["launched"], library.IndexedArchive):
            state["launched"].close()
        state["launched"] = base
        if mask == 0:
            volumes[volume] = base
            log({"event": "patch-applied", "volume": volume, "mask": "00000000"})
            return base
        key = (volume, mask)
        disc = state["patch_cache"].get(key)
        if disc is None:
            entries = state["game_cheats"].get(volume, [])
            disc = cheats.build_patched_disc(base, entries, mask)
            state["patch_cache"] = {key: disc}
        volumes[volume] = disc
        log({"event": "patch-applied", "volume": volume, "mask": f"{mask:08x}",
             "patched": disc is not base})
        return disc

    load_into.get_games = lambda: list(state["games"])
    load_into.get_cheats = lambda: dict(state.get("cheats_by_title", {}))
    return load_into, refresh, patch_handler


def make_async_refresher(refresh, log=None):
    """Wrap refresh(volumes) so UDP requests never block while scanning slow storage."""
    lock = threading.Lock()
    running = [False]

    def trigger(volumes):
        with lock:
            if running[0]:
                return False
            running[0] = True

        def worker():
            try:
                refresh(volumes)
            except Exception as err:
                if log:
                    log({"event": "library-reload-error", "error": str(err)})
            finally:
                with lock:
                    running[0] = False

        threading.Thread(target=worker, daemon=True).start()
        return False

    return trigger


def make_library_refresher(folders, metadata, log, initial_sig):
    _, refresh, _ = make_library_controllers(folders, metadata, log)
    # Seed initial signature so first call with unchanged folder returns False.
    import library
    state = {"sig": initial_sig}

    def wrapped(volumes):
        sig = library_signature(folders, library.image_files)
        if sig == state["sig"]:
            return False
        state["sig"] = sig
        return refresh(volumes)

    return wrapped


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="serve this file read-only as volume 0")
    source.add_argument("--pattern", type=int, metavar="BYTES", help="serve the test pattern as volume 0")
    source.add_argument("--library", type=Path, action="append",
                        help="serve every image under this folder (repeatable), with a game catalog")
    parser.add_argument("--cheats", type=Path, action="append", default=[],
                        help="folder of per-game .json/.ips/.bps cheats and XBE patches (repeatable)")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=37100)
    parser.add_argument("--web-port", type=int, default=0,
                        help="serve the metadata search & override web UI on this TCP port (0 disables)")
    parser.add_argument("--log", type=Path, help="also append JSON lines to this file")
    parser.add_argument("--trace", action="store_true", help="log every successful request")
    parser.add_argument("--metadata-cache", type=Path, help="game information cache (default: XDG cache)")
    parser.add_argument("--igdb-credentials", type=Path,
                        help="file with an IGDB (Twitch) client ID and secret on separate lines")
    parser.add_argument("--offline", action="store_true", help="use only cached game information")
    parser.add_argument("--zar-out", type=Path, help="writable output directory for web UI .iso -> .zar conversions")
    args = parser.parse_args(argv)

    with Server((args.bind, args.port), None, args.log, args.trace) as server:
        refresh = None
        patch_handler = None
        web_server = None
        telemetry = Telemetry()
        activity = {"playing": False, "telemetry": telemetry}
        if args.library:
            import library
            cache_dir = args.metadata_cache or library.default_cache_dir()
            metadata = library.Metadata(cache_dir, igdb_credentials(args.igdb_credentials), args.offline)
            cheat_write_dir = cache_dir / "cheats"
            cheat_write_dir.mkdir(parents=True, exist_ok=True)
            cheat_folders = list(args.cheats) + [cheat_write_dir]
            zar_out_dir = args.zar_out or (cache_dir / "zar")
            load_into, sync_refresh, patch_handler = make_library_controllers(
                args.library, metadata, server.log, cheat_folders, min_refresh_interval=10.0, activity=activity)
            refresh = make_async_refresher(sync_refresh, server.log)
            volumes = {}
            games = load_into(volumes)
            server.image = volumes.get(0) or BytesImage(b"")
            summary = {"games": len(games)}
            if args.web_port:
                import webui
                web_server = webui.start_web_server(
                    args.bind, args.web_port, load_into.get_games, metadata,
                    lambda: load_into(volumes), activity=activity, log=server.log,
                    telemetry=telemetry, get_cheats=load_into.get_cheats,
                    cheat_write_dir=cheat_write_dir, zar_out_dir=zar_out_dir)
                summary["web_port"] = web_server.server_address[1]
        else:
            server.image = FileImage(args.image) if args.image else PatternImage(args.pattern)
            volumes = single_volume(server.image)
            summary = {"size": server.image.size, "kind": server.image.kind, "crc32": f"{server.image.crc32:08x}"}
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        udp.bind((args.bind, args.port))
        threading.Thread(
            target=serve_udp,
            args=(udp, volumes, server.log, args.trace, refresh, patch_handler, activity),
            daemon=True,
        ).start()
        server.log({"event": "listening", "port": server.server_address[1], **summary})
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
        finally:
            if web_server is not None:
                web_server.shutdown()
                web_server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
