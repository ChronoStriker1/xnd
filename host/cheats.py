"""XBE patching (IPS, BPS, JSON hex/offset) and live memory cheat catalog for XND."""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import struct
import zlib

CHEATS_MAGIC = b"XCH1"
CHEAT_HEADER = struct.Struct("<4sIII")
CHEAT_RECORD = struct.Struct("<IHH64s184s")
CHEAT_OP = struct.Struct("<B3xIII")

FLAG_XBE = 1
FLAG_MEM = 2

MAX_CHEATS_PER_GAME = 32
MAX_MEM_OPS_PER_GAME = 64

MEM_OPS = {
    "write8": 1,
    "write16": 2,
    "write32": 3,
    "if_eq32": 4,
    "if_ne32": 5,
    "if_lt32": 6,
    "if_gt32": 7,
    "ptr_load": 8,
    "ptr_write8": 9,
    "ptr_write16": 10,
    "ptr_write32": 11,
}

TITLE_ID_RE = re.compile(r"^([0-9a-fA-F]{8})(?:[\s_\-]+(.*))?$")


@dataclass
class MemOp:
    op: int
    addr: int
    value: int
    extra: int = 0


@dataclass
class XbePatch:
    kind: str  # "ips", "bps", "offset", "pattern"
    offset: int = 0
    find: bytes = b""
    replace: bytes = b""
    raw: bytes = b""


@dataclass
class CheatEntry:
    name: str
    description: str = ""
    xbe_patches: list = field(default_factory=list)
    memory: list = field(default_factory=list)

    @property
    def flags(self):
        return (FLAG_XBE if self.xbe_patches else 0) | (FLAG_MEM if self.memory else 0)


def _parse_int(value):
    if isinstance(value, int):
        return value
    return int(str(value).strip(), 0)


def _parse_hex(text):
    cleaned = re.sub(r"[\s,_:-]+", "", str(text))
    if len(cleaned) % 2 != 0:
        raise ValueError(f"odd hex length: {text!r}")
    return bytes.fromhex(cleaned)


def apply_ips(source, patch):
    """Apply a standard IPS binary patch to source bytes."""
    if len(patch) < 8 or patch[:5] != b"PATCH":
        raise ValueError("not an IPS patch")
    out = bytearray(source)
    pos = 5
    end = len(patch)
    while pos + 3 <= end:
        if patch[pos:pos + 3] == b"EOF":
            pos += 3
            if pos + 3 == end:
                trunc = int.from_bytes(patch[pos:pos + 3], "big")
                del out[trunc:]
            return bytes(out)
        if pos + 5 > end:
            raise ValueError("truncated IPS record")
        offset = int.from_bytes(patch[pos:pos + 3], "big")
        size = int.from_bytes(patch[pos + 3:pos + 5], "big")
        pos += 5
        if size == 0:
            if pos + 3 > end:
                raise ValueError("truncated IPS RLE record")
            rle_len = int.from_bytes(patch[pos:pos + 2], "big")
            byte = patch[pos + 2]
            pos += 3
            if offset + rle_len > len(out):
                out.extend(b"\x00" * (offset + rle_len - len(out)))
            out[offset:offset + rle_len] = bytes([byte]) * rle_len
        else:
            if pos + size > end:
                raise ValueError("truncated IPS payload")
            if offset + size > len(out):
                out.extend(b"\x00" * (offset + size - len(out)))
            out[offset:offset + size] = patch[pos:pos + size]
            pos += size
    raise ValueError("IPS patch missing EOF marker")


def _bps_varint(data, pos):
    value = 0
    shift = 1
    while True:
        if pos >= len(data):
            raise ValueError("truncated BPS varint")
        x = data[pos]
        pos += 1
        value += (x & 0x7F) * shift
        if x & 0x80:
            return value, pos
        shift <<= 7
        value += shift


