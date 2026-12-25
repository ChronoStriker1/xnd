import json
import os
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import library  # noqa: E402
import nlserve  # noqa: E402
import webui  # noqa: E402
from chd_fixture import write_chd  # noqa: E402


def make_fake_xbe(title_id=0x53450036, title="Test Game", regions=1):
    base, cert = 0x10000, 0x200
    xbe = bytearray(0x400)
    xbe[0:4] = b"XBEH"
    struct.pack_into("<I", xbe, 0x104, base)
    struct.pack_into("<I", xbe, 0x118, base + cert)
    struct.pack_into("<I", xbe, cert + 8, title_id)
    enc = title.encode("utf-16-le")[:78]
    xbe[cert + 0xC:cert + 0xC + len(enc)] = enc
    struct.pack_into("<I", xbe, cert + 0xA0, regions)
    return bytes(xbe)


def fake_xiso(title_id, name, regions, partition_offset=0):
    """Build a minimal XDVDFS image with one root file, default.xbe, holding an XBE certificate."""
    xbe = make_fake_xbe(title_id, name, regions)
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

    def test_probe_chd_serves_the_same_xbe(self):
        with tempfile.TemporaryDirectory() as folder:
            data = fake_xiso(0x41540001, "Touge R (JPN)", 7)
            write_chd(Path(folder) / "game.chd", data)
            disc, *cert = library.probe_image(Path(folder) / "game.chd")
            self.assertEqual(cert, [0x41540001, "Touge R (JPN)", 7])
            xbe = data[35 * 2048:35 * 2048 + 0x400]
            import xdvdfs
            entry = {p: (s, n) for p, s, n, _ in xdvdfs.walk(disc.read)}["default.xbe"]
            self.assertEqual(disc.read(entry[0] * 2048, entry[1]), xbe)

    def test_probe_redump_layout_in_a_chd(self):
        game = fake_xiso(0x46530003, "ThousandLand", 2)
        with (tempfile.TemporaryDirectory() as folder,
              mock.patch.object(library, "REDUMP_GAME_PARTITION", 0x100000)):
            path = Path(folder) / "game.chd"
            write_chd(path, bytes(0x100000) + game)
            disc, *cert = library.probe_image(path)
            self.assertEqual((disc.size, *cert), (36 * 2048, 0x46530003, "ThousandLand", 2))
            self.assertEqual(disc.read(0, disc.size), game)

    def test_chd_without_a_game_is_not_an_xbox_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "movie.chd"
            write_chd(path, bytes(40 * 2048))
            self.assertIsNone(library.probe_image(path))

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

    def test_catalog_clears_manufacturing_bit_when_no_cheats(self):
        info = library.GameInfo(title="Debug Disc")
        disc = types.SimpleNamespace(size=4096)
        game = library.Game(Path("/x/debug.iso"), disc, 0x41540001, "Debug", 0x80000007, info, b"", volume=1)
        no_cheats = library.RECORD.unpack_from(library.catalog([game]), 16)
        self.assertEqual(no_cheats[3], 7)
        with_cheats = library.RECORD.unpack_from(library.catalog([game], {0x41540001: ["cheat"]}), 16)
        self.assertEqual(with_cheats[3], 0x80000007)

    def test_catalog_cover_tag_changes_with_cover_and_preserves_region_and_cheats(self):
        info = library.GameInfo(title="OutRun 2")
        disc = types.SimpleNamespace(size=4096)
        cover_a = b"\x11\x22\x33\xff" * (library.COVER_WIDTH * library.COVER_HEIGHT)
        cover_b = b"\x44\x55\x66\xff" * (library.COVER_WIDTH * library.COVER_HEIGHT)
        game_a = library.Game(Path("/x/outrun.iso"), disc, 0x53450036, "OutRun2", 5, info, cover_a, volume=0)
        game_b = library.Game(Path("/x/outrun.iso"), disc, 0x53450036, "OutRun2", 5, info, cover_b, volume=0)
        flags_a = library.RECORD.unpack_from(library.catalog([game_a], {0x53450036: ["c"]}), 16)[3]
        flags_b = library.RECORD.unpack_from(library.catalog([game_b], {0x53450036: ["c"]}), 16)[3]
        tag_a = flags_a & 0x7FFFFFF8
        tag_b = flags_b & 0x7FFFFFF8
        self.assertNotEqual(tag_a, 0)
        self.assertNotEqual(tag_b, 0)
        self.assertNotEqual(tag_a, tag_b)
        self.assertEqual(flags_a & 0x7, 5)
        self.assertEqual(flags_b & 0x7, 5)
        self.assertEqual(flags_a & 0x80000000, 0x80000000)
        self.assertEqual(flags_b & 0x80000000, 0x80000000)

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
            (Path(a) / "sub" / "Zeta.chd").write_bytes(b"z")
            names = [p.name for p in library.image_files([a, b])]
            self.assertEqual(names, ["alpha.XISO", "Zeta.chd"])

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

    def test_network_failure_is_retried_on_rescan_while_not_found_stays_cached(self):
        import io
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            games_dir = root / "games"
            games_dir.mkdir()
            (games_dir / "a.iso").write_bytes(fake_xiso(0x53450036, "OutRun2", 2))
            (games_dir / "b.iso").write_bytes(fake_xiso(0x4D530004, "MissingGame", 1))
            meta = library.Metadata(root / "cache", igdb_credentials=("cid", "sec"), offline=False)
            previous = {}
            calls = []
            network_up = [False]

            def fake_urlopen(req, timeout=20):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                calls.append(url)
                if not network_up[0]:
                    raise urllib.error.URLError("network unreachable")
                if url == library.GAMEDB_URL:
                    return io.BytesIO(self.OUTRUN_GAMEDB.encode())
                if "SE/054/info.json" in url:
                    return io.BytesIO(self.OUTRUN_XDB.encode())
                if "SE/054/cover_front_thumbnail.jpg" in url:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
                if "MS/004/" in url:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
                if url.startswith(library.IGDB_TOKEN_URL):
                    return io.BytesIO(b'{"access_token": "tok"}')
                if url == library.IGDB_GAMES_URL:
                    body = req.data.decode("utf-8")
                    if "OutRun 2" in body:
                        return io.BytesIO(self.OUTRUN_IGDB.encode())
                    return io.BytesIO(b"[]")
                if "images.igdb.com" in url:
                    return io.BytesIO(b"\xff\xd8\xffcover")
                raise AssertionError(f"unexpected url {url}")

            with mock.patch.object(library.urllib.request, "urlopen", side_effect=fake_urlopen):
                first = library.scan([games_dir], meta, log=lambda *_: None, previous=previous)
                self.assertEqual([g.info.sources for g in first], [[], []])
                self.assertEqual(calls.count(library.GAMEDB_URL), 1)

                network_up[0] = True
                calls.clear()
                second = library.scan([games_dir], meta, log=lambda *_: None, previous=previous)
                self.assertEqual(second[0].info.title, "OutRun 2")
                self.assertEqual(second[0].info.developer, "Sega AM2")
                self.assertEqual(second[0].info.sources, ["xdb", "gamedb", "igdb"])
                self.assertEqual(second[1].info.sources, [])
                self.assertIs(second[0].disc, first[0].disc)
                self.assertIs(second[1].disc, first[1].disc)

                calls.clear()
                third = library.scan([games_dir], meta, log=lambda *_: None, previous=previous)
                self.assertEqual(calls, [])
                self.assertIs(third[0], second[0])
                self.assertIs(third[1], second[1])

    def test_fetch_logs_url_and_error_on_network_failure(self):
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            meta = library.Metadata(Path(tmp) / "cache", offline=False)
            url = "https://example.invalid/gamedb.json"
            with mock.patch.object(
                library.urllib.request, "urlopen", side_effect=urllib.error.URLError("dns down")
            ), self.assertLogs("library", level="WARNING") as logs:
                result = meta.fetch(url, Path(tmp) / "cache" / "out.json")
            self.assertIsNone(result)
            self.assertTrue(any(url in msg and "dns down" in msg for msg in logs.output))

    def test_igdb_by_id_logs_error_on_failure(self):
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            meta = library.Metadata(Path(tmp) / "cache", igdb_credentials=("cid", "sec"), offline=False)
            with mock.patch.object(
                meta, "igdb_query", side_effect=urllib.error.URLError("igdb down")
            ), self.assertLogs("library", level="WARNING") as logs:
                result = meta.igdb_by_id(1234)
            self.assertIsNone(result)
            self.assertTrue(any("1234" in msg and "igdb down" in msg for msg in logs.output))

    def test_igdb_logs_error_once_per_scan(self):
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            games_dir = root / "games"
            games_dir.mkdir()
            (games_dir / "a.iso").write_bytes(fake_xiso(0x53450036, "OutRun2", 2))
            (games_dir / "b.iso").write_bytes(fake_xiso(0x4D530004, "Halo", 1))
            meta = library.Metadata(root / "cache", igdb_credentials=("cid", "bad"), offline=False)
            with mock.patch.object(meta, "fetch", return_value=None), mock.patch.object(
                meta, "igdb_query", side_effect=urllib.error.URLError("401 unauthorized")
            ), self.assertLogs("library", level="WARNING") as logs:
                library.scan([games_dir], meta, log=lambda *_: None)
            igdb_logs = [m for m in logs.output if "IGDB lookup failed" in m]
            self.assertEqual(len(igdb_logs), 1)
            self.assertIn("401 unauthorized", igdb_logs[0])


