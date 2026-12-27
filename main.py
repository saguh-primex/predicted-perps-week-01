#!/usr/bin/env python3
"""Grader entrypoint: copy PREDICTED.json into /output/PREDICTED.json."""

import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "PREDICTED.json"
OUT_DIR = Path("/output")
DST = OUT_DIR / "PREDICTED.json"


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SRC, DST)
    print("OK")


if __name__ == "__main__":
    main()