def apply_bps(source, patch):
    """Apply a standard BPS binary patch to source bytes, verifying CRC-32."""
    if len(patch) < 16 or patch[:4] != b"BPS1":
        raise ValueError("not a BPS patch")
    src_crc, dst_crc, patch_crc = struct.unpack_from("<III", patch, len(patch) - 12)
    if (zlib.crc32(patch[:-4]) & 0xFFFFFFFF) != patch_crc:
        raise ValueError("BPS patch CRC-32 mismatch")
    if (zlib.crc32(source) & 0xFFFFFFFF) != src_crc:
        raise ValueError("BPS source CRC-32 mismatch")
    pos = 4
    src_size, pos = _bps_varint(patch, pos)
    if src_size != len(source):
        raise ValueError(f"BPS source size mismatch ({len(source)} != {src_size})")
    dst_size, pos = _bps_varint(patch, pos)
    meta_size, pos = _bps_varint(patch, pos)
    pos += meta_size
    body_end = len(patch) - 12
    out = bytearray()
    src_rel = 0
    dst_rel = 0
    while pos < body_end:
        data, pos = _bps_varint(patch, pos)
        action = data & 3
        length = (data >> 2) + 1
        if action == 0:  # SourceRead
            start = len(out)
            out.extend(source[start:start + length])
        elif action == 1:  # TargetRead
            out.extend(patch[pos:pos + length])
            pos += length
        elif action == 2:  # SourceCopy
            delta, pos = _bps_varint(patch, pos)
            src_rel += -(delta >> 1) if (delta & 1) else (delta >> 1)
            out.extend(source[src_rel:src_rel + length])
            src_rel += length
        else:  # TargetCopy
            delta, pos = _bps_varint(patch, pos)
            dst_rel += -(delta >> 1) if (delta & 1) else (delta >> 1)
            for _ in range(length):
                out.append(out[dst_rel])
                dst_rel += 1
    if len(out) != dst_size:
        raise ValueError(f"BPS output size mismatch ({len(out)} != {dst_size})")
    if (zlib.crc32(out) & 0xFFFFFFFF) != dst_crc:
        raise ValueError("BPS target CRC-32 mismatch")
    return bytes(out)


def recompute_xbe_section_hashes(xbe_bytes):
    """Update SHA-1 section digests in an XBE header after patching section data."""
    if len(xbe_bytes) < 0x180 or xbe_bytes[:4] != b"XBEH":
        return xbe_bytes
    out = bytearray(xbe_bytes)
    base, = struct.unpack_from("<I", out, 0x104)
    n_sec, sec_addr = struct.unpack_from("<II", out, 0x11C)
    sec_off = sec_addr - base
    if sec_off < 0 or sec_off + n_sec * 56 > len(out):
        return bytes(out)
    for i in range(n_sec):
        so = sec_off + i * 56
        _, _, _, raddr, rsize = struct.unpack_from("<IIIII", out, so)
        if rsize == 0 or raddr + rsize > len(out):
            continue
        digest = hashlib.sha1(struct.pack("<I", rsize) + bytes(out[raddr:raddr + rsize])).digest()
        out[so + 36:so + 56] = digest
    return bytes(out)


def apply_xbe_patches(xbe_bytes, patches, recompute_hashes=False):
    """Apply a sequence of XbePatch objects to default.xbe.

    Leaves the XBE header and its RSA signature untouched by default, matching
    standard Xbox softmod/BIOS patching (NKPatcher skips section SHA-1 checks
    while mutating the signed header breaks header checks on XDK 5849+ titles).
    """
    data = bytes(xbe_bytes)
    for patch in patches:
        if patch.kind == "ips":
            data = apply_ips(data, patch.raw)
        elif patch.kind == "bps":
            data = apply_bps(data, patch.raw)
        elif patch.kind == "offset":
            if patch.offset < 0 or patch.offset + len(patch.replace) > len(data):
                raise ValueError(f"offset patch out of range: 0x{patch.offset:x}")
            buf = bytearray(data)
            buf[patch.offset:patch.offset + len(patch.replace)] = patch.replace
            data = bytes(buf)
        elif patch.kind == "pattern":
            if not patch.find or len(patch.find) != len(patch.replace):
                raise ValueError("pattern patch find/replace length mismatch")
            idx = data.find(patch.find)
            if idx < 0:
                raise ValueError(f"pattern not found in XBE: {patch.find.hex()}")
            buf = bytearray(data)
            buf[idx:idx + len(patch.replace)] = patch.replace
            data = bytes(buf)
        else:
            raise ValueError(f"unknown patch kind: {patch.kind}")
    return recompute_xbe_section_hashes(data) if recompute_hashes else data


