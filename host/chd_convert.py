"""Convert Xbox XISO or Redump images to CHD (.chd) with chdman and verify every byte.

usage: chd_convert.py convert IMAGE [OUTPUT.chd]
       chd_convert.py verify IMAGE ARCHIVE.chd
"""

import contextlib
import fcntl
import os
from pathlib import Path
import subprocess
import sys

import chd
import library
import xdvdfs

CHUNK = 1 << 20
HUNK_BYTES = 1 << 16
MAX_THREADS = 4


def image_entries(path):
    disc = library.PartitionFile(path, 0)
    offset = library.game_partition(disc.read, disc.size)
    if offset is None:
        disc.close()
        raise ValueError(f"{path} has no XDVDFS game partition")
    if offset:
        disc.close()
        disc = library.PartitionFile(path, offset)
    return disc, list(xdvdfs.walk(disc.read, 0))


@contextlib.contextmanager
def partial_file(output):
    partial = output.with_name(output.name + ".part")
    with open(partial, "ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = os.path.samestat(os.fstat(lock.fileno()), os.stat(partial))
        except (BlockingIOError, FileNotFoundError):
            locked = False
        if not locked:
            raise OSError(f"{output.name} is already being converted")
        try:
            yield partial
            os.fsync(lock.fileno())
            partial.rename(output)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise


def write_archive(image, partial):
    disc, entries = image_entries(image)
    disc.close()
    if any(size and sector * xdvdfs.SECTOR + size > disc.size for _, sector, size, _ in entries):
        raise OSError(f"{image.name} is truncated")
    result = subprocess.run(
        ["chdman", "createdvd", "-f", "-np", str(min(MAX_THREADS, os.process_cpu_count() or 1)),
         "-hs", str(HUNK_BYTES), "-c", "zstd", "-i", str(image), "-o", str(partial)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, errors="replace")
    if result.returncode:
        raise OSError(f"chdman failed: {' '.join(result.stderr.split())[-300:]}")


def convert(image, output, log=print):
    with partial_file(output) as partial:
        write_archive(image, partial)
        verify(image, partial)
    log(f"{output.name}: verified, {os.path.getsize(image)} -> {os.path.getsize(output)} bytes")


def verify(image, archive):
    """Compare every byte of the image with the archive as the server reads it."""
    size = os.path.getsize(image)
    disc = chd.CHDDisc(archive)
    if disc.size != size:
        raise ValueError(f"sizes differ: {size} and {disc.size} bytes")
    with open(image, "rb") as source:
        for at in range(0, size, CHUNK):
            if source.read(CHUNK) != disc.read(at, min(CHUNK, size - at)):
                raise ValueError(f"{Path(image).name} differs from its CHD near byte {at}")
    return size


def main(argv):
    if len(argv) >= 3 and argv[1] == "convert":
        image = Path(argv[2])
        convert(image, Path(argv[3]) if len(argv) > 3 else image.with_suffix(".chd"))
    elif len(argv) == 4 and argv[1] == "verify":
        print(f"{verify(Path(argv[2]), Path(argv[3]))} bytes identical")
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
