#!/usr/bin/env python3
"""Scripted agent for the Factory v3 phase B end-to-end tests (tests_v2/test_v3_gate_*.py).

It stands in for the AI models only, which surround the unit under test (the engine: driver, loop,
contract gate, runner, gateway, breaks). Reason: a test must not depend on a paid model, and the traps
need exact, known code. Everything else in those tests is real.

    v3b_agent.py <fixture folder>

Reads the prompt on stdin. A checker prompt ("Reply with one JSON object") gets an approval of every
criterion listed; any other prompt is a maker prompt and the files under <fixture>/maker/<plain name>/
are copied into the current folder (the piece's work copy). Every prompt is appended to
<fixture>/events.jsonl so a test can read what each role was shown.

Optional maker controls, kept beside (never inside) <fixture>/maker so they are not copied:
  <fixture>/sleep-<plain name>         seconds the maker waits before it answers
  <fixture>/delete-<plain name>        one path per line the maker deletes from the work copy
  <fixture>/links-<plain name>.json    {"path": "target"}: symbolic links the maker makes
"""

import json
import os
import re
import shutil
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


def main():
    root = Path(sys.argv[1])
    prompt = sys.stdin.read()
    found = re.search(r"^Piece:\s+(.+?)\s*$", prompt, re.M)
    piece = found.group(1) if found else "UNKNOWN"
    role = "checker" if "Reply with one JSON object" in prompt else "maker"
    append(root / "events.jsonl", {"event": "start", "piece": piece, "role": role, "cwd": os.getcwd(),
                                   "at": time.time(), "prompt": prompt})
    if role == "maker":
        pause = root / ("sleep-%s" % piece)
        if pause.is_file():
            time.sleep(float(pause.read_text().strip() or "0"))
        gone = root / ("delete-%s" % piece)
        for name in (gone.read_text().split() if gone.is_file() else []):
            target = Path(os.getcwd()) / name
            if target.is_file() or target.is_symlink():
                target.unlink()
        links = root / ("links-%s.json" % piece)
        for name, where in (json.loads(links.read_text()).items() if links.is_file() else []):
            target = Path(os.getcwd()) / name
            if target.is_symlink() or target.exists():
                target.unlink()
            os.symlink(where, str(target))
        source = root / "maker" / piece
        for path in sorted(source.rglob("*")) if source.is_dir() else []:
            if path.is_file():
                target = Path(os.getcwd()) / path.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(path), str(target))
        print("made %s" % piece)
    else:
        criteria = re.findall(r"^-\s+(G[0-9]+\.[0-9]+):", prompt, re.M)
        print(json.dumps({"verdict": "approved", "rubric_pass": criteria, "rubric_fail": []}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
