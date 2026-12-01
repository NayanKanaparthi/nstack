"""Red team 7, the record findings: C1 (anchor failures must fail closed in every authority reader) and M1 (the
owner's message is shown under one shared record lock).

Real builds with a real sealed record and its real anchor under a Factory home in /tmp. Each attack is one the
review names: lines cut from the end of the record bring an older approval or result back; a line sealed with the
record key after the anchor forges an approval or a pass; a hand-typed line; a missing anchor. On the code before
the fix, every reader below still granted the older or forged authority. Each control shows an honest record still
works.
"""

import fcntl
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3

import contracts  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import lock  # noqa: E402
import proof  # noqa: E402
import report  # noqa: E402


def contract(claim):
    return v3.contract("G1.1", claim=claim)


OLD = contract("Adding a fresh item to an empty list answers with that name and a count of one, saved.")
NEW = contract("Adding a fresh item answers with that name and a count of one, saved, and a second add is refused.")


class RecordCase(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt7r-")
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        self.env = v3.base_env(self.state)

    def tearDown(self):
        self._tmp.cleanup()

    def append(self, **fields):
        fields.setdefault("actor", "kit")
        fields.setdefault("start", lib.now())
        lib.append(self.build, fields)

    def approve(self, item, decision="approved"):
        self.append(kind=contracts.APPROVAL_KIND, decision=decision, by="owner", reason="r",
                    contracts={"G1.1": contracts.contract_hash(item)})

    def cut_last_line(self):
        path = self.build / "trace.jsonl"
        lines = path.read_text().splitlines(True)
        path.write_text("".join(lines[:-1]))

    def seal_after_anchor(self, **fields):
        """Someone holding the record key, but not the anchor, seals one more line by hand."""
        path = self.build / "trace.jsonl"
        key = lib._record_key(self.build)
        line = {"v": 1, "span_id": "s900", "ts": lib.now(), "project": "toy", "feature": "b1", "actor": "kit",
                "start": lib.now()}
        line.update(fields)
        line["seal"] = lib._seal_of(key, lib._last_seal(path.read_text()), line)
        with open(str(path), "a") as stream:
            stream.write(json.dumps(line) + "\n")

    def result(self, value):
        self.append(kind="goal_result", goal="G1.1", piece="P1", result=value, content_hash="c1", tree="t1",
                    contract_hash=contracts.contract_hash(OLD))

    def assert_no_authority(self):
        self.assertTrue(lib.record_findings(self.build))
        # what each authority reader grants (on the code before the fix, all of these still granted it)
        self.assertEqual(contracts.approval_state(self.build, [OLD])["G1.1"]["state"], "not_approved")
        self.assertEqual(proof.latest_results(self.build), {})
        self.assertEqual(lib._trusted_lines(self.build), [])
        self.assertEqual(lib.sealed_lines_readonly(self.build)[0], [])
        board = lib.goals_board(self.build, [{"id": "P1", "goals": ["G1.1"]}])
        self.assertEqual(board["items"], [], "the board shows no results from a record in doubt")
        self.assertIsNone(board["summary"])
        self.assertEqual(len(board["warnings"]), 1, "one plain warning instead of results")
        self.assertIn("no goal results are shown", board["warnings"][0])
        # the one reader they all use
        lines, findings = lib.trusted_record(self.build)
        self.assertEqual(lines, [], "a record in doubt gives no authority lines")
        self.assertTrue(findings)


class AnchorFailsClosed(RecordCase):
    def test_cutting_the_newest_approval_does_not_bring_the_older_one_back(self):
        self.approve(OLD)
        self.approve(NEW)
        self.assertEqual(contracts.approval_state(self.build, [OLD])["G1.1"]["state"], "changed")
        self.cut_last_line()
        self.assertIn("removed from its end", " ".join(lib.record_findings(self.build)))
        self.assert_no_authority()

    def test_cutting_a_failed_result_does_not_bring_the_older_pass_back(self):
        self.approve(OLD)
        self.result("passed")
        self.result("failed")
        self.assertEqual(proof.latest_results(self.build)["G1.1"]["result"], "failed")
        self.cut_last_line()
        self.assert_no_authority()

    def test_an_approval_sealed_after_the_anchor_is_not_trusted(self):
        self.append(kind="note")
        self.seal_after_anchor(kind=contracts.APPROVAL_KIND, decision="approved", by="owner",
                               contracts={"G1.1": contracts.contract_hash(OLD)})
        self.assertIn("added without Factory's anchor", " ".join(lib.record_findings(self.build)))
        self.assert_no_authority()

    def test_a_pass_and_a_verdict_sealed_after_the_anchor_are_not_trusted(self):
        self.approve(OLD)
        self.seal_after_anchor(kind="goal_result", goal="G1.1", piece="P1", result="passed", content_hash="c1",
                               tree="t1", contract_hash=contracts.contract_hash(OLD))
        self.assert_no_authority()
        self.seal_after_anchor(kind="verdict", node="P1", verdict="approved", content_hash="c1")
        self.assertFalse([line for line in lib._trusted_lines(self.build) if line.get("kind") == "verdict"])
        problem = proof.proof_problem(self.build, "P1", ["G1.1"], content_hash="c1", folder=self.repo / "plan",
                                      tree="t1")
        self.assertIsNotNone(problem, "the merge guard must not accept a forged pass")

    def test_a_missing_anchor_gives_no_authority(self):
        self.approve(OLD)
        lib.anchor_path(self.build).unlink()
        self.assertIn("anchor", " ".join(lib.record_findings(self.build)))
        self.assert_no_authority()

    def test_a_hand_typed_line_gives_no_authority(self):
        self.approve(OLD)
        with open(str(self.build / "trace.jsonl"), "a") as stream:
            stream.write(json.dumps({"kind": "note", "actor": "kit"}) + "\n")
        self.assert_no_authority()

    def test_cutting_a_lock_line_off_the_record_still_refuses(self):
        tests = self.repo / "tests_locked.py"
        tests.write_text("assert True\n")
        self.append(kind="note")
        self.append(kind=lock.HAND_KIND, node="P1", path="tests_locked.py", root=str(self.repo),
                    sha256=lock.file_sha256(str(tests)))
        self.assertEqual(lock.hand_problems(self.build), [])
        tests.write_text("assert 1 == 1  # weakened\n")
        self.assertTrue(lock.hand_problems(self.build))
        self.cut_last_line()  # the lock line goes with the tail
        problems = lock.hand_problems(self.build)
        self.assertTrue(problems, "a cut record must not drop the lock silently")
        self.assertIn("cannot be trusted", lock.problem_text(problems[0]))
        self.assertIsNotNone(lock.refusal(self.build, "run"))

    def test_the_board_command_shows_the_one_warning(self):
        self.approve(OLD)
        self.cut_last_line()
        done = v3.factory(self.repo, self.env, "status")
        self.assertNotIn("G1.1", done.stdout)
        self.assertIn("no goal results are shown", done.stdout + done.stderr)

    def test_control_an_honest_record_still_grants_its_authority(self):
        self.approve(OLD)
        self.result("passed")
        self.assertEqual(lib.record_findings(self.build), [])
        self.assertEqual(contracts.approval_state(self.build, [OLD])["G1.1"]["state"], "approved")
        self.assertEqual(proof.latest_results(self.build)["G1.1"]["result"], "passed")
        board = lib.goals_board(self.build, [{"id": "P1", "goals": ["G1.1"]}])
        self.assertEqual([item["id"] for item in board["items"]], ["G1.1"])
        self.assertFalse([w for w in board["warnings"] if "no goal results are shown" in w])

    def test_control_the_board_never_makes_a_record_key(self):
        self.approve(OLD)
        (self.build / "record.key").unlink()
        board = lib.goals_board(self.build, [{"id": "P1", "goals": ["G1.1"]}])
        self.assertFalse((self.build / "record.key").exists())
        self.assertEqual(board["items"], [])


class ShowMessageHoldsTheRecordLock(RecordCase):
    def test_the_check_and_the_whole_write_happen_under_a_shared_record_lock(self):
        self.append(kind="note")
        done = v3.factory(self.repo, self.env, "report", "--for", "owner", "--message")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        seen = []

        def append_blocked(when):
            # an append takes the record's exclusive lock; while the shared lock is held it cannot
            fd = os.open(str(self.build / "trace.jsonl"), os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append((when, False))
            except OSError:
                seen.append((when, True))
            finally:
                os.close(fd)

        real_facts = report.facts

        def facts(build_dir):
            append_blocked("facts")
            return real_facts(build_dir)

        class Out(object):
            text = ""

            def write(self, data):
                append_blocked("write")
                Out.text += data

            def flush(self):
                pass

        old_out, old_home, old_build = sys.stdout, os.environ.get("FACTORY_HOME"), os.environ.get("FACTORY_BUILD")
        report.facts = facts
        sys.stdout = Out()
        os.environ["FACTORY_HOME"], os.environ["FACTORY_BUILD"] = str(self.state), "toy/b1"
        try:
            code = report.main(["--show-message", "001.md"])
        finally:
            sys.stdout = old_out
            report.facts = real_facts
            for name, value in (("FACTORY_HOME", old_home), ("FACTORY_BUILD", old_build)):
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        self.assertEqual(code, 0)
        self.assertEqual(Out.text, (self.build / "outbox" / "001.md").read_text())
        self.assertIn(("facts", True), seen, seen)
        self.assertIn(("write", True), seen, seen)
        self.assertNotIn(("write", False), seen, "a line could be added while the message was being written")

    def test_control_an_append_after_the_show_goes_through(self):
        self.append(kind="note")
        done = v3.factory(self.repo, self.env, "report", "--for", "owner", "--message")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        shown = v3.factory(self.repo, self.env, "report", "--show-message", "001.md")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.append(kind="note")
        self.assertEqual(lib.record_findings(self.build), [])


if __name__ == "__main__":
    unittest.main()
