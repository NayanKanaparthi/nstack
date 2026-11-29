#!/usr/bin/env python3
"""Record an E3 fixture launch without contacting any model or network."""

import json
import os
import sys
from pathlib import Path


def main():
    capture = Path(sys.argv[1])
    mode = sys.argv[2]
    model = sys.argv[3]
    effort = sys.argv[4]
    stdin_text = sys.stdin.read()
    file_text = []
    for value in sys.argv[5:]:
        candidate = Path(value)
        if candidate.is_file() and candidate.resolve() != capture.resolve():
            try:
                file_text.append(candidate.read_text())
            except (OSError, UnicodeError):
                pass
    prompt = stdin_text or "\n".join(file_text)
    payload = {
        "argv": sys.argv[1:],
        "cwd": os.getcwd(),
        "cwd_entries": sorted(os.listdir(os.getcwd())),
        "effort": effort,
        "factory_notify": os.environ.get("FACTORY_NOTIFY"),
        "mode": mode,
        "model": model,
        "prompt": prompt,
    }
    capture.parent.mkdir(parents=True, exist_ok=True)
    capture.write_text(json.dumps(payload, sort_keys=True) + "\n")
    print("model_observed=%s" % model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
