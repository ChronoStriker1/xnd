"""Summarise nlserve JSON-lines logs: console traces and requests, starting at a line number."""

import json
import sys


def main(argv):
    path, start = argv[1], int(argv[2]) if len(argv) > 2 else 0
    with open(path) as handle:
        for number, line in enumerate(handle):
            if number < start:
                continue
            r = json.loads(line)
            t = f"{r['time'] % 1000:8.3f}"
            if r["event"] == "xbox-trace":
                print(t, "TRACE", r["text"], r["value"])
            elif r["event"] in ("udp-request", "udp-error"):
                print(t, r["event"], "op", r["op"], "offset", r["offset"], "length", r["length"], r.get("status", ""))
            else:
                print(t, r["event"])


if __name__ == "__main__":
    main(sys.argv)
