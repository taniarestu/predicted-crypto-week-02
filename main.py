#!/usr/bin/env python3
"""Sandbox entrypoint: copy PREDICTED.json to /output/PREDICTED.json.

Offline and deterministic. Never deletes /output (it may be a mount point).
"""
import os
import shutil
import sys


def find_source():
    candidates = [
        "/bot/PREDICTED.json",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"),
        os.path.join(os.getcwd(), "PREDICTED.json"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def main():
    src = find_source()
    if src is None:
        print("PREDICTED.json not found", file=sys.stderr)
        return 1
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "PREDICTED.json")
    with open(src, "rb") as f:
        data = f.read()
    with open(dst, "wb") as f:
        f.write(data)
    # Byte-identical copy: no timestamps, no reformatting.
    print(f"copied {len(data)} bytes to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
