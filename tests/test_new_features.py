import base64
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

import cci
import cheats
import library
import nlserve
import webui
import xdvdfs


def make_fake_xbe(title_id=0x53450036, title="Test Game", regions=1):
    base = 0x10000
    cert_off = 0x200
    buf = bytearray(0x400)
    buf[:4] = b"XBEH"
    struct.pack_into("<I", buf, 0x104, base)
    struct.pack_into("<I", buf, 0x118, base + cert_off)
    struct.pack_into("<I", buf, cert_off + 8, title_id)
    enc = title.encode("utf-16-le")[:78]
    buf[cert_off + 0xC:cert_off + 0xC + len(enc)] = enc
    struct.pack_into("<I", buf, cert_off + 0xA0, regions)
    return bytes(buf)


def lz4_encode_zero_sector(size=2048):
    # Literal 1 zero byte, then RLE match offset=1 for remaining (size - 1) bytes.
    # Low nibble 15 encodes base match_len = 15 + 4 = 19; extra bytes add to 19.
    rem = size - 1 - 19
    out = bytearray([0x1F, 0x00, 0x01, 0x00])
    while rem >= 255:
        out.append(255)
        rem -= 255
    out.append(rem)
    return bytes(out)


def write_cci_part(path, sectors):
    """Write a valid libCCI v1 part from a list of 2048-byte sector buffers."""
    entries = []
    body = bytearray()
    pos = 32
    zero_lz4 = lz4_encode_zero_sector(2048)
    for sec in sectors:
        assert len(sec) == 2048
        if sec == bytes(2048):
            pad = (- (len(zero_lz4) + 1)) % 4
            entries.append((pos >> 2) | 0x80000000)
            body.append(pad)
            body.extend(zero_lz4)
            body.extend(bytes(pad))
            pos += 1 + len(zero_lz4) + pad
        else:
            entries.append(pos >> 2)
            body.extend(sec)
            pos += 2048
    index_offset = pos
    entries.append(index_offset >> 2)
    header = cci.CCI_HEADER.pack(cci.CCI_MAGIC, 32, len(sectors) * 2048, index_offset, 2048, 1, 2, 0)
    idx_bytes = b"".join(struct.pack("<I", e) for e in entries)
    Path(path).write_bytes(header + bytes(body) + idx_bytes)


