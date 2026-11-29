"""Asking an engine command for help never runs it.

While writing the user guide, `factory start --help` started the driver on a real build, because
the engine commands did not know the flag. These tests pin that every engine command answers
-h and --help with a usage line and exit 0, and leaves the selected build untouched.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
COMMANDS = ("graph", "next", "loop", "reopen", "start", "drive", "stop", "tests", "roles", "lock",
            "conform", "bootstrap")


class HelpNeverRuns(unittest.TestCase):
    def test_every_engine_command_prints_help_and_changes_nothing(self):
        with tempfile.TemporaryDirectory(prefix="factory-d4-") as tmp:
            home = Path(tmp) / "home"
            build = home / "runs" / "toy" / "b"
            build.mkdir(parents=True)
            (build / "build.json").write_text(json.dumps({"project": "toy", "id": "b", "repo": tmp}) + "\n")
            (build / "trace.jsonl").write_text("")
            before = sorted(p.name for p in build.iterdir())
            env = dict(os.environ, FACTORY_HOME=str(home), FACTORY_BUILD="toy/b",
                       FACTORY_OSASCRIPT_BIN="/usr/bin/true")
            for command in COMMANDS:
                for flag in ("--help", "-h"):
                    run = subprocess.run([sys.executable, str(FACTORY), command, flag], cwd=tmp, env=env,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         universal_newlines=True, timeout=30)
                    self.assertEqual(run.returncode, 0, "%s %s: %s" % (command, flag, run.stdout))
                    self.assertTrue(run.stdout.startswith("usage: factory "), "%s %s: %s" % (command, flag, run.stdout))
            self.assertEqual((build / "trace.jsonl").read_text(), "")
            self.assertEqual(sorted(p.name for p in build.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
