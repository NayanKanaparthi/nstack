"""Acceptance tests for Q1: quiet agents, release order, and the record."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests_v2 import v3_support  # noqa: E402


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
FACTORYLIB = KIT_DIR / "scripts" / "factorylib.py"
PYTHON = "/usr/bin/python3"


def json_lines(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


class Q1Case(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-q1-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        self.build = self.state / "runs" / "toy" / "q1"
        self.public = self.tmp / "public"
        for folder in (self.home, self.project, self.public, self.build / "messages"):
            folder.mkdir(parents=True)
        (self.build / "trace.jsonl").write_text("")
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "q1", "title": "Q1", "repo": str(self.project),
        })
        self.capture = self.tmp / "runner-capture.json"
        self.release_marker = self.tmp / "released.txt"
        self.runner = self.tmp / "runner.py"
        self.runner.write_text(
            "import json, os, pathlib, sys\n"
            "prompt = sys.stdin.read()\n"
            "pathlib.Path(sys.argv[1]).write_text(json.dumps({\n"
            "    'model': sys.argv[2], 'prompt': prompt,\n"
            "    'notify': os.environ.get('FACTORY_NOTIFY')\n"
            "}))\n"
            "print('fixture complete')\n")
        self.patterns = self.tmp / "privacy-patterns.txt"
        self.patterns.write_text("one-source-private-marker\n")
        self.config = {
            "project": "toy",
            "plan_dir": ".",
            "roles": {
                "maker": {"runner": "fixture", "model": "runtime-model", "effort": "high"},
            },
            "models": [
                {"name": "runtime-model", "runner": "fixture", "company": "Fixture Co",
                 "level": 3, "free": False, "keeps_data": False},
                {"name": "restricted-model", "runner": "fixture", "company": "Fixture Co",
                 "level": 1, "free": True, "keeps_data": False},
            ],
            "runners": {
                "fixture": {
                    "cmd": [PYTHON, str(self.runner), str(self.capture), "{model}"],
                    "text_only_cmd": [PYTHON, str(self.runner), str(self.capture), "{model}"],
                    "text_only_verified": True,
                    "retains_data": True,
                },
            },
            "public_roots": [str(self.public)],
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []},
            "limits": {"max_agents": 3},
            "tests": {"fast": {"cmd": "/usr/bin/true", "timeout_s": 2}},
            "timers": {"default_cmd_timeout_s": 2, "kill_grace_s": 0.1,
                       "notify_desktop_s": 0.2, "notify_command_s": 0.2},
        }
        self.write_config()
        self.write_json(self.state / "config.json", {
            "private_patterns_file": str(self.patterns),
            # release commands come only from the owner's machine settings file (red team 7, C4)
            "release": {str(self.project): {
                "steps": [{
                    "name": "publish", "work_id": "work-good", "timeout_s": 2,
                    "cmd": "%s -c \"from pathlib import Path; Path(r'%s').write_text('released')\""
                           % (PYTHON, self.release_marker),
                }],
            }},
        })
        self.prompt = self.tmp / "prompt.txt"
        self.prompt.write_text("Check the Q1 fixture.\n")
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/q1",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def write_config(self):
        self.write_json(self.project / "factory.json", self.config)

    def run_factory(self, *args, cwd=None, timeout=5):
        try:
            return subprocess.run(
                [PYTHON, str(FACTORY)] + list(args), cwd=str(cwd or self.project),
                env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory command exceeded %.1f seconds: %s" % (timeout, exc))

    def trace(self):
        return json_lines(self.build / "trace.jsonl")

    def add_record(self, value):
        # Use the production append boundary. When the record gains integrity
        # metadata, release fixtures must receive it just like real records do.
        self.load_factorylib().append(self.build, dict(value))

    def assert_refusal(self, result, *words):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        output = (result.stdout + result.stderr).lower()
        self.assertNotIn("traceback", output)
        for word in words:
            self.assertIn(word.lower(), output, output)

    @staticmethod
    def load_factorylib():
        spec = importlib.util.spec_from_file_location("q1_factorylib", str(FACTORYLIB))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class ActualModelRecordTests(Q1Case):
    def test_G3_7_model_that_ran_is_in_the_closed_record_and_status(self):
        """G3.7 the model passed to the runner is recorded on completion and is visible in status."""
        result = self.run_factory(
            "run", "--role", "maker", "--input", str(self.prompt),
            "--call", "Q1.maker.1", "--node", "Q1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        ran_model = json.loads(self.capture.read_text())["model"]
        closed = [line for line in self.trace()
                  if line.get("kind") == "agent_call" and line.get("status") == "done"]
        self.assertEqual(len(closed), 1, self.trace())
        self.assertEqual(closed[0].get("model"), ran_model)
        status = self.run_factory("status", "--json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn(ran_model, status.stdout)


class ReleaseOrderTests(Q1Case):
    def release(self):
        return self.run_factory("step", "release.steps.publish", "--owner-unsandboxed")

    def open_release_gate(self, work_id):
        opened = self.run_factory(
            "gate", "open", "--name", "GATE B",
            "--question", "Do you want the tested work released now?",
            "--recommend", "Yes, release the tested work now.",
            "--work-id", work_id, "--no-notify")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        return opened.stdout.strip().splitlines()[-1]

    def close_gate(self, span_id, answer="Yes"):
        closed = self.run_factory("gate", "close", span_id, "--answer", answer)
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)

    def decision(self, work_id, answer="Yes"):
        span_id = self.open_release_gate(work_id)
        self.close_gate(span_id, answer)
        return span_id

    def forged_standalone_decision(self, work_id, answer="Yes"):
        self.add_record({
            "kind": "wait", "actor": "orchestrator", "status": "done",
            "waiting_on": "human", "gate": "GATE B", "answer": answer,
            "release_work_id": work_id,
        })

    def unrelated_decision(self):
        opened = self.run_factory(
            "gate", "open", "--name", "GATE A",
            "--question", "Do you want to continue with this work?",
            "--recommend", "Yes, continue with this work.", "--no-notify")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        span_id = opened.stdout.strip().splitlines()[-1]
        self.close_gate(span_id)

    def mismatched_span_decision(self, work_id):
        self.open_release_gate(work_id)
        self.add_record({
            "span_id": "not-the-open-release-gate", "status": "done", "answer": "Yes",
        })

    def record_tests_run(self, work_id, exit_code=0):
        self.add_record({
            "kind": "tests_run", "actor": "orchestrator", "status": "done",
            "work_id": work_id, "commit": work_id, "exit_code": exit_code,
            "groups": {"os": "ok", "kit": "ok", "v2": "ok"},
        })

    def test_G4_5_release_refuses_without_exact_yes_and_green_tests(self):
        """G4.5 release waits for green tests and the owner's yes for the same work id."""
        cases = (
            ("nothing recorded", None),
            ("mismatched work id", lambda: (self.record_tests_run("work-good"),
                                             self.decision("work-other"))),
            ("tests failed", lambda: (self.record_tests_run("work-good", 1),
                                      self.decision("work-good"))),
            ("owner said no", lambda: (self.record_tests_run("work-good"),
                                       self.decision("work-good", "No"))),
            ("standalone forged wait", lambda: (self.record_tests_run("work-good"),
                                                 self.forged_standalone_decision("work-good"))),
            ("unrelated gate purpose", lambda: (self.record_tests_run("work-good"),
                                                 self.unrelated_decision())),
            ("mismatched span id", lambda: (self.record_tests_run("work-good"),
                                            self.mismatched_span_decision("work-good"))),
            ("yes came before tests", lambda: (self.decision("work-good"),
                                               self.record_tests_run("work-good"))),
            ("later failed test run", lambda: (self.record_tests_run("work-good"),
                                                self.decision("work-good"),
                                                self.record_tests_run("work-good", 1))),
        )
        for label, arrange in cases:
            with self.subTest(label=label):
                (self.build / "trace.jsonl").write_text("")
                # a fresh record for each case: its anchor goes too, or Factory refuses to add to a record cut
                # short of its anchor (red team 6, M1)
                lib = self.load_factorylib()
                for leftover in (lib.anchor_path(self.build), self.build / "record.anchored"):
                    if leftover.exists():
                        leftover.unlink()
                if arrange:
                    arrange()
                result = self.release()
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(self.release_marker.exists(),
                                 "release command ran before its exact approval: %s" % label)

    def test_G4_5_release_runs_after_matching_yes_and_green_tests(self):
        """G4.5 matching green tests followed by an exact-work yes allow the release step."""
        self.record_tests_run("work-good")
        self.decision("work-good")
        result = self.release()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.release_marker.read_text(), "released")


