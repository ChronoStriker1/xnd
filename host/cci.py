"""Read Cerbios Compressed Image (.cci / CCIM) files without third-party dependencies.

Supports single-part (.cci) and multi-part split (.1.cci, .2.cci, ...) images
with a pure-Python LZ4 block decompressor per the Team-Resurgent libCCI spec.
"""

import array
import bisect
import os
from pathlib import Path
import re
import struct
import sys

CCI_MAGIC = b"CCIM"
CCI_HEADER = struct.Struct("<4sIQQIBBH")
SECTOR = 2048
SPLIT_RE = re.compile(r"^(.*)\.(\d+)$")


def lz4_decompress_block(src, expected_size=SECTOR):
    """Decompress one raw LZ4 block into exactly expected_size bytes."""
    mv = memoryview(src)
    n = len(mv)
    pos = 0
    out = bytearray()
    while pos < n:
        token = mv[pos]
        pos += 1
        lit_len = token >> 4
        if lit_len == 15:
            while True:
                if pos >= n:
                    raise ValueError("truncated LZ4 literal length")
                b = mv[pos]
                pos += 1
                lit_len += b
                if b != 255:
                    break
        if pos + lit_len > n:
            raise ValueError("truncated LZ4 literals")
        out.extend(mv[pos:pos + lit_len])
        pos += lit_len
        if pos >= n:
            break
        if pos + 2 > n:
            raise ValueError("truncated LZ4 match offset")
        offset = mv[pos] | (mv[pos + 1] << 8)
        pos += 2
        if offset == 0 or offset > len(out):
            raise ValueError(f"invalid LZ4 match offset {offset}")
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while True:
                if pos >= n:
                    raise ValueError("truncated LZ4 match length")
                b = mv[pos]
                pos += 1
                match_len += b
                if b != 255:
                    break
        if len(out) + match_len > expected_size:
            raise ValueError("LZ4 output exceeds expected block size")
        start = len(out) - offset
        if offset >= match_len:
            out.extend(out[start:start + match_len])
        else:
            # Overlapping copy (e.g. RLE zero fill): repeat unit slice.
            unit = bytes(out[start:])
            full, rem = divmod(match_len, len(unit))
            out.extend(unit * full)
            if rem:
                out.extend(unit[:rem])
    if len(out) != expected_size:
        raise ValueError(f"LZ4 block decoded to {len(out)} bytes, expected {expected_size}")
    return bytes(out)


def split_parts(path):
    """Return all ordered part paths for a .cci file (handling .1.cci, .2.cci, ...)."""
    path = Path(path)
    m = SPLIT_RE.match(path.stem)
    if not m:
        return [path]
    base = m.group(1)
    siblings = []
    for candidate in path.parent.iterdir():
        if candidate.suffix.lower() != ".cci" or not candidate.is_file():
            continue
        cm = SPLIT_RE.match(candidate.stem)
        if cm and cm.group(1).lower() == base.lower():
            siblings.append((int(cm.group(2)), candidate))
    if not siblings:
        return [path]
    siblings.sort(key=lambda item: item[0])
    return [p for _, p in siblings]


def is_secondary_split(path):
    """True when path is a non-first split part such as game.2.cci (where game.1.cci exists)."""
    path = Path(path)
    m = SPLIT_RE.match(path.stem)
    if not m or int(m.group(2)) <= 1:
        return False
    first = path.with_name(f"{m.group(1)}.1{path.suffix}")
    return first.is_file()


