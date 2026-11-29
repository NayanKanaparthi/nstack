"""Locked regressions for the E2 tests-first prompt contract."""

from .test_e2_loop import E2Case, FakeLoopHooks


class TestsFirstPromptTests(E2Case):
    def _tests_prompt(self, **changes):
        test_files = changes.get("test_files", ["tests/test_piece.py"])
        for relative in test_files:
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("placeholder\n")
        hooks = FakeLoopHooks(
            self.tmp,
            checks=[
                self.check(["Gx.1", "Gx.2"]),
                self.check([], ["Gx.1", "Gx.2"]),
            ],
        )
        self.execute(
            hooks,
            tests_by="test-writer",
            max_rounds=1,
            **changes
        )
        return next(
            call["prompt"] for call in hooks.launches
            if call["role"] == "test-writer"
        )

    def test_G1_14_tests_first_prompt_names_every_exact_test_file(self):
        """G1.14 the prompt names every test_files path once and requires exactly those files."""
        test_files = [
            "tests/contracts/test_piece_rules.py",
            "tests/regressions/test_piece_edges.py",
        ]

        prompt = self._tests_prompt(test_files=test_files)

        for path in test_files:
            with self.subTest(path=path):
                self.assertEqual(prompt.count(path), 1)
        self.assertIn("write the tests in exactly these files", prompt.lower())

    def test_G1_14_tests_first_prompt_includes_piece_purpose(self):
        """G1.14 the prompt includes the piece purpose supplied by the plan."""
        purpose = "Keep the planned test locations and evidence visible to the writer."

        prompt = self._tests_prompt(purpose=purpose)

        self.assertIn(purpose, prompt)

    def test_G1_14_tests_first_prompt_includes_plain_words_and_available_proof(self):
        """G1.14 each criterion shows its plain words and its Proof text when available."""
        proofs = {
            "Gx.1": "A named contract test demonstrates the first rule.",
        }

        prompt = self._tests_prompt(criteria_proof=proofs)

        for criterion_id, plain_words in self.spec["criteria"].items():
            with self.subTest(criterion=criterion_id):
                self.assertIn(criterion_id, prompt)
                self.assertIn(plain_words, prompt)
                if criterion_id in proofs:
                    self.assertIn(proofs[criterion_id], prompt)
