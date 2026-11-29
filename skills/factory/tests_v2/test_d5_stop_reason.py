"""D5: the test writer is told the piece's files; a stop says what went wrong in plain words."""

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
LOOP_FILE = KIT_DIR / "scripts" / "loop.py"
LIB_FILE = KIT_DIR / "scripts" / "factorylib.py"
GOALS_TEMPLATE = KIT_DIR / "templates" / "GOALS.engine.md"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Hooks:
    """A real-file boundary: the builder writes its owned file only when told to."""

    def __init__(self, repo, checks, checker=(), builder_writes=False):
        self.repo = repo
        self.checks = list(checks)
        self.checker = list(checker)
        self.builder_writes = builder_writes
        self.prompts = []
        self.questions = []
        self.count = 0

    def launch(self, role, prompt, **_fields):
        self.count += 1
        text = Path(prompt).read_text()
        self.prompts.append((role, text))
        if role == "test-writer":
            (self.repo / "test_shout.py").write_text("# G1.1 test\n")
        if role == "builder" and self.builder_writes:
            if self.builder_writes is not True:
                self.builder_writes -= 1
            with open(str(self.repo / "shout.py"), "a") as stream:
                stream.write("# try %d\n" % self.count)
        reply = self.checker.pop(0) if role == "checker" and self.checker else ""
        return {"text": reply, "session": "%s-%d" % (role, self.count), "pid": 7000 + self.count,
                "company": "Outside"}

    def run_check(self, _node, _round):
        return self.checks.pop(0) if self.checks else dict(FAILING)

    def now(self):
        return 0.0

    def stop_process(self, _pid):
        return None

    def process_alive(self, _pid):
        return False

    def files_hash(self, paths):
        digest = hashlib.sha256()
        for name in sorted(paths):
            path = self.repo / name
            digest.update(name.encode() + b"\0" + (path.read_bytes() if path.exists() else b"missing"))
        return digest.hexdigest()

    def lock_test(self, _path, _sha256):
        return None

    def open_decision(self, question):
        self.questions.append(question)
        return None


FAILING = {"exit_code": 1, "output": "\n".join([
    "test_G1_1_shout (test_shout.ShoutTests.test_G1_1_shout) ... ERROR",
    "ERROR: test_G1_1_shout (test_shout.ShoutTests.test_G1_1_shout)",
    "Traceback (most recent call last):",
    '  File "test_shout.py", line 3, in test_G1_1_shout',
    "ModuleNotFoundError: No module named 'shout'",
    "FAILED (errors=1)"])}
PASSING = {"exit_code": 0, "output": "test_G1_1_shout (test_shout.ShoutTests.test_G1_1_shout) ... ok\nOK"}


class StopCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-d5-stop-")
        self.tmp = Path(self._temporary.name)
        self.repo = self.tmp / "repo"
        self.build = self.tmp / "build"
        self.repo.mkdir()
        self.build.mkdir()
        (self.repo / "shout.py").write_text("")
        self.loop = load("factory_d5_loop", LOOP_FILE)
        self.lib = load("factory_d5_lib", LIB_FILE)
        self.spec = {
            "node": "A", "plain_name": "Shout helper", "repo": str(self.repo), "build_dir": str(self.build),
            "criteria": {"G1.1": "A greeting passed to the helper comes back in capital letters."},
            "max_rounds": 2, "max_minutes": 30, "no_progress_rounds": 99,
            "owns_files": ["shout.py"], "test_files": [], "builder_company": "Inside",
            "checker_company": "Outside", "builder_runner": "claude",
        }

    def tearDown(self):
        self._temporary.cleanup()

    def run_loop(self, hooks, **changes):
        spec = dict(self.spec)
        spec.update(changes)
        return self.loop.run_piece(spec, hooks)

    def stop_record(self, result):
        return [r for r in result["records"] if r.get("kind") == "loop_stop"][-1]


