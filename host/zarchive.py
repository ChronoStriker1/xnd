"""Read and write ZArchive (.zar) files: zstd-compressed file archives from https://github.com/Exzap/ZArchive."""

from collections import OrderedDict, deque
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field
import hashlib
import os
import struct
import threading

BLOCK = 64 * 1024
RECORD_ENTRIES = 16
RECORD = struct.Struct(">Q16H")
ENTRY = struct.Struct(">IIII")
FOOTER = struct.Struct(">12Q32sQII")
MAGIC = 0x169F52D6
VERSION = 0x61BF3A01
ROOT_NAME = 0x7FFFFFFF
MAX_TABLE = 64 << 20
MAX_THREADS = 4


def name_key(name):
    return bytes(c + 32 if 65 <= c <= 90 else c for c in name.encode())


@dataclass
class Node:
    name: str
    is_file: bool
    offset: int = 0
    size: int = 0
    children: list = field(default_factory=list)


class ZArchiveReader:
    def __init__(self, path, cache_blocks=64):
        self.path = path
        self.handle = open(path, "rb")
        self.handle.seek(-FOOTER.size, 2)
        footer = FOOTER.unpack(self.handle.read(FOOTER.size))
        (data_off, data_size, rec_off, rec_size, names_off, names_size, tree_off, tree_size,
         _, _, _, _, digest, total, version, magic) = footer
        if magic != MAGIC or version != VERSION:
            raise ValueError(f"{path} is not a ZArchive")
        if total != self.handle.seek(0, 2):
            raise ValueError(f"{path} is truncated")
        if rec_size % RECORD.size or tree_size % ENTRY.size or max(rec_size, names_size, tree_size) > MAX_TABLE:
            raise ValueError(f"{path} has a bad table size")
        self.digest = digest.hex()
        self.data_offset, self.data_size = data_off, data_size
        self.records = self._read(rec_off, rec_size)
        self.names = self._read(names_off, names_size)
        self.entries = self._read(tree_off, tree_size)
        self.cache = OrderedDict()
        self.cache_blocks = cache_blocks
        self.lock = threading.Lock()
        self.root = self._node(0)

    def _read(self, offset, length):
        self.handle.seek(offset)
        data = self.handle.read(length)
        if len(data) != length:
            raise ValueError(f"{self.path}: short read at {offset}")
        return data

    def _name(self, offset):
        first = self.names[offset]
        if first & 0x80:
            length, start = (first & 0x7F) | self.names[offset + 1] << 7, offset + 2
        else:
            length, start = first, offset + 1
        return self.names[start:start + length].decode("utf-8", "surrogateescape")

    def _node(self, index):
        flags, a, b, c = ENTRY.unpack_from(self.entries, index * ENTRY.size)
        name = "" if flags & 0x7FFFFFFF == ROOT_NAME else self._name(flags & 0x7FFFFFFF)
        if flags & 0x80000000:
            return Node(name, True, a | (c & 0xFFFF) << 32, b | (c & 0xFFFF0000) << 16)
        return Node(name, False, children=range(a, a + b))

    def _block(self, index):
        block = self.cache.get(index)
        if block is not None:
            self.cache.move_to_end(index)
            return block
        base, *sizes = RECORD.unpack_from(self.records, index // RECORD_ENTRIES * RECORD.size)
        within = index % RECORD_ENTRIES
        offset = base + sum(s + 1 for s in sizes[:within])
        size = sizes[within] + 1
        raw = self._read(self.data_offset + offset, size)
        try:
            block = raw if size == BLOCK else zstd.decompress(raw)
        except zstd.ZstdError as error:
            raise ValueError(f"{self.path}: block {index} is damaged: {error}") from error
        if len(block) != BLOCK:
            raise ValueError(f"{self.path}: block {index} decompressed to {len(block)} bytes")
        self.cache[index] = block
        if len(self.cache) > self.cache_blocks:
            self.cache.popitem(last=False)
        return block

    def read(self, offset, length):
        """Read from the archive's uncompressed data stream."""
        parts = []
        while length:
            block, within = divmod(offset, BLOCK)
            n = min(length, BLOCK - within)
            with self.lock:
                data = self._block(block)
            parts.append(data[within:within + n])
            offset += n
            length -= n
        return b"".join(parts)

    def walk(self, node=None, prefix=""):
        node = node or self.root
        for child in map(self._node, node.children):
            path = f"{prefix}{child.name}"
            yield path, child
            if not child.is_file:
                yield from self.walk(child, path + "/")


class ZArchiveWriter:
    def __init__(self, path, level=6):
        self.handle = open(path, "wb")
        self.level = level
        self.pool = ThreadPoolExecutor(min(MAX_THREADS, os.process_cpu_count() or 1))
        self.jobs = deque()
        self.sha = hashlib.sha256()
        self.written = 0
        self.pending = bytearray()
        self.stream = 0
        self.records = []
        self.blocks = 0
        self.root = Node("", False)
        self.current = None

    def _out(self, data):
        self.handle.write(data)
        self.sha.update(data)
        self.written += len(data)

    def _compress(self, block):
        compressed = zstd.compress(block, self.level)
        return compressed if len(compressed) < BLOCK else block

    def _store(self, block):
        self.jobs.append(self.pool.submit(self._compress, block))
        if len(self.jobs) > 2 * MAX_THREADS:
            self._write_block()

    def _write_block(self):
        compressed = self.jobs.popleft().result()
        if self.blocks % RECORD_ENTRIES == 0:
            self.records.append([self.written] + [0] * RECORD_ENTRIES)
        self.records[-1][1 + self.blocks % RECORD_ENTRIES] = len(compressed) - 1
        self._out(compressed)
        self.blocks += 1

    def _append(self, data):
        self.pending += data
        self.stream += len(data)
        while len(self.pending) >= BLOCK:
            self._store(self.pending[:BLOCK])
            del self.pending[:BLOCK]

    def _directory(self, parts):
        node = self.root
        for part in parts:
            match = next((c for c in node.children if name_key(c.name) == name_key(part)), None)
            if match is None:
                match = Node(part, False)
                node.children.append(match)
            elif match.is_file:
                raise ValueError(f"{part} is a file")
            node = match
        return node

    def add_directory(self, path):
        self._directory([p for p in path.split("/") if p])

    def add_file(self, path, chunks):
        *parents, name = [p for p in path.split("/") if p]
        directory = self._directory(parents)
        if any(name_key(c.name) == name_key(name) for c in directory.children):
            raise ValueError(f"duplicate path {path}")
        node = Node(name, True, offset=self.stream)
        directory.children.append(node)
        for chunk in chunks:
            self._append(chunk)
            node.size += len(chunk)

    def close(self):
        if self.pending:
            self._append(bytes(BLOCK - len(self.pending)))
        while self.jobs:
            self._write_block()
        self.pool.shutdown()
        data_size = self.written
        self._out(bytes(-self.written % 8))
        records_offset = self.written
        self._out(b"".join(RECORD.pack(*r) for r in self.records))
        records_size = self.written - records_offset

        names, name_offsets = bytearray(), {}
        order = []
        queue = [self.root]
        while queue:
            node = queue.pop(0)
            if not node.is_file:
                node.children.sort(key=lambda c: name_key(c.name))
                queue += node.children
            order.append(node)
        for node in order[1:]:
            if node.name not in name_offsets:
                name_offsets[node.name] = len(names)
                encoded = node.name.encode()[:0x7FFF]
                names += bytes([len(encoded)]) if len(encoded) < 0x80 else bytes(
                    [len(encoded) & 0x7F | 0x80, len(encoded) >> 7])
                names += encoded
        names_offset = self.written
        self._out(bytes(names))

        start, next_index = {}, 1
        for node in order:
            if not node.is_file:
                start[id(node)] = next_index
                next_index += len(node.children)
        tree_offset = self.written
        for node in order:
            name = ROOT_NAME if node is self.root else name_offsets[node.name]
            if node.is_file:
                high = (node.offset >> 32 & 0xFFFF) | (node.size >> 16 & 0xFFFF0000)
                self._out(ENTRY.pack(0x80000000 | name, node.offset & 0xFFFFFFFF, node.size & 0xFFFFFFFF, high))
            else:
                self._out(ENTRY.pack(name, start[id(node)], len(node.children), 0))
        tree_size = self.written - tree_offset
        meta = self.written
        sections = [0, data_size, records_offset, records_size, names_offset, len(names), tree_offset, tree_size,
                    meta, 0, meta, 0]
        total = self.written + FOOTER.size
        self.sha.update(FOOTER.pack(*sections, bytes(32), total, VERSION, MAGIC))
        self.handle.write(FOOTER.pack(*sections, self.sha.digest(), total, VERSION, MAGIC))
        self.handle.close()

    def abort(self):
        self.pool.shutdown(cancel_futures=True)
        with contextlib.suppress(OSError):
            self.handle.close()