class CoverFileTests(unittest.TestCase):
    def test_cover_is_read_from_its_cache_file(self):
        pixels = bytes(range(256)) * 816
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "41410001.bgra"
            path.write_bytes(pixels)
            cover = library.cover_pixels(b"ignored", path)
            volume = nlserve.BytesImage(cover)
            self.assertEqual((len(cover), volume.size), (208896, 208896))
            self.assertEqual(volume.read(208896 - 3, 3), b"\xfd\xfe\xff")
            self.assertEqual(volume.read(1000, 32768), pixels[1000:33768])
            self.assertEqual(webui.bgra_to_bmp(cover)[54:], pixels)
            self.assertEqual(volume.crc32, zlib.crc32(pixels))

    def test_cover_that_cannot_be_saved_is_kept_in_memory(self):
        pixels = bytes(range(256)) * 816
        done = types.SimpleNamespace(returncode=0, stdout=pixels)

        def full_disk(path, data):
            with open(path, "wb") as handle:
                handle.write(data[:1000])
            raise OSError(28, "No space left on device")

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(library.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(library.subprocess, "run", return_value=done):
            path = Path(folder) / "covers" / "41410001.bgra"
            with mock.patch.object(Path, "write_bytes", full_disk):
                self.assertEqual(library.cover_pixels(b"image", path), pixels)
            self.assertEqual(list(path.parent.iterdir()), [])
            with mock.patch.object(Path, "mkdir", side_effect=OSError(30, "Read-only file system")):
                self.assertEqual(library.cover_pixels(b"image", path), pixels)
            self.assertEqual(library.cover_pixels(b"image", path)[:], pixels)
            self.assertEqual([p.name for p in path.parent.iterdir()], ["41410001.bgra"])

    def test_lost_or_shortened_cover_file_gives_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "41410001.bgra"
            path.write_bytes(bytes(208896))
            volumes = {5: nlserve.BytesImage(library.cover_pixels(None, path))}

            def status(op, length):
                request = nlserve.UDP_REQUEST.pack(b"NLU2", op, 1, length, 1024 * bool(length), 5)
                replies = nlserve.udp_replies(volumes, request)
                return [struct.unpack_from("<i", reply, 8)[0] for reply in replies]

            self.assertEqual(status(2, 1024), [0])
            path.write_bytes(bytes(1500))
            self.assertEqual((status(1, 0), status(2, 1024)), ([3], [3]))
            self.assertEqual(nlserve.handle_request(volumes[5], 1, 0, 0, b"")[0], 3)
            path.unlink()
            self.assertEqual((status(1, 0), status(2, 1024)), ([3], [3]))
            self.assertEqual(webui.bgra_to_bmp(volumes[5].data), b"")


class OverridesFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.meta = library.Metadata(tmp.name, offline=True)
        self.path = Path(tmp.name) / "overrides.json"

    def write(self, text, mtime=1):
        self.path.write_text(text)
        os.utime(self.path, (mtime, mtime))

    def same_stat(self):
        real, first = Path.stat, self.path.stat()
        return mock.patch.object(Path, "stat", lambda path, **kwargs: (
            first if path == self.path else real(path, **kwargs)))

    def test_file_is_parsed_once_until_it_changes(self):
        for text, expected in (('{"a.iso": {"title": "One"}}', {"title": "One"}), ("{}", {})):
            with self.subTest(text=text):
                self.write(text)
                with mock.patch.object(library.json, "loads", wraps=json.loads) as loads:
                    for _ in range(5):
                        self.assertEqual(self.meta.override_for("XX-001", "a.iso"), expected)
                    self.assertEqual(loads.call_count, 1)

    def test_filename_entry_wins_over_serial_entry(self):
        self.write('{"XX-001": {"title": "Serial", "genre": "Racing"}, "a.iso": {"title": "File"}, "b.iso": "text"}')
        self.assertEqual(self.meta.override_for("XX-001", "a.iso"), {"title": "File", "genre": "Racing"})
        self.assertEqual(self.meta.override_for("XX-001", "b.iso"), {"title": "Serial", "genre": "Racing"})
        self.assertEqual(self.meta.override_for("XX-002", "b.iso"), {})
        self.assertEqual(self.meta.override_for("", None), {})

    def test_caller_cannot_change_later_results(self):
        self.write('{"XX-001": {"tags": ["x"]}, "a.iso": {"title": "One", "notes": ["y"]}}')
        for _ in range(2):
            override = self.meta.override_for("XX-001", "a.iso")
            self.assertEqual(override, {"tags": ["x"], "title": "One", "notes": ["y"]})
            override["title"] = "Changed"
            override["tags"].append("changed")
            override["notes"].append("changed")
            overrides = self.meta.load_overrides()
            self.assertEqual(overrides, {"XX-001": {"tags": ["x"]}, "a.iso": {"title": "One", "notes": ["y"]}})
            overrides["a.iso"]["title"] = "Changed"
            overrides["XX-001"]["tags"].append("changed")
            overrides["b.iso"] = {"title": "Added"}
        self.assertEqual(self.meta.override_for(None, "b.iso"), {})

    def test_failed_write_changes_nothing(self):
        self.meta.save_override("a.iso", {"title": "One"})
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})
        for method in ("write_text", "replace"):
            with self.subTest(method=method):
                with mock.patch.object(Path, method, side_effect=OSError(28, "No space left on device")):
                    with self.assertRaises(OSError):
                        self.meta.save_override("a.iso", {"title": "Two"})
                    with self.assertRaises(OSError):
                        self.meta.save_override("b.iso", {"title": "Two"})
                    with self.assertRaises(OSError):
                        self.meta.delete_override("a.iso")
                self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})
                self.assertEqual(self.meta.override_for(None, "b.iso"), {})
                self.assertEqual(self.meta.load_overrides(), {"a.iso": {"title": "One"}})

    def test_save_and_delete_are_seen_when_the_file_looks_the_same(self):
        self.meta.save_override("a.iso", {"title": "One"})
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})
        with self.same_stat():
            self.meta.save_override("a.iso", {"title": "Two"})
            self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Two"})
            self.meta.delete_override("a.iso")
            self.assertEqual(self.meta.override_for(None, "a.iso"), {})

    def test_save_and_delete_leave_a_file_they_cannot_read(self):
        for bad in (b'{"a.iso": {"title": "One"},}', b'["a.iso"]', b"\xff\xfe{}"):
            with self.subTest(bad=bad):
                self.path.write_bytes(bad)
                with self.assertRaisesRegex(ValueError, "left unchanged"):
                    self.meta.save_override("b.iso", {"title": "Two"})
                with self.assertRaisesRegex(ValueError, "left unchanged"):
                    self.meta.delete_override("a.iso")
                self.assertEqual(self.path.read_bytes(), bad)
        self.write('{"a.iso": {"title": "One"}}')
        with mock.patch.object(Path, "read_text", side_effect=OSError(24, "Too many open files")):
            with self.assertRaisesRegex(ValueError, "Too many open files"):
                self.meta.save_override("b.iso", {"title": "Two"})
        self.assertEqual(self.meta.load_overrides(), {"a.iso": {"title": "One"}})

    def test_save_replaces_an_empty_file(self):
        self.write("")
        self.meta.save_override("a.iso", {"title": "One"})
        self.assertEqual(self.meta.load_overrides(), {"a.iso": {"title": "One"}})

    def test_save_during_another_threads_read_is_not_lost(self):
        self.meta.save_override("a.iso", {"title": "One"})
        load = self.meta.load_overrides

        def load_then_save():
            data = load()
            with mock.patch.object(self.meta, "load_overrides", load):
                self.meta.save_override("a.iso", {"title": "Two"})
            return data

        with self.same_stat():
            with mock.patch.object(self.meta, "load_overrides", load_then_save):
                self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})
            self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Two"})

    def test_saves_and_deletes_at_the_same_time_keep_each_other(self):
        self.meta.save_override("old.iso", {"title": "Old"})
        read = self.meta._read_overrides
        others = [threading.Thread(target=self.meta.save_override, args=("b.iso", {"title": "Two"})),
                  threading.Thread(target=self.meta.delete_override, args=("old.iso",))]

        def read_then_start_others():
            data = read()
            with mock.patch.object(self.meta, "_read_overrides", read):
                for thread in others:
                    thread.start()
                    thread.join(0.2)
            return data

        with mock.patch.object(self.meta, "_read_overrides", read_then_start_others):
            self.meta.save_override("a.iso", {"title": "One"})
        for thread in others:
            thread.join(5)
        self.assertEqual(self.meta.load_overrides(), {"a.iso": {"title": "One"}, "b.iso": {"title": "Two"}})

    def test_edit_outside_the_program_is_picked_up(self):
        self.write('{"a.iso": {"title": "One"}}')
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})
        self.write('{"a.iso": {"title": "Two"}}', mtime=2)
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Two"})
        self.write('{"a.iso": {"title": "Three"}}', mtime=2)
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Three"})
        replacement = self.path.with_name("edited.json")
        replacement.write_text('{"a.iso": {"title": "Fours"}}')
        os.utime(replacement, (2, 2))
        replacement.replace(self.path)
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Fours"})
        time.sleep(0.02)
        self.write('{"a.iso": {"title": "Fives"}}', mtime=2)
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Fives"})
        self.path.unlink()
        self.assertEqual(self.meta.override_for(None, "a.iso"), {})

    def test_bad_file_gives_no_overrides_until_it_is_repaired(self):
        self.assertEqual(self.meta.load_overrides(), {})
        self.assertEqual(self.meta.override_for(None, "a.iso"), {})
        for bad in (b"", b"{", b'{"a.iso": {"title": "On', b'["a.iso"]', b"null", b"12", b"\xff\xfe{}"):
            with self.subTest(bad=bad):
                self.path.write_bytes(bad)
                self.assertEqual(self.meta.load_overrides(), {})
                self.assertEqual(self.meta.override_for(None, "a.iso"), {})
                self.write('{"a.iso": {"title": "Repaired"}}')
                self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Repaired"})
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(self.meta.load_overrides(), {})
        self.assertEqual(self.meta.override_for(None, "a.iso"), {})
        self.path.rmdir()
        self.write('{"a.iso": {"title": "Repaired"}}')
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "Repaired"})

    def test_one_failed_read_is_not_remembered(self):
        self.write('{"a.iso": {"title": "One"}}')
        with mock.patch.object(Path, "read_text", side_effect=OSError(24, "Too many open files")):
            self.assertEqual(self.meta.override_for(None, "a.iso"), {})
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_file_permissions_are_followed(self):
        self.write('{"a.iso": {"title": "One"}}')
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})
        time.sleep(0.02)
        self.path.chmod(0)
        self.assertEqual(self.meta.override_for(None, "a.iso"), {})
        self.path.chmod(0o600)
        self.assertEqual(self.meta.override_for(None, "a.iso"), {"title": "One"})


if __name__ == "__main__":
    unittest.main()
