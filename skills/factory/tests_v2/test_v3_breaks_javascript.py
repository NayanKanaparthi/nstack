"""A3: Factory's own breaks run against a real JavaScript module and its real node:test checks.

Real files in temporary folders, real copies, a real `node --check` build and real `node --test` runs
writing a real JUnit report. The one stand-in is the report reader in v3_breaks_support (node_check),
standing in for the Phase A1 clean runner built in parallel; it follows the SPEC section 2 rules.

Covers (b): a strong check catches at least 80 percent of valid breaks, a weak check that only asks
"did it return something" is shown as "missed". Skipped, with the reason, when node is not installed.
"""

import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_breaks_support as support

import mutate  # noqa: E402

OWNED = ["src/cart.mjs"]


@unittest.skipUnless(support.NODE, "node is not installed on this computer, so the JavaScript check cannot run")
class StrongAndWeakJavaScript(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-js-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, test_text, seed, limit):
        root = support.write_js_project(self.tmp / ("j-%s-%s" % (seed, limit)), test_text)
        before = support.snapshot(root)
        report = mutate.run_breaks(OWNED + ["test"], root, support.node_check(), seed=seed, limit=limit)
        self.assertEqual(support.snapshot(root), before, "the owner's folder must not change")
        for m in report["mutants"]:
            self.assertEqual(m["file"], "src/cart.mjs", "test files are never broken")
        self.assertEqual(report["baseline"]["result"], "pass")
        return report

    def test_strong_check_catches_breaks(self):
        for seed, limit in (("run-a", 8), ("all", None)):
            report = self._run(support.JS_STRONG_TEST, seed, limit)
            b = report["badge"]
            self.assertEqual(report["control"]["result"], "pass")
            self.assertEqual(b["status"], "caught", b["message"])
            self.assertGreaterEqual(b["caught"], 0.8 * b["valid"])
            if limit is None:
                self.assertGreaterEqual(b["valid"], 15)
                print("\n[A3 numbers] JavaScript strong check, every break: caught %d of %d valid, %d discarded"
                      % (b["caught"], b["valid"], b["discarded"]))

    def test_weak_check_is_shown_as_missed(self):
        for seed, limit in (("run-a", 8), ("all", None)):
            report = self._run(support.JS_WEAK_TEST, seed, limit)
            b = report["badge"]
            self.assertEqual(b["status"], "missed", b["message"])
            self.assertTrue(b["survivors"])
            if limit is None:
                print("\n[A3 numbers] JavaScript weak check, every break: caught %d of %d valid, %d discarded"
                      % (b["caught"], b["valid"], b["discarded"]))


if __name__ == "__main__":
    unittest.main()
