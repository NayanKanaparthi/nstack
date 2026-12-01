"""Issue 16: the test lock is enforced in code on the hand-run path too.

A build run by hand locks its test files with `factory lock add`. After that, a locked file that
changed or disappeared stops `factory step tests.*` before anything runs, stops a checker launch,
stops `factory gate open`, and is named by `factory check` and `factory conform`. The only way to
change a locked test is `factory lock change`, with a reason, a finished planner call that ruled
the test wrong and a finished test writer call after it. Real commands on real files.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from tests_v2 import v3_support  # noqa: E402


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
PYTHON = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else shutil.which("python3")


class HandLockCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-handlock-")
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        for folder in (self.home, self.state, self.project):
            folder.mkdir()
        self.marker = self.tmp / "fast-tests-ran.txt"
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home), "FACTORY_HOME": str(self.state), "FACTORY_BUILD": "toy/hand",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true", "PYTHONDONTWRITEBYTECODE": "1",
        })
        for key in ("FACTORY_NOW", "FACTORY_DEBUG"):
            self.env.pop(key, None)
        (self.project / "factory.json").write_text(json.dumps({
            "project": "toy", "plan_dir": ".",
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []},
            "tests": {"fast": {"cmd": "%s -c \"open(%r, 'a').write('ran\\n')\"" % (PYTHON, str(self.marker)),
                               "timeout_s": 20}},
            "timers": {"default_cmd_timeout_s": 20, "kill_grace_s": 0.1, "poll_s": 0.01},
        }, indent=2) + "\n")
        tests = self.project / "tests"
        tests.mkdir()
        (tests / "test_price.py").write_text(
            "def test_G1_1_price():\n    assert round(2 * 1.25, 2) == 2.5\n")
        (tests / "test_total.py").write_text(
            "def test_G1_2_total():\n    assert sum([1, 2, 3]) == 6\n")
        build = self.state / "runs" / "toy" / "hand"
        (build / "messages").mkdir(parents=True)
        (build / "build.json").write_text(json.dumps({"project": "toy", "id": "hand", "title": "hand",
                                                      "repo": str(self.project)}) + "\n")
        (build / "trace.jsonl").write_text("")
        self.build = build
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def factory(self, *args, timeout=60):
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)

    def ok(self, *args):
        result = self.factory(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def refused(self, result, *words):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertNotIn("Traceback", output)
        for word in words:
            self.assertIn(word, output)
        return output

    def lock_both(self):
        self.ok("lock", "add", "tests/test_price.py", "tests/test_total.py", "--node", "N1")

    def edit_one_byte(self, name="tests/test_price.py"):
        path = self.project / name
        data = bytearray(path.read_bytes())
        data[data.index(b"2.5")] = ord("3")   # 2.5 becomes 3.5: the test now asserts something else
        path.write_bytes(bytes(data))

    def call(self, actor, call, node=None):
        args = ["log", "event", "--kind", "agent_call", "--actor", actor, "--call", call]
        if node:
            args += ["--node", node]
        self.ok(*args)

    def records(self):
        return [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines() if line.strip()]


class StopsTheHandPath(HandLockCase):
    def test_hand_lock_one_changed_byte_stops_tests_fast_before_anything_runs(self):
        """Issue 16 test: change one byte of a locked file, and factory step tests.fast exits non-zero
        before running anything, naming the file."""
        self.lock_both()
        self.ok("step", "tests.fast")
        self.assertTrue(self.marker.exists(), "control: with the lock intact the fast tests run")
        self.marker.unlink()
        self.edit_one_byte()
        result = self.factory("step", "tests.fast")
        output = self.refused(result, "tests/test_price.py", "changed since it was locked", "Nothing was run")
        self.assertIn("factory lock change", output)
        self.assertFalse(self.marker.exists(), "the fast tests ran although a locked test changed")
        breaks = [line for line in self.records() if line.get("kind") == "deviation"
                  and line.get("path") == "tests/test_price.py"]
        self.assertEqual(len(breaks), 1, "the changed lock is on the record once as a departure")
        self.assertEqual(breaks[0]["approved_by"], "none")
        self.refused(self.factory("step", "tests.fast"), "tests/test_price.py")
        self.assertEqual(len([line for line in self.records() if line.get("kind") == "deviation"]), 1)

    def test_hand_lock_a_removed_locked_file_stops_tests_fast(self):
        """A locked test file that is gone stops the fast tests too."""
        self.lock_both()
        os.rename(str(self.project / "tests" / "test_total.py"), str(self.tmp / "moved_away.py"))
        self.refused(self.factory("step", "tests.fast"), "tests/test_total.py", "is missing")
        self.assertFalse(self.marker.exists())

    def test_hand_lock_checker_gate_check_and_conform_all_refuse_a_changed_lock(self):
        """The checker packet, the gates, factory check and factory conform verify the hashes too."""
        self.lock_both()
        prompt = self.tmp / "checker-prompt.md"
        prompt.write_text("Judge piece N1 against its rubric.\n")
        self.ok("check", "--add", "N1.checker.1", "--node", "N1", "--role", "checker", "--try", "1")
        self.ok("log", "start", "--kind", "agent_call", "--actor", "checker", "--call", "N1.checker.1",
                "--node", "N1", "--input", str(prompt))
        self.edit_one_byte()
        self.refused(self.factory("run", "--actor", "checker", "--call", "N1.checker.2", "--node", "N1",
                                  "--input", str(prompt), "--", "/usr/bin/true"),
                     "tests/test_price.py", "Nothing was sent to the checker")
        self.refused(self.factory("log", "start", "--kind", "agent_call", "--actor", "checker",
                                  "--call", "N1.checker.3", "--node", "N1", "--input", str(prompt)),
                     "tests/test_price.py")
        self.refused(self.factory("gate", "open", "--name", "GATE A", "--question",
                                  "Should the export stay off by default?", "--recommend", "Yes, keep it off.",
                                  "--no-notify"), "tests/test_price.py", "Nothing was asked")
        checked = self.factory("check")
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("Locked test changed: The locked test file tests/test_price.py (piece N1)", checked.stdout)
        conform = self.factory("conform", "--json")
        self.assertEqual(conform.returncode, 1, conform.stdout + conform.stderr)
        data = json.loads(conform.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(len(data["locked_tests_changed"]), 1)
        self.assertIn("tests/test_price.py", data["locked_tests_changed"][0])
        listed = self.ok("lock")
        self.assertIn("CHANGED", listed.stdout)

    def test_hand_lock_lines_cannot_be_typed_by_hand(self):
        """`factory log event` cannot write a lock line, and a lock line edited in the file is not trusted."""
        typed = self.factory("log", "event", "--kind", "hand_lock", "--actor", "orchestrator")
        self.refused(typed, "--kind must be one of")
        self.lock_both()
        path = self.build / "trace.jsonl"
        lines = path.read_text().splitlines()
        edited = []
        for text in lines:
            line = json.loads(text)
            if line.get("kind") == "hand_lock" and line.get("path") == "tests/test_price.py":
                line["sha256"] = "0" * 64
            edited.append(json.dumps(line))
        path.write_text("\n".join(edited) + "\n")
        self.refused(self.factory("step", "tests.fast"), "cannot be trusted")  # the whole record fails closed (red team 7, C1)
        self.assertFalse(self.marker.exists())


class OnlyLockChangeChangesALock(HandLockCase):
    def test_hand_lock_a_partial_lock_without_a_reason_is_refused(self):
        """Issue 16 test: adding a file to a piece that already has locked tests needs a reason."""
        self.ok("lock", "add", "tests/test_price.py", "--node", "N1")
        self.refused(self.factory("lock", "add", "tests/test_total.py", "--node", "N1"),
                     "--reason", "Nothing was written")
        self.assertEqual(len([l for l in self.records() if l.get("kind") == "hand_lock"]), 1)
        self.ok("lock", "add", "tests/test_total.py", "--node", "N1", "--reason", "the total goal was added")
        self.assertEqual(len([l for l in self.records() if l.get("kind") == "hand_lock"]), 2)
        self.edit_one_byte()
        self.refused(self.factory("lock", "add", "tests/test_price.py", "--node", "N1", "--reason", "relock"),
                     "already locked", "factory lock change")

    def test_hand_lock_change_needs_a_reason_a_planner_ruling_and_a_test_writer_call_in_order(self):
        """A change needs factory lock change with a reason, a finished planner call, then a test writer call."""
        self.lock_both()
        self.edit_one_byte()
        change = ("lock", "change", "tests/test_price.py", "--node", "N1")
        self.refused(self.factory(*change, "--ruling", "N1.planner.1", "--writer-call", "N1.test-writer.2"),
                     "--reason")
        self.refused(self.factory(*change, "--reason", "the price rounds to cents", "--ruling", "N1.planner.1",
                                  "--writer-call", "N1.test-writer.2"), "no planner call N1.planner.1")
        self.call("test-writer", "N1.test-writer.2", "N1")
        self.call("planner", "N1.planner.1", "N1")
        self.refused(self.factory(*change, "--reason", "the price rounds to cents", "--ruling", "N1.planner.1",
                                  "--writer-call", "N1.test-writer.2"), "started before the planner call")
        self.call("maker", "N1.maker.3", "N1")
        self.refused(self.factory(*change, "--reason", "the price rounds to cents", "--ruling", "N1.planner.1",
                                  "--writer-call", "N1.maker.3"), "no test writer call N1.maker.3")
        self.refused(self.factory(*change, "--reason", "the price rounds to cents", "--ruling", "N1.maker.3",
                                  "--writer-call", "N1.test-writer.2"), "no planner call N1.maker.3")
        self.call("test-writer", "N1.test-writer.4", "N1")
        changed = self.ok(*change, "--reason", "the price rounds to cents", "--ruling", "N1.planner.1",
                          "--writer-call", "N1.test-writer.4")
        self.assertIn("Lock changed for tests/test_price.py (piece N1): 1 line added, 1 removed.", changed.stdout)
        self.assertIn("-     assert round(2 * 1.25, 2) == 2.5", changed.stdout)
        self.assertIn("+     assert round(2 * 1.25, 2) == 3.5", changed.stdout)
        line = [l for l in self.records() if l.get("kind") == "hand_lock" and l.get("action") == "change"][-1]
        self.assertEqual((line["ruling_call"], line["writer_call"]), ("N1.planner.1", "N1.test-writer.4"))
        self.assertEqual((line["diff"]["added"], line["diff"]["removed"]), (1, 1))
        self.ok("step", "tests.fast")
        self.assertTrue(self.marker.exists(), "after a recorded lock change the fast tests run again")
        self.refused(self.factory(*change, "--reason", "again", "--ruling", "N1.planner.1",
                                  "--writer-call", "N1.test-writer.4"), "nothing to change")


if __name__ == "__main__":
    unittest.main()