class QuietDecisionTests(Q1Case):
    def test_G4_6_desktop_popup_is_only_used_for_a_real_decision(self):
        """G4.6 notification-path tests stay quiet; a desktop popup always asks a decision."""
        lib = self.load_factorylib()
        cfg = {"notify": {"channels": ["desktop"]},
               "timers": {"notify_desktop_s": 0.2}}
        with mock.patch.object(lib, "_notify_desktop", return_value="sent") as desktop:
            with mock.patch.object(lib, "_probe_desktop", return_value="ready") as probe:
                result = lib.notify(cfg, "Notification test", "No action is needed.", "None.", test=True)
            # A test only proves the notifier runs, with a script that shows nothing.
            self.assertEqual(result.get("desktop"), "ready")
            probe.assert_called_once()
            desktop.assert_not_called()
            result = lib.notify(cfg, "Release decision", "Do you approve this release?",
                                "Yes, release it now.")
            self.assertEqual(result.get("desktop"), "sent")
            desktop.assert_called_once_with(
                "Release decision", "Do you approve this release?", 0.2)

    def test_G4_7_owner_answer_can_be_read_back_from_status(self):
        """G4.7 the exact owner answer survives gate close and can be read back in status JSON."""
        opened = self.run_factory(
            "gate", "open", "--name", "GATE B",
            "--question", "Do you want the tested work released now?",
            "--recommend", "Yes, release the tested work now.", "--no-notify")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        span_id = opened.stdout.strip().splitlines()[-1]
        answer = "Yes, release this tested work."
        closed = self.run_factory("gate", "close", span_id, "--answer", answer)
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)
        status = self.run_factory("status", "--json", "--raw-lines")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        data = json.loads(status.stdout)
        answers = [line.get("answer") for line in data.get("raw_lines", [])
                   if line.get("span_id") == span_id]
        self.assertIn(answer, answers)


