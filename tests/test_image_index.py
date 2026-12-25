import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import library  # noqa: E402
import nlserve  # noqa: E402
import webui  # noqa: E402
import xdvdfs  # noqa: E402
import zarchive  # noqa: E402

OK, IO_ERROR = 0, 3


def xbe(title_id, name):
    data = bytearray(0x400)
    data[:4] = b"XBEH"
    struct.pack_into("<II", data, 0x104, 0x10000, 0)
    struct.pack_into("<I", data, 0x118, 0x10200)
    struct.pack_into("<I", data, 0x208, title_id)
    data[0x20C:0x20C + 2 * len(name)] = name.encode("utf-16-le")
    struct.pack_into("<I", data, 0x2A0, 1)
    return bytes(data)


def write_zar(path, title_id, name, extra=b"payload"):
    writer = zarchive.ZArchiveWriter(path)
    writer.add_directory("media/empty")
    writer.add_file("default.xbe", [xbe(title_id, name)])
    writer.add_file("media/data.bin", [extra])
    writer.close()


class ImageIndexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.games = self.root / "games"
        self.games.mkdir()
        self.index = self.root / "cache" / "images.idx"
        self.alpha, self.beta = self.games / "alpha.zar", self.games / "beta.zar"
        write_zar(self.alpha, 0x41410001, "Alpha")
        write_zar(self.beta, 0x41410002, "Beta")
        real = zarchive.ZArchiveReader.__init__

        def opening(reader, path, *args):
            self.opened.append(Path(path).name)
            real(reader, path, *args)

        patch = mock.patch.object(zarchive.ZArchiveReader, "__init__", opening)
        patch.start()
        self.addCleanup(patch.stop)

    def start(self):
        self.opened, self.log, self.volumes = [], [], {}
        self.metadata = library.Metadata(self.root / "cache", offline=True)
        self.load, self.refresh, _ = nlserve.make_library_controllers([self.games], self.metadata, self.log.append)
        self.load(self.volumes)
        return self.opened[:]

    def read(self, volume, length=2048, offset=32 * 2048):
        request = nlserve.UDP_REQUEST.pack(b"NLU2", nlserve.OP_READ, 1, length, offset, volume)
        replies = nlserve.udp_replies(self.volumes, request)
        return nlserve.UDP_HEADER.unpack_from(replies[0])[2], b"".join(r[20:] for r in replies)

    def served(self):
        whole = {v: image.read(0, image.size) for v, image in self.volumes.items()}
        return whole, [webui.game_to_dict(g, self.metadata) for g in self.load.get_games()]

    def titles(self):
        return [(g.title_id, g.xbe_title) for g in self.load.get_games()]

    def replace(self, path, *image, keep_times=False):
        before = path.stat()
        time.sleep(0.02)
        write_zar(self.root / "new.zar", *image)
        if keep_times:
            os.utime(self.root / "new.zar", ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(self.root / "new.zar", path)
        return before, path.stat()

    def test_second_start_opens_nothing_and_serves_the_same(self):
        self.assertEqual(self.start(), ["alpha.zar", "beta.zar"])
        first = self.served()
        self.assertEqual(self.start(), [])
        self.assertEqual([g.size for g in self.load.get_games()], [37 * 2048, 37 * 2048])
        self.assertEqual(self.opened, [])
        self.assertEqual(self.served(), first)
        self.assertEqual(self.opened, ["alpha.zar", "beta.zar"])
        self.assertIn(("media/empty", 0, 0, True), list(xdvdfs.walk(self.volumes[0].read)))

    def test_unusable_index_means_a_normal_scan(self):
        self.start()
        good = self.index.read_bytes()
        digest, body = good.split(b"\n")
        other = body.replace(b"Alpha", b"Omega")
        with mock.patch.object(library, "index_layout", lambda: "older layout"):
            older = library.index_digest(other) + b"\n" + other
        for bad in (None, b"", good[:40], good[:-9], digest + b"\n" + other, other, b"\xff\n\xff", older):
            with self.subTest(bad=bad):
                self.index.unlink()
                if bad is not None:
                    self.index.write_bytes(bad)
                self.assertEqual(self.start(), ["alpha.zar", "beta.zar"])
                self.assertEqual(self.titles(), [(0x41410001, "Alpha"), (0x41410002, "Beta")])
                self.assertEqual(self.index.read_bytes(), good)

    def test_only_changed_files_are_opened_and_deleted_ones_forgotten(self):
        self.start()
        self.replace(self.alpha, 0x41410003, "Gamma")
        self.assertEqual(self.start(), ["alpha.zar"])
        self.assertEqual(self.titles(), [(0x41410003, "Gamma"), (0x41410002, "Beta")])
        self.beta.unlink()
        self.assertEqual(self.start(), [])
        self.assertEqual(list(json.loads(self.index.read_bytes().split(b"\n")[1])), [str(self.alpha)])

    def test_replacement_with_the_same_size_and_mtime(self):
        self.start()
        before, after = self.replace(self.alpha, 0x41410001, "Alphb", keep_times=True)
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))
        self.assertEqual(self.read(0)[0], IO_ERROR)
        self.assertTrue(self.refresh(self.volumes))
        self.assertEqual((self.titles()[0][1], self.read(0)[0]), ("Alphb", OK))
        self.assertEqual(self.start(), [])
        self.assertEqual(self.titles()[0][1], "Alphb")

    def test_image_gone_before_its_first_read_fails_alone_and_recovers(self):
        self.start()
        self.start()
        good = self.alpha.read_bytes()
        away = self.root / "away.zar"
        self.alpha.rename(away)
        self.assertEqual(self.read(0), (IO_ERROR, b""))
        for damaged in (b"", good[:-1], bytes(len(good))):
            self.alpha.write_bytes(damaged)
            self.assertEqual(self.read(0), (IO_ERROR, b""))
        writer = zarchive.ZArchiveWriter(self.alpha)
        writer.add_file("default.xbe", [b"XBEH"])
        writer.close()
        with self.assertRaisesRegex(OSError, "cannot open alpha.zar"):
            self.volumes[0].read(0, 2048)
        self.assertEqual(self.read(1)[0], OK)
        away.rename(self.alpha)
        self.assertEqual(self.read(0)[0], OK)

    def test_another_image_is_never_served_and_the_index_is_dropped(self):
        for image in ((0x41410009, "Alpha"), (0x41410001, "Other"), (0x41410001, "Alpha", bytes(5000)),
                      (0x41410001, "Alpha", b"PAYLOAD")):
            with self.subTest(image=image):
                write_zar(self.alpha, 0x41410001, "Alpha")
                self.start()
                self.start()
                self.alpha.rename(self.root / "away.zar")
                write_zar(self.alpha, *image)
                self.assertEqual([self.read(0), self.read(0)], [(IO_ERROR, b"")] * 2)
                os.replace(self.root / "away.zar", self.alpha)
                self.assertEqual(self.read(0)[0], OK)
                self.start()
                self.start()
                self.replace(self.alpha, *image)
                self.assertEqual([self.read(0), self.read(0)], [(IO_ERROR, b"")] * 2)
                self.assertEqual(self.read(1)[0], OK)
                self.assertFalse(self.index.exists())
                self.assertEqual(self.start(), ["alpha.zar", "beta.zar"])
                self.assertEqual((self.titles()[0], self.read(0)[0]), (image[:2], OK))

    def test_wrong_saved_size_is_never_reused_after_it_is_noticed(self):
        self.start()
        entries = library.load_index(self.index)
        entries[str(self.alpha)][3] += 2048
        library.save_index(self.index, entries)
        self.start()
        self.assertEqual(self.read(0), (IO_ERROR, b""))
        self.load(self.volumes)
        self.assertEqual(self.start(), ["alpha.zar"])
        self.assertEqual(self.read(0)[0], OK)

    def test_image_replaced_during_a_scan_is_noticed(self):
        real = library.scan

        def scan(*args, **kwargs):
            games = real(*args, **kwargs)
            self.replace(self.alpha, 0x41410003, "Gamma")
            return games

        with mock.patch.object(library, "scan", scan):
            self.start()
        self.assertTrue(self.refresh(self.volumes))
        self.assertEqual((self.titles()[0], self.read(0)[0]), ((0x41410003, "Gamma"), OK))

    def test_a_failed_read_opens_the_image_again(self):
        self.start()
        self.assertEqual(self.read(0)[0], OK)
        self.volumes[0].disc.archive.handle.close()
        self.volumes[0].disc.archive.cache.clear()
        self.volumes[0].disc.archive.handle = open(os.devnull, "wb")
        offset = self.volumes[0].size - 2048
        self.assertEqual(self.read(0, offset=offset)[0], IO_ERROR)
        self.assertEqual(self.read(0, offset=offset)[0], OK)

    def test_reopening_after_an_error_refuses_a_replaced_image(self):
        self.start()
        offset = self.volumes[0].size - 2048
        self.assertEqual(self.read(0, offset=offset)[1][:7], b"payload")
        self.replace(self.alpha, 0x41410001, "Alpha", b"PAYLOAD")
        self.assertEqual(self.read(0, offset=offset)[1][:7], b"payload")
        self.volumes[0].disc = None
        self.assertEqual(self.read(0, offset=offset), (IO_ERROR, b""))
        self.assertTrue(self.refresh(self.volumes))
        self.assertEqual(self.read(0, offset=offset)[1][:7], b"PAYLOAD")

    def test_concurrent_first_reads_open_once(self):
        self.start()
        self.assertEqual(self.start(), [])
        barrier, results = threading.Barrier(8), []

        def read():
            barrier.wait()
            results.append(self.read(0))

        threads = [threading.Thread(target=read) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((len(results), len(set(results)), results[0][0]), (8, 1, OK))
        self.assertEqual(self.opened, ["alpha.zar"])

    def test_launching_another_game_closes_the_last_one(self):
        self.start()
        _, _, patch = controllers = nlserve.make_library_controllers([self.games], self.metadata, self.log.append)
        controllers[0](self.volumes)
        alpha, beta = self.volumes[0], self.volumes[1]
        patch(self.volumes, 0, 0)
        first = self.read(0)
        self.assertEqual(first[0], OK)
        patch(self.volumes, 0, 0)
        self.assertIsNotNone(alpha.disc)
        patch(self.volumes, 1, 0)
        self.assertEqual(self.read(1)[0], OK)
        self.assertIsNone(alpha.disc)
        self.assertIsNotNone(beta.disc)
        self.assertEqual(self.read(0), first)

    def test_replaced_images_are_not_kept(self):
        cache = {}
        metadata = library.Metadata(self.root / "cache", offline=True)
        for name in ("Gamma", "Delta", "Omega"):
            self.opened = []
            self.replace(self.alpha, 0x41410003, name)
            games = library.scan([self.games], metadata, lambda record: None, previous=cache)
            self.assertEqual([g.xbe_title for g in games], [name, "Beta"])
        self.assertEqual(len(cache), 2)

    def test_index_that_cannot_be_written_does_not_stop_the_start(self):
        self.index.with_name("images.idx.part").mkdir(parents=True)
        self.start()
        self.assertEqual(len(self.titles()), 2)
        self.assertIn("image-index-not-saved", [r["event"] for r in self.log])


if __name__ == "__main__":
    unittest.main()
