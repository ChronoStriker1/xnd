#!/usr/bin/env python3
"""Check the preserved research files against their recorded byte hashes."""

import argparse
import hashlib
import json
from pathlib import Path
import sys


def verify(root: Path) -> int:
    root = root.resolve()
    manifest_path = root / "research/source-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = manifest["files"]
        if not isinstance(files, list) or not files:
            raise ValueError("The manifest must contain a nonempty files list")
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAIL: cannot read the source manifest: {exc}", file=sys.stderr)
        return 1

    errors = []
    seen = set()
    sources = (root / "research/sources").resolve()
    for index, entry in enumerate(files):
        try:
            name = entry["localPath"]
            expected = entry["sha256"]
            if not isinstance(name, str) or not isinstance(expected, str):
                raise ValueError("localPath and sha256 must be strings")
            path = (root / name).resolve()
            if not path.is_relative_to(sources):
                raise ValueError("source path is outside research/sources")
            if name in seen:
                raise ValueError("duplicate source path")
            seen.add(name)
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != expected:
                raise ValueError("SHA-256 mismatch")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"entry {index + 1}: {exc}")

    actual_paths = {
        path.relative_to(root).as_posix()
        for path in sources.rglob("*")
        if path.is_file()
    }
    for name in sorted(actual_paths - seen):
        errors.append(f"unrecorded source file: {name}")

    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(f"PASS: {len(files)} research source snapshots match the manifest")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1],
        help="Project root containing research/source-manifest.json",
    )
    return verify(parser.parse_args().root)


if __name__ == "__main__":
    raise SystemExit(main())
