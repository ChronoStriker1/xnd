"""Print a file from under /E/Netloader on the Xbox over FTP."""

import ftplib
import os
import sys


def main(argv):
    host, relative = argv[1], argv[2]
    ftp = ftplib.FTP()
    ftp.connect(host, 21, timeout=30)
    ftp.login(os.environ["XBOX_FTP_USER"], os.environ["XBOX_FTP_PASSWORD"])
    ftp.retrbinary(f"RETR /E/Netloader/{relative}", sys.stdout.buffer.write)
    ftp.quit()


if __name__ == "__main__":
    main(sys.argv)
