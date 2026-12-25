"""Index a folder of Xbox disc images and attach game information to each one."""

import bisect
import contextlib
import copy
from dataclasses import dataclass, field
import functools
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

SECTOR = 2048
XDVDFS_MAGIC = b"MICROSOFT*XBOX*MEDIA"
REDUMP_GAME_PARTITION = 0x18300000
IMAGE_SUFFIXES = {".iso", ".xiso", ".zar", ".cci"}
GAME_FLAG_REGION_MASK = 0x7
GAME_FLAG_COVER_TAG_MASK = 0x7FFFFFF8
GAME_FLAG_HAS_CHEATS = 0x80000000
DISC_RE = re.compile(r"(?:[\(\[\s_-]+|^)(?:disc|disk|cd)\s*(\d+)(?:[\)\]\s_-]|$)", re.IGNORECASE)
COVER_WIDTH, COVER_HEIGHT = 192, 272
XDB_RAW = "https://raw.githubusercontent.com/xemu-project/xdb/main/titles"
GAMEDB_URL = "https://github.com/niemasd/GameDB-XBOX/releases/latest/download/XBOX.data.json"
IGDB_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
IGDB_GAMES_URL = "https://api.igdb.com/v4/games"
IGDB_XBOX_PLATFORM = 11
USER_AGENT = "xnd"

REGION_NAMES = {1: "North America", 2: "Japan", 4: "Europe"}
REGION_ALIASES = {"usa": "North America", "ntsc-u": "North America", "north america": "North America",
                  "japan": "Japan", "ntsc-j": "Japan", "europe": "Europe", "pal": "Europe"}
IGDB_REGIONS = {"Europe": 1, "North America": 2, "Japan": 5}
IGDB_WORLDWIDE = 8
IGDB_LOCALIZATION_REGIONS = {"Japan": 3, "Europe": 4}
OVERRIDE_TEXT_FIELDS = ("title", "region", "release_date", "developer", "publisher", "genre", "summary")
MAX_CUSTOM_COVER_BYTES = 5 * 1024 * 1024
IGDB_FIELDS = (
    "fields name,summary,first_release_date,genres.name,cover.image_id,"
    "release_dates.date,release_dates.platform,release_dates.region,release_dates.release_region,"
    "game_localizations.region,game_localizations.cover.image_id,"
    "involved_companies.company.name,involved_companies.developer,involved_companies.publisher;"
)


@dataclass
class GameInfo:
    title: str = ""
    region: str = ""
    release_date: str = ""
    developer: str = ""
    publisher: str = ""
    genre: str = ""
    summary: str = ""
    sources: list = field(default_factory=list)


