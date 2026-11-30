"""Index a folder of Xbox disc images and attach game information to each one."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

SECTOR = 2048
XDVDFS_MAGIC = b"MICROSOFT*XBOX*MEDIA"
REDUMP_GAME_PARTITION = 0x18300000
IMAGE_SUFFIXES = {".iso", ".xiso", ".zar"}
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
        files = sorted(((p, n.size, n.offset) for p, n in self.archive.walk() if n.is_file), key=lambda f: f[2])
        self.disc = xdvdfs.VirtualDisc(files, self.archive.read)
        self.size = self.disc.size
        self.default_xbe = next((n for p, n in self.archive.walk() if p.lower() == "default.xbe"), None)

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

    @property
    def size(self):
        return self.disc.size

    @property
    def serial(self):
        return serial_for(self.title_id)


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


def probe_image(path):
    """Return (disc, title id, XBE title, region mask), or None if this is not an Xbox game image."""
    if path.suffix.lower() == ".zar":
        disc = ArchiveDisc(path)
        if disc.default_xbe is None:
            return None
        xbe = disc.archive.read(disc.default_xbe.offset, min(disc.default_xbe.size, 1 << 20))
        return (disc, *read_certificate(xbe))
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


class Metadata:
    """Looks up game information by title ID, caching every download under cache_dir."""

    def __init__(self, cache_dir, igdb_credentials=None, offline=False):
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.igdb_credentials = igdb_credentials
        self.offline = offline
        self._gamedb = None
        self._igdb_token = None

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
            if miss_marker is not None and err.code == 404:
                miss_marker.parent.mkdir(parents=True, exist_ok=True)
                miss_marker.write_bytes(b"")
            return None
        except (OSError, ValueError):
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        return body

    def gamedb(self):
        if self._gamedb is None:
            body = self.fetch(GAMEDB_URL, self.cache / "gamedb-xbox.json")
            self._gamedb = json.loads(body) if body else {}
        return self._gamedb

    def xdb_path(self, serial):
        letters, _, number = serial.partition("-")
        return f"{letters}/{number}"

    def igdb_token(self):
        if self._igdb_token is None:
            client_id, secret = self.igdb_credentials
            query = urllib.parse.urlencode(
                {"client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"})
            request = urllib.request.Request(f"{IGDB_TOKEN_URL}?{query}", data=b"", method="POST",
                                             headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=20) as response:
                self._igdb_token = json.load(response)["access_token"]
        return self._igdb_token

    def igdb(self, serial, name):
        target = self.cache / serial / "igdb-v4.json"
        if not target.exists() and (not self.igdb_credentials or self.offline):
            return None
        escaped = name.replace("\\", "").replace('"', "")
        query = (f'search "{escaped}"; where platforms = ({IGDB_XBOX_PLATFORM}); limit 1; '
                 "fields name,summary,first_release_date,genres.name,cover.image_id,"
                 "release_dates.date,release_dates.platform,release_dates.region,release_dates.release_region,"
                 "game_localizations.region,game_localizations.cover.image_id,"
                 "involved_companies.company.name,involved_companies.developer,involved_companies.publisher;")
        try:
            headers = {} if target.exists() else {
                "Client-ID": self.igdb_credentials[0], "Authorization": f"Bearer {self.igdb_token()}"}
        except (OSError, ValueError, KeyError):
            return None
        body = self.fetch(IGDB_GAMES_URL, target, data=query.encode(), headers=headers)
        results = json.loads(body) if body else []
        return results[0] if results else None

    def lookup(self, title_id, xbe_title, xbe_regions):
        """Describe the game on this disc: identity and region come from its XBE, details from the databases."""
        serial = serial_for(title_id)
        folder = self.cache / serial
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

        igdb = self.igdb(serial, info.title)
        if igdb:
            info.summary = igdb.get("summary", "")
            info.genre = ", ".join(g["name"] for g in igdb.get("genres", []))
            companies = igdb.get("involved_companies", [])
            info.developer = ", ".join(c["company"]["name"] for c in companies if c.get("developer"))
            info.publisher = ", ".join(c["company"]["name"] for c in companies if c.get("publisher"))
            regional = igdb_release_date(igdb, info.region)
            if regional:
                info.release_date = regional
            elif not info.release_date and igdb.get("first_release_date"):
                info.release_date = time.strftime("%Y-%m-%d", time.gmtime(igdb["first_release_date"]))
            image_id = igdb_cover(igdb, info.region)
            if image_id:
                cover = self.fetch(f"https://images.igdb.com/igdb/image/upload/t_cover_big/{image_id}.jpg",
                                   folder / f"igdb-cover-{image_id}.jpg") or cover
            info.sources.append("igdb")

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


def cover_pixels(image_bytes, cache_path=None):
    """Scale and pad a cover image to COVER_WIDTH x COVER_HEIGHT BGRA, or b'' without ffmpeg."""
    expected = COVER_WIDTH * COVER_HEIGHT * 4
    if cache_path is not None and cache_path.is_file():
        cached = cache_path.read_bytes()
        if len(cached) == expected:
            return cached
    if not image_bytes or not shutil.which("ffmpeg"):
        return b""
    scale = (f"scale={COVER_WIDTH}:{COVER_HEIGHT}:force_original_aspect_ratio=decrease,"
             f"pad={COVER_WIDTH}:{COVER_HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black")
    result = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-vf", scale, "-frames:v", "1",
                             "-f", "rawvideo", "-pix_fmt", "bgra", "pipe:1"],
                            input=image_bytes, capture_output=True, timeout=30)
    if result.returncode == 0 and len(result.stdout) == expected:
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(result.stdout)
        return result.stdout
    return b""


def image_files(folders):
    seen = set()
    found = []
    for folder in folders:
        for path in Path(folder).rglob("*"):
            if path.suffix.lower() not in IMAGE_SUFFIXES or not path.is_file() or path.resolve() in seen:
                continue
            if path.suffix.lower() != ".zar" and path.with_suffix(".zar").is_file():
                continue
            seen.add(path.resolve())
            found.append(path)
    return sorted(found, key=lambda p: p.name.lower())


def scan(folders, metadata, log=print, previous=None):
    games = []
    cache = previous if previous is not None else {}
    for path in image_files(folders):
        try:
            st = path.stat()
            key = (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key is not None and key in cache:
            games.append(cache[key])
            continue
        try:
            probed = probe_image(path)
        except (OSError, ValueError, struct.error, UnicodeDecodeError) as error:
            log({"event": "image-skipped", "file": path.name, "error": str(error)})
            continue
        if probed is None:
            log({"event": "image-skipped", "file": path.name, "error": "no XDVDFS game partition"})
            continue
        disc, title_id, xbe_title, regions = probed
        info, cover = metadata.lookup(title_id, xbe_title, regions)
        bgra_cache = (metadata.cache / "covers" / f"{title_id:08X}.bgra") if getattr(metadata, "cache", None) else None
        game = Game(path, disc, title_id, xbe_title, regions, info, cover_pixels(cover, bgra_cache))
        if key is not None:
            cache[key] = game
        games.append(game)
        log({"event": "image-indexed", "file": path.name, "serial": game.serial, "title": info.title,
             "sources": info.sources, "cover": bool(game.cover)})
    return games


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


def catalog(games):
    parts = [CATALOG_HEADER.pack(CATALOG_MAGIC, len(games), RECORD.size, COVER_WIDTH, COVER_HEIGHT)]
    for game in games:
        info = game.info
        parts.append(RECORD.pack(
            game.volume, game.title_id, game.size, game.xbe_regions, len(game.cover),
            text(game.serial, 16), text(info.title, 128), text(info.region, 48), text(info.release_date, 16),
            text(info.developer, 64), text(info.publisher, 64), text(info.genre, 64),
            text(game.path.name, 96), text(info.summary, 1024)))
    return b"".join(parts)


def default_cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "xnd" / "metadata"
