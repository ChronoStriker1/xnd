import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import xdvdfs  # noqa: E402
import chd_convert  # noqa: E402
from chd_fixture import content, fake_chdman, write_chd  # noqa: E402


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
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.image, self.archive = self.folder / "game.iso", self.folder / "game.chd"
        patch = mock.patch.object(chd_convert.subprocess, "run", fake_chdman)
        patch.start()
        self.addCleanup(patch.stop)

    def convert(self):
        chd_convert.convert(self.image, self.archive, log=lambda *_: None)

    def assert_convert_fails(self, before, message, error=OSError):
        for old in (None, b"older archive"):
            files = {"game.iso": before} | ({"game.chd": old} if old else {})
            for name, data in files.items():
                (self.folder / name).write_bytes(data)
            with self.subTest(old=old), self.assertRaisesRegex(error, message):
                self.convert()
            self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, files)

    def test_truncated_image_leaves_no_archive(self):
        data = disc_image([("default.xbe", b"XBEH" * 1000), ("data/a.bin", b"a" * 300000), ("data/z.bin", b"z" * 700000)])
        self.assert_convert_fails(data[:-400000 // 2048 * 2048], "game.iso is truncated")

    def test_chdman_failure_leaves_no_archive(self):
        failed = subprocess.CompletedProcess([], 1, stderr="Compressing, 1.0%\rError writing\nFatal error occurred: 1\n")
        with mock.patch.object(chd_convert.subprocess, "run", return_value=failed):
            self.assert_convert_fails(disc_image([("a.bin", b"abc")]), "chdman failed: .*Error writing")

    def test_missing_chdman_leaves_no_archive(self):
        with mock.patch.object(chd_convert.subprocess, "run", side_effect=FileNotFoundError(2, "missing", "chdman")):
            self.assert_convert_fails(disc_image([("a.bin", b"abc")]), "chdman")

    def test_wrong_output_leaves_no_archive(self):
        def other_chdman(command, **_):
            data = bytearray(self.image.read_bytes())
            data[-2048] ^= 1
            write_chd(Path(command[command.index("-o") + 1]), bytes(data))
            return subprocess.CompletedProcess(command, 0, stderr="")

        with mock.patch.object(chd_convert.subprocess, "run", other_chdman):
            self.assert_convert_fails(disc_image([("a.bin", b"abc")]), "game.iso differs from its CHD", ValueError)

    def test_failed_flush_leaves_no_archive(self):
        with mock.patch.object(chd_convert.os, "fsync", side_effect=OSError("flush failed")):
            self.assert_convert_fails(disc_image([("a.bin", b"abc")]), "flush failed")

    def test_image_that_is_not_a_game_is_refused(self):
        self.assert_convert_fails(bytes(40 * 2048), "no XDVDFS game partition", ValueError)

    def test_second_conversion_of_the_same_game_is_refused(self):
        data = disc_image([("a.bin", b"a" * 300000)])
        self.image.write_bytes(data)
        with chd_convert.partial_file(self.archive) as partial:
            chd_convert.write_archive(self.image, partial)
            with self.assertRaisesRegex(OSError, "game.chd is already being converted"):
                self.convert()
            self.assertEqual(chd_convert.verify(self.image, partial), len(data))
        self.assertEqual(chd_convert.verify(self.image, self.archive), len(data))
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"game.iso", "game.chd"})

    def test_conversion_that_finishes_before_the_lock_is_not_overwritten(self):
        self.image.write_bytes(disc_image([("a.bin", b"a" * 300000)]))
        partial = self.folder / "game.chd.part"

        def finish_first(*_):
            partial.write_bytes(b"finished archive")
            partial.rename(self.archive)

        with mock.patch.object(chd_convert.fcntl, "flock", finish_first):
            with self.assertRaisesRegex(OSError, "game.chd is already being converted"):
                self.convert()
        self.assertEqual(self.archive.read_bytes(), b"finished archive")

    def test_verify_catches_every_difference(self):
        data = disc_image([("default.xbe", b"XBEH"), ("data/big.bin", content("data/big.bin", 2500000))])
        self.image.write_bytes(data)
        self.convert()
        for at in (0, 1 << 20, len(data) - 1):
            with self.subTest(at=at):
                changed = bytearray(data)
                changed[at] ^= 1
                self.image.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, f"near byte {at >> 20 << 20}$"):
                    chd_convert.verify(self.image, self.archive)
        self.image.write_bytes(data + bytes(2048))
        with self.assertRaisesRegex(ValueError, "sizes differ"):
            chd_convert.verify(self.image, self.archive)


@unittest.skipUnless(shutil.which("chdman"), "chdman not installed")
class ChdmanTest(unittest.TestCase):
    def test_real_chdman_converts_and_replaces(self):
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.chd"
            data = disc_image([("default.xbe", b"XBEH"), ("noise.bin", content("noise.bin", 300000)), ("z.bin", bytes(900000))])
            image.write_bytes(data)
            archive.write_bytes(b"older archive")
            chd_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual(chd_convert.chd.CHDDisc(archive).read(0, len(data)), data)
            self.assertLess(archive.stat().st_size, len(data) // 2)
            self.assertEqual({p.name for p in Path(folder).iterdir()}, {"game.iso", "game.chd"})

    @unittest.skipUnless(os.path.exists("/dev/full"), "needs /dev/full")
    def test_full_disk_leaves_no_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            image, archive = Path(folder) / "game.iso", Path(folder) / "game.chd"
            image.write_bytes(disc_image([("noise.bin", content("noise.bin", 300000))]))
            os.symlink("/dev/full", Path(folder) / "game.chd.part")
            with self.assertRaises(OSError):
                chd_convert.convert(image, archive, log=lambda *_: None)
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["game.iso"])


if __name__ == "__main__":
    unittest.main()
