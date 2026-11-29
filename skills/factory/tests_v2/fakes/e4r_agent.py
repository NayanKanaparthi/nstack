#!/usr/bin/env python3
"""Offline agent used by the real-path E4 acceptance tests."""

import json
import os
import re
import signal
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


def read_control(root):
    try:
        return json.loads((root / "control.json").read_text())
    except (OSError, ValueError):
        return {}


def piece_from(prompt):
    match = re.search(r"^Piece:\s+(?:Part\s+)?([A-Za-z0-9._-]+)\s*$", prompt, re.M)
    return match.group(1) if match else "UNKNOWN"


def main():
    root = Path(sys.argv[1])
    prompt = sys.stdin.read()
    piece = piece_from(prompt)
    role = "checker" if "Reply with one JSON object" in prompt else "maker"
    control = read_control(root)
    event = {"event": "start", "piece": piece, "role": role, "pid": os.getpid(),
             "cwd": os.getcwd(), "at": time.time()}
    try:
        event["head"] = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            timeout=2, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        event["head"] = ""
    append(root / "events.jsonl", event)

    stopped = {"value": False}

    def on_stop(_signum, _frame):
        stopped["value"] = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    waits = set(control.get("wait", []))
    if role == "maker" and (piece in waits or "*" in waits):
        while not stopped["value"]:
            time.sleep(0.02)
        append(root / "events.jsonl", {"event": "end", "piece": piece, "role": role,
                                        "pid": os.getpid(), "at": time.time(), "stopped": True})
        return 143

    if role == "maker" and piece in set(control.get("fail", [])):
        append(root / "events.jsonl", {"event": "end", "piece": piece, "role": role,
                                        "pid": os.getpid(), "at": time.time(), "exit": 23})
        return 23

    delay = float(control.get("delay_s", 0.08 if role == "maker" else 0.01))
    if delay > 0:
        time.sleep(delay)
    if role == "maker":
        Path(piece.lower() + ".txt").write_text("approved work for %s\n" % piece)
        print("made %s" % piece)
    else:
        criteria = re.findall(r"^-\s+(G[0-9A-Za-z_.-]+):", prompt, re.M)
        print(json.dumps({"verdict": "approved", "rubric_pass": criteria,
                          "rubric_fail": []}, sort_keys=True))
    append(root / "events.jsonl", {"event": "end", "piece": piece, "role": role,
                                    "pid": os.getpid(), "at": time.time(), "exit": 0})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
