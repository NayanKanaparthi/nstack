"""The project's test runner: runs every checks/test_*.py with unittest and writes a JUnit XML report to
$FACTORY_RESULTS when it is set. Exit 0 when nothing failed or errored, else 1."""

import os
import sys
import time
import unittest
from xml.sax.saxutils import escape, quoteattr

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


class Result(unittest.TestResult):
    def __init__(self):
        unittest.TestResult.__init__(self)
        self.rows = []

    def addSuccess(self, test):
        self.rows.append((test, None, None, None))

    def addFailure(self, test, err):
        unittest.TestResult.addFailure(self, test, err)
        self.rows.append((test, "failure", err[0].__name__, str(err[1])))

    def addError(self, test, err):
        unittest.TestResult.addError(self, test, err)
        self.rows.append((test, "error", err[0].__name__, str(err[1])))

    def addSkip(self, test, reason):
        self.rows.append((test, "skipped", "skip", reason))


def main():
    suite = unittest.defaultTestLoader.discover(HERE, pattern="test_*.py", top_level_dir=HERE)
    result = Result()
    started = time.time()
    suite.run(result)
    counts = {"failure": 0, "error": 0, "skipped": 0}
    cases = []
    for test, outcome, kind, message in result.rows:
        name = getattr(test, "_testMethodName", str(test))
        classname = type(test).__name__
        if outcome is None:
            cases.append("<testcase classname=%s name=%s/>" % (quoteattr(classname), quoteattr(name)))
            continue
        counts[outcome] += 1
        cases.append("<testcase classname=%s name=%s><%s type=%s message=%s>%s</%s></testcase>" % (
            quoteattr(classname), quoteattr(name), outcome, quoteattr(kind), quoteattr(message),
            escape(message), outcome))
    xml = ('<?xml version="1.0" encoding="utf-8"?>\n<testsuites><testsuite name="checks" tests="%d" '
           'failures="%d" errors="%d" skipped="%d" time="%.3f">%s</testsuite></testsuites>\n' % (
               len(result.rows), counts["failure"], counts["error"], counts["skipped"],
               time.time() - started, "".join(cases)))
    if os.environ.get("FACTORY_RESULTS"):
        with open(os.environ["FACTORY_RESULTS"], "w") as stream:
            stream.write(xml)
    print("ran %d checks: %d failed, %d errors, %d skipped" % (
        len(result.rows), counts["failure"], counts["error"], counts["skipped"]))
    return 1 if counts["failure"] or counts["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
