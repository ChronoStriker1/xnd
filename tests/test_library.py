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
            self.assertEqual(len(disc.archive.cache), 0)
            self.assertEqual(cert, [0x41540001, "Touge R (JPN)", 7])
            xbe = data[35 * 2048:35 * 2048 + 0x400]
            import xdvdfs
            entry = {p: (s, n) for p, s, n, _ in xdvdfs.walk(disc.read)}["default.xbe"]
            self.assertEqual(disc.read(entry[0] * 2048, entry[1]), xbe)

    def test_catalog_layout(self):
        info = library.GameInfo(title="Touge R", region="Japan", release_date="2002-01-24")
        disc = types.SimpleNamespace(size=4096)
        game = library.Game(Path("/x/touge.iso"), disc, 0x41540001, "Touge R (JPN)", 7, info, b"", volume=5)
        data = library.catalog([game])
        self.assertEqual(data[:16], b"NLC1" + struct.pack("<IIHH", 1, library.RECORD.size, 192, 272))
        record = library.RECORD.unpack_from(data, 16)
        self.assertEqual(record[:5], (5, 0x41540001, 4096, 7, 0))
        self.assertEqual(record[5].rstrip(b"\0"), b"AT-001")
        self.assertEqual(record[6].rstrip(b"\0"), b"Touge R")
        self.assertEqual(record[12].rstrip(b"\0"), b"touge.iso")

    def test_volume_numbers_survive_added_games_and_restarts(self):
        game = lambda name: library.Game(Path("/games") / name, None, 0, name, 0, library.GameInfo())
        numbers = lambda games: {g.path.name: g.volume for g in games}
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "volumes.json"
            first = library.assign_volumes([game("Ford.iso"), game("Halo.iso")], store)
            self.assertEqual(numbers(first), {"Ford.iso": 0, "Halo.iso": 1})
            later = library.assign_volumes([game("Crash.iso"), game("Ford.iso"), game("Halo.iso")], store)
            self.assertEqual(numbers(later), {"Crash.iso": 2, "Ford.iso": 0, "Halo.iso": 1})
            restarted = library.assign_volumes([game("Halo.iso"), game("Zoo.iso")], store)
            self.assertEqual(numbers(restarted), {"Halo.iso": 1, "Zoo.iso": 3})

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

    def lookup(self, files, xbe_regions):
        with tempfile.TemporaryDirectory() as cache:
            for name, body in files.items():
                path = Path(cache) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body)
            metadata = library.Metadata(cache, offline=True)
            return metadata.lookup(0x53450036, "OutRun2", xbe_regions)[0]

    OUTRUN_XDB = """{"name": "OutRun 2", "releases": [{"region": "Europe"}, {"region": "USA"}, {"region": "Japan"}]}"""
    OUTRUN_GAMEDB = """{"SE-054": {"region": "NTSC-U", "release_date": "2004-06-25", "title": "OutRun 2"}}"""
    OUTRUN_IGDB = """[{"name": "OutRun 2", "cover": {"image_id": "us"},
        "game_localizations": [{"region": 3, "cover": {"image_id": "jp"}}, {"region": 4, "cover": {"image_id": "eu"}}],
        "involved_companies": [{"company": {"name": "Microsoft Game Studios"}, "publisher": true},
                               {"company": {"name": "Sega"}, "publisher": true},
                               {"company": {"name": "Sega AM2"}, "developer": true}],
        "release_dates": [
        {"platform": 11, "region": 2, "date": 1088121600},
        {"platform": 11, "region": 5, "date": 1103155200},
        {"platform": 6, "region": 5, "date": 1}]}]"""

    def test_region_comes_from_the_disc_not_the_first_database_release(self):
        info = self.lookup({"SE-054/xdb.json": self.OUTRUN_XDB, "gamedb-xbox.json": self.OUTRUN_GAMEDB,
                            "SE-054/igdb-v4.json": self.OUTRUN_IGDB}, 2)
        self.assertEqual((info.title, info.region, info.release_date), ("OutRun 2", "Japan", "2004-12-16"))
        self.assertEqual((info.developer, info.publisher), ("Sega AM2", "Microsoft Game Studios, Sega"))

    def test_cover_follows_the_disc_region(self):
        import json
        game = json.loads(self.OUTRUN_IGDB)[0]
        self.assertEqual([library.igdb_cover(game, r) for r in ("Japan", "Europe", "North America", "")],
                         ["jp", "eu", "us", "us"])

    def test_other_region_dates_are_not_used(self):
        info = self.lookup({"SE-054/xdb.json": self.OUTRUN_XDB, "gamedb-xbox.json": self.OUTRUN_GAMEDB}, 2)
        self.assertEqual((info.region, info.release_date), ("Japan", ""))

    def test_multi_region_disc_falls_back_to_single_database_region(self):
        xdb = """{"name": "Touge R", "releases": [{"region": "Japan"}]}"""
        gamedb = """{"SE-054": {"region": "NTSC-J", "release_date": "2002-12-12"}}"""
        info = self.lookup({"SE-054/xdb.json": xdb, "gamedb-xbox.json": gamedb}, 7)
        self.assertEqual((info.region, info.release_date), ("Japan", "2002-12-12"))

    def test_text_never_splits_utf8(self):
        self.assertEqual(library.text("峠R", 4), "峠".encode())

    def test_overrides_keyed_by_filename_separate_shared_title_ids(self):
        import json
        with tempfile.TemporaryDirectory() as cache:
            cache_path = Path(cache)
            (cache_path / "TC-006").mkdir()
            (cache_path / "TC-006" / "xdb.json").write_text('{"name": "Dead or Alive 1 Ultimate"}')
            (cache_path / "igdb-ids").mkdir()
            (cache_path / "igdb-ids" / "9999.json").write_text(json.dumps([{
                "id": 9999,
                "name": "Dead or Alive 2 Ultimate",
                "summary": "Enhanced remake of DOA2.",
                "genres": [{"name": "Fighting"}],
                "involved_companies": [{"company": {"name": "Team Ninja"}, "developer": True},
                                       {"company": {"name": "Tecmo"}, "publisher": True}],
                "release_dates": [{"platform": 11, "region": 2, "date": 1098748800}],
            }]))
            meta = library.Metadata(cache_path, offline=True)
            meta.save_override("DOA2.iso", {"igdb_id": 9999, "region": "North America"})

            info1, _ = meta.lookup(0x54430006, "DOA Ultimate", 1, filename="DOA1.iso")
            info2, _ = meta.lookup(0x54430006, "DOA Ultimate", 1, filename="DOA2.iso")
            self.assertEqual(info1.title, "Dead or Alive 1 Ultimate")
            self.assertNotIn("override", info1.sources)
            self.assertEqual(info2.title, "Dead or Alive 2 Ultimate")
            self.assertEqual(info2.developer, "Team Ninja")
            self.assertEqual(info2.publisher, "Tecmo")
            self.assertEqual(info2.genre, "Fighting")
            self.assertEqual(info2.summary, "Enhanced remake of DOA2.")
            self.assertIn("override", info2.sources)
            self.assertNotEqual(
                meta.cover_cache_path(0x54430006, "DOA1.iso", meta.override_for("TC-006", "DOA1.iso")),
                meta.cover_cache_path(0x54430006, "DOA2.iso", meta.override_for("TC-006", "DOA2.iso")),
            )

    def test_scan_reuses_probe_and_reloads_only_overridden_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            games_dir = root / "games"
            games_dir.mkdir()
            (games_dir / "a.iso").write_bytes(fake_xiso(0x4D530004, "Halo", 1))
            (games_dir / "b.iso").write_bytes(fake_xiso(0x53450036, "OutRun2", 2))
            meta = library.Metadata(root / "cache", offline=True)
            previous = {}
            first = library.scan([games_dir], meta, log=lambda *_: None, previous=previous)
            self.assertEqual([g.info.title for g in first], ["Halo", "OutRun2"])
            meta.save_override("a.iso", {"title": "Halo: Combat Evolved"})
            second = library.scan([games_dir], meta, log=lambda *_: None, previous=previous)
            self.assertEqual([g.info.title for g in second], ["Halo: Combat Evolved", "OutRun2"])
            self.assertIs(second[1], first[1])
            self.assertIsNot(second[0], first[0])


if __name__ == "__main__":
    unittest.main()
