#!/usr/bin/env python3
"""Deterministic check that rejects the first two E4 company rounds."""

import sys
from pathlib import Path


def main():
    if sys.argv[1:2] == ["--fast"]:
        print("group fixture: ok")
        return 0
    counter = Path(sys.argv[1])
    try:
        number = int(counter.read_text()) + 1
    except (OSError, ValueError):
        number = 1
    counter.write_text(str(number) + "\n")
    if number <= 2:
        print("test_G1.13_company_wiring ... FAIL")
        return 1
    print("test_G1.13_company_wiring ... ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
