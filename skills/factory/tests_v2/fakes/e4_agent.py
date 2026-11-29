#!/usr/bin/env python3
"""Controllable offline worker used by E4 driver tests."""

import argparse
import json
import os
import signal
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", required=True)
    parser.add_argument("--piece", required=True)
    parser.add_argument("--mode", choices=("success", "fail", "wait"), default="success")
    args = parser.parse_args()
    with open(args.record, "a") as stream:
        stream.write(json.dumps({"event": "start", "piece": args.piece,
                                 "pid": os.getpid(), "at": time.monotonic()}) + "\n")
    if args.mode == "wait":
        signal.signal(signal.SIGTERM, lambda _sig, _frame: sys.exit(143))
        while True:
            time.sleep(0.05)
    return 9 if args.mode == "fail" else 0


if __name__ == "__main__":
    raise SystemExit(main())