class PartitionFile:
    """The XDVDFS game partition of an XISO or Redump image file."""

    kind = 1
    crc32 = 0
    READAHEAD = 512 * 1024

    def __init__(self, path, offset):
        self.path = path
        self.offset = offset
        self.size = path.stat().st_size - offset
        self._fd = None
        self._buf = b""
        self._buf_off = 0

    def _get_fd(self):
        if self._fd is None:
            self._fd = os.open(self.path, os.O_RDONLY)
        return self._fd

    def close(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        self._buf = b""

    def __del__(self):
        self.close()

    def read(self, offset, length):
        if self._buf_off <= offset and offset + length <= self._buf_off + len(self._buf):
            start = offset - self._buf_off
            return self._buf[start:start + length]
        want = min(max(length, self.READAHEAD), self.size - offset)
        data = os.pread(self._get_fd(), want, self.offset + offset)
        if len(data) < length:
            raise OSError(f"short read: {len(data)} of {length} bytes")
        self._buf = data
        self._buf_off = offset
        return data[:length]


class ArchiveDisc:
    """An XDVDFS disc built on the fly from the files in a ZArchive."""

    kind = 2
    crc32 = 0

    def __init__(self, path):
        import xdvdfs
        import zarchive
        self.path = path
        self.archive = zarchive.ZArchiveReader(path)
        nodes = list(self.archive.walk())
        dirs = [p for p, n in nodes if not n.is_file]
        files = sorted(((p, n.size, n.offset) for p, n in nodes if n.is_file), key=lambda f: f[2])
        self.disc = xdvdfs.VirtualDisc(files, self.archive.read, directories=dirs)
        self.size = self.disc.size
        self.default_xbe = next((n for p, n in nodes if p.lower() == "default.xbe"), None)

    def read(self, offset, length):
        return self.disc.read(offset, length)


class FolderDisc:
    """An XDVDFS disc built on the fly from an extracted Xbox game directory."""

    kind = 4
    crc32 = 0

    def __init__(self, root):
        import xdvdfs
        self.path = Path(root)
        self._spans = []
        self._starts = []
        self._fds = {}
        self._fd_order = []
        entries = []
        dirs = []
        cursor = 0
        self.default_xbe_path = None
        for dirpath, dirnames, filenames in os.walk(self.path):
            dirnames.sort(key=str.lower)
            filenames.sort(key=str.lower)
            rel_dir = Path(dirpath).relative_to(self.path)
            if rel_dir != Path("."):
                dirs.append(rel_dir.as_posix())
            for fname in filenames:
                fpath = Path(dirpath) / fname
                if not fpath.is_file():
                    continue
                size = fpath.stat().st_size
                rel = (rel_dir / fname).as_posix() if rel_dir != Path(".") else fname
                if rel.lower() == "default.xbe":
                    self.default_xbe_path = fpath
                entries.append((rel, size, cursor))
                if size > 0:
                    self._starts.append(cursor)
                    self._spans.append((cursor, size, fpath))
                    cursor += size
        self.disc = xdvdfs.VirtualDisc(entries, self._read_source, directories=dirs)
        self.size = self.disc.size

    def _get_fd(self, fpath):
        fd = self._fds.get(fpath)
        if fd is not None:
            return fd
        if len(self._fd_order) >= 8:
            old = self._fd_order.pop(0)
            old_fd = self._fds.pop(old, None)
            if old_fd is not None:
                try:
                    os.close(old_fd)
                except OSError:
                    pass
        fd = os.open(fpath, os.O_RDONLY)
        self._fds[fpath] = fd
        self._fd_order.append(fpath)
        return fd

    def close(self):
        for fd in self._fds.values():
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds.clear()
        self._fd_order.clear()

    def __del__(self):
        self.close()

    def _read_source(self, offset, length):
        out = bytearray(length)
        done = 0
        idx = max(bisect.bisect_right(self._starts, offset) - 1, 0)
        while done < length and idx < len(self._spans):
            start, size, fpath = self._spans[idx]
            lo = max(start, offset + done)
            hi = min(start + size, offset + length)
            if lo < hi:
                data = os.pread(self._get_fd(fpath), hi - lo, lo - start)
                if len(data) != hi - lo:
                    raise OSError(f"short read from {fpath}")
                out[done:done + len(data)] = data
                done += len(data)
            idx += 1
        if done != length:
            raise OSError(f"short folder disc read: {done} of {length}")
        return bytes(out)

    def read(self, offset, length):
        return self.disc.read(offset, length)


@dataclass
class Game:
    path: Path
    disc: object
    title_id: int
    xbe_title: str
    xbe_regions: int
    info: GameInfo
    cover: bytes = b""
    volume: int = 0
    disc_group: str = ""
    disc_num: int = 0
    disc_total: int = 0
    cover_file: bytes = b""
    cover_tag: int = 0

    @property
    def size(self):
        return self.disc.size

    @property
    def serial(self):
        return serial_for(self.title_id)

    @property
    def format(self):
        if self.path.is_dir():
            return "FOLDER"
        suf = self.path.suffix.lower()
        if suf == ".zar":
            return "ZAR"
        if suf == ".cci":
            return "CCI"
        return "ISO"


def parse_disc_number(name):
    """Extract (group_key, disc_num) if name indicates a multi-disc entry, else ('', 0)."""
    p = Path(name)
    stem = p.stem if p.suffix.lower() in IMAGE_SUFFIXES else name
    m = DISC_RE.search(stem)
    if not m:
        return "", 0
    num = int(m.group(1))
    group = re.sub(r"\s+", " ", (stem[:m.start()] + " " + stem[m.end():])).strip(" -_()[]")
    return group.lower(), num


def assign_disc_groups(games):
    by_group = {}
    for g in games:
        grp, num = parse_disc_number(g.path.name)
        g.disc_group = grp
        g.disc_num = num
        g.disc_total = 0
        if grp:
            by_group.setdefault(grp, []).append(g)
    for grp, members in by_group.items():
        total = max(len(members), max(m.disc_num for m in members))
        for m in members:
            m.disc_total = total
    return games


def serial_for(title_id):
    letters = bytes([title_id >> 24 & 0xFF, title_id >> 16 & 0xFF])
    if not all(0x41 <= c <= 0x5A for c in letters):
        return f"{title_id:08X}"
    return f"{letters.decode()}-{title_id & 0xFFFF:03d}"


def game_partition(handle):
    for offset in (0, REDUMP_GAME_PARTITION):
        handle.seek(offset + 32 * SECTOR)
        if handle.read(len(XDVDFS_MAGIC)) == XDVDFS_MAGIC:
            return offset
    return None


def find_root_file(handle, offset, name):
    handle.seek(offset + 32 * SECTOR + 0x14)
    root_sector, root_size = struct.unpack("<II", handle.read(8))
    handle.seek(offset + root_sector * SECTOR)
    table = handle.read(root_size)
    pending = [0]
    while pending:
        node = pending.pop()
        if node * 4 + 14 > len(table):
            continue
        left, right, sector, size, _, length = struct.unpack_from("<HHIIBB", table, node * 4)
        if left == 0xFFFF:
            continue
        if table[node * 4 + 14:node * 4 + 14 + length].decode("latin-1").lower() == name:
            return sector, size
        pending += [child for child in (left, right) if child]
    return None


def read_certificate(xbe):
    if xbe[:4] != b"XBEH":
        raise ValueError("default.xbe has no XBE header")
    base, = struct.unpack_from("<I", xbe, 0x104)
    cert, = struct.unpack_from("<I", xbe, 0x118)
    cert -= base
    title_id, = struct.unpack_from("<I", xbe, cert + 8)
    name = xbe[cert + 0xC:cert + 0xC + 80].decode("utf-16-le").split("\0")[0]
    regions, = struct.unpack_from("<I", xbe, cert + 0xA0)
    return title_id, name, regions


def find_root_file_reader(read_fn, offset, name):
    vol = read_fn(offset + 32 * SECTOR, SECTOR)
    if vol[:len(XDVDFS_MAGIC)] != XDVDFS_MAGIC:
        return None
    root_sector, root_size = struct.unpack_from("<II", vol, 0x14)
    table = read_fn(offset + root_sector * SECTOR, root_size)
    pending = [0]
    while pending:
        node = pending.pop()
        if node * 4 + 14 > len(table):
            continue
        left, right, sector, size, _, length = struct.unpack_from("<HHIIBB", table, node * 4)
        if left == 0xFFFF:
            continue
        if table[node * 4 + 14:node * 4 + 14 + length].decode("latin-1").lower() == name:
            return sector, size
        pending += [child for child in (left, right) if child]
    return None


def probe_image(path):
    """Return (disc, title id, XBE title, region mask), or None if this is not an Xbox game image."""
    path = Path(path)
    if path.is_dir():
        disc = FolderDisc(path)
        if disc.default_xbe_path is None:
            disc.close()
            return None
        with disc.default_xbe_path.open("rb") as fh:
            xbe = fh.read(1 << 20)
        return (disc, *read_certificate(xbe))
    if path.suffix.lower() == ".zar":
        disc = ArchiveDisc(path)
        if disc.default_xbe is None:
            return None
        xbe = disc.archive.read(disc.default_xbe.offset, min(disc.default_xbe.size, 1 << 20))
        disc.archive.cache.clear()
        return (disc, *read_certificate(xbe))
    if path.suffix.lower() == ".cci":
        import cci
        raw_disc = cci.CCIDisc(path, 0)
        part_off = None
        for cand in (0, REDUMP_GAME_PARTITION):
            if cand + 33 * SECTOR <= raw_disc.total_size:
                if raw_disc.read_raw(cand + 32 * SECTOR, len(XDVDFS_MAGIC)) == XDVDFS_MAGIC:
                    part_off = cand
                    break
        if part_off is None:
            raw_disc.close()
            return None
        entry = find_root_file_reader(raw_disc.read_raw, part_off, "default.xbe")
        if entry is None:
            raw_disc.close()
            return None
        sector, size = entry
        xbe = raw_disc.read_raw(part_off + sector * SECTOR, min(size, 1 << 20))
        raw_disc.partition_offset = part_off
        raw_disc.size = raw_disc.total_size - part_off
        return (raw_disc, *read_certificate(xbe))
    with path.open("rb") as handle:
        offset = game_partition(handle)
        if offset is None:
            return None
        entry = find_root_file(handle, offset, "default.xbe")
        if entry is None:
            return None
        sector, size = entry
        handle.seek(offset + sector * SECTOR)
        title_id, name, regions = read_certificate(handle.read(min(size, 1 << 20)))
    return PartitionFile(path, offset), title_id, name, regions


def archive_entry(probed):
    return [probed[0].size, *probed[1:], probed[0].archive.digest]


class IndexedArchive:
    kind = ArchiveDisc.kind
    crc32 = 0

    def __init__(self, path, entry, store):
        self.path = path
        self.entry = entry
        self.store = store
        self.size = entry[3]
        self.disc = None
        self.lock = threading.Lock()

    def _open(self):
        try:
            probed = probe_image(self.path)
        except Exception as error:
            raise OSError(f"cannot open {self.path.name}: {error!r}") from error
        if probed is None or archive_entry(probed) != self.entry[3:]:
            self.entry[:3] = [0, 0, 0]
            self.store.unlink(missing_ok=True)
            raise OSError(f"{self.path.name} is not the image that was indexed")
        return probed[0]

    def read(self, offset, length):
        with self.lock:
            if self.disc is None:
                self.disc = self._open()
            disc = self.disc
        try:
            return disc.read(offset, length)
        except OSError:
            self.disc = None
            raise

    def close(self):
        self.disc = None


@functools.cache
def index_layout():
    import xdvdfs
    import zarchive
    return "".join(map(inspect.getsource, (xdvdfs, zarchive, ArchiveDisc, probe_image, read_certificate, archive_entry)))


def index_digest(body):
    return hashlib.sha256(index_layout().encode() + body).hexdigest().encode()


def load_index(store):
    try:
        digest, _, body = store.read_bytes().partition(b"\n")
        return json.loads(body) if digest == index_digest(body) else {}
    except OSError:
        return {}


def save_index(store, entries):
    body = json.dumps(entries).encode()
    partial = store.with_name(store.name + ".part")
    partial.write_bytes(index_digest(body) + b"\n" + body)
    partial.replace(store)


def probe_indexed(path, stamp, index, store):
    entry = index.get(str(path), [])
    if entry[:3] != stamp:
        probed = probe_image(path)
        if probed is None or probed[0].kind != ArchiveDisc.kind:
            return probed
        entry = [*stamp, *archive_entry(probed)]
    return IndexedArchive(path, entry, store), *entry[4:7]


class Metadata:
    """Looks up game information by title ID, caching every download under cache_dir."""

    def __init__(self, cache_dir, igdb_credentials=None, offline=False):
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.igdb_credentials = igdb_credentials
        self.offline = offline
        self._gamedb = None
        self._gamedb_failed_in_scan = False
        self._in_scan = False
        self._network_error = False
        self._last_lookup_incomplete = False
        self._igdb_token = None
        self._overrides = (None, {})
        self._overrides_written = None
        self._overrides_lock = threading.Lock()

    def fetch(self, url, target, data=None, headers=None, cache_miss=False):
        if target.exists():
            return target.read_bytes()
        miss_marker = target.with_name(target.name + ".missing") if cache_miss else None
        if miss_marker is not None and miss_marker.exists():
            return None
        if self.offline:
            return None
        request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read()
        except urllib.error.HTTPError as err:
            if err.code == 404:
                if miss_marker is not None:
                    miss_marker.parent.mkdir(parents=True, exist_ok=True)
                    miss_marker.write_bytes(b"")
            else:
                self._network_error = True
            return None
        except (OSError, ValueError):
            self._network_error = True
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        return body

    def gamedb(self):
        if self._gamedb is None:
            if self._gamedb_failed_in_scan:
                self._network_error = True
                return {}
            had_err = self._network_error
            self._network_error = False
            body = self.fetch(GAMEDB_URL, self.cache / "gamedb-xbox.json")
            failed = self._network_error
            self._network_error = had_err or failed
            if body:
                self._gamedb = json.loads(body)
            elif failed:
                if self._in_scan:
                    self._gamedb_failed_in_scan = True
                return {}
            else:
                self._gamedb = {}
        return self._gamedb

    def xdb_path(self, serial):
        letters, _, number = serial.partition("-")
        return f"{letters}/{number}"

    def igdb_token(self, force_refresh=False):
        if self._igdb_token is None or force_refresh:
            client_id, secret = self.igdb_credentials
            query = urllib.parse.urlencode(
                {"client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"})
            request = urllib.request.Request(f"{IGDB_TOKEN_URL}?{query}", data=b"", method="POST",
                                             headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=20) as response:
                self._igdb_token = json.load(response)["access_token"]
        return self._igdb_token

    def igdb_query(self, query):
        """Run an APICALYPSE query against IGDB /v4/games, refreshing the token once on 401."""
        if not self.igdb_credentials or self.offline:
            return []
        for attempt in range(2):
            token = self.igdb_token(force_refresh=(attempt > 0))
            headers = {
                "User-Agent": USER_AGENT,
                "Client-ID": self.igdb_credentials[0],
                "Authorization": f"Bearer {token}",
            }
            request = urllib.request.Request(IGDB_GAMES_URL, data=query.encode("utf-8"), headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return json.load(response)
            except urllib.error.HTTPError as err:
                if err.code == 401 and attempt == 0:
                    continue
                raise
        return []

    def igdb_search(self, term, limit=15, all_platforms=False):
        """Search IGDB for candidate games and return simplified dicts for manual matching."""
        cleaned = term.replace("\\", "").replace('"', "").strip()
        if not cleaned:
            return []
        limit = max(1, min(int(limit), 25))
        where = "" if all_platforms else f"where platforms = ({IGDB_XBOX_PLATFORM}); "
        query = f'search "{cleaned}"; {where}limit {limit}; {IGDB_FIELDS}'
        results = self.igdb_query(query)
        candidates = []
        for item in results:
            companies = item.get("involved_companies", [])
            date = igdb_release_date(item, "")
            if not date and item.get("first_release_date"):
                date = time.strftime("%Y-%m-%d", time.gmtime(item["first_release_date"]))
            image_id = item.get("cover", {}).get("image_id", "")
            candidates.append({
                "id": item.get("id"),
                "name": item.get("name", ""),
                "release_date": date,
                "developer": ", ".join(c["company"]["name"] for c in companies if c.get("developer")),
                "publisher": ", ".join(c["company"]["name"] for c in companies if c.get("publisher")),
                "genre": ", ".join(g["name"] for g in item.get("genres", [])),
                "summary": item.get("summary", ""),
                "cover_image_id": image_id,
                "cover_url": f"https://images.igdb.com/igdb/image/upload/t_cover_small/{image_id}.jpg" if image_id else "",
            })
        return candidates

    def igdb_by_id(self, igdb_id):
        igdb_id = int(igdb_id)
        if igdb_id <= 0:
            return None
        target = self.cache / "igdb-ids" / f"{igdb_id}.json"
        if target.exists():
            results = json.loads(target.read_text())
            return results[0] if results else None
        if not self.igdb_credentials or self.offline:
            return None
        query = f"where id = {igdb_id}; limit 1; {IGDB_FIELDS}"
        try:
            results = self.igdb_query(query)
        except (OSError, ValueError, KeyError):
            self._network_error = True
            return None
        if results:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(results))
            return results[0]
        return None

    def igdb(self, serial, name):
        target = self.cache / serial / "igdb-v4.json"
        if target.exists():
            results = json.loads(target.read_text())
            return results[0] if results else None
        if not self.igdb_credentials or self.offline:
            return None
        escaped = name.replace("\\", "").replace('"', "")
        query = f'search "{escaped}"; where platforms = ({IGDB_XBOX_PLATFORM}); limit 1; {IGDB_FIELDS}'
        try:
            results = self.igdb_query(query)
        except (OSError, ValueError, KeyError):
            self._network_error = True
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(results))
        return results[0] if results else None

    @property
    def overrides_path(self):
        return self.cache / "overrides.json"

    def _read_overrides(self):
        try:
            content = self.overrides_path.read_text()
            data = json.loads(content) if content.strip() else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            reason = getattr(error, "strerror", None) or error
            raise ValueError(f"overrides.json was left unchanged because it cannot be read: {reason}") from error
        if not isinstance(data, dict):
            raise ValueError("overrides.json was left unchanged because it does not hold a JSON object")
        return data

    def load_overrides(self):
        try:
            return self._read_overrides()
        except ValueError:
            return {}

    def overrides_error(self):
        try:
            self._read_overrides()
            return ""
        except ValueError as error:
            return str(error)

    def _write_overrides(self, data):
        path = self.overrides_path
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        partial.write_text(json.dumps(data, indent=2, sort_keys=True))
        partial.replace(path)
        self._overrides_written = object()

    def _kept_overrides(self):
        try:
            st = self.overrides_path.stat()
        except OSError:
            return {}
        key = (self._overrides_written, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        kept = self._overrides
        if kept[0] != key:
            kept = (key, self.load_overrides())
            if kept[1] or st.st_size <= len("{}"):
                self._overrides = kept
        return kept[1]

    def override_for(self, serial, filename=None):
        overrides = self._kept_overrides()
        merged = {}
        if serial and isinstance(overrides.get(serial), dict):
            merged.update(copy.deepcopy(overrides[serial]))
        if filename and isinstance(overrides.get(filename), dict):
            merged.update(copy.deepcopy(overrides[filename]))
        return merged

    def save_override(self, key, entry):
        if not key or not isinstance(key, str):
            raise ValueError("override key must be a non-empty string")
        cleaned = {}
        if "igdb_id" in entry and entry["igdb_id"] not in (None, "", 0):
            igdb_id = int(entry["igdb_id"])
            if igdb_id <= 0:
                raise ValueError("igdb_id must be a positive integer")
            cleaned["igdb_id"] = igdb_id
        for field_name in OVERRIDE_TEXT_FIELDS:
            val = entry.get(field_name)
            if isinstance(val, str) and val.strip():
                cleaned[field_name] = val.strip()
        if isinstance(entry.get("cover_file"), str) and entry["cover_file"].strip():
            cleaned["cover_file"] = Path(entry["cover_file"]).name
        with self._overrides_lock:
            overrides = self._read_overrides()
            if cleaned:
                overrides[key] = cleaned
            else:
                overrides.pop(key, None)
            self._write_overrides(overrides)
        return cleaned

    def delete_override(self, key):
        with self._overrides_lock:
            overrides = self._read_overrides()
            old = overrides.pop(key, None)
            self._write_overrides(overrides)
            if isinstance(old, dict) and old.get("cover_file"):
                still_used = any(
                    isinstance(v, dict) and v.get("cover_file") == old["cover_file"]
                    for v in overrides.values()
                )
                if not still_used:
                    cover_path = self.cache / "custom-covers" / Path(old["cover_file"]).name
                    try:
                        cover_path.unlink(missing_ok=True)
                    except OSError:
                        pass
        return old is not None

    def save_custom_cover(self, key, image_bytes):
        if not image_bytes or len(image_bytes) > MAX_CUSTOM_COVER_BYTES:
            raise ValueError(f"cover image must be 1..{MAX_CUSTOM_COVER_BYTES} bytes")
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        content_tag = hashlib.sha256(image_bytes).hexdigest()[:8]
        name = f"{digest}-{content_tag}.img"
        folder = self.cache / "custom-covers"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        target.write_bytes(image_bytes)
        return name

    def cover_cache_path(self, title_id, filename=None, override=None):
        if override:
            sig = json.dumps({"f": filename or "", "o": override}, sort_keys=True)
            tag = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]
            return self.cache / "covers" / f"ov-{tag}.bgra"
        return self.cache / "covers" / f"{title_id:08X}.bgra"

    def lookup(self, title_id, xbe_title, xbe_regions, filename=None):
        """Describe the game on this disc: identity and region come from its XBE, details from the databases."""
        self._network_error = False
        serial = serial_for(title_id)
        folder = self.cache / serial
        override = self.override_for(serial, filename)
        info = GameInfo(title=xbe_title, region=disc_region(xbe_regions))
        cover = None

        xdb_body = self.fetch(f"{XDB_RAW}/{self.xdb_path(serial)}/info.json", folder / "xdb.json", cache_miss=True)
        if xdb_body:
            xdb = json.loads(xdb_body)
            info.title = xdb.get("name") or info.title
            regions = {canonical_region(r.get("region", "")) for r in xdb.get("releases") or []} - {""}
            if not info.region and len(regions) == 1:
                info.region = regions.pop()
            info.sources.append("xdb")
            cover = self.fetch(f"{XDB_RAW}/{self.xdb_path(serial)}/cover_front_thumbnail.jpg",
                               folder / "xdb-cover.jpg", cache_miss=True)

        record = self.gamedb().get(serial)
        if record:
            gamedb_region = canonical_region(record.get("region", ""))
            if not info.region:
                info.region = gamedb_region
            if gamedb_region == info.region:
                info.release_date = record.get("release_date", "")
            info.title = info.title or record.get("title", "")
            info.sources.append("gamedb")

        pinned_igdb_id = override.get("igdb_id")
        igdb = self.igdb_by_id(pinned_igdb_id) if pinned_igdb_id else self.igdb(serial, info.title)
        if igdb:
            if pinned_igdb_id and igdb.get("name"):
                info.title = igdb["name"]
            info.summary = igdb.get("summary", "")
            info.genre = ", ".join(g["name"] for g in igdb.get("genres", []))
            companies = igdb.get("involved_companies", [])
            info.developer = ", ".join(c["company"]["name"] for c in companies if c.get("developer"))
            info.publisher = ", ".join(c["company"]["name"] for c in companies if c.get("publisher"))
            regional = igdb_release_date(igdb, info.region)
            if regional:
                info.release_date = regional
            elif igdb.get("first_release_date") and (pinned_igdb_id or not info.release_date):
                info.release_date = time.strftime("%Y-%m-%d", time.gmtime(igdb["first_release_date"]))
            image_id = igdb_cover(igdb, info.region)
            if image_id:
                cover_dir = (self.cache / "igdb-ids") if pinned_igdb_id else folder
                cover = self.fetch(f"https://images.igdb.com/igdb/image/upload/t_cover_big/{image_id}.jpg",
                                   cover_dir / f"igdb-cover-{image_id}.jpg") or cover
            info.sources.append("igdb")

        if override:
            for field_name in OVERRIDE_TEXT_FIELDS:
                if field_name in override and isinstance(override[field_name], str) and override[field_name].strip():
                    setattr(info, field_name, override[field_name].strip())
            cover_file = override.get("cover_file")
            if isinstance(cover_file, str) and cover_file:
                custom_path = self.cache / "custom-covers" / Path(cover_file).name
                if custom_path.is_file():
                    cover = custom_path.read_bytes()
            info.sources.append("override")

        self._last_lookup_incomplete = self._network_error
        return info, cover


