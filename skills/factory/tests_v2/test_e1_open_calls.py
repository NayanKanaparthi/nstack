"""Locked regression tests for E1 open-call reconstruction."""

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import sched  # noqa: E402


def files_hash(root, paths):
    """Compute the specified files hash without using production code."""
    digest = hashlib.sha256()
    for relative in sorted(paths):
        path = root / relative
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


class OpenCallsTests(unittest.TestCase):
    def test_G2_2_span_only_close_finishes_call_started_with_call_and_span_ids(self):
        """G2.2 a span-only done line closes a call that began with both identifiers."""
        lines = [
            {"kind": "agent_call", "node": "E1", "call": "E1.maker.1",
             "span_id": "span-1", "status": "running", "pid": os.getpid()},
            {"kind": "agent_call", "node": "E1", "span_id": "span-1",
             "status": "done"},
        ]

        self.assertNotIn("E1", sched._open_calls(lines))

    def test_G2_2_running_line_without_pid_is_not_open(self):
        """G2.2 a running line without a PID cannot be shown alive or open."""
        lines = [
            {"kind": "agent_call", "node": "E1", "call": "E1.maker.1",
             "span_id": "span-1", "status": "running"},
        ]

        self.assertNotIn("E1", sched._open_calls(lines))

    def test_G2_2_running_line_with_live_pid_is_open(self):
        """G2.2 a running line whose PID is alive remains an open call."""
        lines = [
            {"kind": "agent_call", "node": "E1", "call": "E1.maker.1",
             "span_id": "span-1", "status": "running", "pid": os.getpid()},
        ]

        self.assertIn("E1", sched._open_calls(lines))

    def test_G2_4_ready_list_treats_closed_approved_matching_piece_as_done(self):
        """G2.4 a closed approved piece with matching files is done, not running."""
        with tempfile.TemporaryDirectory(prefix="factory-e1-open-calls-") as temporary:
            root = Path(temporary)
            work = root / "work.txt"
            work.write_text("approved work\n")
            piece = {
                "id": "E1",
                "lists": {
                    "depends_on": [],
                    "owns_files": ["work.txt"],
                    "test_files": [],
                },
            }
            lines = [
                {"kind": "agent_call", "node": "E1", "call": "E1.maker.1",
                 "span_id": "span-1", "status": "running", "pid": os.getpid()},
                {"kind": "agent_call", "node": "E1", "span_id": "span-1",
                 "status": "done"},
                {"kind": "verdict", "node": "E1", "verdict": "approved",
                 "content_hash": files_hash(root, ["work.txt"])},
            ]

            item = sched.ready_list([piece], lines, root)[0]

        self.assertEqual(item["state"], "done")


if __name__ == "__main__":
    unittest.main()
