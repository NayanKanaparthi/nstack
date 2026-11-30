"""A3: Factory's own breaks (SPEC section 5): which breaks are made, and where.

These tests read real source files written to temporary folders. Nothing is faked: generate() is the
unit under test and it reads the files from disk the way Phase B will call it.
Covers (d) strings and comments are not changed, (e) the same seed gives the same breaks, (g) test
files and files the piece does not own are never chosen, plus the operators across six languages and
the cheap filters for breaks that change nothing.
"""

import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests_v2 import v3_breaks_support as support  # noqa: F401  (puts scripts/ on the path)

import mutate  # noqa: E402


def _write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return path


def _all(root, files, **kw):
    return mutate.generate(files, root, seed="t", limit=None, **kw)


def _pairs(mutants, line=None):
    return {(m["operator"], m["after"]) for m in mutants if line is None or m["line"] == line}


class Operators(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-ops-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_python_operators(self):
        _write(self.root, "m.py", '''
            def f(a, b, flag):
                if a < b:
                    return a and b
                n = 0
                n += 1
                ok = True
                if a >= b:
                    n = n - 2
                return n
            ''')
        got = _all(self.root, ["m.py"])
        pairs = _pairs(got)
        for expected in [
            ("comparison", "    if a >= b:"),
            ("negate-if", "    if not (a < b):"),
            ("logic", "        return a or b"),
            ("delete-line", "        pass"),
            ("number", "    n += 2"),
            ("arithmetic", "    n -= 1"),
            ("boolean", "    ok = False"),
            ("comparison", "    if a < b:"),
            ("arithmetic", "        n = n + 2"),
            ("number", "        n = n - 3"),
        ]:
            self.assertIn(expected, pairs, expected)
        # the first binding of a name is a declaration: removing it is not offered
        self.assertNotIn(("delete-line", "    pass"), _pairs(got, line=4))
        self.assertIn(("delete-line", "    pass"), _pairs(got, line=5))
        for m in got:
            self.assertEqual(set(m) >= {"id", "file", "line", "column", "operator", "before", "after",
                                        "description", "language"}, True, m)
            self.assertEqual(m["file"], "m.py")
            self.assertTrue(m["description"].startswith("m.py line %d" % m["line"]), m["description"])

    def test_javascript_and_typescript_operators(self):
        _write(self.root, "a.js", '''
            function f(a, b) {
              if (a === b) {
                total = total + 1;
              }
              x = a && b;
              return a.length > 0;
            }
            ''')
        _write(self.root, "b.ts", '''
            export function g(items: Array<number>, m: Map<string, number>): boolean {
              const big = items.length >= 3;
              return big || items.length != 1;
            }
            ''')
        pairs = _pairs(_all(self.root, ["a.js"]))
        for expected in [
            ("comparison", "  if (a !== b) {"),
            ("negate-if", "  if (!(a === b)) {"),
            ("arithmetic", "    total = total - 1;"),
            ("number", "    total = total + 2;"),
            ("delete-line", ""),
            ("logic", "  x = a || b;"),
            ("comparison", "  return a.length <= 0;"),
        ]:
            self.assertIn(expected, pairs, expected)
        ts = _all(self.root, ["b.ts"])
        self.assertEqual([m for m in ts if m["line"] == 1], [], "generics are not comparisons")
        tpairs = _pairs(ts)
        self.assertIn(("comparison", "  const big = items.length < 3;"), tpairs)
        self.assertIn(("logic", "  return big && items.length != 1;"), tpairs)
        self.assertIn(("comparison", "  return big || items.length == 1;"), tpairs)

    def test_go_ruby_java_operators(self):
        _write(self.root, "main.go", '''
            package main

            func f(x int) int {
            \tcount := 0
            \tif x > 0 {
            \t\tcount++
            \t}
            \treturn count
            }
            ''')
        _write(self.root, "lib.rb", '''
            def f(a, b)
              done = false
              if a == b
                done = true
              end
              done
            end
            ''')
        _write(self.root, "App.java", '''
            class App {
                static int f(int a, int b) {
                    int x = 5;
                    if (a != b) {
                        x = x + 1;
                    }
                    return x;
                }
            }
            ''')
        go = _all(self.root, ["main.go"])
        gp = _pairs(go)
        self.assertIn(("negate-if", "\tif !(x > 0) {"), gp)
        self.assertIn(("comparison", "\tif x <= 0 {"), gp)
        self.assertIn(("delete-line", ""), _pairs(go, line=6))
        self.assertEqual(_pairs(go, line=4) & {("delete-line", "")}, set(), "a := declaration is kept")
        self.assertEqual(_pairs(go, line=8) & {("delete-line", "")}, set(), "a Go return is kept")
        rb = _pairs(_all(self.root, ["lib.rb"]))
        self.assertIn(("negate-if", "  if !(a == b)"), rb)
        self.assertIn(("comparison", "  if a != b"), rb)
        self.assertIn(("boolean", "    done = false"), rb)
        self.assertIn(("delete-line", ""), rb)
        java = _all(self.root, ["App.java"])
        jp = _pairs(java)
        self.assertIn(("comparison", "        if (a == b) {"), jp)
        self.assertIn(("negate-if", "        if (!(a != b)) {"), jp)
        self.assertIn(("number", "        int x = 6;"), jp)
        self.assertIn(("delete-line", ""), _pairs(java, line=5))
        self.assertEqual(_pairs(java, line=3) & {("delete-line", "")}, set(), "a Java declaration is kept")
        self.assertEqual(_pairs(java, line=7) & {("delete-line", "")}, set(), "a Java return is kept")

    def test_unknown_language_is_skipped_with_a_reason(self):
        _write(self.root, "notes.txt", "a == b\n")
        report = mutate.survey(["notes.txt"], self.root)
        self.assertEqual(report["candidates"], [])
        self.assertEqual(report["files"][0]["status"], "skipped")
        self.assertIn("language", report["files"][0]["reason"])


TEXT_OPS = {"string", "regex"}


def _code(mutants):
    """The breaks that change code. The string and regex breaks change a literal's text on purpose."""
    return [m for m in mutants if m["operator"] not in TEXT_OPS]


class StringsAndComments(unittest.TestCase):
    """(d) comments are never changed, and code breaks never treat the text inside strings, template
    literals or regexes as code. The string and regex breaks (test_v3_breaks_small_code) change only the
    inside of one literal and keep its quotes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-str-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _assert_only_code_changed(self, mutants, protected):
        """Each code break must leave every protected piece of text on its line exactly as it was."""
        for m in _code(mutants):
            for text in protected:
                if text in m["before"]:
                    self.assertIn(text, m["after"] if m["operator"] != "delete-line" else text,
                                  "%s changed protected text %r" % (m["description"], text))

    def test_python_strings_comments_docstrings(self):
        _write(self.root, "s.py", '''
            """Module words: if x == 1: return a + b and True."""


            def f(a, b):
                s = 'a < b or 1 + 2'  # c == d and True
                t = rb"x > 1"
                u = f"{a + b} and {a == b}"
                doc = """
                if y == 2:
                    z = y - 1
                """
                return s
            ''')
        got = _all(self.root, ["s.py"])
        self.assertEqual([m for m in got if m["line"] in (1, 9, 10, 11)], [], "docstrings are text")
        for line in (5, 6, 7):
            ops = {m["operator"] for m in got if m["line"] == line}
            self.assertEqual(ops - {"delete-line"} - TEXT_OPS, set(), "line %d: %s" % (line, ops))
        for m in got:
            if m["operator"] in TEXT_OPS and m["line"] == 5:
                self.assertTrue(m["after"].endswith("  # c == d and True"), "a comment is never changed")
        self._assert_only_code_changed(got, ["'a < b or 1 + 2'", "# c == d and True", 'rb"x > 1"',
                                             'f"{a + b} and {a == b}"'])

    def test_javascript_strings_comments_templates_regex(self):
        _write(self.root, "s.js", '''
            // a == b && c || true
            /* block comment
               x > 1 && y < 2
            */
            function f(a, b) {
              const s = "a === b || 1 + 2";
              const t = `total ${a + b} is ${a > b ? 1 : 0}`;
              const re = /a+b|c-1/g;
              const q = 'it\\'s true && 3';
              return a === b;
            }
            ''')
        got = _all(self.root, ["s.js"])
        self.assertEqual([m for m in got if m["line"] in (1, 2, 3, 4)], [], "comments are never changed")
        self.assertEqual([m for m in _code(got) if m["line"] in (6, 7, 8, 9)], [])
        for m in got:
            if m["operator"] in TEXT_OPS:
                self.assertEqual(m["before"].split("=")[0], m["after"].split("=")[0], m["description"])
        self.assertIn(("comparison", "  return a !== b;"), _pairs(got, line=10))

    def test_go_ruby_java_strings(self):
        _write(self.root, "s.go", '''
            package main

            // x == 1
            func f() string {
            \ts := `a == b
            \tc > 1`
            \tr := 'x'
            \treturn s + "a && b"
            }
            ''')
        _write(self.root, "s.rb", '''
            # a == b
            def f(a)
              s = "#{a + 1} and true"
              t = <<~TEXT
                if a == 2
                  b = a - 1
              TEXT
              u = %w[a == b]
              s
            end
            ''')
        _write(self.root, "S.java", '''
            class S {
                // a == b
                String f() {
                    String t = """
                        a == b && c
                        """;
                    return "x > 1" + t;
                }
            }
            ''')
        go = _all(self.root, ["s.go"])
        self.assertEqual([m for m in go if m["line"] in (3, 5, 6)], [], "comments and raw text are not changed")
        self.assertEqual(_code([m for m in go if m["line"] == 7]), [])
        self.assertEqual({m["operator"] for m in _code(go) if m["line"] == 8}, {"arithmetic", "return-value"})
        rb = _all(self.root, ["s.rb"])
        self.assertEqual([m for m in rb if m["line"] in (1, 5, 6, 7, 8)], [], [m["description"] for m in rb])
        self.assertEqual(_code([m for m in rb if m["line"] == 3]), [], "code inside #{...} is left alone")
        self.assertEqual([m["after"] for m in rb if m["line"] == 3], ['  s = "_#{a + 1} and true"'])
        java = _all(self.root, ["S.java"])
        self.assertEqual([m for m in java if m["line"] in (2, 4, 5, 6)], [], "comments and text blocks")
        self.assertEqual({m["operator"] for m in _code(java) if m["line"] == 7}, {"arithmetic", "return-value"})


class Filters(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-flt-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_lines_that_change_nothing_are_skipped_with_a_reason(self):
        _write(self.root, "q.py", '''
            import logging

            log = logging.getLogger("q")


            def f(x):
                print("checking", x)
                log.info("x is %s", x)
                if x:
                    pass
                if __name__ == "__main__":
                    x = x
                return
            ''')
        report = mutate.survey(["q.py"], self.root)
        deleted = {c["line"] for c in report["candidates"] if c["operator"] == "delete-line"}
        for line in (7, 8, 10, 13):
            self.assertNotIn(line, deleted)
        reasons = {(s["line"], s["reason"]) for s in report["skipped"]}
        self.assertTrue(any(line == 7 and "print or log" in why for line, why in reasons), reasons)
        self.assertTrue(any(line == 8 and "print or log" in why for line, why in reasons), reasons)
        self.assertTrue(any(line == 10 and "pass" in why for line, why in reasons), reasons)
        self.assertTrue(any(line == 13 and "empty return" in why for line, why in reasons), reasons)
        self.assertEqual([c for c in report["candidates"] if c["line"] == 11], [], "main guard is not changed")
        # a command-line tool's output is its behaviour: the caller can ask to keep print lines
        kept = mutate.survey(["q.py"], self.root, keep_print=True)
        self.assertIn(7, {c["line"] for c in kept["candidates"] if c["operator"] == "delete-line"})

    def test_whitespace_only_changes_are_equivalent(self):
        self.assertTrue(mutate.equivalent_text("x = a  +  b", "x = a + b"))
        self.assertTrue(mutate.equivalent_text("\tif a:", "    if a:"))
        self.assertFalse(mutate.equivalent_text("x = a + b", "x = a - b"))

    def test_no_duplicate_breaks(self):
        _write(self.root, "d.py", "def f(a):\n    return a == 1 and a == 1\n")
        got = _all(self.root, ["d.py"])
        keys = [(m["file"], m["line"], m["after"]) for m in got]
        self.assertEqual(len(keys), len(set(keys)))


class Ownership(unittest.TestCase):
    """(g) only owned, non-test source files are ever chosen."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-own-")
        self.root = Path(self._tmp.name)
        body = "def f(a, b):\n    if a < b:\n        return a + 1\n    return b - 1\n"
        for rel in ("src/app.py", "src/util.py", "src/test_app.py", "src/app_test.py", "src/tests/helper.py",
                    "other.py", "web/cart.js", "web/cart.test.js", "web/cart.spec.ts", "go/x_test.go",
                    "rb/x_spec.rb", "java/AppTest.java", "src/conftest.py"):
            _write(self.root, rel, body if rel.endswith(".py") else
                   "function f(a, b) {\n  if (a < b) {\n    return a + 1;\n  }\n  return b - 1;\n}\n")

    def tearDown(self):
        self._tmp.cleanup()

    def test_tests_and_unowned_files_are_never_chosen(self):
        files = ["src", "web/cart.js", "web/cart.test.js", "web/cart.spec.ts", "go/x_test.go", "rb/x_spec.rb",
                 "java/AppTest.java"]
        report = mutate.survey(files, self.root)
        chosen = {c["file"] for c in report["candidates"]}
        self.assertEqual(chosen, {"src/app.py", "src/util.py", "web/cart.js"})
        status = {f["file"]: f for f in report["files"]}
        for rel in ("web/cart.test.js", "web/cart.spec.ts", "go/x_test.go", "rb/x_spec.rb", "java/AppTest.java",
                    "src/test_app.py", "src/app_test.py", "src/tests/helper.py", "src/conftest.py"):
            self.assertEqual(status[rel]["status"], "skipped", rel)
            self.assertIn("test", status[rel]["reason"], rel)
        self.assertNotIn("other.py", status)

    def test_exclude_list_and_paths_outside_the_project(self):
        outside = tempfile.TemporaryDirectory(prefix="fx-a3-out-")
        self.addCleanup(outside.cleanup)
        _write(outside.name, "evil.py", "def f(a):\n    return a + 1\n")
        os.symlink(str(Path(outside.name) / "evil.py"), str(self.root / "src" / "link.py"))
        report = mutate.survey(["src", "../" + Path(outside.name).name + "/evil.py",
                                str(Path(outside.name) / "evil.py")], self.root, exclude=["src/util.py"])
        chosen = {c["file"] for c in report["candidates"]}
        self.assertEqual(chosen, {"src/app.py"})
        reasons = " | ".join(f["reason"] for f in report["files"] if f["status"] == "skipped")
        self.assertIn("outside the project", reasons)
        self.assertIn("excluded", reasons)


