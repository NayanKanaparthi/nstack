#!/usr/bin/env python3
"""Deterministic fast-test command for the E4 retry lock tests."""

import json
import sys
from pathlib import Path


MARKER = "E4T_FAST_FAILURE_MARKER"


def main():
    state = Path(sys.argv[1])
    mode = sys.argv[2]
    try:
        count = int(json.loads(state.read_text()).get("count", 0))
    except (OSError, ValueError, AttributeError):
        count = 0
    state.write_text(json.dumps({"count": count + 1}) + "\n")
    fail = mode == "always" or (mode == "once" and count == 0)
    if mode == "piece-a":
        fail = Path("a.txt").is_file()
    if fail:
        print("group fixture: FAIL")
        print(MARKER)
        return 1
    print("group fixture: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
