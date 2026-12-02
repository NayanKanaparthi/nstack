#!/usr/bin/env python3
"""Scripted agent for the strong-tests end-to-end tests (tests_v2/test_u_tests_strength.py).

It stands in for the AI models only (no paid model in a test; the weak and strong tests must be exact).
The driver, the loop, the contract gate, the breaks, the locks and the record around it are real.

    u_tests_agent.py <fixture folder>

Reads the prompt on stdin and appends it to <fixture>/events.jsonl, then acts by the prompt:
- a checker prompt ("Reply with one JSON object"): approves every criterion listed;
- the tests-first prompt ("Write the tests for these criteria first"): writes the WEAK test
  (<fixture>/weak_test.py) to checks/test_price.py in its copy;
- a strengthening prompt ("Make the tests stronger"): writes the STRONG test (<fixture>/strong_test.py),
  or, when <fixture>/stay-weak exists, a weak test again with a new comment line each time
  (so the file changes but still catches nothing);
- any other prompt is the builder: copies <fixture>/maker/<piece>/ into its copy; when
  <fixture>/builder-edits-tests exists it also rewrites checks/test_price.py (which it may not do).
"""

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

TEST_FILE = "checks/test_price.py"


def append(path, value):
    data = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def write(relative, text):
    target = Path(os.getcwd()) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def main():
    root = Path(sys.argv[1])
    prompt = sys.stdin.read()
    found = re.search(r"^Piece:\s+(.+?)\s*$", prompt, re.M)
    piece = found.group(1) if found else "UNKNOWN"
    if "Reply with one JSON object" in prompt:
        role = "checker"
    elif "Write the tests for these criteria first" in prompt:
        role = "tests-first"
    elif "Make the tests stronger" in prompt:
        role = "strengthen"
    else:
        role = "maker"
    append(root / "events.jsonl", {"event": "start", "piece": piece, "role": role, "cwd": os.getcwd(),
                                   "at": time.time(), "prompt": prompt})
    if role == "checker":
        criteria = re.findall(r"^-\s+(G[0-9]+\.[0-9]+):", prompt, re.M)
        print(json.dumps({"verdict": "approved", "rubric_pass": criteria, "rubric_fail": []}, sort_keys=True))
    elif role == "tests-first":
        write(TEST_FILE, (root / "weak_test.py").read_text())
        print("wrote the tests")
    elif role == "strengthen":
        if (root / "stay-weak").is_file():
            count = len([e for e in open(str(root / "events.jsonl")) if '"strengthen"' in e])
            write(TEST_FILE, (root / "weak_test.py").read_text() + "# still weak, try %d\n" % count)
        else:
            write(TEST_FILE, (root / "strong_test.py").read_text())
        print("made the tests stronger")
    else:
        source = root / "maker" / piece
        for path in sorted(source.rglob("*")) if source.is_dir() else []:
            if path.is_file():
                target = Path(os.getcwd()) / path.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(path), str(target))
        if (root / "builder-edits-tests").is_file():
            write(TEST_FILE, (root / "strong_test.py").read_text() + "# the builder was here\n")
        print("made %s" % piece)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
