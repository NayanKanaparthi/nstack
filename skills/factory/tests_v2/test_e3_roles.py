"""Round-zero acceptance tests for E3, launch commands built from roles."""

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from tests_v2 import v3_support  # noqa: E402


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
OWNED_FILE = KIT_DIR / "scripts" / "roles.py"
FAKE_RUNNER = TESTS_DIR / "fakes" / "e3_runner.py"
EXAMPLE_CONFIG = KIT_DIR / "factory.example.json"
PYTHON = "/usr/bin/python3"

if not OWNED_FILE.is_file():
    raise unittest.SkipTest(
        "E3 tests skipped until the first owned engine file exists: "
        "skills/factory/scripts/roles.py")


class RolesCase(unittest.TestCase):
    def setUp(self):
        self.assertGreater(
            OWNED_FILE.stat().st_size, 0,
            "E3 owned engine file exists but is empty: skills/factory/scripts/roles.py")
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e3-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        self.home.mkdir()
        self.state.mkdir()
        self.project.mkdir()
        self.capture = self.tmp / "capture.json"
        self.prompt = self.tmp / "prompt.txt"
        self.prompt.write_text("Please check the fixture.\n")
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/e3",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.build = self.state / "runs" / "toy" / "e3"
        (self.build / "messages").mkdir(parents=True)
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "e3", "title": "E3", "repo": str(self.project),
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

    def runner(self, mode, capture=None):
        return [
            PYTHON, str(FAKE_RUNNER), str(capture or self.capture), mode,
            "{model}", "{effort}",
        ]

    def base_config(self):
        return {
            "project": "toy",
            "plan_dir": ".",
            "roles": {
                "maker": {"runner": "fixture", "model": "paid-pro", "effort": "high"},
            },
            "models": [
                {"name": "paid-pro", "runner": "fixture", "company": "Fixture Co",
                 "level": 3, "free": False, "keeps_data": False},
                {"name": "alternate", "runner": "fixture", "company": "Other Co",
                 "level": 2, "free": False, "keeps_data": False},
                {"name": "community", "runner": "fixture", "company": "Fixture Co",
                 "level": 1, "free": True, "keeps_data": False},
                {"name": "retained", "runner": "fixture", "company": "Fixture Co",
                 "level": 1, "free": False, "keeps_data": True},
            ],
            "runners": {
                "fixture": {
                    "cmd": self.runner("normal"),
                    "text_only_cmd": self.runner("text"),
                    "text_only_verified": True,
                },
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
                [PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory command exceeded %.1f seconds: %s" % (timeout, exc))

    def run_role(self, role="maker", extra=()):
        return self.run_factory(
            "run", "--role", role, "--input", str(self.prompt), *list(extra))

    def read_capture(self, path=None):
        return json.loads((path or self.capture).read_text())

    def trace(self):
        return [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines()
                if line.strip()]

    def assert_refusal(self, result, *words):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        output = (result.stdout + result.stderr).lower()
        self.assertNotIn("traceback", output)
        for word in words:
            self.assertIn(word.lower(), output, output)

    @staticmethod
    def load_roles_module():
        spec = importlib.util.spec_from_file_location("e3_roles_under_test", str(OWNED_FILE))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class RoleSelectionTests(RolesCase):
    def test_G3_1_role_builds_command_and_logs_configured_model_and_effort(self):
        """G3.1 the role supplies the entire launch command, model, and effort."""
        result = self.run_role()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        captured = self.read_capture()
        self.assertEqual((captured["model"], captured["effort"]), ("paid-pro", "high"))
        calls = [line for line in self.trace() if line.get("kind") == "agent_call"]
        self.assertTrue(calls, self.trace())
        self.assertEqual((calls[-1].get("model"), calls[-1].get("effort")),
                         ("paid-pro", "high"))

    def test_G3_1_refuses_typed_model_unknown_role_missing_effort_and_unlisted_model(self):
        """G3.1 typed models and incomplete or unknown role settings are refused before launch."""
        cases = []
        cases.append(("typed model", lambda: None,
                      ("run", "--role", "maker", "--model", "alternate",
                       "--input", str(self.prompt)), ("--model", "role")))
        cases.append(("unknown role", lambda: None,
                      ("run", "--role", "not-a-role", "--input", str(self.prompt)),
                      ("not-a-role", "role")))

        def remove_effort():
            self.config["roles"]["maker"].pop("effort")

        cases.append(("missing effort", remove_effort,
                      ("run", "--role", "maker", "--input", str(self.prompt)), ("effort",)))

        def use_unlisted():
            self.config["roles"]["maker"]["model"] = "not-listed"

        cases.append(("unlisted model", use_unlisted,
                      ("run", "--role", "maker", "--input", str(self.prompt)),
                      ("not-listed", "models")))
        original = json.loads(json.dumps(self.config))
        for label, mutate, argv, words in cases:
            with self.subTest(label=label):
                self.config = json.loads(json.dumps(original))
                mutate()
                self.write_config()
                self.assert_refusal(self.run_factory(*argv), *words)
                self.assertFalse(self.capture.exists(), "refused launch still ran the fake")


class OverrideTests(RolesCase):
    def test_G3_2_override_requires_reason_then_runs_and_records_deviation(self):
        """G3.2 another model needs a reason and the accepted override is counted on the record."""
        refused = self.run_role(extra=("--override-model", "alternate"))
        self.assert_refusal(refused, "reason")
        self.assertFalse(self.capture.exists())

        accepted = self.run_role(extra=(
            "--override-model", "alternate", "--reason", "fixture needs the other model"))
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertEqual(self.read_capture()["model"], "alternate")
        deviations = [line for line in self.trace() if line.get("kind") == "deviation"]
        self.assertEqual(len(deviations), 1, self.trace())
        self.assertEqual(deviations[0].get("reason"), "fixture needs the other model")
        status = self.run_factory("status", "--json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertGreaterEqual(json.loads(status.stdout)["deviations"]["total"], 1)


class SafetyInputTests(RolesCase):
    def test_G3_3_prompt_starts_with_exact_fixed_boundary_and_notifications_are_off(self):
        """G3.3 normal and text-only prompts start with all three fixed machine rules."""
        result = self.run_role()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        captured = self.read_capture()
        module = self.load_roles_module()
        boundary = module.MACHINE_BOUNDARY_TEXT
        self.assertIsInstance(boundary, str)
        self.assertTrue(boundary)
        normalized = re.sub(r"\s+", " ", boundary.lower())
        rule_patterns = {
            "no searching outside the work folder": (
                r"(?:do not|don't|never|no)\s+(?:search|scan|list)\b"
                r"[^.;]*\boutside\b[^.;]*\b(?:worktree|workspace|work folder|working folder)\b"),
            "stop only your own processes": (
                r"\b(?:stop|kill|terminate)\b[^.;]*\bonly\b[^.;]*"
                r"\b(?:process(?:es)?|pids?)\b[^.;]*\b(?:you started|your own)\b"),
            "no browser windows": (
                r"(?:do not|don't|never|no)\b[^.;]*\b(?:open|launch)\b"
                r"[^.;]*\bbrowser(?: windows?)?\b"),
        }
        for label, pattern in rule_patterns.items():
            with self.subTest(rule=label):
                self.assertRegex(normalized, pattern, boundary)
        self.assertTrue(captured["prompt"].startswith(boundary), captured["prompt"])
        self.assertIn(self.prompt.read_text().strip(), captured["prompt"])
        self.assertEqual(captured["factory_notify"], "off")

        text_capture = self.tmp / "text-boundary.json"
        self.config["roles"]["maker"]["model"] = "community"
        self.config["runners"]["fixture"]["text_only_cmd"] = self.runner(
            "text", capture=text_capture)
        self.write_config()
        text_result = self.run_role()
        self.assertEqual(text_result.returncode, 0, text_result.stdout + text_result.stderr)
        text_launch = self.read_capture(text_capture)
        self.assertEqual(text_launch["mode"], "text")
        self.assertTrue(text_launch["prompt"].startswith(boundary), text_launch["prompt"])
        self.assertEqual(text_launch["factory_notify"], "off")

    def test_G3_3_claude_launch_has_an_explicit_empty_add_on_tools_setting(self):
        """G3.3 Claude receives an explicitly empty add-on tools setting."""
        self.config["roles"]["maker"]["runner"] = "claude"
        self.config["roles"]["maker"]["model"] = "claude-fixture"
        self.config["models"].append({
            "name": "claude-fixture", "runner": "claude", "company": "Anthropic",
            "level": 3, "free": False, "keeps_data": False,
        })
        self.config["runners"]["claude"] = {
            "cmd": self.runner("normal") + ["--add-on-tools", "nonempty-placeholder"],
            "text_only_cmd": self.runner("text"),
        }
        self.write_config()
        result = self.run_role()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        argv = self.read_capture()["argv"]
        tool_options = [index for index, value in enumerate(argv) if "tool" in value.lower()]
        self.assertTrue(tool_options, argv)
        self.assertTrue(any(index + 1 < len(argv) and argv[index + 1] == ""
                            for index in tool_options), argv)


class TextOnlyTests(RolesCase):
    def test_G3_4_every_free_or_data_keeping_model_uses_text_only_in_a_new_empty_folder(self):
        """G3.4 free and data-keeping models launch only through text_only_cmd in a fresh empty folder."""
        restricted = [model for model in self.config["models"]
                      if model.get("free") is True or model.get("keeps_data") is True]
        self.assertTrue(restricted)
        for model in restricted:
            with self.subTest(model=model["name"]):
                capture = self.tmp / (model["name"] + ".json")
                self.config["runners"]["fixture"]["text_only_cmd"] = self.runner(
                    "text", capture=capture)
                self.config["roles"]["maker"]["model"] = model["name"]
                self.write_config()
                result = self.run_role()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                recorded = self.read_capture(capture)
                self.assertEqual(recorded["mode"], "text")
                self.assertNotEqual(Path(recorded["cwd"]), self.project)
                self.assertEqual(recorded["cwd_entries"], [])

    def test_G3_4_private_home_path_is_refused_before_any_restricted_launch(self):
        """G3.4 text-only does not bypass the privacy scan for a prompt with a home-folder path."""
        self.config["roles"]["maker"]["model"] = "community"
        self.write_config()
        private_path = "/" + "Users" + "/example/private/notes.txt"
        self.prompt.write_text("Read %s before answering.\n" % private_path)
        result = self.run_role()
        self.assert_refusal(result, "privacy")
        self.assertFalse(self.capture.exists())

    def test_G3_4_restricted_model_refuses_runner_without_text_only_command(self):
        """G3.4 a free or data-keeping model cannot run when its runner has no text_only_cmd."""
        self.config["roles"]["maker"]["model"] = "community"
        self.config["runners"]["fixture"].pop("text_only_cmd")
        self.write_config()
        result = self.run_role()
        self.assert_refusal(result, "text_only_cmd")
        self.assertFalse(self.capture.exists())

    def test_G3_4_roles_check_refuses_free_named_model_without_explicit_free_mark(self):
        """G3.4 a model name containing free must carry the explicit free true mark."""
        self.config["models"].append({
            "name": "vendor/free-preview", "runner": "fixture", "company": "Fixture Co",
            "level": 1, "free": False, "keeps_data": False,
        })
        self.write_config()
        result = self.run_factory("roles", "check")
        self.assert_refusal(result, "vendor/free-preview", "free")

    def test_G3_4_example_marks_restricted_models_and_gives_their_runners_text_only_commands(self):
        """G3.4 factory.example.json describes restricted models and text-only runner commands."""
        example = json.loads(EXAMPLE_CONFIG.read_text())
        models = example.get("models")
        self.assertIsInstance(models, list)
        restricted = [model for model in models
                      if model.get("free") is True or model.get("keeps_data") is True]
        self.assertTrue(restricted, "factory.example.json needs a restricted model example")
        runners = example.get("runners", {})
        for model in restricted:
            with self.subTest(model=model.get("name")):
                self.assertIn("text_only_cmd", runners.get(model.get("runner"), {}))
        for model in models:
            if "free" in model.get("name", "").lower():
                self.assertIs(model.get("free"), True, model)


if __name__ == "__main__":
    unittest.main()