def canonical_region(text):
    return REGION_ALIASES.get(text.strip().lower(), "")


def disc_region(mask):
    """The region an XBE is locked to, or "" when it allows several (common in patched or multi-region discs)."""
    names = [name for bit, name in REGION_NAMES.items() if mask & bit]
    return names[0] if len(names) == 1 else ""


def igdb_cover(game, region):
    """The cover for the disc's region when IGDB has a localization for it, otherwise the main cover."""
    wanted = IGDB_LOCALIZATION_REGIONS.get(region)
    for localization in game.get("game_localizations", []):
        if wanted and localization.get("region") == wanted and localization.get("cover", {}).get("image_id"):
            return localization["cover"]["image_id"]
    return game.get("cover", {}).get("image_id")


def igdb_release_date(game, region):
    dates = [d for d in game.get("release_dates", []) if d.get("platform") == IGDB_XBOX_PLATFORM and d.get("date")]
    for wanted in (IGDB_REGIONS.get(region), IGDB_WORLDWIDE):
        matching = sorted(d["date"] for d in dates if d.get("release_region", d.get("region")) == wanted)
        if wanted and matching:
            return time.strftime("%Y-%m-%d", time.gmtime(matching[0]))
    return ""


class CoverFile:
    def __init__(self, path):
        self.path = path

    def __len__(self):
        return COVER_WIDTH * COVER_HEIGHT * 4

    def __getitem__(self, part):
        start, stop, _ = part.indices(len(self))
        with open(self.path, "rb", buffering=0) as handle:
            data = os.pread(handle.fileno(), stop - start, start)
        if len(data) != stop - start:
            raise OSError(f"{self.path}: short read")
        return data


