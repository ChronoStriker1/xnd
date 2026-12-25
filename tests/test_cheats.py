import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import cheats  # noqa: E402
import xdvdfs  # noqa: E402


def _bps_varint_encode(value):
    out = bytearray()
    while True:
        x = value & 0x7F
        value >>= 7
        if value == 0:
            out.append(0x80 | x)
            return bytes(out)
        out.append(x)
        value -= 1


def _make_simple_bps(source, target):
    body = bytearray(b"BPS1")
    body += _bps_varint_encode(len(source))
    body += _bps_varint_encode(len(target))
    body += _bps_varint_encode(0)
    # Emit TargetRead for full target
    body += _bps_varint_encode(((len(target) - 1) << 2) | 1)
    body += target
    body += struct.pack("<II", zlib.crc32(source) & 0xFFFFFFFF, zlib.crc32(target) & 0xFFFFFFFF)
    body += struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)
    return bytes(body)


def _make_fake_xbe(payload=b"HELLO WORLD!" + b"\x00" * 100):
    buf = bytearray(0x2000)
    buf[0:4] = b"XBEH"
    base = 0x00010000
    struct.pack_into("<I", buf, 0x104, base)
    struct.pack_into("<II", buf, 0x11C, 1, base + 0x200)
    # 1 section: raw at 0x1000, size len(payload)
    struct.pack_into("<IIIII", buf, 0x200, 0x7, 0x11000, len(payload), 0x1000, len(payload))
    buf[0x1000:0x1000 + len(payload)] = payload
    return bytes(buf)


class CheatsTest(unittest.TestCase):
    def test_ips_normal_and_rle(self):
        src = bytearray(b"0123456789ABCDEF")
        patch = (
            b"PATCH"
            + (2).to_bytes(3, "big") + (3).to_bytes(2, "big") + b"XYZ"
            + (8).to_bytes(3, "big") + (0).to_bytes(2, "big") + (4).to_bytes(2, "big") + b"!"
            + b"EOF"
        )
        self.assertEqual(cheats.apply_ips(bytes(src), patch), b"01XYZ567!!!!CDEF")

    def test_bps_roundtrip(self):
        src = b"The quick brown fox jumps over the lazy dog."
        dst = b"The quick green cat jumps over the lazy dog!"
        patch = _make_simple_bps(src, dst)
        self.assertEqual(cheats.apply_bps(src, patch), dst)
        with self.assertRaises(ValueError):
            cheats.apply_bps(b"wrong source" + src[12:], patch)

    def test_xbe_pattern_patch_and_sha1(self):
        xbe = _make_fake_xbe()
        # Default preserves XBE header untouched (required on softmodded retail XBEs)
        patched = cheats.apply_xbe_patches(xbe, [cheats.XbePatch("pattern", find=b"WORLD", replace=b"XBOX!")])
        self.assertEqual(patched[0x1000:0x100C], b"HELLO XBOX!!")
        self.assertEqual(patched[:0x1000], xbe[:0x1000])

    def test_scan_serialize_and_patched_disc(self):
        xbe = _make_fake_xbe()
        disc = xdvdfs.VirtualDisc([("default.xbe", len(xbe), 0)], lambda off, n: xbe[off:off + n])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "46530006"
            sub.mkdir()
            (sub / "cheats.json").write_text(json.dumps({
                "cheats": [
                    {
                        "name": "Banner Patch",
                        "description": "Replaces WORLD with XBOX!",
                        "xbe_patches": [{"find": "57 4F 52 4C 44", "replace": "58 42 4F 58 21"}],
                        "memory": [{"op": "write32", "addr": "0x00123456", "value": "999"}],
                    }
                ]
            }))
            ips = b"PATCH" + (0x1000).to_bytes(3, "big") + (5).to_bytes(2, "big") + b"HOWDY" + b"EOF"
            (sub / "Greeting.ips").write_bytes(ips)

            found = cheats.scan_cheats([root])
            self.assertIn(0x46530006, found)
            entries = found[0x46530006]
            self.assertEqual(len(entries), 2)

            blob = cheats.serialize_cheats(entries)
            magic, count, rec_sz, op_count = cheats.CHEAT_HEADER.unpack_from(blob, 0)
            self.assertEqual((magic, count, rec_sz, op_count), (b"XCH1", 2, 256, 1))

            # Apply both patches through PatchedDisc
            pdisc = cheats.build_patched_disc(disc, entries, 0b11)
            loc = cheats.locate_default_xbe(disc)
            self.assertIsNotNone(loc)
            xbe_off, xbe_len = loc
            out_xbe = pdisc.read(xbe_off, xbe_len)
            self.assertEqual(out_xbe[0x1000:0x100C], b"HOWDY XBOX!!")
            # Reads spanning boundary before and inside default.xbe work cleanly
            span = pdisc.read(xbe_off - 8, 20)
            self.assertEqual(span[:8], disc.read(xbe_off - 8, 8))
            self.assertEqual(span[8:], out_xbe[:12])

    def test_memory_cheats_are_not_silently_cut(self):
        ops_a = [cheats.MemOp(3, 0x10000 + i * 4, i) for i in range(40)]
        ops_b = [cheats.MemOp(3, 0x20000 + i * 4, i) for i in range(40)]
        entries = [
            cheats.CheatEntry(name="First", memory=ops_a),
            cheats.CheatEntry(name="Second", memory=ops_b),
        ]
        blob = cheats.serialize_cheats(entries)
        magic, count, rec_sz, op_count = cheats.CHEAT_HEADER.unpack_from(blob, 0)
        self.assertEqual((magic, count, rec_sz, op_count), (b"XCH1", 2, 256, 80))
        rec0 = cheats.CHEAT_RECORD.unpack_from(blob, cheats.CHEAT_HEADER.size)
        rec1 = cheats.CHEAT_RECORD.unpack_from(blob, cheats.CHEAT_HEADER.size + cheats.CHEAT_RECORD.size)
        self.assertEqual((rec0[1], rec0[2]), (0, 40))
        self.assertEqual((rec1[1], rec1[2]), (40, 40))

        too_big = cheats.CheatEntry(
            name="Huge",
            memory=[cheats.MemOp(3, 0x10000 + i * 4, i) for i in range(cheats.MAX_MEM_OPS_PER_GAME + 1)],
        )
        with self.assertRaisesRegex(ValueError, "max 64"):
            cheats.serialize_cheats([too_big])

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "53450036.json"
            path.write_text(json.dumps({
                "title_id": "53450036",
                "cheats": [{
                    "name": "Huge",
                    "memory": [{"op": "write32", "addr": hex(0x10000 + i * 4), "value": str(i)} for i in range(65)],
                }],
            }))
            with self.assertRaisesRegex(ValueError, "max 64"):
                cheats._parse_json_file(path)

    def test_unknown_xbe_patch_keys_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "53450036.json"
            path.write_text(json.dumps({
                "title_id": "53450036",
                "cheats": [{
                    "name": "Typo Patch",
                    "xbe_patches": [{"fnd": "90", "rplace": "90"}],
                }],
            }))
            with self.assertRaisesRegex(ValueError, "53450036.json.*Typo Patch"):
                cheats._parse_json_file(path)


if __name__ == "__main__":
    unittest.main()
