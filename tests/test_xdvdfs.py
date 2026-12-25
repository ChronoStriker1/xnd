import hashlib
import itertools
import os
import random
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import xdvdfs  # noqa: E402
import zar_convert  # noqa: E402
from test_library import fake_xiso  # noqa: E402
from zar_fixture import content  # noqa: E402


def lookup(read, path):
    """Find a path the way the kernel does: a binary search on upper-cased names in each directory tree."""
    volume = read(32 * 2048, 2048)
    sector, size = struct.unpack_from("<II", volume, 0x14)
    for part in path.split("/"):
        table = read(sector * 2048, size)
        node = 0
        while True:
            left, right, start, length, attributes, n = xdvdfs.ENTRY.unpack_from(table, node * 4)
            name = table[node * 4 + 14:node * 4 + 14 + n].decode("latin-1")
            if name.upper() == part.upper():
                sector, size = start, length
                break
            node = left if part.upper() < name.upper() else right
            if node == 0:
                return None
    return sector, size


class VirtualDiscTest(unittest.TestCase):
    def setUp(self):
        self.source = bytes(range(256)) * 1000
        names = ["default.xbe", "Media/Intro.bik", "media/a.txt", "Zeta.bin"] + [f"many/f{i:03}.dat" for i in range(150)]
        self.files = [(n, 3000 + i, i * 100) for i, n in enumerate(names)] + [("empty.dat", 0, 0)]
        self.disc = xdvdfs.VirtualDisc(self.files, lambda at, n: self.source[at:at + n])

    def test_every_file_is_found_by_kernel_style_lookup_with_its_bytes(self):
        for path, size, source in self.files:
            found = lookup(self.disc.read, path)
            self.assertIsNotNone(found, path)
            sector, length = found
            self.assertEqual(length, size)
            self.assertEqual(self.disc.read(sector * 2048, size), self.source[source:source + size])

    def test_walk_lists_files_and_directories(self):
        entries = {p.upper(): d for p, _, _, d in xdvdfs.walk(self.disc.read)}
        self.assertTrue(entries["MEDIA"])
        self.assertTrue(entries["MANY"])
        self.assertFalse(entries["MANY/F149.DAT"])
        self.assertEqual(len([d for d in entries.values() if not d]), len(self.files))

    def test_large_directory_entries_never_cross_sectors(self):
        sector, size = lookup(self.disc.read, "many")
        self.assertGreater(size, 2048)
        table = self.disc.read(sector * 2048, size)
        offsets = []
        nodes = [0]
        while nodes:
            node = nodes.pop()
            left, right, _, _, _, n = xdvdfs.ENTRY.unpack_from(table, node * 4)
            offsets.append((node * 4, 14 + n))
            nodes += [c for c in (left, right) if c]
        for at, length in offsets:
            self.assertEqual(at // 2048, (at + length - 1) // 2048)

    def test_reads_past_end_are_rejected(self):
        with self.assertRaises(ValueError):
            self.disc.read(self.disc.size - 1, 2)

    def test_empty_directories_are_preserved(self):
        import library
        import zarchive

        disc = xdvdfs.VirtualDisc(
            [("default.xbe", 16, 0)],
            lambda at, n: b"\x00" * n,
            directories=["media", "media/sounds", "empty_top/nested_empty"],
        )
        walked = {p.upper(): (s, sz, d) for p, s, sz, d in xdvdfs.walk(disc.read)}
        self.assertEqual(walked["MEDIA/SOUNDS"], (0, 0, True))
        self.assertEqual(walked["EMPTY_TOP/NESTED_EMPTY"], (0, 0, True))
        self.assertTrue(walked["EMPTY_TOP"][2])
        self.assertEqual(lookup(disc.read, "media/sounds"), (0, 0))
        self.assertEqual(lookup(disc.read, "empty_top/nested_empty"), (0, 0))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            zar_path = root / "mvc2.zar"
            writer = zarchive.ZArchiveWriter(zar_path)
            writer.add_directory("media/sounds")
            writer.add_file("default.xbe", [b"XBEH" + b"\x00" * 60])
            writer.close()
            adisc = library.ArchiveDisc(zar_path)
            self.assertEqual(lookup(adisc.read, "media/sounds"), (0, 0))

            game_dir = root / "extracted"
            (game_dir / "media" / "sounds").mkdir(parents=True)
            (game_dir / "default.xbe").write_bytes(b"XBEH" + b"\x00" * 60)
            fdisc = library.FolderDisc(game_dir)
            try:
                self.assertEqual(lookup(fdisc.read, "media/sounds"), (0, 0))
            finally:
                fdisc.close()

    def test_listing_directories_keeps_tables_in_file_order(self):
        disc = xdvdfs.VirtualDisc([("b/x", 1, 0), ("a/y", 1, 1)], lambda at, n: bytes(n),
                                  directories=["a", "b", "c"])
        self.assertEqual(lookup(disc.read, "b"), (34, 2048))
        self.assertEqual(lookup(disc.read, "a"), (35, 2048))
        self.assertEqual(lookup(disc.read, "c"), (0, 0))
        self.assertEqual(lookup(disc.read, "b/x"), (36, 1))


def disc_image(files):
    data = b"".join(body for _, body in files)
    layout, at = [], 0
    for path, body in files:
        layout.append((path, len(body), at))
        at += len(body)
    disc = xdvdfs.VirtualDisc(layout, lambda start, n: data[start:start + n])
    return disc.read(0, disc.size)


class ConvertTest(unittest.TestCase):
    def assert_convert_fails(self, folder, before):
        for name, data in before.items():
            (folder / name).write_bytes(data)
        with self.assertRaises(OSError):
            zar_convert.convert(folder / "game.iso", folder / "game.zar", log=lambda *_: None)
        self.assertEqual({p.name for p in folder.iterdir()}, before.keys())
        self.assertEqual({name: (folder / name).read_bytes() for name in before}, before)

    def test_truncated_image_leaves_no_archive(self):
        data = disc_image([("default.xbe", b"XBEH" * 1000), ("data/a.bin", b"a" * 300000), ("data/z.bin", b"z" * 700000)])
        with tempfile.TemporaryDirectory() as folder:
            self.assert_convert_fails(Path(folder), {"game.iso": data[:-400000]})
            self.assert_convert_fails(Path(folder), {"game.iso": data[:-400000], "game.zar": b"older archive"})

    def test_compression_failure_leaves_no_archive_and_no_threads(self):
        calls = itertools.count(1)

        def compress(block, level):
            if next(calls) == 20:
                raise OSError("compression failed")
            return b""

        before, after = threading.enumerate(), None
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(zar_convert.zarchive.zstd, "compress", compress):
            image = Path(folder) / "game.iso"
            image.write_bytes(disc_image([("a.bin", b"a" * 5000000)]))
            try:
                zar_convert.convert(image, Path(folder) / "game.zar", log=lambda *_: None)
            except OSError as error:
                after, message = threading.enumerate(), str(error)
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["game.iso"])
        self.assertEqual(after, before)
        self.assertEqual(message, "compression failed")

    def test_archive_matches_known_good_hash(self):
        data = disc_image([
            ("default.xbe", random.Random(1).randbytes(70000)),
            ("data/repeat.bin", random.Random(3).randbytes(1000) * 700),
            ("data/zeros.bin", bytes(300001)),
            ("data/noise.bin", random.Random(2).randbytes(700000)),
            ("empty.dat", b""),
        ])
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.zar"
            image.write_bytes(data)
            zar_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),
                             "4045943a365a2441413a1a014e6a8751976f0c65b1d860ad0483546a0d42fb68")

    @unittest.skipUnless(os.path.exists("/dev/full"), "needs /dev/full")
    def test_full_disk_leaves_no_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            for size in (3, 2000000):
                with self.subTest(size=size):
                    os.symlink("/dev/full", Path(folder) / "game.zar.part")
                    self.assert_convert_fails(Path(folder), {"game.iso": disc_image([("a.bin", b"a" * size)])})

    def test_failed_flush_leaves_no_archive(self):
        with (tempfile.TemporaryDirectory() as folder,
              mock.patch.object(zar_convert.os, "fsync", side_effect=OSError("flush failed"))):
            self.assert_convert_fails(Path(folder), {"game.iso": disc_image([("a.bin", b"abc")]),
                                                     "game.zar": b"older archive"})

    def test_second_conversion_of_the_same_game_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.zar"
            image.write_bytes(disc_image([("a.bin", b"a" * 300000)]))
            with zar_convert.partial_file(archive) as partial:
                zar_convert.write_archive(image, partial)
                with self.assertRaisesRegex(OSError, "game.zar is already being converted"):
                    zar_convert.convert(image, archive, log=lambda *_: None)
                self.assertEqual(zar_convert.verify(image, partial), 1)
            self.assertEqual(zar_convert.verify(image, archive), 1)
            self.assertEqual({p.name for p in Path(folder).iterdir()}, {"game.iso", "game.zar"})

    def test_conversion_that_finishes_before_the_lock_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.zar"
            image.write_bytes(disc_image([("a.bin", b"a" * 300000)]))
            partial = Path(folder) / "game.zar.part"

            def finish_first(*_):
                partial.write_bytes(b"finished archive")
                partial.rename(archive)

            with mock.patch.object(zar_convert.fcntl, "flock", finish_first):
                with self.assertRaisesRegex(OSError, "game.zar is already being converted"):
                    zar_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual(archive.read_bytes(), b"finished archive")

    def test_convert_and_verify_xiso(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "game.iso"
            image.write_bytes(fake_xiso(0x41540001, "Touge R (JPN)", 7))
            archive = Path(folder) / "game.zar"
            zar_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual(zar_convert.verify(image, archive), 1)

    def test_verify_catches_every_difference(self):
        big = bytearray(content("data/big.bin", 2500000))
        original = [("default.xbe", b"XBEH"), ("data/big.bin", bytes(big)), ("data/c.bin", b"abc")]
        big[2499999] ^= 1
        cases = {
            "DATA/BIG.BIN differs": [("default.xbe", b"XBEH"), ("data/big.bin", bytes(big)), ("data/c.bin", b"abc")],
            "DATA/C.BIN differs": [("default.xbe", b"XBEH"), original[1], ("data/c.bin", b"abcd")],
            "file lists differ: ['DATA/C.BIN']": original[:2],
            "file lists differ: ['DATA/D.BIN']": original + [("data/d.bin", b"")],
        }
        with tempfile.TemporaryDirectory() as folder:
            image, other = Path(folder) / "game.iso", Path(folder) / "other.iso"
            archive = Path(folder) / "other.zar"
            image.write_bytes(disc_image(original))
            zar_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual(zar_convert.verify(image, archive), 3)
            for message, files in cases.items():
                with self.subTest(message):
                    other.write_bytes(disc_image(files))
                    zar_convert.convert(other, archive, log=lambda *_: None)
                    with self.assertRaises(ValueError) as caught:
                        zar_convert.verify(image, archive)
                    self.assertEqual(str(caught.exception), message)

    def test_verify_catches_one_flipped_bit_in_the_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.zar"
            image.write_bytes(disc_image([("noise.bin", content("noise.bin", 300000))]))
            zar_convert.convert(image, archive, log=lambda *_: None)
            data = bytearray(archive.read_bytes())
            data[150000] ^= 1
            archive.write_bytes(data)
            with self.assertRaises(ValueError) as caught:
                zar_convert.verify(image, archive)
            self.assertEqual(str(caught.exception), "NOISE.BIN differs")

    def test_convert_keeps_empty_directories(self):
        source = xdvdfs.VirtualDisc([("default.xbe", 5, 0), ("media/a.txt", 3, 5)],
                                    lambda at, n: b"XBEH!abc"[at:at + n],
                                    directories=["empty", "media/sounds", "one/two/three"])
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.zar"
            image.write_bytes(source.read(0, source.size))
            zar_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual(zar_convert.verify(image, archive), 2)
            disc = zar_convert.virtual_disc(zar_convert.zarchive.ZArchiveReader(archive))
            for path in ("empty", "media/sounds", "one/two/three"):
                self.assertEqual(lookup(disc.read, path), (0, 0))


if __name__ == "__main__":
    unittest.main()