def cover_pixels(image_bytes, cache_path=None):
    """Scale and pad a cover image to COVER_WIDTH x COVER_HEIGHT BGRA, or b'' without ffmpeg."""
    expected = COVER_WIDTH * COVER_HEIGHT * 4
    if cache_path is not None and cache_path.is_file() and cache_path.stat().st_size == expected:
        return CoverFile(cache_path)
    if not image_bytes or not shutil.which("ffmpeg"):
        return b""
    scale = (f"scale={COVER_WIDTH}:{COVER_HEIGHT}:force_original_aspect_ratio=decrease,"
             f"pad={COVER_WIDTH}:{COVER_HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black")
    result = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-vf", scale, "-frames:v", "1",
                             "-f", "rawvideo", "-pix_fmt", "bgra", "pipe:1"],
                            input=image_bytes, capture_output=True, timeout=30)
    if result.returncode == 0 and len(result.stdout) == expected:
        if cache_path is not None:
            partial = cache_path.with_name(cache_path.name + ".part")
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                partial.write_bytes(result.stdout)
                partial.replace(cache_path)
                return CoverFile(cache_path)
            except OSError:
                with contextlib.suppress(OSError):
                    partial.unlink()
        return result.stdout
    return b""


def _has_default_xbe(folder):
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if entry.is_file() and entry.name.lower() == "default.xbe":
                    return True
    except OSError:
        pass
    return False


