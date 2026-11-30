"""A3: `factory breaks preview <file>...` prints the breaks Factory would make and changes nothing.

Runs the real factory.py as a real process on a real temporary project.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_breaks_support as support

FACTORY = support.KIT_DIR / "scripts" / "factory.py"


class Preview(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-cli-")
        self.tmp = Path(self._tmp.name)
        self.root = support.write_python_project(self.tmp / "proj", support.PY_STRONG_TEST)
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def factory(self, *args, cwd=None):
        env = dict(os.environ, FACTORY_HOME=str(self.home), FACTORY_OSASCRIPT_BIN="/usr/bin/true")
        return subprocess.run([sys.executable, str(FACTORY)] + list(args), cwd=str(cwd or self.root), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def test_preview_lists_breaks_and_changes_nothing(self):
        before = support.snapshot(self.root)
        home_before = sorted(str(p) for p in self.home.rglob("*"))
        run = self.factory("breaks", "preview", "pricing.py", "tests/test_pricing.py", "--seed", "s1")
        self.assertEqual(run.returncode, 0, run.stderr)
        out = run.stdout
        self.assertIn("changes nothing", out)
        self.assertIn("pricing.py line", out)
        self.assertIn("before:", out)
        self.assertIn("after:", out)
        self.assertIn("tests/test_pricing.py", out)
        self.assertIn("a test file", out)
        self.assertEqual(out.count("before:"), 8)
        self.assertEqual(support.snapshot(self.root), before)
        self.assertEqual(sorted(str(p) for p in self.home.rglob("*")), home_before)
        again = self.factory("breaks", "preview", "pricing.py", "tests/test_pricing.py", "--seed", "s1")
        self.assertEqual(again.stdout, out, "same seed, same list")

    def test_preview_json_and_root(self):
        run = self.factory("breaks", "preview", "pricing.py", "--root", str(self.root), "--limit", "3", "--json",
                           cwd=self.tmp)
        self.assertEqual(run.returncode, 0, run.stderr)
        data = json.loads(run.stdout)
        self.assertEqual(len(data["mutants"]), 3)
        self.assertTrue(all(m["file"] == "pricing.py" for m in data["mutants"]))
        self.assertIn("control", data)
        self.assertGreater(data["possible"], 3)

    def test_help_and_mistakes(self):
        for flag in ("--help", "-h"):
            run = self.factory("breaks", flag)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(run.stdout.startswith("usage: factory breaks"), run.stdout)
        listed = self.factory("--help")
        self.assertIn("breaks", listed.stdout)
        missing = self.factory("breaks", "preview", "nope.py")
        self.assertEqual(missing.returncode, 3)
        self.assertIn("nope.py", missing.stderr)
        empty = self.factory("breaks", "preview")
        self.assertEqual(empty.returncode, 2)
        wrong = self.factory("breaks", "apply", "pricing.py")
        self.assertEqual(wrong.returncode, 2)


if __name__ == "__main__":
    unittest.main()
