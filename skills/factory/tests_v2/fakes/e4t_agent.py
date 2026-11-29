#!/usr/bin/env python3
"""Offline builder and checker used only by the E4 retry lock tests."""

import json
import os
import re
import sys
from pathlib import Path


def append(path, item):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(item, sort_keys=True) + "\n")


def main():
    root = Path(sys.argv[1])
    prompt = sys.stdin.read()
    match = re.search(r"^Piece:\s+(?:Part\s+)?([A-Za-z0-9._-]+)\s*$", prompt, re.M)
    piece = match.group(1) if match else "UNKNOWN"
    role = "checker" if "Reply with one JSON object" in prompt else "builder"
    append(root / "events.jsonl", {
        "piece": piece, "role": role, "prompt": prompt, "cwd": os.getcwd(),
    })
    if role == "builder":
        Path(piece.lower() + ".txt").write_text("approved work for %s\n" % piece)
        print("built %s" % piece)
        return 0
    criteria = re.findall(r"^-\s+(G[0-9A-Za-z_.-]+):", prompt, re.M)
    print(json.dumps({
        "verdict": "approved", "rubric_pass": criteria, "rubric_fail": [],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
