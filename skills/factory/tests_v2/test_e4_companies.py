"""Locked G1.13 tests for company wiring through the real E4 driver."""

import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
SCRIPTS_DIR = KIT_DIR / "scripts"
FACTORY = SCRIPTS_DIR / "factory.py"
AGENT = TESTS_DIR / "fakes" / "e4c_agent.py"
CHECK = TESTS_DIR / "fakes" / "e4c_check.py"
PYTHON = "/usr/bin/python3"


class E4CompanyCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e4-companies-")
        self.tmp = Path(self._temporary.name)
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.fixture = self.tmp / "fixture"
        self.build = self.state / "runs" / "toy" / "companies"
        for path in (self.repo, self.home, self.fixture, self.build / "messages"):
            path.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_BUILD": "toy/companies",
            "FACTORY_HOME": str(self.state),
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self._git("init", "-q")
        self._git("config", "user.name", "E4 company fixture")
        self._git("config", "user.email", "e4c" + chr(64) + "example.invalid")
        (self.repo / "README.md").write_text("fixture\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "fixture base")
        self._write_json(self.build / "build.json", {
            "id": "companies", "project": "toy", "repo": str(self.repo),
        })
        (self.build / "trace.jsonl").write_text("")
        self._write_plan()
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self._temporary.cleanup()

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], capture_output=True,
            check=True, text=True, timeout=5,
        )

    @staticmethod
    def _write_json(path, value):
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def _write_plan(self):
        check_cmd = "%s %s %s" % (
            shlex.quote(PYTHON), shlex.quote(str(CHECK)),
            shlex.quote(str(self.fixture / "checks.txt")),
        )
        (self.repo / "GOALS.md").write_text(
            "# Goals\n\n## Criteria\n\n"
            "| Id | In plain words | Proof |\n"
            "|---|---|---|\n"
            "| G1.13 | Outside help is used after two failed attempts. | The driver record proves it. |\n"
        )
        (self.repo / "GRAPH.yaml").write_text(
            "nodes:\n"
            "  - id: A\n"
            "    name: company wiring\n"
            "    plain_name: Company wiring\n"
            "    purpose: Prove outside diagnosis company wiring.\n"
            "    depends_on: []\n"
            "    owns_files: [a.txt]\n"
            "    test_files: []\n"
            "    check_cmd: %s\n" % json.dumps(check_cmd) +
            "    criteria: [G1.13]\n"
            "    max_rounds: 4\n"
            "    max_minutes: 1\n"
            "    no_progress_rounds: 99\n"
        )
        self._git("add", "GOALS.md", "GRAPH.yaml")
        self._git("commit", "-q", "-m", "fixture plan")
        v3_support.waive_plan_goals(self.repo, self.env)  # Factory v3: the owner's waiver, see v3_support

    def configure(self, diagnosis_company):
        runner = [PYTHON, str(AGENT), str(self.fixture), "{model}"]
        self._write_json(self.repo / "factory.json", {
            "limits": {"max_agents": 1},
            "models": [
                {"company": "Company A", "free": False, "keeps_data": False,
                 "level": 1, "name": "maker-model", "runner": "fixture"},
                {"company": diagnosis_company, "free": False, "keeps_data": False,
                 "level": 1, "name": "diagnosis-model", "runner": "fixture"},
            ],
            "notify": {"channels": []},
            "plain_words_ok": [],
            "plan_dir": ".",
            "project": "toy",
            "roles": {
                "checker": {"effort": "low", "model": "maker-model"},
                "maker": {"effort": "low", "model": "maker-model"},
                "stuck-diagnosis": {"effort": "low", "model": "diagnosis-model"},
            },
            "runners": {"fixture": {"cmd": runner, "retains_data": False}},
            "tests": {"fast": {"cmd": [PYTHON, str(CHECK), "--fast"], "timeout_s": 3}},
            "timers": {"default_cmd_timeout_s": 4, "kill_grace_s": 0.05, "poll_s": 0.02},
            "vendors": {"optional": [], "required": []},
        })

    def events(self):
        try:
            return [json.loads(line) for line in (self.fixture / "events.jsonl").read_text().splitlines()
                    if line.strip()]
        except (OSError, ValueError):
            return []

    def trace(self):
        return [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines()
                if line.strip()]

    def run_drive(self):
        return subprocess.run(
            [PYTHON, str(FACTORY), "drive"], cwd=str(self.repo), env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )

    def build_driver_spec(self):
        module_name = "factory_e4c_workspace"
        spec = importlib.util.spec_from_file_location(module_name, str(SCRIPTS_DIR / "workspace.py"))
        module = importlib.util.module_from_spec(spec)
        old_path = list(sys.path)
        try:
            sys.path.insert(0, str(SCRIPTS_DIR))
            spec.loader.exec_module(module)
            with mock.patch.dict(os.environ, self.env, clear=True):
                return module.build_driver_spec(None, str(self.repo))[0]
        finally:
            sys.path[:] = old_path


class E4CompanyTests(E4CompanyCase):
    def test_G1_13_build_driver_spec_sets_builder_and_checker_companies(self):
        """G1.13 build_driver_spec gives every loop the maker and stuck-diagnosis companies."""
        self.configure("Company B")
        spec = self.build_driver_spec()
        self.assertEqual(set(spec["loop_specs"]), {"A"})
        for loop_spec in spec["loop_specs"].values():
            self.assertEqual(loop_spec.get("builder_company"), "Company A")
            self.assertEqual(loop_spec.get("checker_company"), "Company B")

    def test_G1_13_real_driver_uses_outside_diagnosis_before_next_builder(self):
        """G1.13 real drive launches outside diagnosis once and sends its note to the next builder."""
        self.configure("Company B")
        result = self.run_drive()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        events = self.events()
        diagnoses = [event for event in events if event.get("role") == "stuck-diagnosis"]
        self.assertEqual(len(diagnoses), 1, events)
        self.assertEqual(diagnoses[0].get("model"), "diagnosis-model")
        diagnosis_at = events.index(diagnoses[0])
        later_builders = [event for event in events[diagnosis_at + 1:]
                          if event.get("role") == "maker"]
        self.assertTrue(later_builders, events)
        self.assertIn("Outside diagnosis", later_builders[0].get("prompt", ""))

    def test_G1_13_same_company_stops_with_one_owner_question(self):
        """G1.13 same-company diagnosis stops as no_outside_help with one owner question."""
        self.configure("Company A")
        result = self.run_drive()
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse([event for event in self.events()
                          if event.get("role") == "stuck-diagnosis"], self.events())
        trace = self.trace()
        stops = [line for line in trace
                 if line.get("kind") == "loop_stop" and line.get("reason") == "no_outside_help"]
        questions = [line for line in trace
                     if line.get("kind") == "wait" and line.get("waiting_on") == "human"
                     and line.get("status") == "running"]
        self.assertEqual(len(stops), 1, trace)
        self.assertEqual(len(questions), 1, trace)


if __name__ == "__main__":
    unittest.main()
