"""Read MAME CHD v5 (.chd) DVD images, as written by chdman createdvd."""

from array import array
import binascii
from collections import OrderedDict
from compression import zstd
import lzma
from operator import mul
import os
import struct
import sys
import threading
import zlib

HEADER = struct.Struct(">8sII4I3Q2I20s20s20s")
MAP_HEADER = struct.Struct(">I6sHBBBx")
MAP_ENTRY = struct.Struct(">IQ")
SECTOR = 2048
MAX_SIZE = 16 << 30
MAX_HUNK = 1 << 20
CACHE_BYTES = 4 << 20
HUNK_NONE, HUNK_SELF, HUNK_PARENT = 4, 5, 6
RLE_SMALL, RLE_LARGE, SELF_SAME, SELF_NEXT = 7, 8, 9, 10
DAMAGE = (ValueError, IndexError, TypeError, OverflowError, EOFError, zlib.error, lzma.LZMAError, zstd.ZstdError)


class Bits:
    def __init__(self, data):
        self.text = f"{int.from_bytes(data):0{len(data) * 8}b}" + "0" * 32
        self.end = len(data) * 8
        self.at = 0

    def read(self, count):
        start = self.at
        self.at = start + count
        return int(self.text[start:self.at], 2) if count else 0

    def signed(self, count):
        value = self.read(count)
        return value - (1 << count) if count and value >> count - 1 else value

    def unary(self):
        start = self.at
        self.at = self.text.index("1", start) + 1
        return self.at - start - 1

    def finish(self):
        if self.at > self.end:
            raise ValueError("compressed data is truncated")


def code_table(lengths):
    """Return (index width, [(symbol, code length)]) for MAME's canonical codes, where longer codes sort first."""
    width = max(lengths)
    if not width:
        raise ValueError("empty code table")
    table = []
    for symbol, length in sorted(enumerate(lengths), key=lambda item: -item[1]):
        if length:
            table += [(symbol, length)] * (1 << width - length)
    if len(table) > 1 << width:
        raise ValueError("bad code table")
    return width, table


def decode_symbols(bits, table, count):
    width, entries = table
    text, at = bits.text, bits.at
    out = []
    for _ in range(count):
        symbol, length = entries[int(text[at:at + width], 2)]
        at += length
        out.append(symbol)
    bits.at = at
    bits.finish()
    return out


def map_code_lengths(bits):
    lengths = []
    while len(lengths) < 16:
        value = bits.read(4)
        repeat = 1
        if value == 1:
            value = bits.read(4)
            if value != 1:
                repeat = bits.read(4) + 3
        lengths += [value] * repeat
    if len(lengths) != 16:
        raise ValueError("bad code lengths")
    return lengths


def decode_map(data, hunks, hunk_bytes, first, length_bits, self_bits):
    """Expand a compressed hunk map to 12 bytes per hunk: type, 24-bit length, 48-bit offset, CRC-16."""
    bits = Bits(data)
    width, entries = code_table(map_code_lengths(bits))
    text, at = bits.text, bits.at
    kinds = bytearray()
    kind = 0
    while len(kinds) < hunks:
        symbol, length = entries[int(text[at:at + width], 2)]
        at += length
        if symbol == RLE_SMALL:
            count, length = entries[int(text[at:at + width], 2)]
            at += length
            kinds += bytes([kind]) * (count + 3)
        elif symbol == RLE_LARGE:
            high, length = entries[int(text[at:at + width], 2)]
            at += length
            low, length = entries[int(text[at:at + width], 2)]
            at += length
            kinds += bytes([kind]) * ((high << 4) + low + 19)
        else:
            kind = symbol
            kinds.append(kind)
    if len(kinds) != hunks:
        raise ValueError("bad hunk map")

    raw = bytearray(hunks * MAP_ENTRY.size)
    pack = MAP_ENTRY.pack_into
    offset, previous = first, 0
    packed_bits = length_bits + 16
    for index, kind in enumerate(kinds):
        if kind < HUNK_NONE:
            value = int(text[at:at + packed_bits], 2)
            at += packed_bits
            length = value >> 16
            pack(raw, index * 12, kind << 24 | length, offset << 16 | value & 0xFFFF)
            offset += length
        elif kind == HUNK_NONE:
            pack(raw, index * 12, kind << 24 | hunk_bytes, offset << 16 | int(text[at:at + 16], 2))
            at += 16
            offset += hunk_bytes
        elif kind in (HUNK_SELF, SELF_SAME, SELF_NEXT):
            if kind == HUNK_SELF:
                previous = int(text[at:at + self_bits], 2) if self_bits else 0
                at += self_bits
            elif kind == SELF_NEXT:
                previous += 1
            if previous >= index:
                raise ValueError("bad hunk reference")
            pack(raw, index * 12, HUNK_SELF << 24, previous << 16)
        else:
            raise ValueError("it needs a parent CHD")
    bits.at = at
    bits.finish()
    return raw


