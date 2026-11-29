#!/usr/bin/env python3
"""Offline maker and checker used by the C1 post-drive regression test."""

import json
import re
import sys
from pathlib import Path


def main():
    prompt = sys.stdin.read()
    match = re.search(r"^Piece:\s+(?:Part\s+)?([A-Za-z0-9._-]+)\s*$", prompt, re.M)
    piece = match.group(1) if match else "UNKNOWN"
    if "Reply with one JSON object" in prompt:
        criteria = re.findall(r"^-\s+(G[0-9A-Za-z_.-]+):", prompt, re.M)
        print(json.dumps({"verdict": "approved", "rubric_pass": criteria,
                          "rubric_fail": []}, sort_keys=True))
        return 0
    Path(piece.lower() + ".txt").write_text("approved work for %s\n" % piece)
    print("made %s" % piece)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
