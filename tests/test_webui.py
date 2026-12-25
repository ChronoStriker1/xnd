import base64
import json
import struct
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import library  # noqa: E402
import nlserve  # noqa: E402
import webui  # noqa: E402
import zarchive  # noqa: E402
from test_library import fake_xiso  # noqa: E402


class WebUITest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.games_dir = root / "games"
        self.games_dir.mkdir()
        (self.games_dir / "DOA1.iso").write_bytes(fake_xiso(0x54430006, "DOA Ultimate", 1))
        (self.games_dir / "DOA2.iso").write_bytes(fake_xiso(0x54430006, "DOA Ultimate", 1))
        self.meta = library.Metadata(root / "cache", igdb_credentials=("cid", "sec"), offline=False)
        # Pre-seed an IGDB record by ID so we don't hit the network during tests.
        (self.meta.cache / "igdb-ids").mkdir(parents=True, exist_ok=True)
        (self.meta.cache / "igdb-ids" / "4242.json").write_text(json.dumps([{
            "id": 4242,
            "name": "Dead or Alive 2 Ultimate",
            "summary": "Classic 3D fighter.",
            "genres": [{"name": "Fighting"}],
            "involved_companies": [{"company": {"name": "Team Ninja"}, "developer": True}],
            "first_release_date": 1098748800,
        }]))
        # Stub out network calls inside Metadata for offline test determinism.
        self.meta.fetch = lambda url, target, **kw: target.read_bytes() if target.exists() else None
        self.meta.igdb_query = lambda q: [{
            "id": 4242,
            "name": "Dead or Alive 2 Ultimate",
            "summary": "Classic 3D fighter.",
            "genres": [{"name": "Fighting"}],
            "involved_companies": [{"company": {"name": "Team Ninja"}, "developer": True}],
            "cover": {"image_id": "co1234"},
            "first_release_date": 1098748800,
        }]
        self.activity = {"playing": False}
        self.volumes = {}
        self.load_into, _, _ = nlserve.make_library_controllers(
            [self.games_dir], self.meta, lambda *_: None, activity=self.activity)
        self.load_into(self.volumes)
        # Attach a fake cover to volume 0 so /api/cover/0 can be verified.
        self.load_into.get_games()[0].cover = b"\x11\x22\x33\xff" * (library.COVER_WIDTH * library.COVER_HEIGHT)
        self.server = webui.start_web_server(
            "127.0.0.1", 0, self.load_into.get_games, self.meta,
            lambda: self.load_into(self.volumes), activity=self.activity)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def req(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def test_index_games_and_bmp_cover(self):
        status, ctype, body = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b"XND", body)

        status, _, body = self.req("GET", "/api/games")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(len(data["games"]), 2)
        self.assertTrue(data["igdb_configured"])
        self.assertFalse(data["playing"])

        status, ctype, bmp = self.req("GET", "/api/cover/0")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "image/bmp")
        self.assertEqual(bmp[:2], b"BM")
        width, height = struct.unpack_from("<ii", bmp, 18)
        self.assertEqual((width, height), (library.COVER_WIDTH, -library.COVER_HEIGHT))

    def test_igdb_search_override_and_delete(self):
        status, _, body = self.req("GET", "/api/igdb/search?q=Dead+or+Alive+2")
        self.assertEqual(status, 200)
        results = json.loads(body)["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], 4242)
        self.assertIn("co1234", results[0]["cover_url"])

        # Apply IGDB override to volume 1 (DOA2.iso)
        status, _, body = self.req("POST", "/api/games/1/override", {"igdb_id": 4242, "title": "DOA2 Ultimate"})
        self.assertEqual(status, 200)
        res = json.loads(body)
        self.assertFalse(res["deferred"])
        games = json.loads(self.req("GET", "/api/games")[2])["games"]
        by_file = {g["file"]: g for g in games}
        self.assertEqual(by_file["DOA1.iso"]["title"], "DOA Ultimate")
        self.assertEqual(by_file["DOA2.iso"]["title"], "DOA2 Ultimate")
        self.assertEqual(by_file["DOA2.iso"]["developer"], "Team Ninja")
        self.assertIn("override", by_file["DOA2.iso"]["sources"])

        # Delete override and confirm automatic lookup returns
        status, _, _ = self.req("DELETE", "/api/games/1/override")
        self.assertEqual(status, 200)
        games = json.loads(self.req("GET", "/api/games")[2])["games"]
        by_file = {g["file"]: g for g in games}
        self.assertEqual(by_file["DOA2.iso"]["title"], "DOA Ultimate")
        self.assertNotIn("override", by_file["DOA2.iso"]["sources"])

    def test_custom_cover_and_playing_deferral(self):
        self.activity["playing"] = True
        b64 = base64.b64encode(b"fake-png-bytes").decode("ascii")
        status, _, body = self.req("POST", "/api/games/0/override", {"title": "Custom Title", "cover_base64": b64})
        self.assertEqual(status, 200)
        res = json.loads(body)
        self.assertTrue(res["deferred"])
        self.assertTrue(res["override"].get("cover_file"))

        # Rescan also defers while playing, then succeeds when idle
        self.assertTrue(json.loads(self.req("POST", "/api/rescan")[2])["deferred"])
        self.activity["playing"] = False
        self.assertFalse(json.loads(self.req("POST", "/api/rescan")[2])["deferred"])
        games = json.loads(self.req("GET", "/api/games")[2])["games"]
        self.assertEqual(games[0]["title"], "Custom Title")

    def test_damaged_overrides_file_is_reported_and_kept(self):
        damaged = b'{"DOA1.iso": {"title": "Mine"},}'
        (self.meta.overrides_path).write_bytes(damaged)
        for method, payload in (("POST", {"title": "New"}), ("DELETE", None)):
            with self.subTest(method=method):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self.req(method, "/api/games/0/override", payload)
                self.assertEqual(ctx.exception.code, 400)
                self.assertIn("left unchanged", json.loads(ctx.exception.read())["error"])
                self.assertEqual((self.meta.overrides_path).read_bytes(), damaged)

    def convert_with_damaged_blocks(self, volume):
        compress = zarchive.zstd.compress
        with mock.patch.object(zarchive.zstd, "compress",
                               lambda block, level: compress(bytes([block[0] ^ 1]) + block[1:], level)):
            self.assertEqual(self.req("POST", "/api/convert", {"volume": volume})[0], 202)
            for _ in range(200):
                state = json.loads(self.req("GET", "/api/convert/status")[2])
                if not state["running"]:
                    break
                time.sleep(0.05)
        self.assertEqual((state["running"], state["stage"], state["verified"], state["error"]),
                         (False, "failed", False, "DEFAULT.XBE differs"))

    def test_failed_verification_keeps_the_library_unchanged(self):
        self.convert_with_damaged_blocks(0)
        self.assertEqual(sorted(p.name for p in self.games_dir.iterdir()), ["DOA1.iso", "DOA2.iso"])
        self.assertEqual([p.name for p in library.image_files([self.games_dir])], ["DOA1.iso", "DOA2.iso"])

        (self.games_dir / "DOA2.zar").write_bytes(b"older archive")
        self.convert_with_damaged_blocks(1)
        self.assertEqual(sorted(p.name for p in self.games_dir.iterdir()), ["DOA1.iso", "DOA2.iso", "DOA2.zar"])
        self.assertEqual((self.games_dir / "DOA2.zar").read_bytes(), b"older archive")

    def test_bad_inputs_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.req("POST", "/api/games/999/override", {"title": "Nope"})
        self.assertEqual(ctx.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.req("POST", "/api/games/0/override", {"igdb_id": "not-an-int"})
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
