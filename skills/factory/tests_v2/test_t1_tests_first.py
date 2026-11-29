"""Tests for `factory bootstrap tests-first` (G0.5), using tiny fixture repos."""

import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
BOOTSTRAP = KIT / "scripts" / "bootstrap.py"
PY = "/usr/bin/python3"
NAMES = ["test_e1_graph.py", "test_e2_loop.py", "test_e3_roles.py", "test_e4_drive.py"]
CRITS = {"E1": ["G1.1", "G2.1"], "E2": ["G1.3", "G1.10"], "E3": ["G3.1"], "E4": ["G1.2"]}
GRAPH = "nodes:\n" + "".join(
    "  - id: %s\n    criteria: [%s]\n" % (p, ", ".join(c)) for p, c in CRITS.items())
GOOD = '''import unittest
from pathlib import Path
ENGINE = Path(__file__).resolve().parents[1] / "scripts" / "sched.py"

class T(unittest.TestCase):
    def setUp(self):
        if not ENGINE.is_file():
            self.skipTest("engine not built")
%s'''
TEST = '    def test_%s(self):\n        """%s"""\n        self.assertGreater(ENGINE.stat().st_size, 0)\n'


class TestsFirst(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(prefix="factory-t1-")
        self.root = Path(self._t.name)
        self.repo = self.root / "repo"
        self.tests = self.repo / "skills" / "factory" / "tests_v2"
        (self.repo / "bin").mkdir(parents=True)
        (self.repo / "bin" / "test").write_text("#!/bin/bash\nexit 0\n")
        (self.repo / "skills" / "factory" / "scripts").mkdir(parents=True)
        (self.tests / "fakes").mkdir(parents=True)
        (self.tests / "fakes" / "fake.py").write_text("X = 1\n")
        (self.tests / "__init__.py").write_text("")
        (self.root / "GRAPH.yaml").write_text(GRAPH)
        for name, piece in zip(NAMES, CRITS):
            body = "".join(TEST % (c.replace(".", "_"), "Proves %s." % c) for c in CRITS[piece])
            (self.tests / name).write_text(GOOD % body)
        self.lock = self.root / "TESTLOCK"
        self.write_lock()

    def tearDown(self):
        self._t.cleanup()

    def write_lock(self, skip=None, text=None):
        lines = ["# lock"]
        for path in [self.tests / "fakes" / "fake.py"] + [self.tests / n for n in NAMES]:
            rel = path.relative_to(self.repo).as_posix()
            if rel == skip:
                continue
            lines.append("%s  %s" % (hashlib.sha256(path.read_bytes()).hexdigest(), rel))
        self.lock.write_text("\n".join(lines) + "\n" + (text or ""))

    def run_cmd(self):
        done = subprocess.run([PY, str(BOOTSTRAP), "tests-first", "--repo", str(self.repo), "--graph",
                               str(self.root / "GRAPH.yaml"), "--testlock", str(self.lock)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return done.returncode, done.stdout, done.stderr

    def test_all_four_hold(self):
        code, out, err = self.run_cmd()
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "G0_5 engine tests exist before the engine ... ok")

    def test_bin_test_failing(self):
        (self.repo / "bin" / "test").write_text("#!/bin/bash\nexit 3\n")
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(1)", err)
        self.assertNotIn("(2)", err)

    def test_module_that_passes_without_engine(self):
        (self.tests / NAMES[1]).write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n"
            '        """G1.3 G1.10"""\n        pass\n')
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(2)", err)
        self.assertIn(NAMES[1], err)

    def test_one_pass_beside_three_failing_subtests(self):
        (self.tests / NAMES[1]).write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            '    def test_a(self):\n        """G1.3"""\n        pass\n'
            '    def test_b(self):\n        """G1.10"""\n'
            "        for i in range(3):\n            with self.subTest(i=i):\n"
            "                self.fail('x')\n")
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(2)", err)
        self.assertIn("passes 1 test", err)

    def test_passing_test_that_writes_to_stderr_still_counts(self):
        (self.tests / NAMES[1]).write_text(
            "import sys, unittest\nclass T(unittest.TestCase):\n"
            '    def test_a(self):\n        """G1.3"""\n        sys.stderr.write("note\\n")\n'
            '    def test_b(self):\n        """G1.10"""\n        sys.stderr.write("note\\n")\n')
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("passes 2 test(s)", err)

    def test_module_that_skips_every_test_is_refused(self):
        (self.tests / NAMES[1]).write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    def setUp(self):\n        self.skipTest('engine file empty')\n"
            '    def test_a(self):\n        """G1.3"""\n'
            '    def test_b(self):\n        """G1.10"""\n')
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(2)", err)
        self.assertIn("skips every test", err)

    def test_module_that_runs_no_tests(self):
        (self.tests / NAMES[1]).write_text("import unittest\n")
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("ran no tests", err)

    def test_unnamed_criterion(self):
        # G1.10 is only named as G1.1 here, so G1.1 is named but G1.10 is not.
        path = self.tests / NAMES[1]
        path.write_text(path.read_text().replace("G1.10", "G9.9"))
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(3)", err)
        self.assertIn("G1.10", err)

    def test_prefix_does_not_count(self):
        path = self.tests / NAMES[0]
        path.write_text(path.read_text().replace("Proves G2.1.", "Proves G2.15."))
        self.write_lock()
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("G2.1 (E1)", err)

    def test_testlock_missing_entry_and_stale_hash(self):
        self.write_lock(skip="skills/factory/tests_v2/fakes/fake.py")
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(4)", err)
        self.assertIn("fake.py", err)
        self.write_lock()
        (self.tests / "fakes" / "fake.py").write_text("X = 2\n")
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(4)", err)

    def test_sha1_lines_do_not_count(self):
        lines = [l for l in self.lock.read_text().splitlines()]
        sha1 = ["%s  %s" % (hashlib.sha1(b"x").hexdigest(), l.split("  ", 1)[1]) for l in lines if "  " in l]
        self.lock.write_text("\n".join(["# lock"] + sha1) + "\n")
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        self.assertIn("(4)", err)

    def test_names_every_failed_condition(self):
        (self.repo / "bin" / "test").write_text("#!/bin/bash\nexit 1\n")
        shutil.rmtree(str(self.tests / "fakes"))
        (self.tests / NAMES[3]).write_text(GOOD % TEST % ("x", "nothing"))
        code, _out, err = self.run_cmd()
        self.assertNotEqual(code, 0)
        for n in ("(1)", "(3)", "(4)"):
            self.assertIn(n, err)


if __name__ == "__main__":
    unittest.main()
