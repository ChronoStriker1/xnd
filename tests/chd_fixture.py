"""Write small CHD v5 files, uncompressed inside, for tests that need many different images."""

import binascii
import hashlib
from pathlib import Path
import struct
import subprocess

HUNK = 4096


def content(path, size):
    out = bytearray()
    counter = 0
    while len(out) < size:
        out += hashlib.sha256(f"{path}:{counter}".encode()).digest()
        counter += 1
    return bytes(out[:size])


def write_chd(path, data):
    hunks = [data[at:at + HUNK].ljust(HUNK, b"\0") for at in range(0, len(data), HUNK)]
    entries = b"".join(struct.pack(">IQ", 4 << 24 | HUNK, (124 + i * HUNK) << 16 | binascii.crc_hqx(hunk, 0xFFFF))
                       for i, hunk in enumerate(hunks))
    bits = "0100" * 16 + "0100" * len(hunks) + "".join(f"{binascii.crc_hqx(hunk, 0xFFFF):016b}" for hunk in hunks)
    bits += "0" * (-len(bits) % 8)
    packed = int(bits, 2).to_bytes(len(bits) // 8)
    map_header = struct.pack(">I6sHBBBx", len(packed), (124).to_bytes(6), binascii.crc_hqx(entries, 0xFFFF), 0, 0, 0)
    digest = hashlib.sha1(data).digest()
    header = struct.pack(">8sII4s12x3Q2I20s20s20x", b"MComprHD", 124, 5, b"zstd", len(data),
                         124 + len(hunks) * HUNK, 0, HUNK, 2048, digest, digest)
    path.write_bytes(header + b"".join(hunks) + map_header + packed)


def fake_chdman(command, **_):
    options = dict(zip(command[3::2], command[4::2]))
    write_chd(Path(options["-o"]), Path(options["-i"]).read_bytes())
    return subprocess.CompletedProcess(command, 0, stderr="")