class TestCCI(unittest.TestCase):
    def test_lz4_rle_zero_and_literals(self):
        comp = lz4_encode_zero_sector(2048)
        self.assertEqual(cci.lz4_decompress_block(comp, 2048), bytes(2048))
        # Pure literal block of 16 bytes
        raw = bytes(range(16))
        lit_block = bytes([0xF0, 1]) + raw
        self.assertEqual(cci.lz4_decompress_block(lit_block, 16), raw)

    def test_damaged_index_is_an_error_not_zeros(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.cci"
            write_cci_part(path, [bytes([n]) * 2048 for n in range(1, 5)])
            good = path.read_bytes()
            index = cci.CCI_HEADER.unpack(good[:32])[3]
            for entry in (good[index:index + 4], struct.pack("<I", 1)):
                path.write_bytes(good[:index + 4] + entry + good[index + 8:])
                disc = cci.CCIDisc(path)
                self.addCleanup(disc.close)
                with self.assertRaises(ValueError):
                    disc.read(0, 2048)

    def test_single_and_split_cci_probe_and_read(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            xbe = make_fake_xbe(0x4D530004, "Halo CCI", regions=1)
            payload = b"HELLO-CCI-WORLD" * 200
            vdisc = xdvdfs.VirtualDisc(
                [("default.xbe", len(xbe), 0), ("data.bin", len(payload), len(xbe))],
                lambda off, n: (xbe + payload)[off:off + n],
            )
            full_iso = vdisc.read(0, vdisc.size)
            sectors = [full_iso[i:i + 2048] for i in range(0, len(full_iso), 2048)]

            # Single-part .cci
            single = td / "Halo (USA).cci"
            write_cci_part(single, sectors)
            probed = library.probe_image(single)
            self.assertIsNotNone(probed)
            disc, tid, name, regions = probed
            self.assertEqual(tid, 0x4D530004)
            self.assertEqual(name, "Halo CCI")
            self.assertEqual(regions, 1)
            self.assertEqual(disc.read(0, len(full_iso)), full_iso)
            disc.close()

            # Split .1.cci + .2.cci
            split_dir = td / "split"
            split_dir.mkdir()
            mid = len(sectors) // 2
            p1 = split_dir / "Game.1.cci"
            p2 = split_dir / "Game.2.cci"
            write_cci_part(p1, sectors[:mid])
            write_cci_part(p2, sectors[mid:])
            self.assertTrue(cci.is_secondary_split(p2))
            self.assertFalse(cci.is_secondary_split(p1))
            found = library.image_files([split_dir])
            self.assertEqual(found, [p1])
            sdisc, stid, _, _ = library.probe_image(p1)
            self.assertEqual(stid, 0x4D530004)
            self.assertEqual(sdisc.read(0, len(full_iso)), full_iso)
            sdisc.close()


class TestFolderDiscAndMultiDisc(unittest.TestCase):
    def test_folder_disc_and_multidisc_grouping(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            g1 = td / "Shenmue II (USA) (Disc 1)"
            g2 = td / "Shenmue II (USA) (Disc 2)"
            for idx, folder in enumerate((g1, g2), start=1):
                (folder / "sub").mkdir(parents=True)
                (folder / "default.xbe").write_bytes(make_fake_xbe(0x4D530010, f"Shenmue D{idx}", regions=1))
                (folder / "sub" / "hello.txt").write_bytes(f"disc-{idx}".encode())

            found = library.image_files([td])
            self.assertEqual(len(found), 2)
            meta = library.Metadata(td / "cache", offline=True)
            games = library.scan([td], meta, log=lambda *_: None)
            self.assertEqual(len(games), 2)
            self.assertEqual([g.format for g in games], ["FOLDER", "FOLDER"])
            self.assertEqual([g.disc_num for g in games], [1, 2])
            self.assertEqual([g.disc_total for g in games], [2, 2])
            self.assertEqual(games[0].disc_group, games[1].disc_group)
            # Verify readable XDVDFS content
            entries = dict((p.lower(), (s, n)) for p, s, n, d in xdvdfs.walk(games[0].disc.read) if not d)
            sec, sz = entries["sub/hello.txt"]
            self.assertEqual(games[0].disc.read(sec * 2048, sz), b"disc-1")
            for g in games:
                g.disc.close()

    def test_parse_disc_number_keeps_dots_in_folder_names(self):
        self.assertEqual(library.parse_disc_number("Dr. Muto (Disc 1)"), ("dr. muto", 1))
        self.assertEqual(library.parse_disc_number("Dr. Muto (Disc 2)"), ("dr. muto", 2))
        self.assertEqual(library.parse_disc_number("Dr. Muto (Disc 1).iso"), ("dr. muto", 1))
        self.assertEqual(library.parse_disc_number("Dr. Muto (Disc 2).ZAR"), ("dr. muto", 2))
        g1 = library.Game(Path("/games/Dr. Muto (Disc 1)"), None, 1, "Dr. Muto", 1, library.GameInfo())
        g2 = library.Game(Path("/games/Dr. Muto (Disc 2)"), None, 1, "Dr. Muto", 1, library.GameInfo())
        library.assign_disc_groups([g1, g2])
        self.assertEqual([(g.disc_group, g.disc_num, g.disc_total) for g in (g1, g2)],
                         [("dr. muto", 1, 2), ("dr. muto", 2, 2)])


class TestDiscoveryTelemetryAndWebUI(unittest.TestCase):
    def test_udp_discover_and_telemetry(self):
        vols = {0: nlserve.BytesImage(b"A" * 4096), 1: nlserve.BytesImage(b"B" * 4096)}
        req = nlserve.UDP_REQUEST.pack(nlserve.UDP_MAGIC, nlserve.OP_DISCOVER, 77, 0, 0, 0)
        replies = nlserve.udp_replies(vols, req)
        self.assertEqual(len(replies), 1)
        magic, rid, status, at, total = nlserve.UDP_HEADER.unpack_from(replies[0], 0)
        self.assertEqual((magic, rid, status, at, total), (nlserve.UDP_MAGIC, 77, nlserve.OK, 0, 16))
        ver, count, _, _ = nlserve.DISCOVER_PAYLOAD.unpack_from(replies[0], nlserve.UDP_HEADER.size)
        self.assertEqual((ver, count), (2, 2))

        tel = nlserve.Telemetry()
        tel.record_request("192.0.2.10", nlserve.OP_READ, 0, 32768, nlserve.OK)
        tel.record_trace("192.0.2.10", "vnic: connected, traps", 0x3A)
        tel.record_trace("192.0.2.10", "vnic: tx_rx", (12 << 16) | 34)
        snap = tel.snapshot()
        self.assertTrue(snap["playing"])
        self.assertEqual(snap["reads"], 1)
        self.assertEqual(snap["bytes_served"], 32768)
        self.assertEqual(snap["vnic"], {"state": "connected", "traps": 58, "tx": 12, "rx": 34})

    def test_webui_status_cheats_and_convert(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            lib_dir = td / "lib"
            lib_dir.mkdir()
            cache_dir = td / "cache"
            cheat_dir = cache_dir / "cheats"
            cheat_dir.mkdir(parents=True)

            # Build a tiny valid ISO for conversion + cheat testing
            xbe = make_fake_xbe(0x53450036, "OutRun Test", regions=1)
            vdisc = xdvdfs.VirtualDisc([("default.xbe", len(xbe), 0)], lambda o, n: xbe[o:o + n])
            iso_path = lib_dir / "OutRun (USA).iso"
            iso_path.write_bytes(vdisc.read(0, vdisc.size))

            meta = library.Metadata(cache_dir, offline=True)
            tel = nlserve.Telemetry()
            activity = {"playing": False, "telemetry": tel}
            load_into, _, _ = nlserve.make_library_controllers(
                [lib_dir], meta, lambda *_: None, [cheat_dir], activity=activity)
            volumes = {}
            load_into(volumes)

            srv = webui.start_web_server(
                "127.0.0.1", 0, load_into.get_games, meta, lambda: load_into(volumes),
                activity=activity, telemetry=tel, get_cheats=load_into.get_cheats,
                cheat_write_dir=cheat_dir, zar_out_dir=cache_dir / "zar")
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                # 1. /api/status
                with urllib.request.urlopen(f"{base}/api/status") as r:
                    st = json.loads(r.read())
                self.assertIn("vnic", st)
                self.assertIn("convert", st)

                # 2. Save JSON cheat + upload IPS patch
                pack = {
                    "title_id": "53450036",
                    "cheats": [{"name": "Infinite Time", "memory": [{"op": "write32", "addr": "0x10000", "value": "99"}]}],
                }
                req = urllib.request.Request(
                    f"{base}/api/cheats/53450036",
                    data=json.dumps({"json": json.dumps(pack)}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    self.assertTrue(json.loads(r.read())["saved"])

                ips_bytes = b"PATCH" + b"\x00\x00\x10\x00\x02AB" + b"EOF"
                req2 = urllib.request.Request(
                    f"{base}/api/cheats/53450036",
                    data=json.dumps({
                        "patch_name": "Wide.ips",
                        "patch_base64": base64.b64encode(ips_bytes).decode(),
                    }).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req2) as r:
                    self.assertTrue(json.loads(r.read())["saved"])

                with urllib.request.urlopen(f"{base}/api/cheats/53450036") as r:
                    cdata = json.loads(r.read())
                self.assertEqual(len(cdata["cheats"]), 2)
                self.assertEqual(cdata["patch_files"], ["Wide.ips"])
                by_name = {c["name"]: c for c in cdata["cheats"]}
                self.assertEqual(by_name["Infinite Time"]["kind"], "MEM")
                self.assertEqual(by_name["Infinite Time"]["mem_ops"], 1)
                self.assertEqual(by_name["Wide"]["kind"], "XBE")
                self.assertEqual(by_name["Wide"]["xbe_patches"], 1)
                both = cheats.CheatEntry(
                    name="Both",
                    xbe_patches=[cheats.XbePatch("offset", offset=0, replace=b"\x90")],
                    memory=[cheats.MemOp(3, 0x10000, 1)],
                )
                self.assertEqual(webui._serialize_cheat(both), {
                    "name": "Both",
                    "description": "",
                    "kind": "XBE+MEM",
                    "mem_ops": 1,
                    "xbe_patches": 1,
                })

                # Catalog bit 31 GAME_FLAG_HAS_CHEATS must be set
                cat_bytes = volumes[nlserve.CATALOG_VOLUME].read(0, volumes[nlserve.CATALOG_VOLUME].size)
                _, _, _, xbe_flags = struct.unpack_from("<IIQI", cat_bytes, library.CATALOG_HEADER.size)
                self.assertTrue(xbe_flags & library.GAME_FLAG_HAS_CHEATS)

                # Reject bad filename traversal
                bad_req = urllib.request.Request(
                    f"{base}/api/cheats/53450036",
                    data=json.dumps({"patch_name": "../evil.txt", "patch_base64": "QQ=="}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req)
                self.assertEqual(ctx.exception.code, 400)

                # 3. Convert ISO -> ZAR and wait for verification
                conv_req = urllib.request.Request(
                    f"{base}/api/convert",
                    data=json.dumps({"volume": 0}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(conv_req) as r:
                    self.assertEqual(r.status, 202)
                for _ in range(50):
                    with urllib.request.urlopen(f"{base}/api/convert/status") as r:
                        cs = json.loads(r.read())
                    if not cs["running"]:
                        break
                    time.sleep(0.05)
                self.assertTrue(cs["verified"], cs)
                self.assertTrue((lib_dir / "OutRun (USA).zar").is_file())
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
