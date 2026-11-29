#!/usr/bin/env python3
"""Fast-test fixture that rejects A's first candidate and accepts every other candidate."""

import json
import subprocess
import sys
from pathlib import Path


def main():
    state = Path(sys.argv[1])
    try:
        seen = int(json.loads(state.read_text()).get("a_candidates", 0))
    except (OSError, ValueError, AttributeError):
        seen = 0
    subject = subprocess.run(
        ["git", "log", "-1", "--format=%s"], check=True, capture_output=True,
        text=True, timeout=3).stdout.strip()
    if subject == "factory: A approved":
        state.write_text(json.dumps({"a_candidates": seen + 1}) + "\n")
        if seen == 0:
            print("E4O_A_FAST_FAILURE")
            return 1
    print("fast fixture passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
