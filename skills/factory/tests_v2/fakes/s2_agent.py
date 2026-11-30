#!/usr/bin/env python3
"""Offline agent for the step 2 tests (results in any language, installed packages, fresh copies).

It stands in for the AI models only (no paid model in a test). Everything around it is real: the
driver, the piece copies, the installs, the checks and the merges. control.json in the fixture folder:
  write:        {piece: {path: text}}   files the maker writes in its copy, every round
  write_first:  {piece: {path: text}}   extra files the maker writes in its first round only
  look:         [path, ...]             files whose text the maker notes (None when missing)
  delay_s:      {piece: seconds}        how long the maker takes in its first round
  reject_first: [piece, ...]            the checker rejects the piece's first round
  fail:         [piece, ...]            the maker launch fails (exit 23)
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def append(path, value):
    data = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def events(root):
    try:
        return [json.loads(x) for x in (root / "events.jsonl").read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def main():
    root = Path(sys.argv[1])
    prompt = sys.stdin.read()
    match = re.search(r"^Piece:\s+(?:Part\s+)?([A-Za-z0-9._-]+)\s*$", prompt, re.M)
    piece = match.group(1) if match else "UNKNOWN"
    role = "checker" if "Reply with one JSON object" in prompt else "maker"
    try:
        control = json.loads((root / "control.json").read_text())
    except (OSError, ValueError):
        control = {}
    before = [e for e in events(root) if e.get("piece") == piece and e.get("role") == role
              and e.get("event") == "start"]
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
    seen = {}
    for path in control.get("look", []):
        try:
            seen[path] = Path(path).read_text()
        except OSError:
            seen[path] = None
    append(root / "events.jsonl", {"event": "start", "piece": piece, "role": role, "try": len(before) + 1,
                                    "cwd": os.getcwd(), "head": head, "seen": seen, "at": time.time()})
    if role == "maker" and piece in control.get("fail", []):
        return 23
    if role == "maker":
        if not before:
            time.sleep(float((control.get("delay_s") or {}).get(piece, 0)))
            for path, text in ((control.get("write_first") or {}).get(piece) or {}).items():
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text(text)
        for path, text in ((control.get("write") or {}).get(piece) or {}).items():
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text)
        print("made %s" % piece)
        return 0
    criteria = re.findall(r"^-\s+(G[0-9A-Za-z_.-]+):", prompt, re.M)
    if piece in control.get("reject_first", []) and not before:
        print(json.dumps({"verdict": "rejected", "rubric_pass": [], "rubric_fail": criteria,
                          "reasons": {c: "Try once more." for c in criteria}}))
        return 0
    print(json.dumps({"verdict": "approved", "rubric_pass": criteria, "rubric_fail": []}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
