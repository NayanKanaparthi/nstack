"""A3: sorting break results, the "Caught Factory's code changes" badge, the control change, and safe apply/revert.

classify() and badge() are pure functions of the outcomes they are given; these tests call them
directly with outcome records of the shape Phase B will pass (no stand-ins). apply(), revert() and
make_control() change real files in real temporary copies.
"""

import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_breaks_support as support

import mutate  # noqa: E402


def _m(n):
    return {"id": "m%d" % n, "file": "app.py", "line": n, "column": 1, "operator": "comparison",
            "before": "if a < b:", "after": "if a >= b:",
            "description": "app.py line %d: flip the comparison `<` to `>=`" % n}


def _out(n, result, build_ok=True, ready_ok=None):
    return {"mutant": _m(n), "build_ok": build_ok, "ready_ok": ready_ok, "result": result}


class Classify(unittest.TestCase):
    def test_caught_survived_discarded(self):
        results = mutate.classify([
            _out(1, "fail"),
            _out(2, "pass"),
            _out(3, "fail", build_ok=False),
            _out(4, "fail", ready_ok=False),
            _out(5, "couldnt_tell"),
            _out(6, "couldn't tell"),
            _out(7, "fail", ready_ok=True),
        ])
        self.assertEqual([e["mutant"]["id"] for e in results["caught"]], ["m1", "m7"])
        self.assertEqual([e["mutant"]["id"] for e in results["survived"]], ["m2"])
        self.assertEqual([e["mutant"]["id"] for e in results["discarded"]], ["m3", "m4", "m5", "m6"])
        why = {e["mutant"]["id"]: e["why"] for e in results["discarded"]}
        self.assertIn("did not build", why["m3"])
        self.assertIn("never became ready", why["m4"])
        self.assertIn("could not tell", why["m5"])
        self.assertIn("noticed", results["caught"][0]["why"])
        self.assertIn("still passed", results["survived"][0]["why"])

    def test_unknown_result_is_discarded_not_caught(self):
        results = mutate.classify([_out(1, "weird"), {"mutant": _m(2)}])
        self.assertEqual(results["caught"], [])
        self.assertEqual(len(results["discarded"]), 2)


class Badge(unittest.TestCase):
    def _results(self, caught, survived, discarded=0):
        outs = [_out(i, "fail") for i in range(caught)]
        outs += [_out(100 + i, "pass") for i in range(survived)]
        outs += [_out(200 + i, "couldnt_tell") for i in range(discarded)]
        return mutate.classify(outs)

    def test_caught(self):
        b = mutate.badge(self._results(7, 1, 2))
        self.assertEqual(b["status"], "caught")
        self.assertEqual((b["caught"], b["survived"], b["discarded"], b["valid"]), (7, 1, 2, 8))
        self.assertIn("7 of 8", b["message"])
        self.assertEqual(len(b["survivors"]), 1)
        self.assertIn("app.py line 100", b["survivors"][0])

    def test_exactly_the_threshold_is_caught(self):
        self.assertEqual(mutate.badge(self._results(4, 1))["status"], "caught")
        self.assertEqual(mutate.badge(self._results(3, 2))["status"], "missed")

    def test_missed_lists_the_survivors(self):
        b = mutate.badge(self._results(1, 6))
        self.assertEqual(b["status"], "missed")
        self.assertEqual(len(b["survivors"]), 6)
        self.assertIn("1 of 7", b["message"])

    def test_too_few_valid_breaks(self):
        b = mutate.badge(self._results(2, 0, 6))
        self.assertEqual(b["status"], "too few valid breaks")
        self.assertIn("at least 3", b["message"])
        self.assertEqual(mutate.badge(self._results(0, 0))["status"], "too few valid breaks")

    def test_settings_change_the_bar(self):
        self.assertEqual(mutate.badge(self._results(3, 1), min_ratio=0.9)["status"], "missed")
        self.assertEqual(mutate.badge(self._results(2, 0), min_valid=2)["status"], "caught")

    def test_a_check_that_fails_on_a_harmless_change_does_not_get_the_badge(self):
        b = mutate.badge(self._results(8, 0), control={"build_ok": True, "result": "fail"})
        self.assertEqual(b["status"], "missed")
        self.assertIn("harmless", b["message"])
        b = mutate.badge(self._results(8, 0), control={"build_ok": True, "result": "couldnt_tell"})
        self.assertEqual(b["status"], "too few valid breaks")
        b = mutate.badge(self._results(8, 0), control={"build_ok": True, "result": "pass"})
        self.assertEqual(b["status"], "caught")