def _parse_json_file(path, folder_title_id=None):
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name}: cheat pack must be a JSON object")
    tid_str = raw.get("title_id")
    if tid_str is not None:
        title_id = int(str(tid_str).strip(), 16)
    elif folder_title_id is not None:
        title_id = folder_title_id
    else:
        m = TITLE_ID_RE.match(path.stem)
        if not m:
            raise ValueError(f"{path.name}: missing title_id")
        title_id = int(m.group(1), 16)

    raw_cheats = raw.get("cheats", [])
    if not isinstance(raw_cheats, list):
        raise ValueError(f"{path.name}: 'cheats' must be a list")
    entries = []
    for item in raw_cheats:
        if not isinstance(item, dict):
            raise ValueError(f"{path.name}: each cheat must be an object")
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        desc = str(item.get("description", "")).strip()
        raw_xbe = item.get("xbe_patches", [])
        if not isinstance(raw_xbe, list):
            raise ValueError(f"{path.name}: 'xbe_patches' must be a list")
        xbe_patches = []
        for p in raw_xbe:
            if not isinstance(p, dict):
                raise ValueError(f"{path.name}: each xbe_patch must be an object")
            if "find" in p and "replace" in p:
                xbe_patches.append(XbePatch("pattern", find=_parse_hex(p["find"]), replace=_parse_hex(p["replace"])))
            elif "offset" in p and ("bytes" in p or "replace" in p):
                rep = _parse_hex(p.get("bytes", p.get("replace")))
                xbe_patches.append(XbePatch("offset", offset=_parse_int(p["offset"]), replace=rep))
            elif "ips" in p:
                xbe_patches.append(XbePatch("ips", raw=(path.parent / str(p["ips"])).read_bytes()))
            elif "bps" in p:
                xbe_patches.append(XbePatch("bps", raw=(path.parent / str(p["bps"])).read_bytes()))
        raw_mem = item.get("memory", [])
        if not isinstance(raw_mem, list):
            raise ValueError(f"{path.name}: 'memory' must be a list")
        mem_ops = []
        for m in raw_mem:
            if not isinstance(m, dict):
                raise ValueError(f"{path.name}: each memory op must be an object")
            op_name = str(m.get("op", "")).strip().lower()
            if op_name not in MEM_OPS:
                raise ValueError(f"{path.name}: unknown memory op {op_name!r}")
            mem_ops.append(MemOp(
                op=MEM_OPS[op_name],
                addr=_parse_int(m.get("addr", 0)) & 0xFFFFFFFF,
                value=_parse_int(m.get("value", 0)) & 0xFFFFFFFF,
                extra=_parse_int(m.get("offset", m.get("extra", 0))) & 0xFFFFFFFF,
            ))
        if len(mem_ops) > MAX_MEM_OPS_PER_GAME:
            raise ValueError(f"{path.name}: cheat {name!r} has {len(mem_ops)} memory ops (max {MAX_MEM_OPS_PER_GAME})")
        if xbe_patches or mem_ops:
            entries.append(CheatEntry(name=name, description=desc, xbe_patches=xbe_patches, memory=mem_ops))
    return title_id, entries


def scan_cheats(folders, log=None):
    """Scan cheat folders and return {title_id: [CheatEntry, ...]}."""
    by_title = {}
    for root in folders:
        root = Path(root)
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            if ext not in (".json", ".ips", ".bps"):
                continue
            parent_match = TITLE_ID_RE.match(path.parent.name) if path.parent != root else None
            folder_tid = int(parent_match.group(1), 16) if parent_match else None
            try:
                if ext == ".json":
                    tid, entries = _parse_json_file(path, folder_tid)
                else:
                    stem_match = TITLE_ID_RE.match(path.stem)
                    if stem_match:
                        tid = int(stem_match.group(1), 16)
                        name = (stem_match.group(2) or path.stem).strip()
                    elif folder_tid is not None:
                        tid = folder_tid
                        name = path.stem.strip()
                    else:
                        continue
                    kind = "ips" if ext == ".ips" else "bps"
                    entries = [CheatEntry(
                        name=name,
                        description=f"{kind.upper()} patch for default.xbe ({path.name})",
                        xbe_patches=[XbePatch(kind=kind, raw=path.read_bytes())],
                    )]
            except Exception as err:
                if log:
                    log({"event": "cheat-error", "file": str(path), "error": str(err)})
                continue
            bucket = by_title.setdefault(tid, [])
            for entry in entries:
                if len(bucket) < MAX_CHEATS_PER_GAME:
                    bucket.append(entry)
    return by_title


