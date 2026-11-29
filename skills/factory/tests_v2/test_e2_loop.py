"""Acceptance tests for E2, the single-piece goal loop.

The test seam is ``loop.run_piece(spec, hooks)``.  ``spec`` is an ordinary
dictionary and ``hooks`` supplies deterministic launch, check, clock, process,
gate, and hashing operations.  The result is a dictionary containing the
append-only ``records`` and the final state.  This keeps policy in loop.py and
machine/model effects behind tiny fakes.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
LOOP_FILE = KIT_DIR / "scripts" / "loop.py"
FACTORY_FILE = KIT_DIR / "scripts" / "factory.py"
FAKE_AGENT = TESTS_DIR / "fakes" / "e2_agent.py"
PYTHON = "/usr/bin/python3"

if not LOOP_FILE.is_file():
    raise unittest.SkipTest("E2 engine is not installed: skills/factory/scripts/loop.py is missing")


def records(result, kind):
    return [item for item in result.get("records", []) if item.get("kind") == kind]


class FakeLoopHooks:
    """Deterministic boundary object consumed by loop.run_piece."""

    def __init__(self, root, checks=(), checker=(), decisions=(), clock=(), sessions=None):
        self.root = Path(root)
        self.checks = list(checks)
        self.checker = list(checker)
        self.decisions = list(decisions)
        self.clock_values = list(clock) or [0.0] * 50
        self.launches = []
        self.questions = []
        self.stopped = []
        self.locked = []
        self.alive = {}
        self.sessions = dict(sessions or {})

    def launch(self, role, prompt, rejected_rounds=0, session=None, **fields):
        prompt_text = str(prompt)
        try:
            prompt_path = Path(str(prompt))
            if prompt_path.is_file():
                prompt_text = prompt_path.read_text()
        except OSError:
            pass
        reply = ""
        if role == "checker" and self.checker:
            reply = self.checker.pop(0)
        if role == "stuck-diagnosis":
            reply = fields.get("reply", "Outside diagnosis: inspect the failing assertion.")
        request = {
            "role": role, "reply": reply, "rejected_rounds": rejected_rounds,
            "session": self.sessions.get(role, session or "%s-session-%d" %
                                         (role, len(self.launches) + 1)),
            "pid": 4100 + len(self.launches),
        }
        if "company" in fields:
            request["company"] = fields["company"]
        completed = subprocess.run(
            [PYTHON, str(FAKE_AGENT)], input=json.dumps(request), text=True,
            capture_output=True, timeout=10, env={"HOME": str(self.root),
                                                "FACTORY_HOME": str(self.root / "state")})
        if completed.returncode:
            raise AssertionError(completed.stderr)
        answer = json.loads(completed.stdout)
        self.launches.append({"role": role, "prompt": prompt_text,
                              "rejected_rounds": rejected_rounds, "answer": answer,
                              "fields": dict(fields)})
        self.alive[answer["pid"]] = True
        return answer

    def run_check(self, _node, _round):
        if not self.checks:
            raise AssertionError("loop requested more checks than the fixture supplied")
        return self.checks.pop(0)

    def now(self):
        return self.clock_values.pop(0) if self.clock_values else 999.0

    def stop_process(self, pid):
        self.stopped.append(pid)
        self.alive[pid] = False

    def process_alive(self, pid):
        return self.alive.get(pid, False)

    def files_hash(self, paths):
        """Use real fixture bytes, not an answer supplied by the test."""
        manifest = []
        for value in sorted(paths):
            path = Path(value)
            if not path.is_absolute():
                path = self.root / "repo" / path
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            try:
                name = path.relative_to(self.root / "repo").as_posix()
            except ValueError:
                name = str(value)
            manifest.append("%s\0%s\n" % (name, digest))
        return hashlib.sha256("".join(manifest).encode("utf-8")).hexdigest()

    def lock_test(self, path, sha256):
        self.locked.append((path, sha256))

    def open_decision(self, question):
        self.questions.append(question)
        return self.decisions.pop(0) if self.decisions else None


class E2Case(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e2-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.repo = self.tmp / "repo"
        self.build = self.state / "runs" / "toy" / "loop"
        for folder in (self.home, self.repo, self.build / "messages"):
            folder.mkdir(parents=True)
        spec = importlib.util.spec_from_file_location("factory_e2_loop", str(LOOP_FILE))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.run_piece = getattr(self.module, "run_piece", None)
        if not callable(self.run_piece):
            self.fail("E2 contract missing: loop.py must define run_piece(spec, hooks)")
        self.spec = {
            "node": "P", "plain_name": "Piece P", "repo": str(self.repo),
            "build_dir": str(self.build), "started_by": "drive",
            "criteria": {"Gx.1": "First rule", "Gx.2": "Second rule"},
            "max_rounds": 3, "max_minutes": 60, "no_progress_rounds": 2,
            "owns_files": ["one.txt"], "test_files": [],
            "builder_company": "inside-fixture", "checker_company": "outside-fixture",
        }

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def check(passed=(), failed=(), lines=None):
        if lines is None:
            lines = (["test_%s_probe ... ok" % item.replace(".", "_") for item in passed] +
                     ["test_%s_probe ... FAIL" % item.replace(".", "_") for item in failed])
        return {"exit_code": 0 if not failed else 1, "passed": list(passed),
                "failed": list(failed), "output": "\n".join(lines)}

    @staticmethod
    def verdict(passed=(), failed=(), approved=False, session=None):
        return json.dumps({"verdict": "approved" if approved else "rejected",
                           "rubric_pass": list(passed), "rubric_fail": list(failed),
                           "session": session})

    def execute(self, hooks, **changes):
        spec = dict(self.spec)
        spec.update(changes)
        return self.run_piece(spec, hooks)


class CheckAndVerdictTests(E2Case):
    def test_G1_3_failed_kit_check_rejects_without_checker(self):
        """G1.3 a failed kit check rejects immediately and returns its output tail."""
        lines = ["line %d" % number for number in range(50)] + ["test_Gx_2_probe ... FAIL"]
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"], lines)])
        result = self.execute(hooks, max_rounds=1)
        verdict = records(result, "verdict")[0]
        kinds = [item.get("kind") for item in result["records"]]
        self.assertLess(kinds.index("check"), kinds.index("verdict"))
        self.assertEqual((verdict["verdict"], verdict["judged_by"]), ("rejected", "kit"))
        self.assertFalse(any(call["role"] == "checker" for call in hooks.launches))
        self.assertIn("test_Gx_2_probe ... FAIL", "\n".join(verdict["sent_back"]))
        tail = "\n".join(verdict["sent_back"])
        self.assertIn("line 11", tail)
        self.assertNotIn("line 10", tail)

    def test_G1_4_every_round_has_one_complete_partitioned_verdict(self):
        """G1.4 every round records one verdict and partitions every criterion exactly once."""
        hooks = FakeLoopHooks(
            self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
            checker=[self.verdict(["Gx.1"], ["Gx.2"])])
        result = self.execute(hooks, max_rounds=1)
        verdicts = records(result, "verdict")
        self.assertEqual(len(verdicts), 1)
        verdict = verdicts[0]
        self.assertEqual(verdict["node"], "P")
        self.assertEqual(verdict["round"], 1)
        self.assertEqual(set(verdict["rubric_pass"]) | set(verdict["rubric_fail"]), {"Gx.1", "Gx.2"})
        self.assertFalse(set(verdict["rubric_pass"]) & set(verdict["rubric_fail"]))
        for field in ("verdict", "judged_by", "sent_back"):
            self.assertIn(field, verdict)

    def test_G1_5_approval_with_failed_or_missing_criterion_is_rejected(self):
        """G1.5 checker approval cannot override a failed or omitted criterion."""
        bad = (
            json.dumps({"verdict": "approved", "rubric_pass": ["Gx.1"], "rubric_fail": ["Gx.2"]}),
            json.dumps({"verdict": "approved", "rubric_pass": ["Gx.1"], "rubric_fail": []}),
        )
        for reply in bad:
            with self.subTest(reply=reply):
                hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])], checker=[reply])
                result = self.execute(hooks, max_rounds=1)
                self.assertEqual(records(result, "verdict")[0]["verdict"], "rejected")

    def test_G1_5_unreadable_verdict_retries_once_then_stops(self):
        """G1.5 an unreadable checker reply is retried once, then stops as no_verdict."""
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
                              checker=["not json", "still not json"])
        result = self.execute(hooks)
        self.assertEqual(len([call for call in hooks.launches if call["role"] == "checker"]), 2)
        self.assertEqual(result["loop_stop"], "no_verdict")

    def test_G1_5_unreadable_verdict_retry_can_return_a_valid_approval(self):
        """G1.5 the one parse retry is a real retry, not an unconditional stop."""
        hooks = FakeLoopHooks(
            self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
            checker=["not json", self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        result = self.execute(hooks)
        checker_calls = [call for call in hooks.launches if call["role"] == "checker"]
        self.assertEqual(len(checker_calls), 2)
        self.assertEqual(records(result, "verdict")[-1]["verdict"], "approved")
        self.assertNotIn("loop_stop", result)

    def test_G1_5_full_checker_pass_is_actually_approved(self):
        """G1.5 full pass lists plus checker approval produce approval, not a default rejection."""
        hooks = FakeLoopHooks(
            self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
            checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        result = self.execute(hooks)
        verdict = records(result, "verdict")[-1]
        self.assertEqual((verdict["verdict"], verdict["judged_by"]), ("approved", "checker"))
        self.assertNotIn("loop_stop", result)

    def test_G1_6_next_builder_prompt_contains_only_failed_piece_criteria(self):
        """G1.6 the next builder gets missed ids, their text, feedback, and rejection count."""
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[self.check(["Gx.1"], ["Gx.2"]), self.check(["Gx.1", "Gx.2"])],
            checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        goals = self.repo / "GOALS.md"
        goals.write_text("# Goals\n\n| Id | Words |\n|---|---|\n"
                         "| Gx.1 | First rule |\n| Gx.2 | Second rule |\n"
                         "| Other.1 | must never appear |\n")
        result = self.execute(hooks, goals_file=str(goals))
        builders = [call for call in hooks.launches if call["role"] == "builder"]
        self.assertGreaterEqual(len(builders), 2, result)
        second = builders[1]
        self.assertIn("Gx.2", second["prompt"])
        self.assertIn("Second rule", second["prompt"])
        self.assertIn("FAIL", second["prompt"])
        self.assertNotIn("First rule", second["prompt"])
        self.assertNotIn("must never appear", second["prompt"])
        self.assertEqual(second["rejected_rounds"], 1)


class StopRuleTests(E2Case):
    def test_G1_7_checker_rejection_stops_at_exact_round_limit(self):
        """G1.7 repeated checker rejection runs exactly three rounds then round_limit."""
        checks = [self.check(["Gx.1", "Gx.2"])] * 3
        replies = [self.verdict(["Gx.1"], ["Gx.2"])] * 3
        result = self.execute(FakeLoopHooks(self.tmp, checks=checks, checker=replies),
                          max_rounds=3, no_progress_rounds=99)
        self.assertEqual(len(records(result, "verdict")), 3)
        self.assertEqual(result["loop_stop"], "round_limit")

    def test_G1_8_time_limit_counts_open_call_time_and_stops_saved_pid(self):
        """G1.8 a two-second open-call budget stops the saved pid and records time_limit."""
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])],
                              clock=[0.0, 0.0, 2.1, 2.1, 2.1])
        result = self.execute(hooks, max_minutes=2.0 / 60.0)
        self.assertEqual(result["loop_stop"], "time_limit")
        self.assertTrue(hooks.stopped)
        self.assertEqual(hooks.stopped[0], hooks.launches[0]["answer"]["pid"])
        self.assertFalse(hooks.process_alive(hooks.stopped[0]))
        stop = records(result, "loop_stop")[-1]
        self.assertEqual(stop.get("reason"), "time_limit")

    def test_G1_8_idle_wall_time_between_short_calls_does_not_spend_call_budget(self):
        """G1.8 ten idle seconds between short calls do not trigger the open-call time limit."""
        class IdleGapHooks(FakeLoopHooks):
            def __init__(inner, *args, **kwargs):
                super(IdleGapHooks, inner).__init__(*args, **kwargs)
                inner.fixture_now = 0.0

            def now(inner):
                return inner.fixture_now

            def launch(inner, *args, **kwargs):
                answer = super(IdleGapHooks, inner).launch(*args, **kwargs)
                inner.fixture_now += 0.4
                return answer

            def run_check(inner, *args, **kwargs):
                inner.fixture_now += 10.0
                return super(IdleGapHooks, inner).run_check(*args, **kwargs)

        hooks = IdleGapHooks(
            self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
            checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        result = self.execute(hooks, max_minutes=2.0 / 60.0)
        self.assertEqual(records(result, "verdict")[-1]["verdict"], "approved")
        self.assertFalse(hooks.stopped)
        self.assertGreaterEqual(hooks.fixture_now, 10.8)

    def test_G1_9_two_non_improving_rounds_stop_but_a_gain_resets_count(self):
        """G1.9 two no-progress rounds stop, while a newly passing criterion permits another round."""
        stalled = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])] * 3)
        stopped = self.execute(stalled, max_rounds=5)
        self.assertEqual(stopped["loop_stop"], "no_progress")
        self.assertEqual(len(records(stopped, "verdict")), 3)
        gaining = FakeLoopHooks(self.tmp, checks=[self.check([], ["Gx.1", "Gx.2"]),
                                                  self.check(["Gx.1"], ["Gx.2"]),
                                                  self.check(["Gx.1"], ["Gx.2"])])
        continued = self.execute(gaining, max_rounds=3)
        self.assertEqual(len(records(continued, "verdict")), 3)

    def assert_plain_question(self, question):
        text = question if isinstance(question, str) else (
            question.get("plain") or question.get("question") or question.get("message"))
        self.assertIsInstance(text, str, question)
        lib_spec = importlib.util.spec_from_file_location(
            "partb_factorylib", str(KIT_DIR / "scripts" / "factorylib.py"))
        lib = importlib.util.module_from_spec(lib_spec)
        lib_spec.loader.exec_module(lib)
        self.assertEqual(lib.plain_check(text), [])

    def test_G1_10_more_rounds_runs_exactly_the_two_added_rounds(self):
        """G1.10 choosing two more attempts runs exactly two further builder rounds."""
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])] * 3,
                              decisions=[{"more_rounds": 2}, {"stop_piece": True}])
        result = self.execute(hooks, max_rounds=1, no_progress_rounds=99, dependents=["Q"])
        self.assertEqual(len(hooks.questions), 2)
        for question in hooks.questions:
            self.assert_plain_question(question)
        self.assertEqual(len([call for call in hooks.launches if call["role"] == "builder"]), 3)
        self.assertEqual(len(records(result, "verdict")), 3)
        self.assertEqual(result["piece_state"], "stopped")

    def test_G1_10_stop_piece_makes_no_further_builder_call(self):
        """G1.10 stop leaves the piece stopped and never launches another builder."""
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])],
                              decisions=[{"stop_piece": True}])
        result = self.execute(hooks, max_rounds=1, dependents=["Q"])
        self.assertEqual(len([call for call in hooks.launches if call["role"] == "builder"]), 1)
        self.assertEqual(result["piece_state"], "stopped")
        self.assert_plain_question(hooks.questions[0])

    def test_G1_10_changed_criterion_is_in_the_next_builder_prompt_and_blocking_is_scoped(self):
        """G1.10 changed words reach the next builder; only the piece and its waiters block."""
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[self.check(["Gx.1"], ["Gx.2"]), self.check(["Gx.1"], ["Gx.2"])],
            decisions=[{"change_criterion": {"Gx.2": "Revised second rule"}}])
        self.execute(hooks, max_rounds=1, no_progress_rounds=99, dependents=["Q"])
        builders = [call for call in hooks.launches if call["role"] == "builder"]
        self.assertEqual(len(builders), 2)
        self.assertIn("Revised second rule", builders[1]["prompt"])
        blocked = getattr(self.module, "blocked", None)
        self.assertTrue(callable(blocked), "loop.py must expose blocked(piece)")
        self.assertTrue(blocked("P"))
        self.assertTrue(blocked("Q"))
        self.assertFalse(blocked("unrelated"))
        self.assert_plain_question(hooks.questions[0])


class IntegrityTests(E2Case):
    def test_G1_11_same_builder_and_checker_session_rejects_and_deviates(self):
        """G1.11 a checker sharing the builder session cannot approve and writes a deviation."""
        reply = self.verdict(["Gx.1", "Gx.2"], [], approved=True, session="shared")
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])], checker=[reply],
                              sessions={"builder": "shared", "checker": "shared"})
        result = self.execute(hooks)
        self.assertEqual(records(result, "verdict")[0]["verdict"], "rejected")
        deviations = records(result, "deviation")
        self.assertTrue(deviations)
        self.assertIn("session", json.dumps(deviations).lower())

    def test_G1_11_different_sessions_allow_a_full_approval(self):
        """G1.11 distinct builder and checker sessions are the non-deviation control."""
        hooks = FakeLoopHooks(
            self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
            checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True,
                                  session="checker-session")],
            sessions={"builder": "builder-session", "checker": "checker-session"})
        result = self.execute(hooks)
        self.assertEqual(records(result, "verdict")[-1]["verdict"], "approved")
        self.assertFalse(records(result, "deviation"))

    def test_G1_12_approved_verdict_uses_independently_computed_files_hash(self):
        """G1.12 approved content_hash equals the specified files hash."""
        (self.repo / "one.txt").write_bytes(b"owned bytes\n")
        inner = hashlib.sha256(b"owned bytes\n").hexdigest()
        digest = hashlib.sha256(("one.txt\0%s\n" % inner).encode("utf-8")).hexdigest()
        hash_files = getattr(self.module, "files_hash", None)
        self.assertTrue(callable(hash_files), "loop.py must expose its real files_hash(root, paths)")
        real_digest = hash_files(self.repo, ["one.txt"])
        self.assertEqual(real_digest, digest)
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
                              checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        hooks.files_hash = lambda paths: hash_files(self.repo, paths)
        result = self.execute(hooks)
        self.assertEqual(records(result, "verdict")[0]["verdict"], "approved")
        self.assertEqual(records(result, "verdict")[0]["content_hash"], digest)
        self.assertNotEqual(digest, hashlib.sha256(b"owned bytes\n").hexdigest(),
                            "the contract hashes the path/digest manifest, not just file bytes")
        (self.repo / "one.txt").write_bytes(b"owned bytes.\n")
        self.assertNotEqual(hash_files(self.repo, ["one.txt"]), real_digest)

    def test_G1_13_twice_failed_criterion_gets_outside_diagnosis_before_builder(self):
        """G1.13 a twice-failed criterion triggers outside diagnosis before the next builder."""
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])] * 3)
        result = self.execute(hooks, max_rounds=3, no_progress_rounds=99)
        roles = [call["role"] for call in hooks.launches]
        diagnosis = roles.index("stuck-diagnosis")
        self.assertEqual(roles[:diagnosis].count("builder"), 2)
        later_builder = roles.index("builder", diagnosis + 1)
        self.assertLess(diagnosis, later_builder)
        self.assertIn("Outside diagnosis", hooks.launches[later_builder]["prompt"])
        diagnosis_call = hooks.launches[diagnosis]
        self.assertEqual(diagnosis_call["answer"].get("company"), self.spec["checker_company"])
        self.assertNotEqual(self.spec["builder_company"], diagnosis_call["answer"].get("company"))
        later_verdict = next(item for item in records(result, "verdict") if item.get("round") == 3)
        self.assertIn("Outside diagnosis", json.dumps(later_verdict.get("sent_back")))
        self.assertEqual(result["loop_stop"], "round_limit")

    def test_G1_13_same_company_diagnosis_is_unavailable(self):
        """G1.13 a diagnosis from the builder's company is refused as no outside help."""
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])] * 3)
        result = self.execute(hooks, max_rounds=4, no_progress_rounds=99,
                              checker_company=self.spec["builder_company"])
        self.assertEqual(result["loop_stop"], "no_outside_help")
        self.assertFalse(any(call["role"] == "stuck-diagnosis" for call in hooks.launches))

    def test_G1_13_unavailable_outside_help_stops_without_silent_skip(self):
        """G1.13 failure to start outside diagnosis stops as no_outside_help."""
        class NoHelp(FakeLoopHooks):
            def launch(self, role, *args, **kwargs):
                if role == "stuck-diagnosis":
                    raise RuntimeError("outside runner unavailable")
                return super().launch(role, *args, **kwargs)
        hooks = NoHelp(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"])] * 3)
        result = self.execute(hooks, max_rounds=4, no_progress_rounds=99)
        self.assertEqual(result["loop_stop"], "no_outside_help")

    def test_G1_14_test_writer_runs_first_locks_hashes_and_mutation_rejects(self):
        """G1.14 tests run before round one, are locked, and later mutation rejects with LOCK."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")

        class WritingAndMutatingHooks(FakeLoopHooks):
            def launch(inner, role, *args, **kwargs):
                if role == "test-writer":
                    test_file.write_text("first\n")
                if role == "builder" and len([call for call in inner.launches
                                               if call["role"] == "builder"]) == 1:
                    test_file.write_text("maker changed locked test\n")
                return super(WritingAndMutatingHooks, inner).launch(role, *args, **kwargs)

        hooks = WritingAndMutatingHooks(
            self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"]),
                              self.check(["Gx.1"], ["Gx.2"]),
                              self.check(["Gx.1", "Gx.2"])])
        result = self.execute(hooks, tests_by="test-writer", test_files=["test_piece.py"],
                              max_rounds=2)
        roles = [call["role"] for call in hooks.launches]
        self.assertEqual(roles[0], "test-writer")
        self.assertTrue(hooks.locked)
        locks = records(result, "test_lock")
        self.assertEqual(locks[0]["sha256"], hashlib.sha256(b"first\n").hexdigest())
        first_lock = result["records"].index(locks[0])
        first_builder = next(index for index, item in enumerate(result["records"])
                             if item.get("kind") == "agent_call" and
                             item.get("actor") in ("builder", "maker"))
        self.assertLess(first_lock, first_builder)
        baseline = next(item for item in records(result, "check")
                        if item.get("round") in (0, "baseline") or item.get("baseline") is True)
        self.assertIn("Gx.1", baseline.get("rubric_pass", baseline.get("passed", [])))
        self.assertLess(result["records"].index(baseline), first_builder)
        lock_verdict = [item for item in records(result, "verdict") if "LOCK" in item["rubric_fail"]]
        self.assertTrue(lock_verdict)
        self.assertIn("Gx.1", lock_verdict[0]["rubric_pass"])
        self.assertIn("test_piece.py", json.dumps(lock_verdict[0]["sent_back"]))
        self.assertFalse(any(call["role"] == "checker" for call in hooks.launches))

    def test_G1_15_reopen_requires_reason_and_continues_round_count(self):
        """G1.15 reopen refuses no reason, records reopened deviation, and preserves the next round."""
        trace = self.build / "trace.jsonl"
        trace.write_text(json.dumps({"kind": "verdict", "node": "P", "round": 3,
                                     "verdict": "approved", "rubric_pass": ["Gx.1", "Gx.2"],
                                     "rubric_fail": []}) + "\n")
        (self.build / "build.json").write_text(json.dumps({"project": "toy", "id": "loop",
                                                            "repo": str(self.repo)}) + "\n")
        env = dict(os.environ)
        env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state),
                    "FACTORY_BUILD": "toy/loop", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true"})
        refused = subprocess.run([PYTHON, str(FACTORY_FILE), "reopen", "P"], cwd=str(self.repo),
                                 env=env, capture_output=True, text=True, timeout=2)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("reason", (refused.stdout + refused.stderr).lower())
        opened = subprocess.run([PYTHON, str(FACTORY_FILE), "reopen", "P", "--reason", "new evidence"],
                                cwd=str(self.repo), env=env, capture_output=True, text=True, timeout=2)
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        lines = [json.loads(line) for line in trace.read_text().splitlines()]
        deviation = [line for line in lines if line.get("kind") == "deviation"][-1]
        self.assertEqual(deviation.get("failure_class"), "reopened")
        self.assertEqual(deviation.get("reason"), "new evidence")
        self.assertEqual(deviation.get("next_round"), 4)
        self.assertEqual(deviation.get("state"), "sent_back")

        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
                              checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        resumed = self.execute(hooks, existing_records=lines)
        round_fours = [item for item in resumed["records"] if item.get("round") == 4]
        self.assertTrue(round_fours, "the reopened piece must actually resume at round four")
        self.assertFalse(any(item.get("round") == 1 for item in resumed["records"]
                             if item.get("kind") in ("check", "verdict")))


if __name__ == "__main__":
    unittest.main()
