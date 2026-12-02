#!/usr/bin/env python3
"""Plays an AI coding tool for the usage tests (issue 13), without contacting any model or network.

    x1_usage_agent.py <capture file> <model>            a launch (the prompt comes on stdin)
    x1_usage_agent.py -p "Reply with exactly: OK" --model <model>   preflight's probe (capture file from the
                                                                       X1_CAPTURE file next to this program)

A model whose name starts with "spent" answers the way Claude Code does when the owner's usage is gone (its usage
limit message with the reset time) and exits 1; every other model answers normally. Each start is added to the
capture file as one JSON line: {"kind": "probe" or "launch", "model": ...}.
"""

import json
import os
import sys
import time


def main(argv):
    if "-p" in argv:
        kind = "probe"
        model = argv[argv.index("--model") + 1] if "--model" in argv else ""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "X1_CAPTURE")) as handle:
            capture = handle.read().strip()
    else:
        kind = "launch"
        capture, model = argv[0], argv[1]
        sys.stdin.read()
    with open(capture, "a") as handle:
        handle.write(json.dumps({"kind": kind, "model": model}) + "\n")
    if model.startswith("spent"):
        print("Claude AI usage limit reached|%d" % (int(time.time()) + 2 * 3600))
        return 1
    print("OK" if kind == "probe" else "model_observed=%s" % model)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
