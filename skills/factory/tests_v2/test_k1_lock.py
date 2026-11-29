"""Locked-test acceptance tests for G4.1 and G4.2."""

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
LOOP_FILE = TESTS_DIR.parent / "scripts" / "loop.py"


class LockHooks:
    """Small deterministic boundary for the single-piece loop."""

    def __init__(self, repo):
        self.repo = Path(repo)
        self.launches = []
        self.recorded = []

    def now(self):
        return 0.0

    def launch(self, role, _prompt, **_fields):
        self.launches.append(role)
        if role == "checker":
            text = json.dumps({
                "verdict": "approved",
                "rubric_pass": ["G4.2"],
                "rubric_fail": [],
            })
        else:
            text = ""
        return {"text": text, "pid": 9000 + len(self.launches),
                "session": "%s-session" % role}

    def run_check(self, _node, _round):
        return {"exit_code": 0, "passed": ["G4.2"], "failed": [],
                "output": "test_G4_2_lock_change ... ok\n"}

    def files_hash(self, paths):
        manifest = []
        for name in sorted(paths):
            data = (self.repo / name).read_bytes()
            manifest.append("%s\0%s\n" % (name, hashlib.sha256(data).hexdigest()))
        return hashlib.sha256("".join(manifest).encode("utf-8")).hexdigest()

    def process_alive(self, _pid):
        return False

    def stop_process(self, _pid):
        raise AssertionError("the fixture never leaves a live process")

    def open_decision(self, _question):
        return None

    def lock_test(self, _path, _sha256):
        raise AssertionError("a restored lock must not be locked as a new test")

    def record(self, item):
        self.recorded.append(dict(item))


class LockedTestCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-k1-lock-")
        self.root = Path(self._temporary.name)
        self.repo = self.root / "repo"
        self.build = self.root / "build"
        self.test_path = "tests/test_feature.py"
        (self.repo / "tests").mkdir(parents=True)
        self.build.mkdir()

        module_spec = importlib.util.spec_from_file_location("factory_k1_loop", str(LOOP_FILE))
        self.loop = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(self.loop)

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def sha(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def write_test(self, text):
        (self.repo / self.test_path).write_text(text)

    def lock(self, text):
        return {"kind": "test_lock", "node": "K1", "path": self.test_path,
                "sha256": self.sha(text)}

    def execute(self, history, criterion="G4.1"):
        hooks = LockHooks(self.repo)
        result = self.loop.run_piece({
            "node": "K1",
            "plain_name": "Locked tests stay locked",
            "repo": str(self.repo),
            "build_dir": str(self.build),
            "criteria": {criterion: "Locked test policy"},
            "owns_files": [],
            "test_files": [self.test_path],
            "existing_records": history,
            "max_rounds": 1,
            "max_minutes": 1,
            "no_progress_rounds": 2,
        }, hooks)
        return result, hooks

    def assert_lock_refused_before_agent(self, history):
        result, hooks = self.execute(history)
        self.assertEqual(hooks.launches, [], "no agent may run after a lock violation")
        self.assertEqual(result.get("loop_stop"), "locked_test_changed")
        violations = [item for item in result.get("records", [])
                      if item.get("kind") == "deviation"
                      and item.get("failure_class") == "test-wrong"]
        self.assertTrue(violations, result)
        self.assertEqual(violations[-1].get("path"), self.test_path)


class LockedTestPolicyTests(LockedTestCase):
    def test_G4_1_changed_or_missing_locked_test_stops_before_any_agent(self):
        """G4.1 a changed or missing locked test stops the piece before any agent runs."""
        original = "def test_original(): pass\n"
        for replacement in ("def test_changed(): pass\n", None):
            with self.subTest(replacement=replacement):
                self.write_test(original)
                history = [self.lock(original)]
                if replacement is None:
                    (self.repo / self.test_path).unlink()
                else:
                    self.write_test(replacement)
                self.assert_lock_refused_before_agent(history)

    def test_G4_2_replacement_lock_needs_planner_ruling_then_test_writer_edit(self):
        """G4.2 a replacement lock needs a planner ruling followed by a test-writer edit."""
        original = "def test_old(): pass\n"
        changed = "def test_corrected(): pass\n"
        self.write_test(changed)
        first = self.lock(original)
        ruling = {"kind": "deviation", "node": "K1", "failure_class": "test-wrong",
                  "state": "approved", "decided_by": "planner", "path": self.test_path,
                  "reason": "the locked assertion is wrong"}
        writer = {"kind": "agent_call", "node": "K1", "actor": "test-writer",
                  "call": "K1.test-writer.2", "status": "done", "paths": [self.test_path]}
        replacement = self.lock(changed)

        bad_histories = {
            "new hash alone": [first, replacement],
            "writer without ruling": [first, writer, replacement],
            "planner without writer": [first, ruling, replacement],
            "writer before ruling": [first, writer, ruling, replacement],
            "maker edited it": [first, ruling, dict(writer, actor="maker"), replacement],
        }
        for label, history in bad_histories.items():
            with self.subTest(label=label):
                self.assert_lock_refused_before_agent(history)

    def test_G4_2_planner_ruling_then_test_writer_edit_can_replace_lock(self):
        """G4.2 planner test-wrong ruling followed by a test-writer edit replaces the lock."""
        original = "def test_old(): pass\n"
        changed = "def test_corrected(): pass\n"
        self.write_test(changed)
        history = [
            self.lock(original),
            {"kind": "deviation", "node": "K1", "failure_class": "test-wrong",
             "state": "approved", "decided_by": "planner", "path": self.test_path,
             "reason": "the locked assertion is wrong"},
            {"kind": "agent_call", "node": "K1", "actor": "test-writer",
             "call": "K1.test-writer.2", "status": "done", "paths": [self.test_path]},
            self.lock(changed),
        ]

        result, hooks = self.execute(history, criterion="G4.2")

        self.assertEqual(result.get("piece_state"), "approved", result)
        self.assertEqual(hooks.launches, ["builder", "checker"])
        self.assertFalse(any(item.get("failure_class") == "test-wrong"
                             for item in result.get("records", [])))


if __name__ == "__main__":
    unittest.main()
