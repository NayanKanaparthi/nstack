#!/usr/bin/env python3
"""Deterministic file checker used by the C1 post-drive regression test."""

import sys
from pathlib import Path


def main():
    if sys.argv[1:2] == ["--fast"]:
        print("group fixture: ok")
        return 0
    criterion, relative = sys.argv[1:3]
    if Path(relative).is_file():
        print("test_%s ... ok" % criterion)
        return 0
    print("test_%s ... FAIL" % criterion)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
