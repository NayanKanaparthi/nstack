"""G3.4 locked acceptance tests for verified text-only role launches."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from tests_v2 import v3_support  # noqa: E402


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
FAKE_RUNNER = TESTS_DIR / "fakes" / "e3_runner.py"
EXAMPLE_CONFIG = KIT_DIR / "factory.example.json"
PYTHON = "/usr/bin/python3"


class TextOnlyCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e3t-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.project = self.tmp / "project"
        for path in (self.home, self.state, self.project):
            path.mkdir()
        self.capture = self.tmp / "capture.json"
        self.prompt = self.tmp / "prompt.txt"
        self.prompt.write_text("Check the text-only fixture.\n")
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/e3-text-only",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.build = self.state / "runs" / "toy" / "e3-text-only"
        (self.build / "messages").mkdir(parents=True)
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "e3-text-only", "title": "E3 text only",
            "repo": str(self.project),
        })
        (self.build / "trace.jsonl").write_text("")
        self.config = self.base_config()
        self.write_config()
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def runner(self, mode):
        return [PYTHON, str(FAKE_RUNNER), str(self.capture), mode, "{model}", "{effort}"]

    def base_config(self):
        return {
            "project": "toy", "plan_dir": ".",
            "roles": {
                "maker": {"runner": "fixture", "model": "paid", "effort": "high"},
            },
            "models": [
                {"name": "paid", "runner": "fixture", "company": "Fixture",
                 "level": 2, "free": False, "keeps_data": False},
                {"name": "free-model", "runner": "fixture", "company": "Fixture",
                 "level": 1, "free": True, "keeps_data": False},
                {"name": "data-model", "runner": "fixture", "company": "Fixture",
                 "level": 1, "free": False, "keeps_data": True},
            ],
            "runners": {
                "fixture": {"cmd": self.runner("normal"),
                            "text_only_cmd": self.runner("text"),
                            "text_only_verified": True},
            },
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []},
            "timers": {"default_cmd_timeout_s": 2, "kill_grace_s": 0.1},
        }

    def write_config(self):
        self.write_json(self.project / "factory.json", self.config)

    def run_factory(self, *args, timeout=4):
        try:
            return subprocess.run(
                [PYTHON, str(FACTORY), *args], cwd=str(self.project), env=self.env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory command exceeded %.1f seconds: %s" % (timeout, exc))

    def run_role(self):
        return self.run_factory(
            "run", "--role", "maker", "--input", str(self.prompt))

    def assert_refusal(self, result, *words):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        output = (result.stdout + result.stderr).lower()
        self.assertNotIn("traceback", output)
        for word in words:
            self.assertIn(word.lower(), output, output)


class VerifiedTextOnlyTests(TextOnlyCase):
    def test_G3_4_missing_or_misspelled_model_privacy_marks_fail_closed(self):
        """G3.4 missing or misspelled free and keeps_data marks refuse launch plainly."""
        cases = (
            ("missing free", "free", None, "free"),
            ("missing keeps_data", "keeps_data", None, "keeps_data"),
            ("Free", "free", ("Free", True), "free"),
            ("free space", "free", ("free ", True), "free"),
            ("fre", "free", ("fre", True), "free"),
            ("is_free", "free", ("is_free", True), "free"),
            ("keep_data", "keeps_data", ("keep_data", True), "keeps_data"),
        )
        for label, removed, replacement, expected in cases:
            with self.subTest(case=label):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                model = next(item for item in self.config["models"] if item["name"] == "paid")
                model.pop(removed)
                if replacement is not None:
                    model[replacement[0]] = replacement[1]
                self.write_config()

                result = self.run_role()

                self.assert_refusal(result, "model", expected)
                self.assertFalse(self.capture.exists(),
                                 "model with incomplete privacy marks was launched")

    def test_G3_4_duplicate_model_names_are_refused_before_launch(self):
        """G3.4 two settings models with the same name are refused before launch."""
        self.config["models"].append({
            "name": "paid", "runner": "fixture", "company": "Fixture",
            "level": 1, "free": True, "keeps_data": True,
        })
        self.write_config()

        result = self.run_role()

        self.assert_refusal(result, "model", "paid")
        reason = (result.stdout + result.stderr).lower()
        self.assertRegex(reason, r"same name|duplicate|more than once|unique", reason)
        self.assertFalse(self.capture.exists(), "duplicate model name still launched a runner")

    def test_G3_4_legacy_actor_model_role_launch_is_refused(self):
        """G3.4 legacy run --actor and --model role launches point to factory run --role."""
        cases = ("free-model", "data-model", "unmarked-model")
        for model_name in cases:
            with self.subTest(model=model_name):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                if model_name == "unmarked-model":
                    self.config["models"].append({
                        "name": model_name, "runner": "fixture", "company": "Fixture",
                        "level": 1,
                    })
                self.write_config()
                result = self.run_factory(
                    "run", "--actor", "maker", "--model", model_name,
                    "--call", "legacy.maker.1", "--input", str(self.prompt),
                    "--", PYTHON, str(FAKE_RUNNER), str(self.capture), "normal",
                    model_name, "low")

                self.assert_refusal(result, "factory run --role")
                self.assertFalse(self.capture.exists(), "legacy role launch reached the runner")

    def test_G3_4_legacy_actor_rejects_model_absent_from_settings(self):
        """G3.4 legacy run --actor refuses model names absent from the settings models list."""
        for model_name in ("free-modelx", "Free-Model", "free-model "):
            with self.subTest(model=model_name):
                self.capture.unlink(missing_ok=True)
                result = self.run_factory(
                    "run", "--actor", "legacy-maker", "--model", model_name,
                    "--runner", "fixture", "--call", "legacy.maker.1",
                    "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
                    str(self.capture), "normal", model_name, "low")

                self.assert_refusal(result, "model")
                reason = (result.stdout + result.stderr).lower()
                self.assertRegex(
                    reason, r"not (?:in|found|configured)|unknown|settings.+models|models.+list",
                    reason)
                self.assertFalse(self.capture.exists(),
                                 "an unlisted legacy model reached the runner")

    def test_G3_4_legacy_actor_requires_one_exact_name_key_match(self):
        """G3.4 legacy run --actor requires one exact model name key match in settings."""
        cases = ("Name", "nmae", "empty models", "missing models", "duplicate name")
        for case in cases:
            with self.subTest(case=case):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                paid = next(item for item in self.config["models"] if item["name"] == "paid")
                if case in ("Name", "nmae"):
                    paid[case] = paid.pop("name")
                elif case == "empty models":
                    self.config["models"] = []
                elif case == "missing models":
                    self.config.pop("models")
                else:
                    self.config["models"].append(dict(paid))
                self.write_config()

                result = self.run_factory(
                    "run", "--actor", "legacy-maker", "--model", "paid",
                    "--runner", "fixture", "--call", "legacy.maker.1",
                    "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
                    str(self.capture), "normal", "paid", "low")

                if case == "missing models":
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    observed = json.loads(self.capture.read_text())
                    self.assertEqual(observed["model"], "paid")
                else:
                    self.assert_refusal(result, "model", "exactly once")
                    self.assertFalse(self.capture.exists(),
                                     "legacy launch ignored an unsafe models list")

    def test_G3_4_legacy_actor_model_name_match_is_case_and_space_exact(self):
        """G3.4 legacy run --actor does not normalize model name case or spaces."""
        for model_name in ("Paid", "PAID", "paid ", " paid"):
            with self.subTest(model=model_name):
                self.capture.unlink(missing_ok=True)
                result = self.run_factory(
                    "run", "--actor", "legacy-maker", "--model", model_name,
                    "--runner", "fixture", "--call", "legacy.maker.1",
                    "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
                    str(self.capture), "normal", model_name, "low")

                self.assert_refusal(result, "model", "exactly once")
                self.assertFalse(self.capture.exists(),
                                 "a normalized model name reached the legacy runner")

    def test_G3_4_legacy_actor_refuses_free_in_model_name_in_any_case(self):
        """G3.4 legacy run --actor refuses any free-named model even when marked paid."""
        for model_name in ("free-paid", "PaidFREEModel", "FrEe"):
            with self.subTest(model=model_name):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                self.config["models"].append({
                    "name": model_name, "runner": "fixture", "company": "Fixture",
                    "level": 2, "free": False, "keeps_data": False,
                })
                self.write_config()

                result = self.run_factory(
                    "run", "--actor", "legacy-maker", "--model", model_name,
                    "--runner", "fixture", "--call", "legacy.maker.1",
                    "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
                    str(self.capture), "normal", model_name, "low")

                self.assert_refusal(result, "free")
                self.assertFalse(self.capture.exists(),
                                 "a free-named model reached the legacy runner")

    def test_G3_4_legacy_actor_requires_literal_false_privacy_marks(self):
        """G3.4 legacy run --actor requires boolean false free and keeps_data marks."""
        cases = (
            ("missing free", "free", None, True),
            ("missing keeps_data", "keeps_data", None, True),
            ("free true", "free", True, False),
            ("keeps_data true", "keeps_data", True, False),
            ("free string false", "free", "false", False),
            ("keeps_data zero", "keeps_data", 0, False),
        )
        for label, field, value, remove in cases:
            with self.subTest(case=label):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                paid = next(item for item in self.config["models"] if item["name"] == "paid")
                if remove:
                    paid.pop(field)
                else:
                    paid[field] = value
                self.write_config()

                result = self.run_factory(
                    "run", "--actor", "legacy-maker", "--model", "paid",
                    "--runner", "fixture", "--call", "legacy.maker.1",
                    "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
                    str(self.capture), "normal", "paid", "low")

                self.assert_refusal(result, "model")
                self.assertFalse(self.capture.exists(),
                                 "non-boolean-false privacy marks reached the legacy runner")

    def test_G3_4_legacy_actor_launches_exactly_listed_paid_model(self):
        """G3.4 legacy run --actor launches one exact paid non-data-keeping model."""
        result = self.run_factory(
            "run", "--actor", "legacy-maker", "--model", "paid",
            "--runner", "fixture", "--call", "legacy.maker.1",
            "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
            str(self.capture), "normal", "paid", "low")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        observed = json.loads(self.capture.read_text())
        self.assertEqual(observed["model"], "paid")

    def test_G3_4_repeated_settings_keys_are_refused_before_launch(self):
        """G3.4 repeated settings keys anywhere are refused plainly before launch."""
        original = json.dumps(self.base_config(), indent=2, sort_keys=True) + "\n"
        cases = {
            "model free": original.replace(
                '"free": false,', '"free": true,\n      "free": false,', 1),
            "top-level models": original.replace(
                '"models": [', '"models": [],\n  "models": [', 1),
        }
        for label, config_text in cases.items():
            with self.subTest(case=label):
                self.capture.unlink(missing_ok=True)
                (self.project / "factory.json").write_text(config_text)

                result = self.run_role()

                self.assert_refusal(result, "key")
                reason = (result.stdout + result.stderr).lower()
                self.assertRegex(reason, r"duplicate|repeated|more than once", reason)
                self.assertFalse(self.capture.exists(), "settings with repeated keys launched")

    def test_G3_4_models_must_be_a_list_for_role_and_legacy_actor(self):
        """G3.4 a non-list models block is refused for run --role and run --actor."""
        commands = {
            "role": ("run", "--role", "maker", "--input", str(self.prompt)),
            "actor": (
                "run", "--actor", "legacy-maker", "--model", "paid",
                "--runner", "fixture", "--call", "legacy.maker.1",
                "--input", str(self.prompt), "--", PYTHON, str(FAKE_RUNNER),
                str(self.capture), "normal", "paid", "low"),
        }
        for command_name, command in commands.items():
            with self.subTest(command=command_name):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                self.config["models"] = {"paid": self.config["models"][0]}
                self.write_config()

                result = self.run_factory(*command)

                self.assert_refusal(result, "models", "list")
                self.assertFalse(self.capture.exists(),
                                 "a non-list models block reached the runner")

    def test_G3_4_restricted_model_requires_verified_text_only_command(self):
        """G3.4 free or data-keeping models require text_only_verified true before launch."""
        for model in ("free-model", "data-model"):
            with self.subTest(model=model):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                self.config["roles"]["maker"]["model"] = model
                self.config["runners"]["fixture"].pop("text_only_verified")
                self.write_config()
                result = self.run_role()
                self.assert_refusal(result, "text-only", "not verified")
                self.assertFalse(self.capture.exists(), "unverified text-only command was launched")

    def test_G3_4_example_verification_marks_and_opencode_refusal(self):
        """G3.4 example marks opencode unverified and claude, codex, and ollama verified."""
        example = json.loads(EXAMPLE_CONFIG.read_text())
        runners = example.get("runners", {})
        self.assertIs(runners.get("opencode", {}).get("text_only_verified"), False)
        for name in ("claude", "codex", "ollama"):
            with self.subTest(runner=name):
                self.assertIs(runners.get(name, {}).get("text_only_verified"), True)

        opencode_model = next(model for model in example["models"]
                              if model.get("runner") == "opencode" and model.get("free") is True)
        self.config = example
        self.config["project"] = "toy"
        self.config["plan_dir"] = "."
        self.config["roles"] = {
            "maker": {"runner": "opencode", "model": opencode_model["name"], "effort": "low"},
        }
        self.config["runners"]["opencode"]["cmd"] = self.runner("normal")
        self.config["runners"]["opencode"]["text_only_cmd"] = self.runner("text")
        self.config["vendors"] = {"required": [], "optional": []}
        self.config["notify"] = {"channels": []}
        self.write_config()
        result = self.run_role()
        self.assert_refusal(result, "opencode", "text-only", "not verified")
        self.assertFalse(self.capture.exists(), "unverified opencode text-only command was launched")

    def test_G3_4_free_and_keeps_data_must_be_booleans(self):
        """G3.4 free and keeps_data values other than true or false are refused."""
        cases = (("free", "yes"), ("keeps_data", "no"))
        for field, value in cases:
            with self.subTest(field=field, value=value):
                self.capture.unlink(missing_ok=True)
                self.config = self.base_config()
                model = next(item for item in self.config["models"] if item["name"] == "paid")
                model[field] = value
                self.write_config()
                result = self.run_role()
                self.assert_refusal(result, field, "true or false")
                self.assertFalse(self.capture.exists(), "invalid model metadata still launched")

    def test_G3_4_disallowed_tools_does_not_replace_empty_allowed_tools(self):
        """G3.4 Claude with only empty disallowedTools still receives empty allowed tools."""
        self.config["roles"]["maker"].update({"runner": "claude", "model": "claude-fixture"})
        self.config["models"].append({
            "name": "claude-fixture", "runner": "claude", "company": "Fixture",
            "level": 2, "free": False, "keeps_data": False,
        })
        self.config["runners"]["claude"] = {
            "cmd": self.runner("normal") + ["--disallowedTools", ""],
            "text_only_cmd": self.runner("text"),
            "text_only_verified": True,
        }
        self.write_config()

        result = self.run_role()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        argv = json.loads(self.capture.read_text())["argv"]
        self.assertIn("--disallowedTools", argv)
        allowed = [index for index, value in enumerate(argv)
                   if value.lower() in ("--allowedtools", "--allowed-tools", "--allowed_tools")]
        self.assertTrue(allowed, argv)
        self.assertTrue(any(index + 1 < len(argv) and argv[index + 1] == ""
                            for index in allowed), argv)

    def test_G3_4_blank_effort_is_refused(self):
        """G3.4 an effort containing only blank space is refused before launch."""
        self.config["roles"]["maker"]["effort"] = "   "
        self.write_config()

        result = self.run_role()

        self.assert_refusal(result, "effort", "blank")
        self.assertFalse(self.capture.exists(), "blank effort still launched the runner")


if __name__ == "__main__":
    unittest.main()