def serialize_cheats(entries):
    """Pack a game's CheatEntry list into the binary XCH1 catalog blob for the Xbox."""
    entries = list(entries)[:MAX_CHEATS_PER_GAME]
    ops = []
    records = []
    for entry in entries:
        if len(entry.memory) > MAX_MEM_OPS_PER_GAME:
            raise ValueError(f"cheat {entry.name!r} has {len(entry.memory)} memory ops (max {MAX_MEM_OPS_PER_GAME})")
        start = len(ops)
        for op in entry.memory:
            ops.append(CHEAT_OP.pack(op.op, op.addr, op.value, op.extra))
        name_b = entry.name.encode("utf-8", "replace")[:63].ljust(64, b"\x00")
        desc_b = entry.description.encode("utf-8", "replace")[:183].ljust(184, b"\x00")
        records.append(CHEAT_RECORD.pack(entry.flags, start, len(entry.memory), name_b, desc_b))
    header = CHEAT_HEADER.pack(CHEATS_MAGIC, len(entries), CHEAT_RECORD.size, len(ops))
    return header + b"".join(records) + b"".join(ops)


def locate_default_xbe(disc):
    """Return (byte_offset, byte_length) of default.xbe inside a disc image, or None."""
    import xdvdfs
    for rel, sector, size, is_dir in xdvdfs.walk(disc.read, 0):
        if not is_dir and rel.lower() == "default.xbe":
            return sector * xdvdfs.SECTOR, size
    return None


class PatchedDisc:
    """Read-only disc overlay that serves patched default.xbe bytes in RAM."""

    def __init__(self, base_disc, xbe_offset, patched_xbe):
        self.base = base_disc
        self.xbe_offset = xbe_offset
        self.patched_xbe = patched_xbe
        self.xbe_end = xbe_offset + len(patched_xbe)
        self.size = base_disc.size
        self.kind = getattr(base_disc, "kind", 2)
        self.crc32 = 0

    def read(self, offset, length):
        end = offset + length
        if end <= self.xbe_offset or offset >= self.xbe_end:
            return self.base.read(offset, length)
        parts = []
        if offset < self.xbe_offset:
            parts.append(self.base.read(offset, self.xbe_offset - offset))
        ov_start = max(offset, self.xbe_offset)
        ov_end = min(end, self.xbe_end)
        parts.append(self.patched_xbe[ov_start - self.xbe_offset:ov_end - self.xbe_offset])
        if end > self.xbe_end:
            parts.append(self.base.read(self.xbe_end, end - self.xbe_end))
        return b"".join(parts)


def build_patched_disc(base_disc, entries, mask):
    """Return a PatchedDisc applying all XBE patches selected by mask, or base_disc if none."""
    patches = []
    for bit, entry in enumerate(entries[:MAX_CHEATS_PER_GAME]):
        if (mask & (1 << bit)) and entry.xbe_patches:
            patches.extend(entry.xbe_patches)
    if not patches:
        return base_disc
    loc = locate_default_xbe(base_disc)
    if loc is None:
        raise ValueError("default.xbe not found in disc image")
    xbe_offset, xbe_size = loc
    orig = base_disc.read(xbe_offset, xbe_size)
    patched = apply_xbe_patches(orig, patches)
    if len(patched) != xbe_size:
        raise ValueError(f"patched default.xbe changed size ({len(patched)} != {xbe_size})")
    return PatchedDisc(base_disc, xbe_offset, patched)