def unhuffman(data, size):
    bits = Bits(data)
    small = [bits.read(3)]
    start = bits.read(3) + 1
    small += [0] * (start - 1)
    while len(small) < 24:
        length = bits.read(3)
        if length == 7:
            break
        small.append(length)
    small += [0] * (24 - len(small))
    table = code_table(small)
    lengths, last = [], 0
    while len(lengths) < 256:
        value, = decode_symbols(bits, table, 1)
        if value:
            last = value - 1
            lengths.append(last)
        else:
            count = bits.read(3) + 2
            if count == 9:
                count += bits.read(8)
            lengths += [last] * count
    return bytes(decode_symbols(bits, code_table(lengths[:256]), size))


FIXED = ((), (1,), (-1, 2), (1, -3, 3), (-1, 4, -6, 4))


def flac_residual(bits, block, order):
    wide = bits.read(2)
    if wide > 1:
        raise ValueError("bad FLAC residual")
    param_bits = 4 + wide
    partition_order = bits.read(4)
    out = []
    text = bits.text
    for partition in range(1 << partition_order):
        count = (block >> partition_order) - (0 if partition else order)
        param = bits.read(param_bits)
        if param == (1 << param_bits) - 1:
            raw = bits.read(5)
            out += [bits.signed(raw) for _ in range(count)]
            continue
        at = bits.at
        for _ in range(count):
            one = text.index("1", at)
            value = one - at
            at = one + 1 + param
            if param:
                value = value << param | int(text[one + 1:at], 2)
            out.append(value >> 1 ^ -(value & 1))
        bits.at = at
    return out


def flac_subframe(bits, block, depth):
    kind = bits.read(7)
    wasted = bits.unary() + 1 if bits.read(1) else 0
    depth -= wasted
    if kind == 0:
        out = [bits.signed(depth)] * block
    elif kind == 1:
        out = [bits.signed(depth) for _ in range(block)]
    elif 8 <= kind <= 12 or 32 <= kind <= 63:
        order = kind - 31 if kind >= 32 else kind - 8
        out = [bits.signed(depth) for _ in range(order)]
        if kind >= 32:
            precision = bits.read(4) + 1
            shift = bits.signed(5)
            weights = [bits.signed(precision) for _ in range(order)][::-1]
        else:
            shift, weights = 0, FIXED[order]
        for index, residual in enumerate(flac_residual(bits, block, order)):
            out.append(residual + (sum(map(mul, weights, out[index:])) >> shift))
    else:
        raise ValueError("bad FLAC subframe")
    return [value << wasted for value in out] if wasted else out


def unflac(data, size):
    """Decode headerless 16-bit stereo FLAC frames; the first byte names the sample byte order."""
    bits = Bits(data[1:])
    samples = array("h")
    while len(samples) * 2 < size:
        if bits.read(15) != 0x7FFC:
            raise ValueError("bad FLAC frame")
        bits.read(1)
        block_code, rate_code, channels = bits.read(4), bits.read(4), bits.read(4)
        bits.read(4)
        extra = bits.read(8)
        while extra & 0xC0 == 0xC0:
            bits.read(8)
            extra = extra << 1 & 0xFF
        if block_code == 1:
            block = 192
        elif block_code in (6, 7):
            block = bits.read(8 * (block_code - 5)) + 1
        else:
            block = 576 << block_code - 2 if block_code < 6 else 256 << block_code - 8
        bits.read({12: 8, 13: 16, 14: 16}.get(rate_code, 0))
        bits.read(8)
        if channels not in (1, 8, 9, 10):
            raise ValueError("FLAC data is not stereo")
        first = flac_subframe(bits, block, 17 if channels == 9 else 16)
        second = flac_subframe(bits, block, 17 if channels in (8, 10) else 16)
        if channels == 8:
            second = [left - side for left, side in zip(first, second)]
        elif channels == 9:
            first = [side + right for side, right in zip(first, second)]
        elif channels == 10:
            first = [mid + (side + 1 >> 1) for mid, side in zip(first, second)]
            second = [left - side for left, side in zip(first, second)]
        frame = array("h", bytes(4 * block))
        frame[0::2], frame[1::2] = array("h", first), array("h", second)
        samples += frame
        bits.at = (bits.at + 7 & ~7) + 16
        bits.finish()
    if (sys.byteorder == "big") != (data[:1] == b"B"):
        samples.byteswap()
    return samples.tobytes()


