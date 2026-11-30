#!/usr/bin/env python3
"""Scripted plan reviewer for the `factory contracts review` test.

It stands in for the outside model (another company than the maker), which surrounds the unit under
test (the review command). Reason: no paid model in a test. It writes what it was given, and where it
ran, to <record file>, then answers with one finding and a verdict.

    v3b_reviewer.py <record file>
"""

import json
import os
import sys


def main():
    prompt = sys.stdin.read()
    with open(sys.argv[1], "w", encoding="utf-8") as out:
        json.dump({"prompt": prompt, "cwd": os.getcwd(), "files_here": sorted(os.listdir("."))}, out)
    print("1. G1.1, major: the check uses fixed amounts only; add an amount made fresh each run.")
    print("Verdict: needs changes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
