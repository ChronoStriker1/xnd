import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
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


if __name__ == "__main__":
    unittest.main()