def unlzma(data, size):
    filters = [{"id": lzma.FILTER_LZMA1, "dict_size": max(size, 4096), "lc": 3, "lp": 0, "pb": 2}]
    return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=filters).decompress(data, size)


CODECS = {
    b"lzma": unlzma,
    b"zlib": lambda data, size: zlib.decompressobj(-15).decompress(data, size),
    b"zstd": lambda data, size: zstd.ZstdDecompressor().decompress(data, size),
    b"huff": unhuffman,
    b"flac": unflac,
}


class CHDDisc:
    """Random-access reader over a CHD DVD image, starting at partition_offset."""

    kind = 2
    crc32 = 0

    def __init__(self, path):
        self.path = path
        self.handle = open(path, "rb")
        self.lock = threading.Lock()
        self.cache = OrderedDict()
        header = self._pread(0, HEADER.size)
        (magic, length, version, *codecs, total, map_offset, _, hunk_bytes, unit_bytes,
         _, digest, parent) = HEADER.unpack(header)
        if magic != b"MComprHD":
            raise ValueError(f"{path} is not a CHD")
        if version != 5 or length != HEADER.size:
            raise ValueError(f"{path} is CHD version {version}; only version 5 is supported")
        if any(parent):
            raise ValueError(f"{path} needs a parent CHD")
        if unit_bytes != SECTOR:
            raise ValueError(f"{path} is not a DVD image; make it with chdman createdvd")
        if not codecs[0]:
            raise ValueError(f"{path} is an uncompressed CHD, which is not supported")
        if not 0 < total <= MAX_SIZE or not SECTOR <= hunk_bytes <= MAX_HUNK or hunk_bytes % SECTOR:
            raise ValueError(f"{path} has a bad size")
        self.codecs = [codec.to_bytes(4) for codec in codecs if codec]
        for codec in self.codecs:
            if codec not in CODECS:
                raise ValueError(f"{path} uses unsupported compression {codec.decode('latin-1')}")
        self.digest = digest.hex()
        self.hunk_bytes = hunk_bytes
        self.cache_hunks = max(CACHE_BYTES // hunk_bytes, 1)
        self.total_size = self.size = total
        self.partition_offset = 0
        hunks = -(-total // hunk_bytes)
        map_length, first, map_crc, length_bits, self_bits, _ = MAP_HEADER.unpack(
            self._pread(map_offset, MAP_HEADER.size))
        if length_bits > 24 or self_bits > 32 or map_length > hunks * 8 + 64:
            raise ValueError(f"{path} has a bad hunk map")
        packed = self._pread(map_offset + MAP_HEADER.size, map_length)
        try:
            self.map = decode_map(packed, hunks, hunk_bytes, int.from_bytes(first), length_bits, self_bits)
        except DAMAGE + (struct.error,) as error:
            raise ValueError(f"{path}: cannot read the hunk map: {error}") from error
        if binascii.crc_hqx(self.map, 0xFFFF) != map_crc:
            raise ValueError(f"{path} has a damaged hunk map")

    def _pread(self, offset, length):
        data = os.pread(self.handle.fileno(), length, offset)
        if len(data) != length:
            raise OSError(f"{self.path}: short read at {offset}")
        return data

    def _hunk(self, index):
        head, tail = MAP_ENTRY.unpack_from(self.map, index * MAP_ENTRY.size)
        while head >> 24 == HUNK_SELF:
            index = tail >> 16
            head, tail = MAP_ENTRY.unpack_from(self.map, index * MAP_ENTRY.size)
        hunk = self.cache.get(index)
        if hunk is not None:
            self.cache.move_to_end(index)
            return hunk
        kind = head >> 24
        hunk = self._pread(tail >> 16, head & 0xFFFFFF)
        if kind != HUNK_NONE:
            try:
                hunk = CODECS[self.codecs[kind]](hunk, self.hunk_bytes)
            except DAMAGE as error:
                raise ValueError(f"{self.path}: hunk {index} is damaged: {error}") from error
        if len(hunk) != self.hunk_bytes or binascii.crc_hqx(hunk, 0xFFFF) != tail & 0xFFFF:
            raise ValueError(f"{self.path}: hunk {index} is damaged")
        self.cache[index] = hunk
        if len(self.cache) > self.cache_hunks:
            self.cache.popitem(last=False)
        return hunk

    def read(self, offset, length):
        if offset < 0 or offset + length > self.size:
            raise ValueError("read past the end of the CHD image")
        offset += self.partition_offset
        parts = []
        while length:
            index, within = divmod(offset, self.hunk_bytes)
            count = min(length, self.hunk_bytes - within)
            with self.lock:
                hunk = self._hunk(index)
            parts.append(hunk[within:within + count])
            offset += count
            length -= count
        return b"".join(parts)