class SeedsAndSpread(unittest.TestCase):
    """(e) the same seed gives the same breaks; choices are spread across files."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a3-seed-")
        self.root = Path(self._tmp.name)
        for name in ("a", "b", "c"):
            _write(self.root, name + ".py", '''
                def f(x, y):
                    if x < y and y > 0:
                        x = x + 1
                        y = y - 2
                    while x == 3 or y != 4:
                        x += 5
                    return x >= y
                ''')

    def tearDown(self):
        self._tmp.cleanup()

    def test_same_seed_same_breaks(self):
        files = ["a.py", "b.py", "c.py"]
        first = mutate.generate(files, self.root, seed="run-123", limit=8)
        again = mutate.generate(files, self.root, seed="run-123", limit=8)
        self.assertEqual(first, again)
        self.assertEqual(len(first), 8)
        others = [mutate.generate(files, self.root, seed="run-%d" % n, limit=8) for n in range(5)]
        self.assertTrue(any(o != first for o in others), "different seeds should give different choices")

    def test_choices_spread_across_files(self):
        got = mutate.generate(["a.py", "b.py", "c.py"], self.root, seed="spread", limit=6)
        per_file = {}
        for m in got:
            per_file[m["file"]] = per_file.get(m["file"], 0) + 1
        self.assertEqual(per_file, {"a.py": 2, "b.py": 2, "c.py": 2})
        self.assertEqual(len({m["id"] for m in got}), 6)

    def test_default_limit_is_eight(self):
        self.assertEqual(len(mutate.generate(["a.py", "b.py", "c.py"], self.root, seed=1)), 8)


if __name__ == "__main__":
    unittest.main()
