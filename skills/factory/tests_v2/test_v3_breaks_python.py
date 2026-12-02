"""A3: Factory's own breaks run against a real Python project and its real unittest checks.

Real files in temporary folders, real copies, real `python3 -m py_compile` builds and real
`python3 -m unittest` runs. The one stand-in is the small result reader in v3_breaks_support
(python_check), standing in for the Phase A1 clean runner that is built in parallel; it follows the
SPEC section 2 rules for pass, fail and couldn't tell.

Covers (a) a strong check catches at least 80 percent of valid breaks and a weak check is shown as
"missed", (c) a break that stops the build or the import is discarded, not counted as caught,
(f) the harmless control change passes on a good check, (g) the owner's folder, test files and
files the piece does not own are never touched, plus stale compiled files.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_breaks_support as support

import mutate  # noqa: E402

OWNED = ["pricing.py"]


def _guarded(check, root, protected):
    """Wrap a real check so every run also proves the protected files in its copy are unchanged."""
    original = {rel: (Path(root) / rel).read_bytes() for rel in protected}
    seen = []

    def run(copy):
        for rel, data in original.items():
            if (Path(copy) / rel).read_bytes() != data:
                raise AssertionError("a protected file was changed in the copy: %s" % rel)
        seen.append(str(copy))
        return check(copy)

    run.seen = seen
    return run


class StrongAndWeak(unittest.TestCase):
    """(a) and (g)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-py-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, test_text, seed, limit):
        root = support.write_python_project(self.tmp / ("p-%s-%s" % (seed, limit)), test_text)
        before = support.snapshot(root)
        check = _guarded(support.python_check("tests.test_pricing"), root, ["tests/test_pricing.py", "other.py"])
        report = mutate.run_breaks(OWNED, root, check, seed=seed, limit=limit)
        self.assertEqual(support.snapshot(root), before, "the owner's folder must not change")
        for copy in check.seen:
            self.assertFalse(Path(copy).resolve() == root.resolve())
        for m in report["mutants"]:
            self.assertEqual(m["file"], "pricing.py")
        return report

    def test_strong_check_catches_breaks(self):
        for seed, limit in (("run-a", 8), ("run-b", 8), ("all", None)):
            report = self._run(support.PY_STRONG_TEST, seed, limit)
            b = report["badge"]
            self.assertEqual(report["baseline"]["result"], "pass")
            self.assertEqual(report["control"]["result"], "pass", "(f) the harmless change must pass")
            self.assertEqual(b["status"], "caught", b["message"])
            self.assertGreaterEqual(b["valid"], 3)
            self.assertGreaterEqual(b["caught"], 0.8 * b["valid"])
            if limit is None:
                self.assertGreaterEqual(b["valid"], 20, "the whole module should give many valid breaks")
                print("\n[A3 numbers] Python strong check, every break: caught %d of %d valid, %d discarded"
                      % (b["caught"], b["valid"], b["discarded"]))

    def test_weak_check_is_shown_as_missed(self):
        for seed, limit in (("run-a", 8), ("all", None)):
            report = self._run(support.PY_WEAK_TEST, seed, limit)
            b = report["badge"]
            self.assertEqual(report["baseline"]["result"], "pass", "the weak check passes on good code")
            self.assertEqual(b["status"], "missed", b["message"])
            self.assertLess(b["caught"], 0.8 * b["valid"])
            self.assertTrue(b["survivors"], "the breaks it missed are listed")
            for line in b["survivors"]:
                self.assertIn("pricing.py line", line)
            self.assertIn("missed", b["message"])
            if limit is None:
                print("\n[A3 numbers] Python weak check, every break: caught %d of %d valid, %d discarded"
                      % (b["caught"], b["valid"], b["discarded"]))


