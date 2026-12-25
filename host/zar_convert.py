"""Convert Xbox XISO or Redump images to ZArchive (.zar) and verify the result file by file.

usage: zar_convert.py convert IMAGE [OUTPUT.zar]
       zar_convert.py verify IMAGE ARCHIVE.zar
"""

import contextlib
import fcntl
import os
from pathlib import Path
import sys

import library
import xdvdfs
import zarchive

CHUNK = 1 << 20


def image_reader(handle, offset):
    def read(at, length):
        data = os.pread(handle.fileno(), length, offset + at)
        if len(data) != length:
            raise OSError(f"short read at {offset + at}")
        return data
    return read


def image_entries(path):
    handle = open(path, "rb")
    offset = library.game_partition(handle)
    if offset is None:
        raise ValueError(f"{path} has no XDVDFS game partition")
    read = image_reader(handle, 0)
    return handle, offset, list(xdvdfs.walk(read, offset))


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
    handle, offset, entries = image_entries(image)
    with handle:
        read = image_reader(handle, offset)
        writer = zarchive.ZArchiveWriter(partial)
        try:
            for path, _, _, is_directory in entries:
                if is_directory:
                    writer.add_directory(path)
            files = sorted((e for e in entries if not e[3]), key=lambda e: (e[1], e[0]))
            for path, sector, size, _ in files:
                start = sector * xdvdfs.SECTOR
                writer.add_file(path, (read(start + at, min(CHUNK, size - at)) for at in range(0, size, CHUNK)))
            writer.close()
        except BaseException:
            writer.abort()
            raise
    return len(files)


def convert(image, output, log=print):
    with partial_file(output) as partial:
        count = write_archive(image, partial)
    log(f"{output.name}: {count} files, {os.path.getsize(image)} -> {os.path.getsize(output)} bytes")


def virtual_disc(reader):
    dirs = [p for p, n in reader.walk() if not n.is_file]
    files = sorted(((p, n.size, n.offset) for p, n in reader.walk() if n.is_file), key=lambda f: f[2])
    return xdvdfs.VirtualDisc(files, reader.read, directories=dirs)


def verify(image, archive):
    """Compare every file in the image with the same file read back through the virtual disc."""
    handle, offset, entries = image_entries(image)
    original = {p.upper(): (s, n) for p, s, n, d in entries if not d}
    disc = virtual_disc(zarchive.ZArchiveReader(archive))
    rebuilt = {p.upper(): (s, n) for p, s, n, d in xdvdfs.walk(disc.read) if not d}
    if original.keys() != rebuilt.keys():
        raise ValueError(f"file lists differ: {sorted(original.keys() ^ rebuilt.keys())[:10]}")
    read_image = image_reader(handle, offset)
    for path, (sector, size) in original.items():
        new_sector, new_size = rebuilt[path]
        start, new_start = sector * xdvdfs.SECTOR, new_sector * xdvdfs.SECTOR
        if size != new_size or any(
                read_image(start + at, min(CHUNK, size - at)) != disc.read(new_start + at, min(CHUNK, size - at))
                for at in range(0, size, CHUNK)):
            raise ValueError(f"{path} differs")
    handle.close()
    return len(original)


def main(argv):
    if len(argv) >= 3 and argv[1] == "convert":
        image = Path(argv[2])
        convert(image, Path(argv[3]) if len(argv) > 3 else image.with_suffix(".zar"))
    elif len(argv) == 4 and argv[1] == "verify":
        print(f"{verify(Path(argv[2]), Path(argv[3]))} files identical")
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