class TestWriterPromptTests(StopCase):
    def test_D5_3_test_writer_is_told_which_files_the_piece_owns(self):
        """D5.3 the test writer's prompt lists owns_files and test_files and says to import from them."""
        hooks = Hooks(self.repo, checks=[dict(FAILING), dict(FAILING)], builder_writes=True)
        self.run_loop(hooks, tests_by="test-writer", test_files=["test_shout.py"], max_rounds=1,
                      check_cmd="python3 -m unittest test_shout -v")
        prompt = [text for role, text in hooks.prompts if role == "test-writer"][0]
        self.assertIn("- shout.py", prompt)
        self.assertIn("- test_shout.py", prompt)
        self.assertIn("Import the code under test from these files", prompt)
        self.assertIn("Factory runs the tests with this command, so write them so that it finds and runs "
                      "every one of them: python3 -m unittest test_shout -v", prompt)

    def test_D5_3_goals_template_asks_for_file_and_function_in_the_proof_column(self):
        """D5.3 the engine GOALS template tells plan writers to name the file and function in Proof."""
        text = GOALS_TEMPLATE.read_text()
        self.assertIn("In the Proof column, name the file and the function", text)


class NoChangeTests(StopCase):
    def test_D5_5_a_builder_that_changes_nothing_is_named_as_the_reason(self):
        """D5.5 rounds with no change at all stop with a plain reason that points at the runner command."""
        hooks = Hooks(self.repo, checks=[dict(FAILING), dict(FAILING)], builder_writes=False)
        result = self.run_loop(hooks)
        self.assertEqual(result.get("loop_stop"), "round_limit")
        stop = self.stop_record(result)
        self.assertEqual(stop.get("why"), "The builder made no changes to the piece's files. It may not be "
                                          "allowed to edit files; check runners.claude.cmd in factory.json.")
        question = hooks.questions[-1]
        self.assertIn("What went wrong in the last try: The builder made no changes to its files", question)
        self.assertEqual(self.lib.plain_check(question), [])
        self.assertLessEqual(len(question), 300)

    def test_D5_5_a_failing_test_error_is_carried_into_the_stop(self):
        """D5.5 when the builder did change files, the last error line of the check is the reason."""
        hooks = Hooks(self.repo, checks=[dict(FAILING), dict(FAILING)], builder_writes=True)
        result = self.run_loop(hooks)
        stop = self.stop_record(result)
        self.assertEqual(stop.get("why"), "The tests failed with ModuleNotFoundError: No module named 'shout'.")
        self.assertIn("What went wrong in the last try: The tests failed with this message: No module named",
                      hooks.questions[-1])
        self.assertEqual(self.lib.plain_check(hooks.questions[-1]), [])


    def test_D5_5_no_change_after_an_earlier_change_is_not_blamed_on_permissions(self):
        """D5.5 a builder that wrote code once and then had nothing to change gets the check's reason."""
        none_ran = {"exit_code": 5, "output": "\n----------------------------------------------------------------------\n"
                                              "Ran 0 tests in 0.000s\n\nNO TESTS RAN"}
        hooks = Hooks(self.repo, checks=[dict(none_ran), dict(none_ran)], builder_writes=1)
        result = self.run_loop(hooks)
        stop = self.stop_record(result)
        self.assertEqual(stop.get("why"), "The check command ran no tests, so the tests may not be written in a "
                                          "form that command can find.")
        self.assertNotIn("made no changes", hooks.questions[-1])
        self.assertEqual(self.lib.plain_check(hooks.questions[-1]), [])


class QuestionTextTests(StopCase):
    def test_D5_6_no_doubled_period_when_a_rule_ends_with_one(self):
        """D5.6 a criterion that ends with a period does not make ".." in the question."""
        bare = {"exit_code": 1, "output": "test_G1_1_shout ... FAIL"}
        hooks = Hooks(self.repo, checks=[dict(bare), dict(bare)], builder_writes=True)
        self.run_loop(hooks)
        question = hooks.questions[-1]
        self.assertNotIn("..", question)
        self.assertIn("comes back in capital letters. Do you want", question)

    def test_D5_6_the_checker_reason_is_the_one_sentence_of_what_went_wrong(self):
        """D5.6 a checker rejection puts its reason in the question as what went wrong."""
        reply = json.dumps({"verdict": "rejected", "rubric_pass": [], "rubric_fail": ["G1.1"],
                            "reasons": {"G1.1": "The greeting keeps its small letters"}})
        hooks = Hooks(self.repo, checks=[dict(PASSING)], checker=[reply], builder_writes=True)
        result = self.run_loop(hooks, max_rounds=1)
        self.assertEqual(result.get("loop_stop"), "round_limit")
        question = hooks.questions[-1]
        self.assertIn("What went wrong in the last try: The checker said: The greeting keeps its small "
                      "letters.", question)
        self.assertNotIn("..", question)
        self.assertEqual(self.lib.plain_check(question), [])


if __name__ == "__main__":
    unittest.main()