class StillbornBreaks(unittest.TestCase):
    """(c) a break that stops the build or the import is discarded, never caught."""

    GUARDED = (
        "import sys\n"
        "\n"
        "if sys.version_info < (3, 0):\n"
        "    raise ImportError(\"needs Python 3\")\n"
        "\n"
        "\n"
        "def double(x):\n"
        "    return x * 2\n"
    )
    TEST = (
        "import unittest\n"
        "\n"
        "import guarded\n"
        "\n"
        "\n"
        "class T(unittest.TestCase):\n"
        "    def test_double(self):\n"
        "        self.assertEqual(guarded.double(4), 8)\n"
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-dead-")
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / "guarded.py").write_text(self.GUARDED, encoding="utf-8")
        (self.root / "test_guarded.py").write_text(self.TEST, encoding="utf-8")
        self.check = support.python_check("test_guarded", build_files=("guarded.py",))

    def tearDown(self):
        self._tmp.cleanup()

    def test_import_breaks_are_discarded(self):
        every = mutate.generate(["guarded.py"], self.root, seed="x", limit=None)
        on_guard = [m for m in every if m["line"] == 3 and m["operator"] in ("comparison", "negate-if")]
        self.assertEqual(len(on_guard), 2, [m["description"] for m in every])
        report = mutate.run_mutants(on_guard, self.root, self.check, seed="x")
        self.assertEqual(report["baseline"]["result"], "pass")
        results = report["results"]
        self.assertEqual(results["caught"], [])
        self.assertEqual(len(results["discarded"]), 2)
        for entry in results["discarded"]:
            self.assertIn("could not tell", entry["why"])
        self.assertEqual(report["badge"]["status"], "too few valid breaks")
        self.assertEqual(report["badge"]["caught"], 0)

    def test_build_break_is_discarded(self):
        broken = mutate.custom_mutant(self.root, "guarded.py", 7, "def double(x)",
                                      "remove the colon after def (does not compile)")
        flip = mutate.custom_mutant(self.root, "guarded.py", 8, "    return x * 3", "multiply by 3 instead")
        report = mutate.run_mutants([broken, flip], self.root, self.check, seed="y")
        results = report["results"]
        self.assertEqual([e["mutant"]["id"] for e in results["discarded"]], [broken["id"]])
        self.assertIn("did not build", results["discarded"][0]["why"])
        self.assertEqual([e["mutant"]["id"] for e in results["caught"]], [flip["id"]])


class StaleCompiledFiles(unittest.TestCase):
    """A break must be seen by the check even when a compiled copy of the old file is lying around."""

    def test_apply_defeats_stale_bytecode(self):
        with tempfile.TemporaryDirectory(prefix="fx-a3-pyc-") as tmp:
            root = support.write_python_project(Path(tmp) / "proj", support.PY_STRONG_TEST)
            cache = Path(tmp) / "pycache"
            env = dict(os.environ, PYTHONPYCACHEPREFIX=str(cache))
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            mutant = [m for m in mutate.generate(OWNED, root, seed="s", limit=None)
                      if m["operator"] == "number" and m["before"].strip() == "return age >= 18"][0]
            self.assertEqual(len(mutant["before"]), len(mutant["after"]), "same size on purpose")

            def is_adult_18(copy):
                out = subprocess.run([support.PYTHON, "-c", "import pricing; print(pricing.is_adult(18))"],
                                     cwd=str(copy), env=env, stdout=subprocess.PIPE, universal_newlines=True)
                return out.stdout.strip()

            # The hazard is real: a same-size edit that keeps the old modified time runs the old code.
            naive = mutate.make_copy(root)
            self.addCleanup(mutate.remove_copy, naive)
            self.assertEqual(is_adult_18(naive), "True")
            target = Path(naive) / "pricing.py"
            stat = target.stat()
            target.write_text(target.read_text().replace(mutant["before"], mutant["after"]))
            os.utime(str(target), (stat.st_atime, stat.st_mtime))
            self.assertEqual(is_adult_18(naive), "True", "python used the stale compiled file")

            # apply() makes the break visible even so.
            copy = mutate.make_copy(root)
            self.addCleanup(mutate.remove_copy, copy)
            self.assertEqual(is_adult_18(copy), "True")
            info = mutate.apply(mutant, copy)
            self.assertTrue(info["needs_rebuild"])
            self.assertNotEqual(info["sha256_before"], info["sha256_after"])
            self.assertEqual(is_adult_18(copy), "False")


if __name__ == "__main__":
    unittest.main()
