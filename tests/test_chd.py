import hashlib
import random
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chd  # noqa: E402
import library  # noqa: E402
import nlserve  # noqa: E402
from chd_fixture import HUNK, write_chd  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
IMAGE_SIZE = 169984
IMAGE_SHA256 = "8cc03476cb14640d4f273bcefd863e89c15b632b00c66b15204e874a12c8a26b"


class CHDTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "game.chd"

    def test_reads_every_codec_written_by_chdman(self):
        for name in ("lzma", "zlib", "huff", "flac", "zstd", "default"):
            for step in (IMAGE_SIZE, 7777):
                with self.subTest(codec=name, step=step):
                    disc = chd.CHDDisc(FIXTURES / f"{name}.chd")
                    self.assertEqual(disc.size, IMAGE_SIZE)
                    data = b"".join(disc.read(at, min(step, disc.size - at)) for at in range(0, disc.size, step))
                    self.assertEqual(hashlib.sha256(data).hexdigest(), IMAGE_SHA256)

    def test_scan_indexes_chdman_images(self):
        games = library.scan([FIXTURES], library.Metadata(self.folder / "cache", offline=True), lambda _: None)
        self.assertEqual([(g.title_id, g.xbe_title, g.format, g.size) for g in games],
                         [(0x41540001, "Touge R (JPN)", "CHD", IMAGE_SIZE)] * 6)

    def test_reads_past_the_end_are_rejected(self):
        disc = chd.CHDDisc(FIXTURES / "zstd.chd")
        for offset, length in ((IMAGE_SIZE - 1, 2), (-1, 1)):
            with self.assertRaises(ValueError):
                disc.read(offset, length)

    def test_every_flipped_bit_in_a_hunk_is_an_error(self):
        for name in ("lzma", "zlib", "huff", "flac", "zstd"):
            good = (FIXTURES / f"{name}.chd").read_bytes()
            disc = chd.CHDDisc(FIXTURES / f"{name}.chd")
            pick = random.Random(name)
            for index in range(len(disc.map) // 12):
                head, tail = chd.MAP_ENTRY.unpack_from(disc.map, index * 12)
                if head >> 24 == chd.HUNK_SELF:
                    continue
                at = (tail >> 16) + pick.randrange((head & 0xFFFFFF) - 8)
                data = bytearray(good)
                data[at] ^= 1 << pick.randrange(8)
                self.path.write_bytes(data)
                expected = disc.read(index * disc.hunk_bytes, 2048)
                with self.subTest(codec=name, hunk=index, at=at):
                    try:
                        got = chd.CHDDisc(self.path).read(index * disc.hunk_bytes, 2048)
                    except ValueError as error:
                        self.assertIn(f"hunk {index} is damaged", str(error))
                    else:
                        self.assertEqual(got, expected)

    def test_damaged_and_unsupported_files_are_refused(self):
        good = (FIXTURES / "zstd.chd").read_bytes()
        map_offset, = struct.unpack_from(">Q", good, 40)
        cases = {
            "empty": b"",
            "zeros": bytes(500),
            "header only": good[:124],
            "cut": good[:-1],
            "version": good[:12] + struct.pack(">I", 4) + good[16:],
            "codec": good[:16] + b"avhu" + good[20:],
            "uncompressed": good[:16] + bytes(4) + good[20:],
            "cd image": good[:60] + struct.pack(">I", 2448) + good[64:],
            "parent": good[:104] + b"\x01" + good[105:],
            "huge": good[:32] + struct.pack(">Q", 1 << 60) + good[40:],
            "hunk size": good[:56] + struct.pack(">I", 1 << 30) + good[60:],
            "map offset": good[:40] + struct.pack(">Q", len(good) - 4) + good[48:],
            "map length": good[:map_offset] + b"\x7f" + good[map_offset + 1:],
            "map bit": good[:map_offset + 40] + bytes([good[map_offset + 40] ^ 4]) + good[map_offset + 41:],
        }
        for name, data in cases.items():
            with self.subTest(name):
                self.path.write_bytes(data)
                with self.assertRaises((ValueError, OSError)):
                    chd.CHDDisc(self.path)

    def test_scan_skips_a_corrupt_image(self):
        self.path.write_bytes((FIXTURES / "zstd.chd").read_bytes()[:-1])
        events = []
        self.assertEqual(library.scan([self.folder], None, events.append), [])
        self.assertEqual([(e["event"], e["file"]) for e in events], [("image-skipped", "game.chd")])

    def test_damaged_hunk_is_an_io_error_and_the_rest_still_reads(self):
        data = bytes(range(256)) * 48
        write_chd(self.path, data)
        with self.path.open("r+b") as handle:
            handle.seek(124 + HUNK)
            handle.write(b"damage")
        image = chd.CHDDisc(self.path)
        request = lambda offset: struct.pack("<4sIIIQI", b"NLU2", 2, 7, 2048, offset, 0)
        reply, = nlserve.udp_replies({0: image}, request(HUNK))
        self.assertEqual(struct.unpack("<4sIiII", reply), (b"NLU2", 7, 3, 0, 2048))
        status, body, reason = nlserve.handle_request(image, 2, 2048, HUNK, b"")
        self.assertEqual((status, body), (3, b""))
        self.assertIn("hunk 1 is damaged", reason)
        self.assertFalse(image.lock.locked())
        replies = nlserve.udp_replies({0: image}, request(2 * HUNK))
        self.assertEqual(b"".join(r[20:] for r in replies), data[2 * HUNK:2 * HUNK + 2048])

    def test_concurrent_reads(self):
        data = random.Random(1).randbytes(64 * HUNK)
        write_chd(self.path, data)
        disc = chd.CHDDisc(self.path)
        disc.cache_hunks = 2
        wrong = []

        def work(step):
            for i in range(1500):
                at = i * step % 64 * HUNK
                try:
                    if disc.read(at, 512) != data[at:at + 512]:
                        wrong.append(at)
                except Exception as error:
                    wrong.append(error)

        interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-5)
        try:
            threads = [threading.Thread(target=work, args=(step,)) for step in (1, 3, 5, 7)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            sys.setswitchinterval(interval)
        self.assertEqual(wrong, [])
        self.assertEqual(len(disc.cache), 2)


if __name__ == "__main__":
    unittest.main()
