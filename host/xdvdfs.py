"""Read XDVDFS file trees and build XDVDFS disc images on the fly from a set of files."""

from array import array
import bisect
from dataclasses import dataclass, field
import struct

SECTOR = 2048
MAGIC = b"MICROSOFT*XBOX*MEDIA"
VOLUME_SECTOR = 32
ENTRY = struct.Struct("<HHIIBB")
ATTR_DIRECTORY = 0x10
ATTR_ARCHIVE = 0x20


def sort_key(name):
    return name.encode("latin-1", "replace").upper()


def walk(read, offset=0):
    """Yield (path, start_sector, size, is_directory) for every entry, given read(offset, length)."""
    volume = read(offset + VOLUME_SECTOR * SECTOR, SECTOR)
    if volume[:20] != MAGIC:
        raise ValueError("no XDVDFS volume descriptor")
    root_sector, root_size = struct.unpack_from("<II", volume, 0x14)
    pending = [("", root_sector, root_size)]
    while pending:
        prefix, sector, size = pending.pop()
        if size == 0:
            continue
        table = read(offset + sector * SECTOR, size)
        nodes = [0]
        while nodes:
            node = nodes.pop()
            if node * 4 + ENTRY.size > len(table):
                continue
            left, right, start, length, attributes, name_length = ENTRY.unpack_from(table, node * 4)
            if left == 0xFFFF and right == 0xFFFF:
                continue
            name = table[node * 4 + 14:node * 4 + 14 + name_length].decode("latin-1")
            path = prefix + name
            is_directory = bool(attributes & ATTR_DIRECTORY)
            yield path, start, length, is_directory
            if is_directory:
                pending.append((path + "/", start, length))
            nodes += [child for child in (left, right) if child]


@dataclass
class _Dir:
    name: str
    children: dict = field(default_factory=dict)
    sector: int = 0
    table: bytes = b""


@dataclass
class _File:
    name: str
    size: int
    source: int
    sector: int = 0


def _table(entries):
    """Serialize sorted (name, sector, size, attributes) entries as a balanced XDVDFS directory tree."""
    if not entries:
        return b"\xff" * SECTOR
    out = bytearray()
    layout = {}

    def place(lo, hi):
        if lo >= hi:
            return 0
        mid = (lo + hi) // 2
        name = entries[mid][0].encode("latin-1")
        size = (ENTRY.size + len(name) + 3) & ~3
        if len(out) // SECTOR != (len(out) + size - 1) // SECTOR:
            out.extend(b"\xff" * (-len(out) % SECTOR))
        at = len(out)
        out.extend(bytes(size))
        layout[mid] = at
        left, right = place(lo, mid), place(mid + 1, hi)
        _, sector, length, attributes = entries[mid]
        out[at:at + ENTRY.size] = ENTRY.pack(left // 4, right // 4, sector, length, attributes, len(name))
        out[at + ENTRY.size:at + ENTRY.size + len(name)] = name
        for pad in range(at + ENTRY.size + len(name), at + size):
            out[pad] = 0xFF
        return at

    place(0, len(entries))
    out.extend(b"\xff" * (-len(out) % SECTOR))
    return bytes(out)


class VirtualDisc:
    """An XDVDFS image laid out from files; read(offset, length) serves its bytes."""

    def __init__(self, files, read_source, directories=()):
        """files: iterable of (path, size, source_offset) in the order to lay them out."""
        self.read_source = read_source
        root = _Dir("")
        ordered = []
        for path, size, source in files:
            *parents, name = [p for p in path.split("/") if p]
            directory = root
            for part in parents:
                directory = directory.children.setdefault(part.upper(), _Dir(part))
                if not isinstance(directory, _Dir):
                    raise ValueError(f"{path} is inside a file")
            node = _File(name, size, source)
            directory.children[name.upper()] = node
            ordered.append(node)
        for path in directories:
            parts = [p for p in path.split("/") if p]
            directory = root
            for part in parts:
                directory = directory.children.setdefault(part.upper(), _Dir(part))
                if not isinstance(directory, _Dir):
                    raise ValueError(f"{path} conflicts with a file")

        dirs, queue = [], [root]
        while queue:
            directory = queue.pop(0)
            dirs.append(directory)
            queue += [c for c in directory.children.values() if isinstance(c, _Dir)]

        sizes = {}
        sector = VOLUME_SECTOR + 1
        for directory in dirs:
            if directory is root or directory.children:
                sz = len(_table([(c.name, 0, 0, 0) for c in self._sorted(directory)]))
                sizes[id(directory)] = sz
                directory.sector = sector
                sector += sz // SECTOR
            else:
                sizes[id(directory)] = 0
                directory.sector = 0
        for node in ordered:
            node.sector = sector if node.size else 0
            sector += -(-node.size // SECTOR)
        self.size = sector * SECTOR

        for directory in reversed(dirs):
            if directory is root or directory.children:
                directory.table = _table([
                    (c.name, c.sector, len(c.table) if isinstance(c, _Dir) else c.size,
                     ATTR_DIRECTORY if isinstance(c, _Dir) else ATTR_ARCHIVE)
                    for c in self._sorted(directory)])
                if len(directory.table) != sizes[id(directory)]:
                    raise AssertionError("directory table size depends on sector numbers")
            else:
                directory.table = b""

        volume = bytearray(SECTOR)
        volume[:20] = MAGIC
        struct.pack_into("<II", volume, 0x14, root.sector, len(root.table))
        volume[0x7EC:0x7EC + 20] = MAGIC
        extents = [(VOLUME_SECTOR * SECTOR, bytes(volume), None)]
        extents += [(d.sector * SECTOR, d.table, None) for d in dirs if d.table]
        extents += [(n.sector * SECTOR, n.size, n.source) for n in ordered if n.size]
        extents.sort(key=lambda e: e[0])
        self.tables = b"".join(data for _, data, source in extents if source is None)
        self.starts, self.sizes, self.sources = (
            array("Q", [e[i] for e in extents if e[2] is not None]) for i in range(3))

    @staticmethod
    def _sorted(directory):
        return sorted(directory.children.values(), key=lambda c: sort_key(c.name))

    def read(self, offset, length):
        if offset < 0 or offset + length > self.size:
            raise ValueError("read past the end of the virtual disc")
        out = bytearray(length)
        start = VOLUME_SECTOR * SECTOR
        lo, hi = max(start, offset), min(start + len(self.tables), offset + length)
        if lo < hi:
            out[lo - offset:hi - offset] = self.tables[lo - start:hi - start]
        index = max(bisect.bisect_right(self.starts, offset) - 1, 0)
        while index < len(self.starts) and self.starts[index] < offset + length:
            start = self.starts[index]
            lo, hi = max(start, offset), min(start + self.sizes[index], offset + length)
            if lo < hi:
                out[lo - offset:hi - offset] = self.read_source(self.sources[index] + lo - start, hi - lo)
            index += 1
        return bytes(out)
