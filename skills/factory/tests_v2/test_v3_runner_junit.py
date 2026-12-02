"""Factory v3 A1: reading JUnit XML reports and classifying a check as pass, fail or couldn't tell.

The reports read here are written by real test tools run for real in temporary folders: the tiny
project's own unittest harness, pytest (when installed) and node:test (when node is installed).
The adversarial reports at the end are hand-written inputs (a report is data); the reader under test
is the real one.
"""

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests_v2 import v3_support as sup

import runner  # noqa: E402  (scripts/ is on the path through v3_support)

PYTHON3 = shutil.which("python3") or sys.executable
NODE = shutil.which("node")


def _has_pytest():
    try:
        return subprocess.run([PYTHON3, "-m", "pytest", "--version"], capture_output=True,
                              timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


HAS_PYTEST = _has_pytest()

PY_CASES = '''
import unittest

class Mixed(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(1, 1)

    def test_assert(self):
        self.assertEqual(1, 2)

    def test_crash(self):
        None + 1

    @unittest.skip("later")
    def test_skip(self):
        pass
'''

PYTEST_CASES = '''
import pytest

def test_pass():
    assert 1 == 1

def test_assert():
    assert 1 == 2

def test_crash():
    None + 1

@pytest.mark.skip(reason="later")
def test_skip():
    pass

@pytest.fixture
def broken():
    raise RuntimeError("fixture")

def test_fixture_error(broken):
    pass
'''

NODE_CASES = '''
import test from 'node:test';
import assert from 'node:assert/strict';
test('pass', () => { assert.equal(1, 1); });
test('assert', () => { assert.equal(1, 2); });
test('crash', () => { null.x; });
test('skip', { skip: true }, () => {});
test('todo', { todo: true }, () => {});
'''


class RealReports(unittest.TestCase):
    def setUp(self):
        self._tmp = sup.temp_root("fx-a1-junit-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_tool(self, argv, cwd, report):
        env = dict(os.environ, FACTORY_RESULTS=str(report), PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=120)

    def by_name(self, report):
        return {case["name"]: case["outcome"] for case in report["cases"]}

    def test_unittest_harness_report_tells_failures_errors_and_skips_apart(self):
        project = self.tmp / "py"
        shutil.copytree(str(sup.FIXTURES / "v3_pyapp" / "checks"), str(project / "checks"))
        (project / "checks" / "mixed_check.py").write_text(PY_CASES)
        report_path = self.tmp / "py.xml"
        done = self.run_tool([PYTHON3, "checks/run_checks.py", "mixed_check"], project, report_path)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        report = runner.read_junit(report_path)
        self.assertTrue(report["readable"], report)
        self.assertEqual((report["tests"], report["failures"], report["errors"], report["skipped"]), (4, 1, 1, 1))
        self.assertEqual(self.by_name(report), {"test_pass": "passed", "test_assert": "failed",
                                                "test_crash": "error", "test_skip": "skipped"})

    @unittest.skipUnless(HAS_PYTEST, "pytest is not installed for python3 on PATH")
    def test_pytest_report_body_exceptions_are_errors_not_assertion_failures(self):
        (self.tmp / "mixed_pytest.py").write_text(PYTEST_CASES)
        report_path = self.tmp / "pytest.xml"
        done = self.run_tool([PYTHON3, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                              "--junitxml=%s" % report_path, "mixed_pytest.py"], self.tmp, report_path)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        report = runner.read_junit(report_path)
        self.assertEqual(self.by_name(report), {"test_pass": "passed", "test_assert": "failed",
                                                "test_crash": "error", "test_skip": "skipped",
                                                "test_fixture_error": "error"})
        self.assertEqual((report["failures"], report["errors"], report["skipped"]), (1, 2, 1))

    @unittest.skipUnless(NODE, "node is not installed, so the node:test report is not checked")
    def test_node_test_report_assertion_crash_skip_and_todo(self):
        (self.tmp / "mixed.test.mjs").write_text(NODE_CASES)
        report_path = self.tmp / "node.xml"
        done = self.run_tool([NODE, "--test", "--test-reporter=junit",
                              "--test-reporter-destination=%s" % report_path, "mixed.test.mjs"],
                             self.tmp, report_path)
        self.assertNotEqual(done.returncode, 0)
        report = runner.read_junit(report_path)
        self.assertEqual(self.by_name(report), {"pass": "passed", "assert": "failed", "crash": "error",
                                                "skip": "skipped", "todo": "skipped"})

    def test_classify_follows_the_protocol(self):
        project = self.tmp / "py"
        shutil.copytree(str(sup.FIXTURES / "v3_pyapp" / "checks"), str(project / "checks"))
        (project / "checks" / "one_pass.py").write_text(
            "import unittest\nclass A(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(True)\n")
        (project / "checks" / "one_fail.py").write_text(
            "import unittest\nclass A(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(False)\n")
        (project / "checks" / "one_crash.py").write_text(
            "import unittest\nclass A(unittest.TestCase):\n    def test_a(self):\n        raise KeyError('x')\n")
        (project / "checks" / "one_skip.py").write_text(
            "import unittest\nclass A(unittest.TestCase):\n    def test_a(self):\n        pass\n"
            "    @unittest.skip('later')\n    def test_b(self):\n        pass\n")
        (project / "checks" / "zero.py").write_text("import unittest\n")
        outcomes = {}
        for name in ("one_pass", "one_fail", "one_crash", "one_skip", "zero"):
            path = self.tmp / (name + ".xml")
            done = self.run_tool([PYTHON3, "checks/run_checks.py", name], project, path)
            outcomes[name] = runner.classify(done.returncode, runner.read_junit(path))
        self.assertEqual(outcomes["one_pass"][0], "pass")
        self.assertEqual(outcomes["one_fail"][0], "fail")
        self.assertEqual(outcomes["one_crash"][0], "couldnt_tell")
        self.assertIn("error", outcomes["one_crash"][1])
        self.assertEqual(outcomes["one_skip"][0], "couldnt_tell")
        self.assertIn("skipped", outcomes["one_skip"][1])
        self.assertEqual(outcomes["zero"][0], "couldnt_tell")
        self.assertIn("no tests", outcomes["zero"][1])


GOOD = ('<?xml version="1.0"?><testsuites><testsuite name="s" tests="1">'
        '<testcase classname="c" name="t"/></testsuite></testsuites>')


class AdversarialReports(unittest.TestCase):
    def setUp(self):
        self._tmp = sup.temp_root("fx-a1-junit-adv-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        path = self.tmp / name
        path.write_text(text)
        return path

    def test_missing_report_is_couldnt_tell(self):
        report = runner.read_junit(self.tmp / "nothing.xml")
        self.assertFalse(report["readable"])
        outcome, reason = runner.classify(0, report)
        self.assertEqual(outcome, "couldnt_tell")
        self.assertIn("report", reason)

    def test_counts_come_from_test_cases_not_from_what_the_suite_claims(self):
        lying = self.write("lying.xml", '<testsuites><testsuite name="s" tests="12" failures="0" errors="0">'
                                        '</testsuite></testsuites>')
        report = runner.read_junit(lying)
        self.assertEqual(report["tests"], 0)
        self.assertEqual(runner.classify(0, report)[0], "couldnt_tell")
        hiding = self.write("hiding.xml", '<testsuite name="s" tests="2" failures="1">'
                                          '<testcase classname="c" name="a"/><testcase classname="c" name="b"/>'
                                          '</testsuite>')
        self.assertEqual(runner.classify(0, runner.read_junit(hiding))[0], "couldnt_tell")

    def test_entities_doctype_trailing_junk_and_garbage_are_unreadable(self):
        bomb = ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
                '<testsuite><testcase name="&b;"/></testsuite>')
        for name, text in (("bomb.xml", bomb), ("trailing.xml", GOOD + "<testsuites/>"),
                           ("garbage.xml", "PASS 12 tests"), ("empty.xml", ""),
                           ("wrongroot.xml", "<html><testcase name='a'/></html>")):
            report = runner.read_junit(self.write(name, text))
            self.assertFalse(report["readable"], name)
            self.assertEqual(runner.classify(0, report)[0], "couldnt_tell", name)

    def test_a_report_that_is_a_link_elsewhere_is_refused(self):
        target = self.write("real.xml", GOOD)
        link = self.tmp / "link.xml"
        os.symlink(str(target), str(link))
        self.assertFalse(runner.read_junit(link)["readable"])
        self.assertTrue(runner.read_junit(target)["readable"])

    def test_a_huge_report_is_refused(self):
        path = self.tmp / "huge.xml"
        with open(str(path), "w") as stream:
            stream.write("<testsuite>")
            stream.write("<testcase name='x'/>" * (runner.JUNIT_MAX_BYTES // 20 + 10))
            stream.write("</testsuite>")
        self.assertFalse(runner.read_junit(path)["readable"])

    def test_exit_code_and_report_must_agree(self):
        report = runner.read_junit(self.write("good.xml", GOOD))
        self.assertEqual(runner.classify(0, report)[0], "pass")
        self.assertEqual(runner.classify(1, report)[0], "couldnt_tell")
        failed = runner.read_junit(self.write("failed.xml", '<testsuite><testcase name="a"><failure '
                                              'type="AssertionError" message="1 != 2"/></testcase></testsuite>'))
        self.assertEqual(runner.classify(1, failed)[0], "fail")
        self.assertEqual(runner.classify(0, failed)[0], "couldnt_tell")

    def test_infrastructure_trouble_and_time_limits_are_never_pass_or_fail(self):
        report = runner.read_junit(self.write("good.xml", GOOD))
        self.assertEqual(runner.classify(0, report, timed_out=True)[0], "couldnt_tell")
        outcome, reason = runner.classify(0, report, infra="the model service was down")
        self.assertEqual(outcome, "couldnt_tell")
        self.assertIn("model service was down", reason)


if __name__ == "__main__":
    unittest.main()
