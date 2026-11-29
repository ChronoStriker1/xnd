"""Set the title ID in an XBE's certificate, in place."""

import struct
import sys
from pathlib import Path


def main(argv):
    path, title_id = Path(argv[1]), int(argv[2], 0)
    data = bytearray(path.read_bytes())
    if data[:4] != b"XBEH":
        raise SystemExit(f"{path} is not an XBE")
    base, cert = struct.unpack_from("<I", data, 0x104)[0], struct.unpack_from("<I", data, 0x118)[0]
    struct.pack_into("<I", data, cert - base + 8, title_id)
    path.write_bytes(data)


if __name__ == "__main__":
    main(sys.argv)
