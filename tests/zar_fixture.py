"""Deterministic file tree used to build and check tests/fixtures/sample.zar."""

import hashlib

FILES = {
    "default.xbe": 70000,
    "Media/Intro.bik": 66001,
    "media/empty.dat": 0,
    "media/sub/a.txt": 5,
    "MEDIA/sub/B.TXT": 65536,
    "Zeta.bin": 3,
}


def content(path, size):
    out = bytearray()
    counter = 0
    while len(out) < size:
        out += hashlib.sha256(f"{path}:{counter}".encode()).digest()
        counter += 1
    return bytes(out[:size])