def image_files(folders):
    import cci
    seen = set()
    found = []
    for folder in folders:
        root = Path(folder)
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            if cur != root and _has_default_xbe(cur):
                resolved = cur.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(cur)
                dirnames.clear()
                continue
            for fname in filenames:
                path = cur / fname
                suf = path.suffix.lower()
                if suf not in IMAGE_SUFFIXES or not path.is_file():
                    continue
                if suf == ".cci" and cci.is_secondary_split(path):
                    continue
                if suf != ".zar" and path.with_suffix(".zar").is_file():
                    continue
                resolved = path.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                found.append(path)
    return sorted(found, key=lambda p: p.name.lower())


def scan(folders, metadata, log=print, previous=None):
    games = []
    cache = previous if previous is not None else {}
    has_overrides = hasattr(metadata, "override_for")
    store = metadata.cache / "images.idx" if getattr(metadata, "cache", None) else None
    index = load_index(store) if store else {}
    tracks_scan = hasattr(metadata, "_in_scan")
    if tracks_scan:
        metadata._in_scan = True
        metadata._gamedb_failed_in_scan = False
    try:
        for path in image_files(folders):
            try:
                st = path.stat()
                key = (str(path), st.st_mtime_ns, st.st_ctime_ns, st.st_size)
            except OSError:
                key = None
            cached_key, cached = cache.get(str(path), (None, None))
            if key is None or cached_key != key:
                cached = None
            if cached is not None:
                override = metadata.override_for(cached.serial, path.name) if has_overrides else {}
                tag = json.dumps(override, sort_keys=True)
                if getattr(cached, "_override_tag", "") == tag and not getattr(cached, "_lookup_incomplete", False):
                    games.append(cached)
                    continue
                disc, title_id, xbe_title, regions = cached.disc, cached.title_id, cached.xbe_title, cached.xbe_regions
            else:
                try:
                    probed = probe_indexed(path, list(key[1:]), index, store) if key and store else probe_image(path)
                except Exception as error:
                    log({"event": "image-skipped", "file": path.name, "error": str(error) or type(error).__name__})
                    continue
                if probed is None:
                    log({"event": "image-skipped", "file": path.name, "error": "no XDVDFS game partition"})
                    continue
                disc, title_id, xbe_title, regions = probed
                override = metadata.override_for(serial_for(title_id), path.name) if has_overrides else {}
                tag = json.dumps(override, sort_keys=True)
            info, cover = metadata.lookup(title_id, xbe_title, regions, filename=path.name)
            if hasattr(metadata, "cover_cache_path"):
                bgra_cache = metadata.cover_cache_path(title_id, path.name, override)
            elif getattr(metadata, "cache", None):
                bgra_cache = metadata.cache / "covers" / f"{title_id:08X}.bgra"
            else:
                bgra_cache = None
            game = Game(path, disc, title_id, xbe_title, regions, info, cover_pixels(cover, bgra_cache))
            game.cover_file = cover if cover and len(cover) <= COVER_WIDTH * COVER_HEIGHT * 4 else b""
            if game.cover:
                if cover:
                    game.cover_tag = cover_tag_for(cover)
                else:
                    try:
                        game.cover_tag = cover_tag_for(game.cover[:])
                    except OSError:
                        game.cover_tag = 0
            game._override_tag = tag
            game._lookup_incomplete = bool(getattr(metadata, "_last_lookup_incomplete", False))
            if key is not None:
                cache[str(path)] = key, game
            games.append(game)
            log({"event": "image-indexed", "file": path.name, "serial": game.serial, "title": info.title,
                 "sources": info.sources, "cover": bool(game.cover)})
    finally:
        if tracks_scan:
            metadata._in_scan = False
            metadata._gamedb_failed_in_scan = False
    entries = {str(game.path): game.disc.entry for game in games if getattr(game.disc, "entry", None)}
    if store and entries != index:
        try:
            save_index(store, entries)
        except OSError as error:
            log({"event": "image-index-not-saved", "error": str(error)})
    return assign_disc_groups(games)


