#!/usr/bin/env python3
"""Entrypoint: copy PREDICTED.json (repo root) to /output/PREDICTED.json."""
import os
import shutil
import sys


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src = None
    for cand in (os.path.join(here, "PREDICTED.json"),
                 os.path.join(os.getcwd(), "PREDICTED.json")):
        if os.path.isfile(cand):
            src = cand
            break
    if src is None:
        print("PREDICTED.json not found", file=sys.stderr)
        return 1
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(src, "/output/PREDICTED.json")
    print("copied", src, "-> /output/PREDICTED.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