class ApplyRevertControl(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-apply-")
        self.root = support.write_python_project(Path(self._tmp.name) / "proj", support.PY_STRONG_TEST)

    def tearDown(self):
        self._tmp.cleanup()

    def test_apply_refuses_the_owners_folder(self):
        mutant = mutate.generate(["pricing.py"], self.root, seed=1, limit=1)[0]
        before = support.snapshot(self.root)
        with self.assertRaises(mutate.BreakError) as caught:
            mutate.apply(mutant, self.root)
        self.assertIn("copy", str(caught.exception))
        self.assertEqual(support.snapshot(self.root), before)

    def test_apply_then_revert_restores_every_byte(self):
        copy = mutate.make_copy(self.root)
        self.addCleanup(mutate.remove_copy, copy)
        original = support.snapshot(copy)
        for mutant in mutate.generate(["pricing.py"], self.root, seed="r", limit=None):
            mutate.apply(mutant, copy)
            changed = (Path(copy) / "pricing.py").read_text(encoding="utf-8").splitlines()
            self.assertEqual(changed[mutant["line"] - 1], mutant["after"])
            mutate.revert(mutant, copy)
            self.assertEqual(support.snapshot(copy), original, mutant["description"])

    def test_apply_refuses_a_file_that_changed_since_the_plan(self):
        copy = mutate.make_copy(self.root)
        self.addCleanup(mutate.remove_copy, copy)
        mutant = mutate.generate(["pricing.py"], self.root, seed=2, limit=1)[0]
        path = Path(copy) / "pricing.py"
        path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
        with self.assertRaises(mutate.BreakError) as caught:
            mutate.apply(mutant, copy)
        self.assertIn("changed", str(caught.exception))

    def test_apply_refuses_test_files_and_paths_outside(self):
        copy = mutate.make_copy(self.root)
        self.addCleanup(mutate.remove_copy, copy)
        mutant = dict(mutate.generate(["pricing.py"], self.root, seed=3, limit=1)[0])
        for bad in ("tests/test_pricing.py", "../pricing.py"):
            mutant["file"] = bad
            with self.assertRaises(mutate.BreakError):
                mutate.apply(mutant, copy)

    def test_control_is_a_harmless_no_op_line_in_an_owned_file(self):
        control = mutate.make_control(["pricing.py", "tests"], self.root, seed="c")
        self.assertEqual(control["operator"], "control")
        self.assertEqual(control["file"], "pricing.py")
        self.assertEqual(control, mutate.make_control(["pricing.py", "tests"], self.root, seed="c"))
        copy = mutate.make_copy(self.root)
        self.addCleanup(mutate.remove_copy, copy)
        original = (Path(copy) / "pricing.py").read_text(encoding="utf-8")
        mutate.apply(control, copy)
        changed = (Path(copy) / "pricing.py").read_text(encoding="utf-8")
        self.assertNotEqual(changed, original)
        extra = [line for line in changed.splitlines() if line not in original.splitlines()]
        self.assertEqual(len(extra), 1)
        # red team 4, item 8: a statement that does nothing, then a comment (not only a comment)
        self.assertTrue(extra[0].startswith("_factory_control_") and "# factory control" in extra[0], extra)
        result = support.python_check("tests.test_pricing")(copy)
        self.assertEqual(result["result"], "pass", "(f) the control change passes on a good check")
        mutate.revert(control, copy)
        self.assertEqual((Path(copy) / "pricing.py").read_text(encoding="utf-8"), original)

    def test_control_comment_style_per_language(self):
        root = Path(self._tmp.name) / "langs"
        for rel in ("a.js", "b.go", "c.rb", "D.java", "e.ts"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x\n", encoding="utf-8")
        marks = {"a.js": "//", "b.go": "//", "c.rb": "#", "D.java": "//", "e.ts": "//"}
        for rel, mark in marks.items():
            control = mutate.make_control([rel], root, seed="k")
            self.assertIn(mark + " factory control", control["after"].splitlines()[-1], control)


if __name__ == "__main__":
    unittest.main()
