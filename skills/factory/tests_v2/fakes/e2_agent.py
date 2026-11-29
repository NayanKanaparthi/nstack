#!/usr/bin/env python3
"""Deterministic fake builder/checker for E2 tests.

One JSON request is read from stdin and one JSON reply is written to stdout.
The program never reads the real home folder and never uses the network.
"""

import json
import sys


def main():
    request = json.load(sys.stdin)
    role = request.get("role")
    reply = {
        "role": role,
        "session": request.get("session", "fixture-%s" % role),
        "pid": request.get("pid", 4100),
        "rejected_rounds": request.get("rejected_rounds", 0),
    }
    if role == "checker":
        reply["text"] = request.get("reply", "")
    elif role == "stuck-diagnosis":
        reply["text"] = request.get("reply", "Outside diagnosis: inspect the failing assertion.")
        reply["company"] = request.get("company", "outside-fixture")
    else:
        reply["text"] = request.get("reply", "fixture work complete")
    json.dump(reply, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
