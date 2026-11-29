#!/usr/bin/env python3
"""Offline role runner for the E4 company wiring regression tests."""

import json
import os
import re
import sys
from pathlib import Path


def append(path, value):
    data = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def main():
    root = Path(sys.argv[1])
    model = sys.argv[2]
    prompt = sys.stdin.read()
    piece_match = re.search(r"^Piece:\s+(?:Part\s+)?([A-Za-z0-9._-]+)\s*$", prompt, re.M)
    piece = piece_match.group(1) if piece_match else "UNKNOWN"
    if "Reply with one JSON object" in prompt:
        role = "checker"
    elif "Begin with: Outside diagnosis:" in prompt:
        role = "stuck-diagnosis"
    else:
        role = "maker"
    append(root / "events.jsonl", {
        "model": model, "piece": piece, "prompt": prompt, "role": role,
    })
    if role == "checker":
        criteria = re.findall(r"^-\s+(G[0-9A-Za-z_.-]+):", prompt, re.M)
        print(json.dumps({
            "rubric_fail": [], "rubric_pass": criteria, "verdict": "approved",
        }, sort_keys=True))
    elif role == "stuck-diagnosis":
        print("Outside diagnosis: inspect the repeated failing assertion.")
    else:
        Path("a.txt").write_text("work from %s\n" % model)
        print("made %s" % piece)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
