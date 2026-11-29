"""Locked regression tests for criterion IDs and visible E2 check diagnostics."""

import unittest

from .test_e2_loop import E2Case, FakeLoopHooks, records


class CriterionIdAndCheckRecordTests(E2Case):
    def _named_check(self, passed=(), failed=(), prefix_lines=0):
        lines = ["setup line %d" % number for number in range(prefix_lines)]
        lines.extend("test_%s_contract ... ok" % cid.replace(".", "_") for cid in passed)
        lines.extend("test_%s_contract ... FAIL" % cid.replace(".", "_") for cid in failed)
        return {
            "exit_code": 0 if not failed else 1,
            "output": "\n".join(lines),
        }

    def test_G1_14_tests_first_prompt_requires_each_criterion_id_in_test_name_or_docstring(self):
        """G1.14 the test-writer prompt names every ID and requires it in each test name or first docstring line."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[
                self._named_check(passed=("Gx.1", "Gx.2")),
                self._named_check(failed=("Gx.1", "Gx.2")),
            ],
        )

        self.execute(
            hooks,
            tests_by="test-writer",
            test_files=["test_piece.py"],
            max_rounds=1,
        )

        prompt = next(call["prompt"] for call in hooks.launches if call["role"] == "test-writer")
        for criterion_id in self.spec["criteria"]:
            self.assertIn(criterion_id, prompt)
        self.assertIn(
            "each test's name or first docstring line must contain its criterion id",
            prompt.lower(),
        )

    def test_G1_3_every_baseline_and_round_check_records_exit_code_and_last_40_output_lines(self):
        """G1.3 every baseline and round check records exit_code and the last 40 output lines."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")
        baseline = self._named_check(passed=("Gx.1", "Gx.2"), prefix_lines=45)
        round_one = self._named_check(passed=("Gx.1",), failed=("Gx.2",), prefix_lines=45)
        hooks = FakeLoopHooks(self.tmp, checks=[baseline, round_one])

        result = self.execute(
            hooks,
            tests_by="test-writer",
            test_files=["test_piece.py"],
            max_rounds=1,
        )

        checks = records(result, "check")
        self.assertEqual(len(checks), 2)
        for recorded, supplied in zip(checks, (baseline, round_one)):
            with self.subTest(round=recorded.get("round")):
                self.assertEqual(recorded.get("exit_code"), supplied["exit_code"])
                self.assertEqual(
                    recorded.get("output_tail"),
                    supplied["output"].splitlines()[-40:],
                )

    def test_G1_3_zero_exit_with_unnamed_tests_stops_and_asks_owner_instead_of_burning_rounds(self):
        """G1.3 a zero-exit unnamed test run explains the cause, stops as tests_unnamed, and asks the owner."""
        unnamed = {
            "exit_code": 0,
            "output": "test_greets_person_by_name_with_friendly_hello ... ok",
        }
        hooks = FakeLoopHooks(self.tmp, checks=[dict(unnamed) for _ in range(3)])

        result = self.execute(hooks, max_rounds=3, no_progress_rounds=99)

        verdicts = records(result, "verdict")
        self.assertEqual(len(verdicts), 1, "unnamed tests must not silently consume more rounds")
        sent_back = "\n".join(verdicts[0]["sent_back"]).lower()
        self.assertIn("tests do not name their criteria", sent_back)
        self.assertEqual(result.get("loop_stop"), "tests_unnamed")
        stop = records(result, "loop_stop")[-1]
        self.assertEqual(stop.get("reason"), "tests_unnamed")
        self.assertTrue(hooks.questions, "the dedicated stop must ask the owner")
        self.assertIn("test", hooks.questions[-1].lower())
        self.assertIn("criteria", hooks.questions[-1].lower())

    def test_G1_3_two_line_unittest_pass_uses_id_from_name_line_and_reaches_checker(self):
        """G1.3 a two-line unittest pass inherits the criterion id from its test name line."""
        output = "\n".join([
            "test_Gx_1_contract (piece.ContractTests.test_Gx_1_contract)",
            "the first contract holds ... ok",
            "test_Gx_2_contract (piece.ContractTests.test_Gx_2_contract)",
            "the second contract holds ... ok",
        ])
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[{"exit_code": 0, "output": output}],
            checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)],
        )

        result = self.execute(hooks, max_rounds=1)

        check = records(result, "check")[0]
        self.assertEqual(check["rubric_pass"], ["Gx.1", "Gx.2"])
        self.assertEqual(check["rubric_fail"], [])
        self.assertTrue(any(call["role"] == "checker" for call in hooks.launches))
        self.assertEqual(records(result, "verdict")[0]["verdict"], "approved")

    def test_G1_3_two_line_unittest_failure_uses_id_from_name_line(self):
        """G1.3 a two-line unittest failure inherits the criterion id from its test name line."""
        output = "\n".join([
            "test_Gx_1_contract (piece.ContractTests.test_Gx_1_contract)",
            "the first contract holds ... ok",
            "test_Gx_2_contract (piece.ContractTests.test_Gx_2_contract)",
            "the second contract holds ... FAIL",
        ])
        hooks = FakeLoopHooks(self.tmp, checks=[{"exit_code": 1, "output": output}])

        result = self.execute(hooks, max_rounds=1)

        check = records(result, "check")[0]
        self.assertEqual(check["rubric_pass"], ["Gx.1"])
        self.assertEqual(check["rubric_fail"], ["Gx.2"])
        verdict = records(result, "verdict")[0]
        self.assertEqual(verdict["rubric_pass"], ["Gx.1"])
        self.assertEqual(verdict["rubric_fail"], ["Gx.2"])
        self.assertFalse(any(call["role"] == "checker" for call in hooks.launches))

    def test_G1_3_one_line_pass_before_non_test_failure_keeps_first_criterion_passed(self):
        """G1.3 a one-line pass stays passed when the next non-test failure names another criterion."""
        output = "\n".join([
            "test_Gx_1_contract ... ok",
            "Gx.2 contract ... FAIL",
        ])
        hooks = FakeLoopHooks(self.tmp, checks=[{"exit_code": 1, "output": output}])

        result = self.execute(hooks, max_rounds=1)

        check = records(result, "check")[0]
        self.assertEqual(check["rubric_pass"], ["Gx.1"])
        self.assertEqual(check["rubric_fail"], ["Gx.2"])
        verdict = records(result, "verdict")[0]
        self.assertEqual(verdict["rubric_pass"], ["Gx.1"])
        self.assertEqual(verdict["rubric_fail"], ["Gx.2"])

    def test_G1_3_failed_test_loader_error_rejects_with_output_and_reaches_second_builder(self):
        """G1.3 a loader error is an ordinary rejection with diagnostics and permits another build round."""
        loader_output = "\n".join([
            "test_piece (unittest.loader._FailedTest) ... ERROR",
            "ImportError: No module named thing_being_built",
        ])
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[
                {"exit_code": 1, "output": loader_output},
                self._named_check(failed=("Gx.1", "Gx.2")),
            ],
        )

        result = self.execute(hooks, max_rounds=2, no_progress_rounds=99)

        builders = [call for call in hooks.launches if call["role"] == "builder"]
        self.assertEqual(len(builders), 2)
        first_verdict = records(result, "verdict")[0]
        self.assertEqual(first_verdict["judged_by"], "kit")
        sent_back = "\n".join(first_verdict["sent_back"])
        self.assertIn("test_piece (unittest.loader._FailedTest) ... ERROR", sent_back)
        self.assertIn("ImportError: No module named thing_being_built", sent_back)
        self.assertNotEqual(result.get("loop_stop"), "tests_unnamed")

    def test_G1_14_failed_test_loader_baseline_locks_tests_and_starts_builder(self):
        """G1.14 a loader-error baseline locks the tests and continues into the first build round."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("import thing_being_built\n")
        loader_output = "\n".join([
            "test_piece (unittest.loader._FailedTest) ... ERROR",
            "ImportError: No module named thing_being_built",
        ])
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[
                {"exit_code": 1, "output": loader_output},
                self._named_check(failed=("Gx.1", "Gx.2")),
            ],
        )

        result = self.execute(
            hooks,
            tests_by="test-writer",
            test_files=["test_piece.py"],
            max_rounds=1,
        )

        self.assertTrue(hooks.locked)
        self.assertEqual(len(records(result, "test_lock")), 1)
        self.assertTrue(any(call["role"] == "builder" for call in hooks.launches))
        self.assertNotEqual(result.get("loop_stop"), "tests_unnamed")

    def test_G1_7_more_rounds_after_round_zero_stop_adds_to_configured_build_budget(self):
        """G1.7 after a round-zero stop, more rounds adds to max_rounds instead of replacing it."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")
        failed = self._named_check(failed=("Gx.1", "Gx.2"))
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[
                {"exit_code": 0, "output": "test_contract_without_criterion ... ok"},
                failed,
                failed,
                failed,
                failed,
            ],
            decisions=[{"more_rounds": 1}, {"stop_piece": True}],
        )

        result = self.execute(
            hooks,
            tests_by="test-writer",
            test_files=["test_piece.py"],
            max_rounds=2,
            no_progress_rounds=99,
        )

        builders = [call for call in hooks.launches if call["role"] == "builder"]
        self.assertEqual(len(builders), 3)
        build_verdicts = [item for item in records(result, "verdict") if item["round"] > 0]
        self.assertEqual([item["round"] for item in build_verdicts], [1, 2, 3])

    def test_G1_6_first_builder_after_round_zero_tests_unnamed_restart_has_zero_rejections(self):
        """G1.6 the first builder after a round-zero tests_unnamed restart gets rejected_rounds zero."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")
        stopped = self.execute(
            FakeLoopHooks(
                self.tmp,
                checks=[{"exit_code": 0, "output": "test_contract_without_criterion ... ok"}],
            ),
            tests_by="test-writer",
            test_files=["test_piece.py"],
        )
        self.assertEqual(stopped.get("loop_stop"), "tests_unnamed")

        hooks = FakeLoopHooks(
            self.tmp,
            checks=[
                self._named_check(failed=("Gx.1", "Gx.2")),
                self._named_check(passed=("Gx.1", "Gx.2")),
            ],
            checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)],
            decisions=[{"more_rounds": 1}],
        )
        result = self.execute(
            hooks,
            tests_by="test-writer",
            test_files=["test_piece.py"],
            existing_records=stopped["records"],
        )

        first_builder = next(call for call in hooks.launches if call["role"] == "builder")
        self.assertEqual(first_builder["rejected_rounds"], 0)
        self.assertEqual(records(result, "verdict")[-1]["verdict"], "approved")

    def test_G1_13_round_zero_tests_unnamed_restart_waits_for_two_build_failures_to_diagnose(self):
        """G1.13 a restart after tests_unnamed waits for two failed build rounds before diagnosis."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")
        stopped = self.execute(
            FakeLoopHooks(
                self.tmp,
                checks=[{"exit_code": 0, "output": "test_contract_without_criterion ... ok"}],
            ),
            tests_by="test-writer",
            test_files=["test_piece.py"],
        )
        self.assertEqual(stopped.get("loop_stop"), "tests_unnamed")

        failed = self._named_check(passed=("Gx.1",), failed=("Gx.2",))
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[failed, failed, failed, failed, failed, failed, failed],
            decisions=[{"more_rounds": 3}],
        )
        result = self.execute(
            hooks,
            tests_by="test-writer",
            test_files=["test_piece.py"],
            existing_records=stopped["records"],
            max_rounds=3,
            no_progress_rounds=99,
        )

        roles = [call["role"] for call in hooks.launches]
        diagnosis = roles.index("stuck-diagnosis")
        self.assertEqual(roles[:diagnosis].count("builder"), 2)
        self.assertEqual(result.get("loop_stop"), "round_limit")

    def test_G1_14_unnamed_baseline_stops_before_builder_for_any_exit_code(self):
        """G1.14 an unnamed round-zero baseline stops before a builder for every exit code."""
        test_file = self.repo / "test_piece.py"
        test_file.write_text("placeholder\n")

        for exit_code, result_word in ((0, "ok"), (1, "FAIL")):
            with self.subTest(exit_code=exit_code):
                baseline = {
                    "exit_code": exit_code,
                    "output": "test_contract_without_criterion ... %s" % result_word,
                }
                later_check = self._named_check(failed=("Gx.1", "Gx.2"))
                hooks = FakeLoopHooks(self.tmp, checks=[baseline, later_check])

                result = self.execute(
                    hooks,
                    tests_by="test-writer",
                    test_files=["test_piece.py"],
                    max_rounds=1,
                )

                self.assertEqual(result.get("loop_stop"), "tests_unnamed")
                self.assertFalse(any(call["role"] == "builder" for call in hooks.launches))
                stop = records(result, "loop_stop")[-1]
                self.assertEqual(stop.get("reason"), "tests_unnamed")


if __name__ == "__main__":
    unittest.main()