class _CCIPart:
    def __init__(self, path):
        self.path = Path(path)
        self._fd = os.open(self.path, os.O_RDONLY)
        hdr = os.pread(self._fd, CCI_HEADER.size, 0)
        if len(hdr) != CCI_HEADER.size:
            self.close()
            raise ValueError("truncated CCI header")
        magic, hdr_size, uncomp_size, index_off, block_size, version, idx_align, _ = CCI_HEADER.unpack(hdr)
        if magic != CCI_MAGIC:
            self.close()
            raise ValueError("not a CCIM file")
        if hdr_size != 32 or version != 1 or block_size != SECTOR:
            self.close()
            raise ValueError(f"unsupported CCI header (v{version}, block {block_size}, hdr {hdr_size})")
        if uncomp_size % block_size != 0:
            self.close()
            raise ValueError("CCI uncompressed size is not sector-aligned")
        self.uncompressed_size = uncomp_size
        self.sector_count = uncomp_size // block_size
        self.index_offset = index_off
        self.index_alignment = idx_align
        self.block_size = block_size
        idx_bytes = os.pread(self._fd, (self.sector_count + 1) * 4, index_off)
        if len(idx_bytes) != (self.sector_count + 1) * 4:
            self.close()
            raise ValueError("truncated CCI index table")
        self.index = array.array("I")
        self.index.frombytes(idx_bytes)
        if sys.byteorder != "little":
            self.index.byteswap()

    def close(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def __del__(self):
        self.close()

    def read_sector(self, idx):
        entry = self.index[idx]
        nxt = self.index[idx + 1]
        pos = (entry & 0x7FFFFFFF) << self.index_alignment
        end = (nxt & 0x7FFFFFFF) << self.index_alignment
        span = end - pos
        if span <= 0:
            raise ValueError(f"invalid CCI sector length {span}")
        raw = os.pread(self._fd, span, pos)
        if len(raw) != span:
            raise OSError(f"short CCI sector read: {len(raw)} of {span} bytes")
        if entry & 0x80000000:
            pad = raw[0]
            if 1 + pad > span:
                raise ValueError("invalid CCI sector padding")
            return lz4_decompress_block(raw[1:span - pad], self.block_size)
        if span != self.block_size:
            raise ValueError(f"raw CCI sector length {span} != {self.block_size}")
        return raw


class CCIDisc:
    """Random-access reader over a single-part or split Cerbios .cci image."""

    kind = 3
    crc32 = 0

    def __init__(self, path, partition_offset=0):
        self.path = Path(path)
        self.parts = [_CCIPart(p) for p in split_parts(self.path)]
        self._part_starts = []
        total_sectors = 0
        for part in self.parts:
            self._part_starts.append(total_sectors)
            total_sectors += part.sector_count
        self.total_size = total_sectors * SECTOR
        self.partition_offset = partition_offset
        self.size = self.total_size - partition_offset
        self._cache = {}
        self._cache_order = []
        self._cache_max = 128

    def close(self):
        for part in self.parts:
            part.close()

    def _read_sector(self, logical_sector):
        cached = self._cache.get(logical_sector)
        if cached is not None:
            return cached
        pidx = bisect.bisect_right(self._part_starts, logical_sector) - 1
        if pidx < 0:
            raise ValueError("sector out of range")
        part = self.parts[pidx]
        local = logical_sector - self._part_starts[pidx]
        data = part.read_sector(local)
        if len(self._cache_order) >= self._cache_max:
            evict = self._cache_order.pop(0)
            self._cache.pop(evict, None)
        self._cache[logical_sector] = data
        self._cache_order.append(logical_sector)
        return data

    def read_raw(self, offset, length):
        if offset < 0 or offset + length > self.total_size:
            raise ValueError("read past end of CCI image")
        out = bytearray(length)
        done = 0
        while done < length:
            cur = offset + done
            sec = cur // SECTOR
            in_sec = cur % SECTOR
            take = min(SECTOR - in_sec, length - done)
            data = self._read_sector(sec)
            out[done:done + take] = data[in_sec:in_sec + take]
            done += take
        return bytes(out)

    def read(self, offset, length):
        if offset < 0 or offset + length > self.size:
            raise ValueError("read past end of CCI game partition")
        return self.read_raw(self.partition_offset + offset, length)
