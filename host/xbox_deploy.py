"""Upload a test XBE to its own directory on the Xbox over FTP, read it back, and optionally launch it.

Credentials come from XBOX_FTP_USER and XBOX_FTP_PASSWORD. Deployments go under /E/Netloader only.
"""

import argparse
import ftplib
import hashlib
import io
import os
from pathlib import PurePosixPath, Path
import sys

ROOT = PurePosixPath("/E/Netloader")


def ensure_dirs(ftp, path):
    current = PurePosixPath("/")
    for part in path.parts[1:]:
        current /= part
        try:
            ftp.cwd(str(current))
        except ftplib.error_perm:
            ftp.mkd(str(current))


def names(ftp, directory):
    lines = []
    ftp.retrlines(f"LIST {directory}", lines.append)
    return {line.split(None, 8)[8] for line in lines if len(line.split(None, 8)) == 9}


def deploy(ftp, local, name):
    target_dir = ROOT / name
    data = local.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    ensure_dirs(ftp, target_dir)
    staging, final = target_dir / "default.xbe.part", target_dir / "default.xbe"
    ftp.storbinary(f"STOR {staging}", io.BytesIO(data))
    if "default.xbe" in names(ftp, target_dir):
        ftp.delete(str(final))
    ftp.rename(str(staging), str(final))
    readback = io.BytesIO()
    ftp.retrbinary(f"RETR {final}", readback.write)
    if hashlib.sha256(readback.getvalue()).hexdigest() != digest:
        raise RuntimeError(f"read-back of {final} does not match {local}")
    return final, digest, len(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xbe", type=Path)
    parser.add_argument("--name", required=True, help="subdirectory of /E/Netloader")
    parser.add_argument("--host", required=True)
    parser.add_argument("--launch", action="store_true", help="launch with the FTP server's SITE EXEC command")
    args = parser.parse_args(argv)
    if "/" in args.name or args.name in {"", ".", ".."}:
        parser.error("--name must be a single directory name")

    ftp = ftplib.FTP()
    ftp.connect(args.host, 21, timeout=30)
    if "UnleashX FTP Server" not in ftp.getwelcome():
        raise RuntimeError("unexpected FTP server identity")
    ftp.login(os.environ["XBOX_FTP_USER"], os.environ["XBOX_FTP_PASSWORD"])
    final, digest, size = deploy(ftp, args.xbe, args.name)
    print(f"uploaded and read back {final} ({size} bytes, sha256 {digest})", flush=True)
    if args.launch:
        windows_path = "E:\\" + "\\".join(final.parts[2:])
        print(ftp.sendcmd(f"SITE EXEC {windows_path}"), flush=True)
    else:
        ftp.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
