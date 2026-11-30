"""Copy files to the Xbox over FTP under /E/XND (or --root), read them back, and optionally launch an XBE.

Credentials come from XBOX_FTP_USER and XBOX_FTP_PASSWORD.
"""

import argparse
import ftplib
import hashlib
import os
from pathlib import PurePosixPath, Path
import sys

ROOT = PurePosixPath("/E/XND")
CHUNK = 1 << 20


def ensure_dirs(ftp, path):
    current = PurePosixPath("/")
    for part in path.parts[1:]:
        current /= part
        try:
            ftp.cwd(str(current))
        except ftplib.error_perm:
            ftp.mkd(str(current))


def names(ftp, directory):
    ftp.cwd(str(directory))
    lines = []
    ftp.retrlines("LIST", lines.append)
    return {parts[8] for parts in (line.split(None, 8) for line in lines) if len(parts) == 9}


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def put(ftp, local, relative, root=ROOT):
    """Upload under a temporary name, rename into place, and verify a full read-back."""
    final = root / relative
    if final.suffix == "":
        raise ValueError("UnleashX turns extensionless uploads into directories; give the file an extension")
    ensure_dirs(ftp, final.parent)
    staging = final.with_name(final.name + ".part")
    expected = sha256_file(local)
    with local.open("rb") as handle:
        ftp.storbinary(f"STOR {staging}", handle, blocksize=CHUNK)
    if final.name in names(ftp, final.parent):
        ftp.delete(str(final))
    ftp.rename(str(staging), str(final))
    digest = hashlib.sha256()
    ftp.retrbinary(f"RETR {final}", digest.update, blocksize=CHUNK)
    if digest.hexdigest() != expected:
        raise RuntimeError(f"read-back of {final} does not match {local}")
    return final, expected, local.stat().st_size


def windows_path(final):
    return final.parts[1] + ":\\" + "\\".join(final.parts[2:])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument(
        "--root",
        type=PurePosixPath,
        default=ROOT,
        choices=[
            ROOT,
            PurePosixPath("/E/Applications/XND"),
            PurePosixPath("/E/Netloader"),
            PurePosixPath("/E/Applications/Netloader"),
        ],
        help="destination folder on the console",
    )
    parser.add_argument("--launch", metavar="RELATIVE_XBE", help="after uploading, launch this XBE with SITE EXEC")
    parser.add_argument("files", nargs="*", metavar="LOCAL=RELATIVE",
                        help="copy LOCAL to ROOT/RELATIVE")
    args = parser.parse_args(argv)
    pairs = []
    for spec in args.files:
        local, _, relative = spec.partition("=")
        rel = PurePosixPath(relative)
        if not relative or rel.is_absolute() or ".." in rel.parts:
            parser.error(f"bad destination in {spec!r}")
        pairs.append((Path(local), rel))

    ftp = ftplib.FTP()
    ftp.connect(args.host, 21, timeout=60)
    if "UnleashX FTP Server" not in ftp.getwelcome():
        raise RuntimeError("unexpected FTP server identity")
    ftp.login(os.environ["XBOX_FTP_USER"], os.environ["XBOX_FTP_PASSWORD"])
    for local, relative in pairs:
        final, digest, size = put(ftp, local, relative, args.root)
        print(f"uploaded and read back {final} ({size} bytes, sha256 {digest})", flush=True)
    if args.launch:
        print(ftp.sendcmd(f"SITE EXEC {windows_path(args.root / args.launch)}"), flush=True)
    else:
        ftp.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
