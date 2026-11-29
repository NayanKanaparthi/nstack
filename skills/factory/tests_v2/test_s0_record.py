"""Round-zero acceptance tests for S0, Groundwork in the record.

The production modules named here deliberately do not exist yet.  Tests invoke
the command entry point as a child process so one absent seam produces one
ordinary assertion failure rather than preventing this module from importing.
"""

import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
REPO_ROOT = KIT_DIR.parents[1]
FACTORY = KIT_DIR / "scripts" / "factory.py"
PYTHON = "/usr/bin/python3"


def json_lines(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


class S0Case(unittest.TestCase):
    """An isolated home, state folder, project, and build for every test."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-s0-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        self.home.mkdir()
        self.state.mkdir()
        self.project.mkdir()
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/s0",
            "FACTORY_NOW": "2026-11-28T12:00:00Z",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.write_json(self.project / "factory.json", {
            "project": "toy",
            "plan_dir": ".",
            "roles": {"maker": {"runner": "claude", "model": "fixture", "effort": "low"}},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []},
            "limits": {"max_agents": 3},
            "tests": {"fast": {"cmd": "/usr/bin/true", "timeout_s": 1}},
            "timers": {"default_cmd_timeout_s": 1, "kill_grace_s": 0.1,
                       "poll_s": 0.01, "notify_command_s": 0.1},
        })
        self.build = self.make_build("toy", "s0")
        self.write_graph()

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")

    @staticmethod
    def write_jsonl(path, values):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(value, sort_keys=True) + "\n" for value in values))

    def make_build(self, project, build):
        folder = self.state / "runs" / project / build
        (folder / "messages").mkdir(parents=True)
        self.write_json(folder / "build.json", {
            "project": project, "id": build, "title": build, "repo": str(self.project),
        })
        (folder / "trace.jsonl").write_text("")
        return folder

    def write_graph(self, check_cmd=None):
        check_cmd = check_cmd or ("%s -c \"print('test_G0_6_probe ... ok')\"" % PYTHON)
        text = """nodes:
  - id: S0
    plain_name: Groundwork
    depends_on: []
    owns_files: [one.py]
    test_files: [test_one.py]
    check_cmd: %s
    criteria: [G0.1, G0.2, G0.3, G0.4, G0.6, G2.7]
    max_rounds: 4
    max_minutes: 90
    no_progress_rounds: 2
  - id: T1
    plain_name: Tests first
    depends_on: [S0]
    owns_files: [two.py]
    test_files: [test_two.py]
    check_cmd: /usr/bin/true
    criteria: [G0.5]
    max_rounds: 3
    max_minutes: 90
    no_progress_rounds: 2
""" % json.dumps(check_cmd)
        (self.project / "GRAPH.yaml").write_text(text)

    def run_factory(self, *args, cwd=None, timeout=10, env=None, factory=None):
        child_env = dict(self.env)
        if env:
            child_env.update(env)
        command = [PYTHON, str(factory or FACTORY)] + list(args)
        try:
            return subprocess.run(command, cwd=str(cwd or self.project), env=child_env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("command exceeded %.1f seconds: %s" % (timeout, exc))

    def assert_refusal(self, result, words):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        output = (result.stdout + result.stderr).lower()
        self.assertIn(words.lower(), output, output)
        self.assertNotIn("traceback", output)


class RecordDepartureTests(S0Case):
    def test_G0_1_incident_and_deviation_require_rule(self):
        """G0.1 incident and deviation records refuse a missing rule field."""
        for kind in ("incident", "deviation"):
            with self.subTest(kind=kind):
                result = self.run_factory(
                    "log", "event", "--kind", kind, "--actor", "orchestrator",
                    "--expected", "one agent", "--actual", "two agents",
                    "--decided-by", "orchestrator", "--reason", "fixture",
                    "--owner-told", "yes", "--approved-by", "nobody")
                self.assert_refusal(result, "rule")

    def test_G0_1_complete_departure_is_counted_and_checked(self):
        """G0.1 a complete departure is stored, counted, and listed by check."""
        result = self.run_factory(
            "log", "event", "--kind", "deviation", "--actor", "orchestrator",
            "--rule", "machine-agent-limit", "--expected", "three or fewer",
            "--actual", "four", "--decided-by", "owner", "--reason", "fixture",
            "--owner-told", "yes", "--approved-by", "owner",
            "--failure-class", "rule-override")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        status = self.run_factory("status", "--json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        departures = json.loads(status.stdout)["deviations"]
        self.assertEqual(departures["total"], 1)
        self.assertEqual(departures["unexplained"], 0)
        checked = self.run_factory("check")
        self.assertIn("machine-agent-limit", checked.stdout + checked.stderr)

    def test_G0_1_owner_not_told_makes_departure_unexplained(self):
        """G0.1 empty or no owner_told values make otherwise explained departures unexplained."""
        self.write_jsonl(self.build / "trace.jsonl", [
            {"kind": "deviation", "rule": "machine-agent-limit", "expected": "three",
             "actual": "four", "decided_by": "orchestrator", "reason": "fixture",
             "owner_told": owner_told, "approved_by": "owner"}
            for owner_told in ("", "no")
        ])
        status = self.run_factory("status", "--json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        departures = json.loads(status.stdout)["deviations"]
        self.assertEqual(departures["total"], 2)
        self.assertEqual(departures["unexplained"], 2)


class CommandSeamTests(S0Case):
    def test_G0_2_missing_and_installed_command_seams(self):
        """G0.2 every planned command refuses when absent and dispatches when installed."""
        seams = {
            "graph": "sched", "next": "sched", "loop": "loopview", "reopen": "loop",
            "start": "drive", "drive": "drive", "stop": "drive", "tests": "workspace",
            "roles": "roles", "lock": "lock", "conform": "conform", "notice": "notices",
            "rules": "rules", "guard": "guard", "bootstrap": "bootstrap",
        }
        invocations = {name: [name] for name in seams}
        invocations["run-role"] = ["run", "--role", "maker"]
        modules = dict(seams)
        modules["run-role"] = "roles"
        source_factory_hash = hashlib.sha256(FACTORY.read_bytes()).hexdigest()
        source_lib_hash = hashlib.sha256((FACTORY.parent / "factorylib.py").read_bytes()).hexdigest()
        for label, argv in invocations.items():
            with self.subTest(command=label):
                copy_root = self.tmp / ("kit-" + label)
                scripts = copy_root / "scripts"
                shutil.copytree(str(FACTORY.parent), str(scripts))
                module_path = scripts / (modules[label] + ".py")
                if module_path.exists():
                    module_path.unlink()
                missing = self.run_factory(*argv, factory=scripts / "factory.py")
                self.assert_refusal(missing, "is not installed")
                module_path.write_text(
                    "def main(argv):\n"
                    "    print('stub ok')\n"
                    "    return 0\n")
                installed = self.run_factory(*argv, factory=scripts / "factory.py")
                self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
                self.assertIn("stub ok", installed.stdout)
                self.assertEqual(hashlib.sha256((scripts / "factory.py").read_bytes()).hexdigest(),
                                 source_factory_hash)
                self.assertEqual(hashlib.sha256((scripts / "factorylib.py").read_bytes()).hexdigest(),
                                 source_lib_hash)


class RawRecordTests(S0Case):
    def test_G0_3_round_records_are_returned_unchanged(self):
        """G0.3 status raw-lines returns every round-result record unchanged."""
        records = [
            {"kind": "verdict", "node": "S0", "round": 2, "verdict": "approved",
             "rubric_pass": ["G0.1"], "rubric_fail": [], "judged_by": "checker",
             "sent_back": [], "loop_stop": None, "started_by": "hand", "pid": 321,
             "content_hash": "files-hash", "reviewed_tree": "tree-hash"},
            {"kind": "check", "node": "S0", "round": 2, "exit_code": 0,
             "passed": ["G0.1"], "failed": [], "output_tail": "test_G0_1_x ... ok"},
            {"kind": "tests_run", "commit": "abc123", "exit_code": 0,
             "groups": {"os": "ok", "kit": "ok", "v2": "ok"}, "seconds": 1.25},
            {"kind": "test_lock", "path": "test_one.py", "sha256": "deadbeef"},
            {"kind": "notice_sent", "notice": "notice-1", "via": "connector",
             "exit_code": 0, "receipt": "message-123"},
        ]
        self.write_jsonl(self.build / "trace.jsonl", records)
        result = self.run_factory("status", "--json", "--raw-lines")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["raw_lines"], records)

    def test_G0_3_builder_cannot_write_a_verdict(self):
        """G0.3 a builder actor is refused when it tries to log a verdict."""
        result = self.run_factory(
            "log", "event", "--kind", "verdict", "--actor", "maker", "--node", "S0",
            "--round", "1", "--verdict", "approved", "--rubric-pass", "G0.1",
            "--rubric-fail", "", "--judged-by", "maker", "--started-by", "hand",
            "--pid", "123", "--content-hash", "hash")
        self.assert_refusal(result, "builder")

    def test_G0_3_verdict_refuses_call_recorded_as_builder(self):
        """G0.3 verdicts cannot name calls recorded under builder actors or their suffixes."""
        for recorded_actor in ("maker", "test-writer", "builder", "Maker-2"):
            with self.subTest(recorded_actor=recorded_actor):
                call = "S0.%s.1" % recorded_actor
                self.write_jsonl(self.build / "trace.jsonl", [{
                    "kind": "agent_call", "call": call, "node": "S0", "iteration": 1,
                    "actor": recorded_actor, "status": "done", "pid": 101,
                }])
                result = self.run_factory(
                    "log", "event", "--kind", "verdict", "--actor", "orchestrator",
                    "--call", call, "--node", "S0", "--round", "1",
                    "--verdict", "approved", "--rubric-pass", "G0.1",
                    "--rubric-fail", "", "--judged-by", "checker",
                    "--started-by", "hand", "--pid", "123", "--content-hash", "hash")
                self.assert_refusal(result, "builder")

    def test_G0_3_notice_sent_accepts_and_stores_receipt_and_via(self):
        """G0.3 notice_sent accepts a receipt and stores connector or command as its route."""
        for via in ("connector", "command"):
            with self.subTest(via=via):
                receipt = "%s-receipt" % via
                result = self.run_factory(
                    "log", "event", "--kind", "notice_sent", "--actor", "orchestrator",
                    "--node", "S0", "--receipt", receipt, "--via", via)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                written = [line for line in json_lines(self.build / "trace.jsonl")
                           if line.get("kind") == "notice_sent" and line.get("receipt") == receipt]
                self.assertEqual(len(written), 1, written)
                self.assertEqual(written[0].get("via"), via)

    def test_G0_3_notice_sent_refuses_missing_receipt_and_invalid_via(self):
        """G0.3 notice_sent refuses a missing receipt and any route other than connector or command."""
        cases = (
            ("missing receipt", [], "receipt"),
            ("invalid via", ["--receipt", "message-1", "--via", "carrier"], "via"),
        )
        for label, extra, word in cases:
            with self.subTest(case=label):
                self.write_jsonl(self.build / "trace.jsonl", [])
                result = self.run_factory(
                    "log", "event", "--kind", "notice_sent", "--actor", "orchestrator",
                    "--node", "S0", *extra)
                self.assert_refusal(result, word)
                self.assertEqual(json_lines(self.build / "trace.jsonl"), [])


class FastTestGroupTests(S0Case):
    @classmethod
    def setUpClass(cls):
        if not (REPO_ROOT / "bin" / "test").is_file():
            raise unittest.SkipTest(
                "bin/test is part of the private workspace, not the exported kit")

    def test_G0_4_fast_test_script_declares_three_independent_limits(self):
        """G0.4 the fast runner gives os, kit, and v2 groups separate 60 second limits."""
        text = (REPO_ROOT / "bin" / "test").read_text()
        for group in ("os", "kit", "v2"):
            self.assertIn("group %s:" % group, text)
        self.assertGreaterEqual(text.count("60"), 3, "each group needs its own 60 second limit")
        self.assertIn("skills/factory/tests_v2", text)


class BootstrapCheckTests(S0Case):
    def test_G0_6_factory_run_records_unique_session_on_each_start_line(self):
        """G0.6 factory run gives every agent-call start its own non-empty session id."""
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("fixture prompt\n")
        for number in (1, 2):
            result = self.run_factory(
                "run", "--actor", "maker", "--call", "S0.maker.%d" % number,
                "--node", "S0", "--iteration", str(number), "--input", str(prompt),
                "--", "/usr/bin/true")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        starts = [line for line in json_lines(self.build / "trace.jsonl")
                  if line.get("kind") == "agent_call" and line.get("status") == "running"]
        self.assertEqual([line.get("call") for line in starts], ["S0.maker.1", "S0.maker.2"])
        sessions = [line.get("session") for line in starts]
        self.assertTrue(all(isinstance(session, str) and session.strip() for session in sessions), sessions)
        self.assertEqual(len(set(sessions)), len(sessions), sessions)

    def test_G0_6_log_event_and_start_store_session(self):
        """G0.6 factory log event and start accept --session and store it on the written line."""
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("fixture prompt\n")
        commands = (
            ("event", "event-session", [
                "log", "event", "--kind", "agent_call", "--actor", "maker",
                "--call", "S0.maker.event", "--node", "S0", "--session", "event-session",
            ]),
            ("start", "start-session", [
                "log", "start", "--kind", "agent_call", "--actor", "checker",
                "--call", "S0.checker.start", "--node", "S0", "--input", str(prompt),
                "--session", "start-session",
            ]),
        )
        for action, session, argv in commands:
            with self.subTest(action=action):
                result = self.run_factory(*argv)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                written = [line for line in json_lines(self.build / "trace.jsonl")
                           if line.get("session") == session]
                self.assertEqual(len(written), 1, written)
                self.assertEqual(written[0].get("session"), session)

    def test_G0_6_run_check_records_result_lines(self):
        """G0.6 run-check executes the piece check and writes its parsed check record."""
        result = self.run_factory("bootstrap", "run-check", "S0", "--round", "2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        checks = [line for line in json_lines(self.build / "trace.jsonl")
                  if line.get("kind") == "check"]
        self.assertEqual(len(checks), 1)
        expected = {"node": "S0", "round": 2, "exit_code": 0,
                    "passed": ["G0.6"], "failed": []}
        for key, value in expected.items():
            self.assertEqual(checks[0].get(key), value)
        self.assertIn("test_G0_6_probe ... ok", checks[0]["output_tail"])

    def _audit(self, lines, before=None):
        self.write_jsonl(self.build / "trace.jsonl", lines)
        argv = ["bootstrap", "audit"]
        if before:
            argv += ["--before", before]
        return self.run_factory(*argv)

    def _assert_bad_audit(self, fact, lines, words):
        result = self._audit(lines)
        self.assert_refusal(result, "S0")
        self.assertIn("fact %s" % fact, (result.stdout + result.stderr).lower())
        self.assertIn(words, (result.stdout + result.stderr).lower())

    def test_G0_6_audit_fact_a_dependency_order(self):
        """G0.6 fact a rejects a call begun before its dependency was approved."""
        self._assert_bad_audit("a", [
            {"kind": "agent_call", "call": "T1.maker.1", "node": "T1", "round": 1,
             "actor": "maker", "status": "done", "start": "2026-11-28T10:00:00Z",
             "end": "2026-11-28T10:01:00Z", "pid": 101},
            {"kind": "verdict", "node": "S0", "round": 1, "verdict": "approved",
             "rubric_pass": ["G0.1", "G0.2", "G0.3", "G0.4", "G0.6", "G2.7"],
             "rubric_fail": [], "end": "2026-11-28T10:02:00Z"},
        ], "dependency")

    def test_G0_6_audit_fact_b_checker_requires_passing_check(self):
        """G0.6 fact b rejects a checker without an earlier passing check."""
        self._assert_bad_audit("b", [
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "session": "build", "status": "done", "pid": 101},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "check", "status": "done", "pid": 102},
        ], "check")

    def test_G0_6_factory_run_iteration_is_audited_as_round(self):
        """G0.6 factory run iteration records make fact b require the matching check line."""
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("fixture prompt\n")
        for actor in ("maker", "checker"):
            result = self.run_factory(
                "run", "--actor", actor, "--call", "S0.%s.1" % actor,
                "--node", "S0", "--iteration", "1", "--input", str(prompt),
                "--", "/usr/bin/true")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = [line for line in json_lines(self.build / "trace.jsonl")
                 if line.get("kind") == "agent_call" and line.get("iteration") == 1]
        self.assertEqual([line.get("iteration") for line in calls], [1, 1])
        self.assertTrue(all("round" not in line for line in calls))
        audit = self.run_factory("bootstrap", "audit")
        self.assert_refusal(audit, "fact b")
        output = (audit.stdout + audit.stderr).lower()
        self.assertIn("round 1", output)
        self.assertIn("check", output)

    def test_G0_6_checker_without_round_or_iteration_fails_fact_b(self):
        """G0.6 a checker with neither round nor iteration is reported under fact b."""
        self._assert_bad_audit("b", [{
            "kind": "agent_call", "call": "S0.checker.unknown", "node": "S0",
            "actor": "checker", "session": "check", "status": "done", "pid": 102,
        }], "round")

    def test_G0_6_audit_fact_c_checker_session_is_separate(self):
        """G0.6 fact c rejects builder and checker calls sharing one session."""
        self._assert_bad_audit("c", [
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "session": "same", "status": "done", "pid": 101},
            {"kind": "check", "node": "S0", "round": 1, "exit_code": 0,
             "passed": ["G0.1", "G0.2", "G0.3", "G0.4", "G0.6", "G2.7"], "failed": []},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "same", "status": "done", "pid": 102},
        ], "session")

    def test_G0_6_factory_run_sessions_pass_fact_c(self):
        """G0.6 fact c passes when factory run starts the round's builder and checker calls."""
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("fixture prompt\n")
        maker = self.run_factory(
            "run", "--actor", "maker", "--call", "S0.maker.1", "--node", "S0",
            "--iteration", "1", "--input", str(prompt), "--", "/usr/bin/true")
        self.assertEqual(maker.returncode, 0, maker.stdout + maker.stderr)
        checked = self.run_factory("bootstrap", "run-check", "S0", "--round", "1")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        checker = self.run_factory(
            "run", "--actor", "checker", "--call", "S0.checker.1", "--node", "S0",
            "--iteration", "1", "--input", str(prompt), "--", "/usr/bin/true")
        self.assertEqual(checker.returncode, 0, checker.stdout + checker.stderr)

        audit = self.run_factory("bootstrap", "audit")
        self.assertEqual(audit.returncode, 0, audit.stdout + audit.stderr)
        self.assertNotIn("fact c", (audit.stdout + audit.stderr).lower())

    def test_G0_6_checker_given_builder_session_fails_fact_c(self):
        """G0.6 fact c fails when a checker is explicitly given the builder's session id."""
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("fixture prompt\n")
        maker = self.run_factory(
            "run", "--actor", "maker", "--call", "S0.maker.1", "--node", "S0",
            "--iteration", "1", "--input", str(prompt), "--", "/usr/bin/true")
        self.assertEqual(maker.returncode, 0, maker.stdout + maker.stderr)
        maker_start = next(line for line in json_lines(self.build / "trace.jsonl")
                           if line.get("call") == "S0.maker.1" and line.get("status") == "running")
        builder_session = maker_start.get("session")
        self.assertTrue(isinstance(builder_session, str) and builder_session.strip(), maker_start)
        checked = self.run_factory("bootstrap", "run-check", "S0", "--round", "1")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        checker = self.run_factory(
            "log", "event", "--kind", "agent_call", "--actor", "checker",
            "--call", "S0.checker.1", "--node", "S0", "--iteration", "1",
            "--session", builder_session)
        self.assertEqual(checker.returncode, 0, checker.stdout + checker.stderr)

        audit = self.run_factory("bootstrap", "audit")
        self.assert_refusal(audit, "fact c")
        self.assertIn("same session", (audit.stdout + audit.stderr).lower())

    def test_G0_6_audit_fact_d_verdict_partitions_criteria(self):
        """G0.6 fact d rejects a verdict that does not partition every criterion once."""
        self._assert_bad_audit("d", [
            {"kind": "verdict", "node": "S0", "round": 1, "verdict": "rejected",
             "rubric_pass": ["G0.1"], "rubric_fail": ["G0.1", "G0.2"],
             "loop_stop": "fixture"},
        ], "criterion")

    def test_G0_6_audit_fact_e_concurrency_before_approval(self):
        """G0.6 fact e rejects overlap above one call before S0 approval."""
        self._assert_bad_audit("e", [
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "status": "running", "start": "2026-11-28T10:00:00Z", "pid": 101},
            {"kind": "agent_call", "call": "S0.helper.1", "node": "S0", "round": 1,
             "actor": "helper", "status": "running", "start": "2026-11-28T10:00:01Z", "pid": 102},
        ], "open")

    def test_G0_6_audit_fact_f_round_limit_or_stop_reason(self):
        """G0.6 fact f rejects excess rounds and a non-approved end without loop_stop."""
        self._assert_bad_audit("f", [
            {"kind": "verdict", "node": "S0", "round": 5, "verdict": "rejected",
             "rubric_pass": [], "rubric_fail": ["G0.1", "G0.2", "G0.3", "G0.4", "G0.6", "G2.7"],
             "loop_stop": None},
        ], "round")

    def test_G0_6_audit_fact_g_finished_piece_needs_notice_receipt(self):
        """G0.6 fact g rejects a finished piece without a sent-notice receipt."""
        self._assert_bad_audit("g", [
            {"kind": "verdict", "node": "S0", "round": 1, "verdict": "approved",
             "rubric_pass": ["G0.1", "G0.2", "G0.3", "G0.4", "G0.6", "G2.7"],
             "rubric_fail": []},
        ], "receipt")

    def test_G0_6_audit_fact_h_later_piece_needs_bootstrap_check(self):
        """G0.6 fact h rejects a first later-piece call without an earlier bootstrap check."""
        result = self._audit([
            {"kind": "agent_call", "call": "T1.maker.1", "node": "T1", "round": 1,
             "actor": "maker", "status": "done", "start": "2026-11-28T11:00:00Z", "pid": 101},
        ], before="T1")
        self.assert_refusal(result, "T1")
        self.assertIn("fact h", (result.stdout + result.stderr).lower())
        self.assertIn("bootstrap_check", result.stdout + result.stderr)

    def test_G0_6_matching_later_deviation_explains_audit_finding(self):
        """G0.6 a later matching deviation explains a finding and lets an otherwise clean audit pass."""
        result = self._audit([
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "check", "status": "done", "pid": 102},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
             "expected": "a passing check before the checker", "actual": "no check line",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
        ])
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("audit explained: S0, fact b:", output)
        self.assertNotIn("audit failed:", output)

    def test_G0_6_empty_placeholder_approval_or_untold_owner_does_not_explain(self):
        """G0.6 empty or placeholder approval and owner_told no leave an audit finding unexplained."""
        cases = (
            ("empty approval", "", "yes"),
            ("nobody approval", "nobody", "yes"),
            ("none approval", "none", "yes"),
            ("owner not told", "Alex", "no"),
        )
        for label, approved_by, owner_told in cases:
            with self.subTest(case=label):
                result = self._audit([
                    {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
                     "actor": "checker", "session": "check", "status": "done", "pid": 102},
                    {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
                     "expected": "a passing check before the checker", "actual": "no check line",
                     "decided_by": "orchestrator", "reason": "fixture", "owner_told": owner_told,
                     "approved_by": approved_by},
                ])
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertIn("audit failed: S0, fact b:", output)
                self.assertNotIn("audit explained:", output)

    def test_G0_6_deviation_before_event_cannot_explain_audit_finding(self):
        """G0.6 a deviation written before the event it would cover cannot approve it in advance."""
        result = self._audit([
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
             "expected": "a passing check before the checker", "actual": "no check line",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "check", "status": "done", "pid": 102},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact b:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_later_completion_cannot_create_a_finding_for_earlier_deviation(self):
        """G0.6 a later line completing a call cannot make an earlier deviation explain overlap."""
        result = self._audit([
            {"kind": "agent_call", "span_id": "maker-span", "call": "S0.maker.1",
             "node": "S0", "round": 1, "actor": "maker", "status": "done",
             "start": "2026-11-28T10:00:00Z", "pid": 101},
            {"kind": "agent_call", "span_id": "helper-span", "call": "S0.helper.1",
             "node": "S0", "round": 1, "actor": "helper", "status": "running",
             "start": "2026-11-28T10:01:00Z", "pid": 102},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact e",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
            {"span_id": "maker-span", "status": "done", "end": "2026-11-28T10:02:00Z"},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact e:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_later_same_session_builder_cannot_be_explained_in_advance(self):
        """G0.6 a same-session builder after a deviation creates a new unexplained finding."""
        result = self._audit([
            {"kind": "check", "node": "S0", "round": 1, "exit_code": 0,
             "passed": ["G0.6"], "failed": []},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "shared", "status": "done", "pid": 101},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact c",
             "expected": "separate sessions", "actual": "same session",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "session": "shared", "status": "done", "pid": 102},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact c:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_later_start_times_cannot_create_explained_overlap(self):
        """G0.6 overlapping start times added after a deviation create an unexplained finding."""
        result = self._audit([
            {"kind": "agent_call", "span_id": "maker-span", "call": "S0.maker.1",
             "node": "S0", "round": 1, "actor": "maker", "status": "running", "pid": 101},
            {"kind": "agent_call", "span_id": "helper-span", "call": "S0.helper.1",
             "node": "S0", "round": 1, "actor": "helper", "status": "running", "pid": 102},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact e",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
            {"span_id": "maker-span", "start": "2026-11-28T10:00:00Z"},
            {"span_id": "helper-span", "start": "2026-11-28T10:01:00Z"},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact e:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_instant_call_after_deviation_cannot_be_explained_in_advance(self):
        """G0.6 an instant same-session call after a deviation creates an unexplained finding."""
        result = self._audit([
            {"kind": "check", "node": "S0", "round": 1, "exit_code": 0,
             "passed": ["G0.6"], "failed": []},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "shared", "status": "done", "pid": 101},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact c",
             "expected": "separate sessions", "actual": "same session",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
            {"kind": "agent_call", "call": "S0.maker.instant", "node": "S0", "round": 1,
             "actor": "maker", "session": "shared", "status": "done", "pid": 102,
             "start": "2026-11-28T10:01:00Z", "end": "2026-11-28T10:01:00Z"},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact c:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_finding_already_in_deviation_prefix_is_explained(self):
        """G0.6 a deviation explains the identical finding already reported by its log prefix."""
        finding = "audit failed: S0, fact b: round 1 checker call S0.checker.1 has no earlier check line"
        prefix = [
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "check", "status": "done", "pid": 101},
        ]
        before = self._audit(prefix)
        self.assertNotEqual(before.returncode, 0, before.stdout + before.stderr)
        self.assertIn(finding, before.stdout + before.stderr)

        result = self._audit(prefix + [
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
             "expected": "a passing check before the checker", "actual": "no check line",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
        ])
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(finding.replace("audit failed:", "audit explained:"), output)
        self.assertNotIn("audit failed:", output)

    def test_G0_6_one_deviation_explains_only_prefix_count_of_same_finding(self):
        """G0.6 one deviation cannot explain a duplicate message first produced after it."""
        text = "S0, fact b: round 1 checker call duplicate-checker has no earlier check line"
        result = self._audit([
            {"kind": "agent_call", "span_id": "checker-before", "call": "duplicate-checker",
             "node": "S0", "round": 1, "actor": "checker", "session": "check-1",
             "status": "done", "pid": 101},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
             "expected": "a passing check before the checker", "actual": "no check line",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
            {"kind": "agent_call", "span_id": "checker-after", "call": "duplicate-checker",
             "node": "S0", "round": 1, "actor": "checker", "session": "check-2",
             "status": "done", "pid": 102},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(output.count("audit explained: " + text), 1, output)
        self.assertEqual(output.count("audit failed: " + text), 1, output)

    def test_G0_6_deviation_before_later_round_limit_check_cannot_explain(self):
        """G0.6 a fact f deviation before a later round-five check cannot explain that finding."""
        result = self._audit([
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "status": "done", "start": "2026-11-28T09:00:00Z",
             "end": "2026-11-28T09:01:00Z", "pid": 101},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact f",
             "expected": "at most four rounds", "actual": "round five",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
            {"kind": "check", "node": "S0", "round": 5, "exit_code": 0,
             "passed": ["G0.6"], "failed": []},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact f: round 5", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_deviation_before_later_nodeless_overlap_cannot_explain(self):
        """G0.6 a fact e deviation before later node-less overlapping calls cannot explain them."""
        result = self._audit([
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "status": "done", "start": "2026-11-28T09:00:00Z",
             "end": "2026-11-28T09:01:00Z", "pid": 101},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact e",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
            {"kind": "agent_call", "call": "unknown.maker.1", "round": 1,
             "actor": "maker", "status": "running", "start": "2026-11-28T10:00:00Z",
             "pid": 102},
            {"kind": "agent_call", "call": "unknown.helper.1", "round": 1,
             "actor": "helper", "status": "running", "start": "2026-11-28T10:00:01Z",
             "pid": 103},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact e:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_deviation_before_later_other_piece_overlap_cannot_explain(self):
        """G0.6 a fact e deviation before later overlapping calls on T1 cannot explain them."""
        result = self._audit([
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "status": "done", "start": "2026-11-28T09:00:00Z",
             "end": "2026-11-28T09:01:00Z", "pid": 101},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact e",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
            {"kind": "agent_call", "call": "T1.maker.1", "node": "T1", "round": 1,
             "actor": "maker", "status": "running", "start": "2026-11-28T10:00:00Z",
             "pid": 102},
            {"kind": "agent_call", "call": "T1.helper.1", "node": "T1", "round": 1,
             "actor": "helper", "status": "running", "start": "2026-11-28T10:00:01Z",
             "pid": 103},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact e:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_finding_without_known_log_position_is_never_explained(self):
        """G0.6 a finding with no known log position is never explained by a deviation."""
        result = self._audit([
            {"kind": "agent_call", "call": "unknown.maker.1", "round": 1,
             "actor": "maker", "status": "running", "start": "2026-11-28T10:00:00Z",
             "pid": 101},
            {"kind": "agent_call", "call": "unknown.helper.1", "round": 1,
             "actor": "helper", "status": "running", "start": "2026-11-28T10:00:01Z",
             "pid": 102},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact e",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit failed: S0, fact e:", output)
        self.assertNotIn("audit explained:", output)

    def test_G0_6_deviation_must_match_finding_fact_and_piece(self):
        """G0.6 deviations for another fact or another piece do not explain a fact e finding."""
        deviations = (
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
            {"kind": "deviation", "node": "T1", "rule": "bootstrap audit fact e",
             "expected": "one open call", "actual": "two", "decided_by": "orchestrator",
             "reason": "fixture", "owner_told": "yes", "approved_by": "Alex"},
        )
        for deviation in deviations:
            with self.subTest(rule=deviation["rule"], node=deviation["node"]):
                result = self._audit([
                    {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
                     "actor": "maker", "status": "running", "start": "2026-11-28T10:00:00Z",
                     "pid": 101},
                    {"kind": "agent_call", "call": "S0.helper.1", "node": "S0", "round": 1,
                     "actor": "helper", "status": "running", "start": "2026-11-28T10:00:01Z",
                     "pid": 102},
                    deviation,
                ])
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertIn("audit failed: S0, fact e:", output)
                self.assertNotIn("audit explained:", output)

    def test_G0_6_unexplained_finding_still_fails_beside_explained_one(self):
        """G0.6 an unexplained finding still fails an audit that also has an explained finding."""
        result = self._audit([
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "status": "running", "start": "2026-11-28T10:00:00Z",
             "pid": 101},
            {"kind": "agent_call", "call": "S0.helper.1", "node": "S0", "round": 1,
             "actor": "helper", "status": "running", "start": "2026-11-28T10:00:01Z",
             "pid": 102},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "check", "status": "done", "pid": 103},
            {"kind": "deviation", "node": "S0", "rule": "bootstrap audit fact b",
             "expected": "a passing check before the checker", "actual": "no check line",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "yes",
             "approved_by": "Alex"},
        ])
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("audit explained: S0, fact b:", output)
        self.assertIn("audit failed: S0, fact e:", output)

    def test_G0_6_clean_audit_writes_bootstrap_check(self):
        """G0.6 a clean audit succeeds and records the next-piece bootstrap check."""
        lines = [
            {"kind": "agent_call", "call": "S0.maker.1", "node": "S0", "round": 1,
             "actor": "maker", "session": "build", "status": "done", "pid": 101,
             "start": "2026-11-28T10:00:00Z", "end": "2026-11-28T10:01:00Z"},
            {"kind": "check", "node": "S0", "round": 1, "exit_code": 0,
             "passed": ["G0.1", "G0.2", "G0.3", "G0.4", "G0.6", "G2.7"], "failed": []},
            {"kind": "agent_call", "call": "S0.checker.1", "node": "S0", "round": 1,
             "actor": "checker", "session": "check", "status": "done", "pid": 102},
            {"kind": "verdict", "node": "S0", "round": 1, "verdict": "approved",
             "rubric_pass": ["G0.1", "G0.2", "G0.3", "G0.4", "G0.6", "G2.7"],
             "rubric_fail": [], "judged_by": "checker"},
            {"kind": "notice_sent", "node": "S0", "receipt": "message-1", "via": "connector"},
        ]
        result = self._audit(lines, before="T1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = json_lines(self.build / "trace.jsonl")
        self.assertEqual(records[-1]["kind"], "bootstrap_check")
        self.assertEqual(records[-1]["result"], "ok")
        self.assertEqual(records[-1]["before"], "T1")


class MachineAgentLimitTests(S0Case):
    def test_G2_7_fourth_live_agent_across_builds_is_refused(self):
        """G2.7 a fourth live agent across state-folder builds is refused and names the three."""
        sleepers = []
        calls = []
        try:
            for number in range(1, 4):
                process = subprocess.Popen(
                    [PYTHON, "-c", "import time; time.sleep(20)"],
                    cwd=str(self.project), env=self.env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)
                sleepers.append(process)
                call = "P%d.maker.1" % number
                calls.append(call)
                folder = self.make_build("other", "build%d" % number)
                self.write_jsonl(folder / "trace.jsonl", [{
                    "kind": "agent_call", "call": call, "node": "P%d" % number,
                    "actor": "maker", "status": "running", "pid": process.pid,
                    "start": "2026-11-28T10:00:0%dZ" % number,
                }])
            marker = self.tmp / "fourth-started"
            fake = self.tmp / "fake-agent"
            fake.write_text("#!%s\nfrom pathlib import Path\nPath(%r).write_text('started')\n" %
                            (PYTHON, str(marker)))
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            prompt = self.tmp / "prompt.txt"
            prompt.write_text("fixture prompt\n")
            result = self.run_factory(
                "run", "--actor", "maker", "--call", "S0.maker.1", "--node", "S0",
                "--input", str(prompt), "--", str(fake))
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            output = result.stdout + result.stderr
            for call in calls:
                self.assertIn(call, output)
            self.assertFalse(marker.exists(), "the fourth program was started")
        finally:
            for process in sleepers:
                if process.poll() is None:
                    os.kill(process.pid, signal.SIGTERM)
            for process in sleepers:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.kill(process.pid, signal.SIGKILL)
                    process.wait(timeout=2)

    def test_G2_7_six_simultaneous_runs_start_at_most_three(self):
        """G2.7 six simultaneous run calls start at most three and refusals name live calls."""
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("fixture prompt\n")
        marker_dir = self.tmp / "started"
        marker_dir.mkdir()
        fake = self.tmp / "fake-agent"
        fake.write_text(
            "#!%s\nimport sys, time\nfrom pathlib import Path\n"
            "Path(sys.argv[1]).write_text('started')\ntime.sleep(2)\n" % PYTHON)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        gate = self.tmp / "start-gate"
        launcher = (
            "import os, sys, time\n"
            "while not os.path.exists(sys.argv[1]): time.sleep(0.001)\n"
            "os.execve(sys.argv[2], sys.argv[2:], os.environ)\n")
        processes = []
        calls = ["S0.maker.%d" % number for number in range(1, 7)]
        try:
            for number, call in enumerate(calls, 1):
                self.make_build("simultaneous", "run%d" % number)
                marker = marker_dir / ("run%d" % number)
                command = [
                    PYTHON, "-c", launcher, str(gate), PYTHON, str(FACTORY),
                    "run", "--actor", "maker", "--call", call, "--node", "S0",
                    "--iteration", "1", "--input", str(prompt), "--timeout", "5",
                    "--build", "simultaneous/run%d" % number, "--", str(fake), str(marker),
                ]
                processes.append(subprocess.Popen(
                    command, cwd=str(self.project), env=self.env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            gate.write_text("go\n")
            results = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=8)
                results.append((process.returncode, stdout + stderr))
            started_calls = [call for number, call in enumerate(calls, 1)
                             if (marker_dir / ("run%d" % number)).exists()]
            self.assertLessEqual(len(started_calls), 3, started_calls)
            refused = [output for returncode, output in results if returncode != 0]
            self.assertEqual(len(refused), 6 - len(started_calls), results)
            for output in refused:
                for call in started_calls:
                    self.assertIn(call, output)
        finally:
            for process in processes:
                if process.poll() is None:
                    os.kill(process.pid, signal.SIGTERM)
            for process in processes:
                if process.poll() is None:
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.kill(process.pid, signal.SIGKILL)
                        process.wait(timeout=2)


if __name__ == "__main__":
    unittest.main()
