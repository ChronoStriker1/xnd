import hashlib
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import library  # noqa: E402
import zarchive  # noqa: E402
from zar_fixture import FILES, content  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample.zar"


def files_of(reader):
    return {path.lower(): reader.read(node.offset, node.size) for path, node in reader.walk() if node.is_file}


def expected():
    return {path.lower(): content(path, size) for path, size in FILES.items()}


class ZArchiveTest(unittest.TestCase):
    def test_reads_archive_made_by_reference_tool(self):
        self.assertEqual(files_of(zarchive.ZArchiveReader(FIXTURE)), expected())

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "out.zar"
            writer = zarchive.ZArchiveWriter(path)
            for name, size in FILES.items():
                data = content(name, size)
                writer.add_file(name, [data[i:i + 10000] for i in range(0, len(data), 10000)] or [b""])
            writer.close()
            self.assertEqual(files_of(zarchive.ZArchiveReader(path)), expected())

    @unittest.skipUnless(shutil.which("zarchive"), "reference zarchive tool not installed")
    def test_reference_tool_extracts_our_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "out.zar"
            writer = zarchive.ZArchiveWriter(path)
            for name, size in FILES.items():
                writer.add_file(name, [content(name, size)])
            writer.close()
            subprocess.run(["zarchive", str(path), str(Path(folder) / "x")], check=True, capture_output=True)
            got = {str(p.relative_to(Path(folder) / "x")).lower(): p.read_bytes()
                   for p in (Path(folder) / "x").rglob("*") if p.is_file()}
            self.assertEqual(got, expected())

    def test_rejects_non_archive(self):
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(bytes(200))
            handle.flush()
            with self.assertRaises(ValueError):
                zarchive.ZArchiveReader(handle.name)

    def test_virtual_disc_bytes(self):
        disc = library.ArchiveDisc(FIXTURE)
        self.assertEqual(disc.size, 282624)
        for step in (disc.size, 7777):
            data = b"".join(disc.read(at, min(step, disc.size - at)) for at in range(0, disc.size, step))
            self.assertEqual(hashlib.sha256(data).hexdigest(),
                             "7b3e853d4267d4f2bd9fefbf2ea440a93177d13156a6c1ed70688c988dfc815c")

    def test_reads_past_the_first_block_record(self):
        data = b"".join(i.to_bytes(4) for i in range(600000))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "out.zar"
            writer = zarchive.ZArchiveWriter(path)
            writer.add_file("a.bin", [data])
            writer.close()
            reader = zarchive.ZArchiveReader(path)
            self.assertEqual(reader.read(0, len(data)), data)
            for at in (16 * zarchive.BLOCK, 32 * zarchive.BLOCK):
                self.assertEqual(reader.read(at - 3, 9), data[at - 3:at + 6])

    def test_concurrent_reads(self):
        data = random.Random(1).randbytes(64 * zarchive.BLOCK)
        wrong = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "out.zar"
            writer = zarchive.ZArchiveWriter(path)
            writer.add_file("a.bin", [data])
            writer.close()
            reader = zarchive.ZArchiveReader(path, cache_blocks=2)

            def work(step):
                for i in range(1500):
                    at = i * step % 64 * zarchive.BLOCK
                    try:
                        if reader.read(at, 512) != data[at:at + 512]:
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

    def test_writer_uses_no_more_threads_than_cpus(self):
        for cpus, expected_threads in ((1, 1), (2, 2), (64, 4)):
            together = threading.Barrier(expected_threads)
            threads = set()

            def compress(block, level):
                threads.add(threading.get_ident())
                together.wait(10)
                return b"x"

            with (self.subTest(cpus=cpus), tempfile.TemporaryDirectory() as folder,
                  mock.patch.object(zarchive.os, "process_cpu_count", return_value=cpus),
                  mock.patch.object(zarchive.zstd, "compress", compress)):
                writer = zarchive.ZArchiveWriter(Path(folder) / "out.zar")
                writer.add_file("a.bin", [bytes(16 * zarchive.BLOCK)])
                writer.close()
                self.assertEqual(len(threads), expected_threads)

    def test_writer_keeps_few_blocks_in_memory(self):
        finished = []
        waiting = []

        def compress(block, level):
            time.sleep(0.001)
            finished.append(1)
            return b"x"

        def chunks():
            for i in range(100):
                waiting.append(i - len(finished))
                yield bytes(zarchive.BLOCK)

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(zarchive.zstd, "compress", compress):
            writer = zarchive.ZArchiveWriter(Path(folder) / "out.zar")
            writer.add_file("a.bin", chunks())
            writer.close()
        self.assertEqual(len(finished), 100)
        self.assertLessEqual(max(waiting), 8)

    def test_scan_skips_a_corrupt_archive(self):
        good = FIXTURE.read_bytes()
        footer = list(zarchive.FOOTER.unpack(good[-zarchive.FOOTER.size:]))
        footer[5] = 0
        events = []
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "bad.zar").write_bytes(good[:-zarchive.FOOTER.size] + zarchive.FOOTER.pack(*footer))
            self.assertEqual(library.scan([folder], None, events.append), [])
        self.assertEqual([(e["event"], e["file"]) for e in events], [("image-skipped", "bad.zar")])

    def test_rejects_corrupt_tables(self):
        good = FIXTURE.read_bytes()
        footer = zarchive.FOOTER.unpack(good[-zarchive.FOOTER.size:])
        records, records_size, names, names_size, tree, tree_size = range(2, 8)
        cases = [(records_size, footer[records_size] + 1), (tree_size, footer[tree_size] + 1),
                 (records_size, 40 << 30), (names_size, 1 << 63), (tree_size, 16 << 30),
                 (records, len(good)), (names, len(good)), (tree, (1 << 64) - 1)]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.zar"
            for field, value in cases:
                with self.subTest(field=field, value=value):
                    changed = list(footer)
                    changed[field] = value
                    path.write_bytes(good[:-zarchive.FOOTER.size] + zarchive.FOOTER.pack(*changed))
                    with self.assertRaises(ValueError):
                        zarchive.ZArchiveReader(path)

    def test_block_past_the_end_is_an_error(self):
        data = bytearray(FIXTURE.read_bytes())
        records = zarchive.FOOTER.unpack(data[-zarchive.FOOTER.size:])[2]
        data[records:records + 8] = len(data).to_bytes(8)
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(data)
            handle.flush()
            with self.assertRaises(ValueError):
                zarchive.ZArchiveReader(handle.name).read(0, 1)


if __name__ == "__main__":
    unittest.main()
