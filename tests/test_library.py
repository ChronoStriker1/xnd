import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import library  # noqa: E402


def fake_xiso(title_id, name, regions, partition_offset=0):
    """Build a minimal XDVDFS image with one root file, default.xbe, holding an XBE certificate."""
    base, cert = 0x10000, 0x200
    xbe = bytearray(0x400)
    xbe[0:4] = b"XBEH"
    struct.pack_into("<I", xbe, 0x104, base)
    struct.pack_into("<I", xbe, 0x118, base + cert)
    struct.pack_into("<I", xbe, cert + 8, title_id)
    xbe[cert + 0xC:cert + 0xC + 2 * len(name)] = name.encode("utf-16-le")
    struct.pack_into("<I", xbe, cert + 0xA0, regions)
    root_sector, xbe_sector = 34, 35
    image = bytearray(partition_offset + 36 * 2048)
    volume = partition_offset + 32 * 2048
    image[volume:volume + 20] = b"MICROSOFT*XBOX*MEDIA"
    struct.pack_into("<II", image, volume + 0x14, root_sector, 2048)
    entry = struct.pack("<HHIIBB", 0, 0, xbe_sector, len(xbe), 0x20, 11) + b"default.xbe"
    image[partition_offset + root_sector * 2048:partition_offset + root_sector * 2048 + len(entry)] = entry
    image[partition_offset + xbe_sector * 2048:partition_offset + xbe_sector * 2048 + len(xbe)] = xbe
    return bytes(image)


class LibraryTest(unittest.TestCase):
    def test_serial_matches_xdb_naming(self):
        self.assertEqual(library.serial_for(0x41540001), "AT-001")
        self.assertEqual(library.serial_for(0x46530003), "FS-003")
        self.assertEqual(library.serial_for(0x00000001), "00000001")

    def probe(self, data):
        with tempfile.NamedTemporaryFile(suffix=".iso") as handle:
            handle.write(data)
            handle.flush()
            probed = library.probe_image(Path(handle.name))
            return probed and (probed[0].offset, probed[0].size, *probed[1:])

    def test_probe_xiso(self):
        data = fake_xiso(0x41540001, "Touge R (JPN)", 7)
        self.assertEqual(self.probe(data), (0, len(data), 0x41540001, "Touge R (JPN)", 7))

    def test_probe_redump_layout(self):
        data = fake_xiso(0x46530003, "ThousandLand", 2, library.REDUMP_GAME_PARTITION)
        self.assertEqual(self.probe(data), (library.REDUMP_GAME_PARTITION, 36 * 2048, 0x46530003, "ThousandLand", 2))

    def test_not_an_xbox_image(self):
        self.assertIsNone(self.probe(bytes(40 * 2048)))

    def test_probe_zar_serves_the_same_xbe(self):
        import zar_convert
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "game.iso"
            data = fake_xiso(0x41540001, "Touge R (JPN)", 7)
            image.write_bytes(data)
            zar_convert.convert(image, Path(folder) / "game.zar", log=lambda *_: None)
            disc, *cert = library.probe_image(Path(folder) / "game.zar")
            self.assertEqual(cert, [0x41540001, "Touge R (JPN)", 7])
            xbe = data[35 * 2048:35 * 2048 + 0x400]
            import xdvdfs
            entry = {p: (s, n) for p, s, n, _ in xdvdfs.walk(disc.read)}["default.xbe"]
            self.assertEqual(disc.read(entry[0] * 2048, entry[1]), xbe)

    def test_catalog_layout(self):
        info = library.GameInfo(title="Touge R", region="Japan", release_date="2002-01-24")
        disc = types.SimpleNamespace(size=4096)
        game = library.Game(Path("/x/touge.iso"), disc, 0x41540001, "Touge R (JPN)", 7, info, b"")
        data = library.catalog([game])
        self.assertEqual(data[:16], b"NLC1" + struct.pack("<IIHH", 1, library.RECORD.size, 192, 272))
        record = library.RECORD.unpack_from(data, 16)
        self.assertEqual(record[:5], (0, 0x41540001, 4096, 7, 0))
        self.assertEqual(record[5].rstrip(b"\0"), b"AT-001")
        self.assertEqual(record[6].rstrip(b"\0"), b"Touge R")
        self.assertEqual(record[12].rstrip(b"\0"), b"touge.iso")

    def test_image_files_recurse_dedupe_and_sort(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            (Path(a) / "sub").mkdir()
            (Path(a) / "sub" / "Zeta.iso").write_bytes(b"z")
            (Path(a) / "alpha.XISO").write_bytes(b"a")
            (Path(a) / "notes.txt").write_bytes(b"n")
            (Path(a) / "half.iso.part").write_bytes(b"p")
            (Path(b) / "link.iso").symlink_to(Path(a) / "alpha.XISO")
            (Path(a) / "sub" / "Zeta.zar").write_bytes(b"z")
            names = [p.name for p in library.image_files([a, b])]
            self.assertEqual(names, ["alpha.XISO", "Zeta.zar"])

    def test_text_never_splits_utf8(self):
        self.assertEqual(library.text("峠R", 4), "峠".encode())


if __name__ == "__main__":
    unittest.main()
