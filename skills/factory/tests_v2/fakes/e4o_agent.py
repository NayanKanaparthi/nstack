#!/usr/bin/env python3
"""Offline agent for the E4 ownership-retry real-driver tests."""

import json
import os
import re
import sys
from pathlib import Path


def append(path, value):
    data = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
    descriptor = os.open(str(path), os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, data)
    finally:
        os.close(descriptor)


def main():
    fixture = Path(sys.argv[1])
    prompt = sys.stdin.read()
    match = re.search(r"^Piece:\s+(?:Part\s+)?([A-Za-z0-9._-]+)\s*$", prompt, re.M)
    piece = match.group(1) if match else "UNKNOWN"
    role = "checker" if "Reply with one JSON object" in prompt else "builder"
    append(fixture / "events.jsonl", {
        "cwd": os.getcwd(), "piece": piece, "role": role,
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
