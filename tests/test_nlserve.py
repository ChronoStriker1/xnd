import socket
import struct
import sys
import tempfile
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
    def request(self, op, request_id, length, offset):
        return struct.pack("<4sIIIQ", b"NLU1", op, request_id, length, offset)

    def test_read_is_chunked_and_complete(self):
        image = nlserve.PatternImage(10 * 2048)
        replies = nlserve.udp_replies(image, self.request(2, 7, 2500, 100))
        self.assertEqual(len(replies), 3)
        data = b""
        for at, reply in zip((0, 1024, 2048), replies):
            self.assertEqual(struct.unpack_from("<4sIiII", reply), (b"NLU1", 7, 0, at, 2500))
            data += reply[20:]
        self.assertEqual(data, nlserve.pattern_sector(0)[100:] + nlserve.pattern_sector(1)[:552])

    def test_info_and_errors(self):
        image = nlserve.PatternImage(4096)
        info = nlserve.udp_replies(image, self.request(1, 1, 0, 0))
        self.assertEqual(struct.unpack("<QII", info[0][20:]), (4096, 0, image.crc32))
        self.assertEqual(struct.unpack_from("<4sIiII", nlserve.udp_replies(image, self.request(2, 2, 1, 4096))[0])[2], 2)
        self.assertEqual(struct.unpack_from("<4sIiII", nlserve.udp_replies(image, self.request(2, 3, 32769, 0))[0])[2], 1)
        self.assertIsNone(nlserve.udp_replies(image, b"NLR1" + bytes(20)))


if __name__ == "__main__":
    unittest.main()
