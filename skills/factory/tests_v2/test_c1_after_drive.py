"""G4.3 locks conformance checks after a successful real factory drive."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_support


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
AGENT = TESTS_DIR / "fakes" / "c1d_agent.py"
CHECK = TESTS_DIR / "fakes" / "c1d_check.py"
PYTHON = "/usr/bin/python3"


class ConformAfterDriveTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-c1-drive-")
        self.tmp = Path(self._temporary.name)
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.build = self.state / "runs" / "toy" / "c1d"
        for path in (self.repo, self.home, self.build / "messages"):
            path.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/c1d",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self._git("init", "-q")
        self._git("config", "user.name", "C1 drive fixture")
        self._git("config", "user.email", "c1d.invalid")
        (self.repo / "README.md").write_text("fixture\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "fixture base")
        self._write_json(self.build / "build.json", {
            "project": "toy", "id": "c1d", "title": "C1 drive path",
            "repo": str(self.repo),
        })
        (self.build / "trace.jsonl").write_text("")
        self._configure()

    def tearDown(self):
        self._temporary.cleanup()

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], capture_output=True,
            text=True, check=True, timeout=4,
        )

    @staticmethod
    def _write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def _configure(self):
        runner = [PYTHON, str(AGENT)]
        self._write_json(self.repo / "factory.json", {
            "project": "toy",
            "plan_dir": ".",
            "roles": {
                "maker": {"runner": "fixture", "model": "fixture-maker", "effort": "low"},
                "checker": {"runner": "fixture", "model": "fixture-checker", "effort": "low"},
            },
            "models": [
                {"name": "fixture-maker", "runner": "fixture", "company": "Fixture",
                 "level": 1, "free": False, "keeps_data": False},
                {"name": "fixture-checker", "runner": "fixture", "company": "Fixture",
                 "level": 1, "free": False, "keeps_data": False},
            ],
            "runners": {"fixture": {"cmd": runner, "retains_data": False}},
            "tests": {"fast": {"cmd": [PYTHON, str(CHECK), "--fast"], "timeout_s": 3}},
            "limits": {"max_agents": 2},
            "timers": {"poll_s": 0.05, "default_cmd_timeout_s": 4, "kill_grace_s": 0.05},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []},
            "plain_words_ok": [],
        })
        goals = []
        nodes = []
        for index, piece in enumerate(("A", "B"), 1):
            criterion = "G9.%d" % index
            goals.append("| %s | People can see part %s is ready. | The command proves it. |" %
                         (criterion, piece))
            command = "%s %s %s %s" % (
                shlex.quote(PYTHON), shlex.quote(str(CHECK)), shlex.quote(criterion),
                shlex.quote(piece.lower() + ".txt"),
            )
            nodes.extend([
                "  - id: %s" % piece,
                "    name: %s" % piece,
                "    plain_name: Part %s" % piece,
                "    purpose: Complete fixture part %s." % piece,
                "    depends_on: []",
                "    owns_files: [%s.txt]" % piece.lower(),
                "    test_files: []",
                "    check_cmd: %s" % json.dumps(command),
                "    criteria: [%s]" % criterion,
                "    max_rounds: 2",
                "    max_minutes: 1",
                "    no_progress_rounds: 2",
            ])
        (self.repo / "GOALS.md").write_text(
            "# Fixture goals\n\n## Criteria\n\n| Id | In plain words | Proof |\n"
            "|---|---|---|\n" + "\n".join(goals) + "\n"
        )
        (self.repo / "GRAPH.yaml").write_text("nodes:\n" + "\n".join(nodes) + "\n")
        self._git("add", "factory.json", "GOALS.md", "GRAPH.yaml")
        self._git("commit", "-q", "-m", "fixture plan")
        v3_support.waive_plan_goals(self.repo, self.env)  # Factory v3: the owner's waiver, see v3_support

    def _run_factory(self, *args, timeout=15):
        return subprocess.run(
            [PYTHON, str(FACTORY), *args], cwd=str(self.repo), env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
        )

    def _json_result(self, command):
        result = self._run_factory(command, "--json")
        try:
            output = json.loads(result.stdout)
        except ValueError as exc:
            self.fail("factory %s --json did not return JSON: %s\n%s" %
                      (command, exc, result.stdout + result.stderr))
        return result, output

    def test_G4_3_conform_and_check_accept_all_calls_after_real_drive(self):
        """G4.3 a finished real drive leaves no maker or checker call missing."""
        drive = self._run_factory("drive")
        self.assertEqual(drive.returncode, 0, drive.stdout + drive.stderr)

        results = {command: self._json_result(command)
                   for command in ("conform", "check")}
        for command, (result, output) in results.items():
            with self.subTest(command=command):
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(output.get("ok"), output)
                self.assertEqual(output.get("missing"), [], output)
                self.assertEqual(output.get("counts", {}).get("missing"), 0, output)
                missing_text = "\n".join(output.get("missing", [])).lower()
                self.assertNotIn("maker", missing_text)
                self.assertNotIn("checker", missing_text)


if __name__ == "__main__":
    unittest.main()
