import socket
import struct
import sys
import tempfile
import types
import threading
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import nlserve  # noqa: E402

# First four bytes and CRC-32 of each sector, printed by tests/pattern_vectors.c
# from the C implementation the Xbox probe uses.
C_VECTORS = {
    0: ("1fc7ae40", 0x7439854C),
    1: ("8d3cd5f7", 0x2826C975),
    2: ("af162f62", 0xFECBA40B),
    4095: ("e7827f34", 0xC21CA856),
    0x12345678: ("239fd230", 0x752D43D8),
}


class PatternTest(unittest.TestCase):
    def test_matches_c_implementation(self):
        for sector, (head, crc) in C_VECTORS.items():
            data = nlserve.pattern_sector(sector)
            self.assertEqual(len(data), 2048)
            self.assertEqual(data[:4].hex(), head)
            self.assertEqual(zlib.crc32(data), crc)

    def test_unaligned_read_spans_sectors(self):
        image = nlserve.PatternImage(3 * 2048 + 100)
        expected = nlserve.pattern_sector(0)[2000:] + nlserve.pattern_sector(1)[:52]
        self.assertEqual(image.read(2000, 100), expected)
        self.assertEqual(image.read(3 * 2048, 100), nlserve.pattern_sector(3)[:100])


class ServerTest(unittest.TestCase):
    def serve(self, image):
        server = nlserve.Server(("127.0.0.1", 0), image, None, False, idle_timeout=5)
        server.log = lambda record: self.records.append(record)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        sock = socket.create_connection(server.server_address, timeout=5)
        self.addCleanup(sock.close)
        return sock

    def setUp(self):
        self.records = []

    def call(self, sock, op, request_id, length=0, offset=0, payload=b""):
        sock.sendall(struct.pack("<4sIIIQ", b"NLR1", op, request_id, length, offset) + payload)
        magic, got_id, status, size = struct.unpack("<4sIiI", nlserve.recv_exact(sock, 16))
        self.assertEqual((magic, got_id), (b"NLR1", request_id))
        return status, nlserve.recv_exact(sock, size) if size else b""

    def test_pattern_info_read_and_errors(self):
        size = 5 * 2048 + 7
        sock = self.serve(nlserve.PatternImage(size))
        status, info = self.call(sock, 1, 1)
        whole = b"".join(nlserve.pattern_sector(s) for s in range(6))[:size]
        self.assertEqual((status, struct.unpack("<QII", info)), (0, (size, 0, zlib.crc32(whole))))
        self.assertEqual(self.call(sock, 2, 2, 10, size - 10), (0, whole[-10:]))
        self.assertEqual(self.call(sock, 2, 3, 11, size - 10), (2, b""))
        self.assertEqual(self.call(sock, 2, 4, 0, 0), (1, b""))
        self.assertEqual(self.call(sock, 2, 5, 65537, 0), (1, b""))
        self.assertEqual(self.call(sock, 9, 6), (1, b""))
        self.assertEqual(self.call(sock, 3, 7, 5, 0, b"hello"), (0, b""))
        self.assertIn({"event": "log", "peer": "127.0.0.1", "text": "hello"},
                      [{k: r[k] for k in r if k != "time"} for r in self.records])

    def test_file_image(self):
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"0123456789")
            handle.flush()
            sock = self.serve(nlserve.FileImage(Path(handle.name)))
            status, info = self.call(sock, 1, 1)
            self.assertEqual(struct.unpack("<QII", info), (10, 1, zlib.crc32(b"0123456789")))
            self.assertEqual(self.call(sock, 2, 2, 4, 3), (0, b"3456"))
            self.assertEqual(self.call(sock, 2, 3, 4, 7), (2, b""))

    def test_bad_magic_closes_connection(self):
        sock = self.serve(nlserve.PatternImage(2048))
        sock.sendall(struct.pack("<4sIIIQ", b"XXXX", 2, 9, 1, 0))
        magic, got_id, status, size = struct.unpack("<4sIiI", nlserve.recv_exact(sock, 16))
        self.assertEqual((magic, got_id, status, size), (b"NLR1", 9, 1, 0))
        self.assertEqual(sock.recv(1), b"")


