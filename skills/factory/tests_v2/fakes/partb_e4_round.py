#!/usr/bin/env python3
"""Offline piece worker that writes one genuine round transcript for E4 tests."""

import argparse
import json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", required=True)
    parser.add_argument("--piece", required=True)
    parser.add_argument("--round", type=int, default=1)
    args = parser.parse_args()
    lines = [
        {"kind": "agent_call", "actor": "maker", "node": args.piece,
         "round": args.round, "started_by": "drive", "status": "done"},
        {"kind": "check", "node": args.piece, "round": args.round,
         "passed": ["G.fixture"], "failed": []},
        {"kind": "agent_call", "actor": "checker", "node": args.piece,
         "round": args.round, "started_by": "drive", "status": "done"},
        {"kind": "verdict", "node": args.piece, "round": args.round,
         "verdict": "approved", "rubric_pass": ["G.fixture"], "rubric_fail": []},
    ]
    with open(args.record, "a", encoding="utf-8") as stream:
        for line in lines:
            stream.write(json.dumps(line, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