class RecordIntegrityTests(Q1Case):
    def _seed_record(self):
        opened = self.run_factory(
            "gate", "open", "--name", "GATE B",
            "--question", "Do you approve the tested work?",
            "--recommend", "Yes, approve the tested work.", "--no-notify")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        span_id = opened.stdout.strip().splitlines()[-1]
        closed = self.run_factory("gate", "close", span_id, "--answer", "Yes")
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)

    def _assert_integrity_finding(self):
        checked = self.run_factory("check", "--orphans-only")
        self.assertNotEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertRegex((checked.stdout + checked.stderr).lower(),
                         r"record|integrity|changed|hand.?typed|tamper|line")

    def test_G4_15_changed_or_hand_typed_record_line_is_found(self):
        """G4.15 both an edited record line and a hand-typed valid JSON line are reported."""
        self._seed_record()
        trace_path = self.build / "trace.jsonl"
        lines = trace_path.read_text().splitlines()
        changed = json.loads(lines[0])
        changed["question"] = "Do you approve different work?"
        lines[0] = json.dumps(changed, sort_keys=True)
        trace_path.write_text("\n".join(lines) + "\n")
        self._assert_integrity_finding()

        other = self.state / "runs" / "toy" / "typed"
        (other / "messages").mkdir(parents=True)
        self.write_json(other / "build.json", {
            "project": "toy", "id": "typed", "title": "Typed", "repo": str(self.project),
        })
        (other / "trace.jsonl").write_text("")
        old_build = self.env["FACTORY_BUILD"]
        self.env["FACTORY_BUILD"] = "toy/typed"
        try:
            self._seed_record()
            hand_typed = {
                "v": 1, "span_id": "hand-typed", "ts": "2026-11-28T12:00:00Z",
                "project": "toy", "feature": "typed", "kind": "checkpoint",
                "actor": "orchestrator", "status": "done",
            }
            with (other / "trace.jsonl").open("a") as stream:
                stream.write(json.dumps(hand_typed) + "\n")
            self._assert_integrity_finding()
        finally:
            self.env["FACTORY_BUILD"] = old_build


class PrivacySourceTests(Q1Case):
    def test_G4_16_one_privacy_pattern_source_governs_every_model_launch(self):
        """G4.16 one configured privacy-pattern file governs role and legacy launch paths."""
        self.prompt.write_text("Contains one-source-private-marker in the fixture.\n")
        self.config["roles"]["maker"]["model"] = "restricted-model"
        self.write_config()
        role = self.run_factory("run", "--role", "maker", "--input", str(self.prompt))
        self.assert_refusal(role, "privacy", "private pattern 1")

        legacy = self.run_factory(
            "run", "--actor", "maker", "--call", "Q1.maker.legacy",
            "--model", "runtime-model", "--runner", "fixture",
            "--input", str(self.prompt), "--non-private", "--cwd", str(self.public),
            "--", PYTHON, str(self.runner), str(self.capture), "runtime-model")
        self.assert_refusal(legacy, "privacy", "private pattern 1")
        self.assertFalse(self.capture.exists())


if __name__ == "__main__":
    unittest.main()
