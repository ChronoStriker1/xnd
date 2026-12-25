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

    def answers_around_slow_read(self, before, during, volumes, patch_handler=None, activity=None, failures=0):
        started, finish = threading.Event(), threading.Event()
        read = volumes[0].read

        def slow_read(offset, length):
            started.set()
            finish.wait(5)
            return read(offset, length)

        volumes[0].read = slow_read
        server, *clients = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(3))
        for sock in (server, *clients):
            self.addCleanup(sock.close)
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(5)
        server.settimeout(None)
        pending = [OSError("send failed")] * failures

        def sendto(data, peer):
            if pending:
                raise pending.pop()
            server.sendto(data, peer)

        def recvfrom(*args):
            data, peer = server.recvfrom(*args)
            if data == b"stop":
                raise SystemExit
            return data, peer

        records = []
        for client, data in before:
            clients[client].sendto(data, server.getsockname())
        flaky = types.SimpleNamespace(recvfrom=recvfrom, sendto=sendto)
        thread = threading.Thread(target=nlserve.serve_udp, daemon=True,
                                  args=(flaky, volumes, records.append, True, None, patch_handler, activity))
        thread.start()
        self.assertTrue(started.wait(5))
        for client, data in (*during, (0, self.request(5, 99, 0, 0)), (1, self.request(5, 99, 0, 0))):
            clients[client].sendto(data, server.getsockname())
        finish.set()
        answers = ([], [])
        for client, got in zip(clients, answers):
            while (reply := client.recv(2048))[4:8] != b"\x63\0\0\0":
                got.append((*struct.unpack_from("<IiI", reply, 4), reply[20:]))
        clients[0].sendto(b"stop", server.getsockname())
        thread.join(5)
        return *answers, records

    def test_slow_read_is_answered_once_under_newest_id(self):
        activity = {"telemetry": nlserve.Telemetry()}
        trace = self.request(3, 0, 13, 0) + b"resend: offset"
        console, _, records = self.answers_around_slow_read(
            [(0, self.request(2, 1, 1500, 2))],
            [(0, trace), (0, self.request(2, 2, 1500, 2)), (0, trace), (0, self.request(2, 3, 1500, 2))],
            {0: nlserve.BytesImage(b"--" + b"a" * 1024 + b"b" * 476)}, activity=activity)
        self.assertEqual(console, [(3, 0, 0, b"a" * 1024), (3, 0, 1024, b"b" * 476)])
        self.assertEqual([r["id"] for r in records if r["event"] == "udp-request" and r["op"] == 2], [3])
        self.assertEqual(len([r for r in records if r["event"] == "xbox-trace"]), 2)
        seen = activity["telemetry"].snapshot()
        self.assertEqual((seen["reads"], seen["bytes_served"], seen["resends"]), (1, 1500, 2))
        self.assertTrue(activity["playing"])

    def test_slow_read_leaves_other_ranges_and_consoles_alone(self):
        for other, expected in ((self.request(2, 2, 3, 2), b"234"), (self.request(2, 2, 4, 3), b"3456"),
                                (self.request(2, 2, 4, 2 + (1 << 32)), None), (self.request(2, 2, 4, 2, 1), b"cdef")):
            with self.subTest(other=other):
                console, neighbour, _ = self.answers_around_slow_read(
                    [(0, self.request(2, 1, 4, 2))],
                    [(1, self.request(2, 8, 4, 2)), (0, other), (1, self.request(2, 9, 4, 2))],
                    {0: nlserve.BytesImage(b"0123456789"), 1: nlserve.BytesImage(b"abcdefgh")})
                self.assertEqual(console, [(1, 0, 0, b"2345"), (2, 0, 0, expected) if expected else (2, 2, 0, b"")])
                self.assertEqual(neighbour, [(9, 0, 0, b"2345")])

    def test_patch_during_slow_read_forces_fresh_read(self):
        first, patch, resend = self.request(2, 1, 4, 0), self.request(4, 2, 16, 1), self.request(2, 3, 4, 0)
        for sender, before, during in ((0, [(0, first)], [(0, patch), (0, resend)]),
                                       (1, [(0, first)], [(1, patch), (0, resend)]),
                                       (1, [(0, first), (1, patch)], [(0, resend)])):
            with self.subTest(sender=sender, before=len(before)):
                def patch_handler(volumes, volume, mask):
                    volumes[volume] = nlserve.BytesImage(b"BBBB")
                    return volumes[volume]
                *answers, _ = self.answers_around_slow_read(before, during, {0: nlserve.BytesImage(b"AAAA")},
                                                            patch_handler)
                self.assertEqual([a for a in answers[0] if a[0] != 2], [(1, 0, 0, b"AAAA"), (3, 0, 0, b"BBBB")])
                self.assertEqual([a[:3] for a in answers[sender] if a[0] == 2], [(2, 0, 0)])

    def test_slow_failed_read_leaves_the_resend_its_own_read(self):
        good = nlserve.BytesImage(b"0123456789").read
        for failures, last in ((1, (2, 0, 0, b"2345")), (2, (2, 3, 0, b""))):
            with self.subTest(failures=failures):
                pending = [OSError("transient")] * failures

                def read(offset, length):
                    if pending:
                        raise pending.pop()
                    return good(offset, length)

                image = nlserve.BytesImage(b"0123456789")
                image.read = read
                console, _, records = self.answers_around_slow_read(
                    [(0, self.request(2, 1, 4, 2))], [(0, self.request(2, 2, 4, 2))], {0: image})
                self.assertEqual(console, [(1, 3, 0, b""), last])
                self.assertEqual(len([r for r in records if r["event"] == "read-failed"]), failures)

    def test_failed_send_keeps_the_queued_resend(self):
        console, neighbour, records = self.answers_around_slow_read(
            [(0, self.request(2, 1, 4, 2))], [(0, self.request(2, 2, 4, 2)), (1, self.request(2, 8, 4, 2))],
            {0: nlserve.BytesImage(b"0123456789")}, failures=1)
        self.assertEqual((console, neighbour), ([(2, 0, 0, b"2345")], [(8, 0, 0, b"2345")]))
        self.assertEqual(len([r for r in records if r["event"] == "udp-failed"]), 1)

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

    def test_playing_expires_after_console_goes_silent(self):
        import library
        from unittest import mock
        from test_library import fake_xiso

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            games_dir = root / "games"
            games_dir.mkdir()
            (games_dir / "game.iso").write_bytes(fake_xiso(0x53450036, "OutRun2", 1))
            meta = library.Metadata(root / "cache", offline=True)
            tel = nlserve.Telemetry()
            activity = {"playing": False, "telemetry": tel}
            load_into, _, _ = nlserve.make_library_controllers(
                [games_dir], meta, lambda *_: None, activity=activity)
            volumes = {}
            self.assertIsNotNone(load_into(volumes))
            sock = types.SimpleNamespace(sendto=lambda *_: None, recvfrom=lambda *_: (_ for _ in ()).throw(BlockingIOError))
            now = [1000.0]
            with mock.patch.object(nlserve.time, "time", side_effect=lambda: now[0]):
                nlserve.serve_datagram(sock, self.request(nlserve.OP_READ, 1, 16, 0, 0), ("127.0.0.1", 1),
                                       volumes, lambda *_: None, False, None, None, activity, [])
                self.assertTrue(activity["playing"])
                self.assertIsNone(load_into(volumes))

                now[0] = 1100.0
                trace = self.request(nlserve.OP_LOG, 0, 5, 0, 0) + b"alive"
                nlserve.serve_datagram(sock, trace, ("127.0.0.1", 1),
                                       volumes, lambda *_: None, False, None, None, activity, [])
                now[0] = 1150.0
                self.assertIsNone(load_into(volumes))

                now[0] = 1221.0
                self.assertFalse(tel.snapshot()["playing"])
                self.assertIsNotNone(load_into(volumes))
                self.assertFalse(activity["playing"])


if __name__ == "__main__":
    unittest.main()