class UdpTest(unittest.TestCase):
    def request(self, op, request_id, length, offset, volume=0):
        return struct.pack("<4sIIIQI", b"NLU2", op, request_id, length, offset, volume)

    def test_read_is_chunked_and_complete(self):
        image = nlserve.PatternImage(10 * 2048)
        replies = nlserve.udp_replies(nlserve.single_volume(image), self.request(2, 7, 2500, 100))
        self.assertEqual(len(replies), 3)
        data = b""
        for at, reply in zip((0, 1024, 2048), replies):
            self.assertEqual(struct.unpack_from("<4sIiII", reply), (b"NLU2", 7, 0, at, 2500))
            data += reply[20:]
        self.assertEqual(data, nlserve.pattern_sector(0)[100:] + nlserve.pattern_sector(1)[:552])

    def test_info_and_errors(self):
        image = nlserve.PatternImage(4096)
        volumes = nlserve.single_volume(image)
        info = nlserve.udp_replies(volumes, self.request(1, 1, 0, 0))
        self.assertEqual(struct.unpack("<QII", info[0][20:]), (4096, 0, image.crc32))
        status = lambda replies: struct.unpack_from("<4sIiII", replies[0])[2]
        self.assertEqual(status(nlserve.udp_replies(volumes, self.request(2, 2, 1, 4096))), 2)
        self.assertEqual(status(nlserve.udp_replies(volumes, self.request(2, 3, 32769, 0))), 1)
        self.assertEqual(status(nlserve.udp_replies(volumes, self.request(2, 4, 16, 0, volume=5))), 1)
        self.assertIsNone(nlserve.udp_replies(volumes, b"NLU1" + bytes(24)))

    def test_damaged_zar_block_is_an_io_error(self):
        import library
        import zarchive
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "damaged.zar"
            writer = zarchive.ZArchiveWriter(path)
            writer.add_file("default.xbe", [bytes(65536)])
            writer.close()
            with path.open("r+b") as handle:
                handle.write(bytes(8))
            image = library.ArchiveDisc(path)
            offset = image.size - 65536
            reply, = nlserve.udp_replies({0: image}, struct.pack("<4sIIIQI", b"NLU2", 2, 7, 2048, offset, 0))
            self.assertEqual(struct.unpack("<4sIiII", reply), (b"NLU2", 7, 3, 0, 2048))
            status, body, reason = nlserve.handle_request(image, 2, 2048, offset, b"")
            self.assertEqual((status, body), (3, b""))
            self.assertIn("block 0 is damaged", reason)
            self.assertEqual(len(image.archive.cache), 0)
            self.assertFalse(image.archive.lock.locked())

    def test_loop_answers_after_failed_reads_and_sends(self):
        class BrokenImage:
            size, kind, crc32 = 4096, 1, 0

            def read(self, offset, length):
                raise struct.error("bad table")

        class FlakySocket:
            def __init__(self, sock):
                self.recvfrom = sock.recvfrom
                self.sock = sock
                self.failures = 1

            def sendto(self, data, peer):
                if self.failures:
                    self.failures -= 1
                    raise OSError("send failed")
                self.sock.sendto(data, peer)

        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.settimeout(5)
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        volumes = {0: nlserve.BytesImage(b"healthy"), 1: BrokenImage()}
        records = []
        for op, request_id, volume in ((1, 1, 0), (1, 2, 0), (2, 3, 1)):
            client.sendto(self.request(op, request_id, 4 if op == 2 else 0, 0, volume), server.getsockname())
        threading.Thread(target=nlserve.serve_udp, args=(FlakySocket(server), volumes, records.append, False),
                         daemon=True).start()
        self.assertEqual(struct.unpack_from("<4sIi", client.recv(2048)), (b"NLU2", 2, 0))
        self.assertEqual(struct.unpack_from("<4sIi", client.recv(2048)), (b"NLU2", 3, 3))
        client.sendto(self.request(2, 4, 7, 0), server.getsockname())
        self.assertEqual(client.recv(2048)[20:], b"healthy")
        errors = {r["event"]: r["error"] for r in records if "error" in r}
        self.assertIn("send failed", errors["udp-failed"])
        self.assertIn("bad table", errors["read-failed"])

    def test_only_newest_queued_read_per_peer_is_served(self):
        a, b = ("10.0.0.2", 1), ("10.0.0.3", 1)
        batch = [(self.request(2, 1, 16, 0), a), (self.request(3, 0, 5, 0) + b"trace", a),
                 (self.request(2, 2, 16, 0), b), (self.request(2, 3, 16, 0), a),
                 (self.request(1, 4, 0, 0), a), (self.request(2, 5, 16, 0), a)]
        self.assertEqual(nlserve.superseded_reads(batch), {0, 3})

    def test_serve_udp_skips_superseded_reads(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.settimeout(5)
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        for request_id in (1, 2, 3):
            client.sendto(self.request(2, request_id, 16, 0), server.getsockname())
        volumes = nlserve.single_volume(nlserve.PatternImage(4096))
        threading.Thread(target=nlserve.serve_udp, args=(server, volumes, lambda r: None, False),
                         daemon=True).start()
        reply = client.recv(2048)
        self.assertEqual(struct.unpack_from("<4sI", reply), (b"NLU2", 3))
        client.settimeout(0.3)
        with self.assertRaises(socket.timeout):
            client.recv(2048)

    def test_library_volumes(self):
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"x" * 100 + b"game partition")
            handle.flush()
            game = types.SimpleNamespace(disc=nlserve.FileImage(Path(handle.name), 100, 14, checksum=False),
                                         cover=b"\1\2", volume=9)
            volumes = nlserve.library_volumes([game], b"catalog")
            read = lambda volume, length: nlserve.udp_replies(volumes, self.request(2, 1, length, 0, volume))[0][20:]
            self.assertEqual(read(9, 14), b"game partition")
            self.assertEqual(read(nlserve.CATALOG_VOLUME, 7), b"catalog")
            self.assertEqual(read(nlserve.COVER_VOLUME | 9, 2), b"\1\2")
            self.assertNotIn(0, volumes)

    def test_library_refresher_rescans_on_change(self):
        import library
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            metadata = library.Metadata(folder / "cache", None, offline=True)
            logs = []
            sig = nlserve.library_signature([folder], library.image_files)
            refresh = nlserve.make_library_refresher([folder], metadata, logs.append, sig)
            volumes = {}
            self.assertFalse(refresh(volumes))
            (folder / "new.iso").write_bytes(b"not-an-xbox-iso")
            self.assertTrue(refresh(volumes))
            self.assertIn(nlserve.CATALOG_VOLUME, volumes)
            self.assertFalse(refresh(volumes))

    def test_set_patch_op(self):
        orig = nlserve.BytesImage(b"AAAA")
        patched = nlserve.BytesImage(b"BBBB")
        volumes = {0: orig}
        def handler(vols, vol, mask):
            vols[vol] = patched if mask else orig
            return vols[vol]
        r1 = nlserve.udp_replies(volumes, self.request(nlserve.OP_SET_PATCH, 1, 16, 1, 0), handler)
        self.assertEqual(struct.unpack_from("<4sIiII", r1[0])[2], nlserve.OK)
        self.assertEqual(volumes[0].read(0, 4), b"BBBB")
        r2 = nlserve.udp_replies(volumes, self.request(nlserve.OP_SET_PATCH, 2, 16, 0, 0), handler)
        self.assertEqual(struct.unpack_from("<4sIiII", r2[0])[2], nlserve.OK)
        self.assertEqual(volumes[0].read(0, 4), b"AAAA")


if __name__ == "__main__":
    unittest.main()