CATALOG_MAGIC = b"NLC1"
CATALOG_HEADER = struct.Struct("<4sIIHH")
RECORD = struct.Struct("<IIQII16s128s48s16s64s64s64s96s1024s")


def text(value, size):
    data = value.encode("utf-8")[:size - 1]
    while data:
        try:
            data.decode("utf-8")
            break
        except UnicodeDecodeError:
            data = data[:-1]
    return data


def assign_volumes(games, store=None):
    """Give each game the volume number its image path has always had, so catalogs a console already
    holds keep pointing at the same games when images are added or removed. store is a JSON file."""
    numbers = {}
    if store is not None and store.exists():
        numbers = json.loads(store.read_text())
    changed = False
    for game in games:
        key = str(game.path)
        if key not in numbers:
            numbers[key] = max(numbers.values(), default=-1) + 1
            changed = True
        game.volume = numbers[key]
    if changed and store is not None:
        store.parent.mkdir(parents=True, exist_ok=True)
        partial = store.with_name(store.name + ".part")
        partial.write_text(json.dumps(numbers, indent=1, sort_keys=True))
        partial.replace(store)
    return games


def cover_tag_for(data):
    return (zlib.crc32(data) & 0x0FFFFFFF) or 1


def catalog(games, cheats_by_title=None):
    parts = [CATALOG_HEADER.pack(CATALOG_MAGIC, len(games), RECORD.size, COVER_WIDTH, COVER_HEIGHT)]
    for game in games:
        info = game.info
        flags = game.xbe_regions & GAME_FLAG_REGION_MASK
        if game.cover:
            tag = getattr(game, "cover_tag", 0)
            if not tag:
                source = getattr(game, "cover_file", b"")
                if not source:
                    try:
                        source = game.cover[:]
                    except OSError:
                        source = b""
                if source:
                    tag = cover_tag_for(source)
            if tag:
                flags |= (tag << 3) & GAME_FLAG_COVER_TAG_MASK
        if cheats_by_title and cheats_by_title.get(game.title_id):
            flags |= GAME_FLAG_HAS_CHEATS
        parts.append(RECORD.pack(
            game.volume, game.title_id, game.size, flags, len(game.cover),
            text(game.serial, 16), text(info.title, 128), text(info.region, 48), text(info.release_date, 16),
            text(info.developer, 64), text(info.publisher, 64), text(info.genre, 64),
            text(game.path.name, 96), text(info.summary, 1024)))
    return b"".join(parts)


def default_cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "xnd" / "metadata"
