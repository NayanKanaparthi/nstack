"""Factory's own breaks in small, real code: return values, strings, regexes, chained calls, swapped
arguments, indexes and slices, and operators written without spaces.

Why: on a real Node build a one-line slugify module gave Factory a single possible break, and that break
stopped the file from loading, so no honest goal could pass. These tests use that exact module and a short
Python function, real `node --test` and `python3 -m unittest` checks run as real processes, a real
`node --check` on every break, and real regex compiles in Python and in node. The one stand-in is the small
result reader in v3_breaks_support (python_check, node_check), standing in for the clean runner.

Also: a goal whose files give fewer than 3 breaks is "couldn't tell" with a plain reason that says what to
do, and `factory contracts check` warns about it at plan time (real projects, real commands).
"""

import json
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests_v2 import v3_breaks_support as support

import mutate  # noqa: E402

SLUGIFY_JS = ("export function slugify(s){ return s.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-')"
              ".replace(/^-+|-+$/g, ''); }\n")

SLUGIFY_STRONG = '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { slugify } from '../src/slugify.mjs';

test('words become a lower-case slug', () => {
  assert.equal(slugify('Hello World'), 'hello-world');
  assert.equal(slugify('a b c'), 'a-b-c');
  assert.equal(slugify('Rock & Roll'), 'rock-roll');
  assert.equal(slugify('x'), 'x');
  assert.equal(slugify('A1'), 'a1');
});

test('separators at the ends are dropped', () => {
  assert.equal(slugify('  --Hello, World!--  '), 'hello-world');
  assert.equal(slugify('-a-'), 'a');
  assert.equal(slugify('!a'), 'a');
  assert.equal(slugify('a!'), 'a');
  assert.equal(slugify('!!!'), '');
});
'''

SLUGIFY_WEAK = '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { slugify } from '../src/slugify.mjs';

test('gives a string', () => {
  assert.equal(typeof slugify('Hello World'), 'string');
});
'''

PY_SLUG = '''import re


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
'''

PY_SLUG_STRONG = '''import unittest

from slug import slugify


class Strong(unittest.TestCase):
    def test_words(self):
        self.assertEqual(slugify("Hello World"), "hello-world")
        self.assertEqual(slugify("a  b"), "a-b")
        self.assertEqual(slugify("A1"), "a1")

    def test_ends(self):
        self.assertEqual(slugify("  --Hello, World!--  "), "hello-world")
        self.assertEqual(slugify("!a!"), "a")
        self.assertEqual(slugify("x"), "x")


if __name__ == "__main__":
    unittest.main()
'''

PY_SLUG_WEAK = '''import unittest

from slug import slugify


class Weak(unittest.TestCase):
    def test_gives_text(self):
        self.assertIsInstance(slugify("Hello World"), str)


if __name__ == "__main__":
    unittest.main()
'''

_JS_REGEX = re.compile(r"(?<![\w)\]])/((?:\\.|\[(?:\\.|[^\]])*\]|[^/\\\n\[])+)/([a-z]*)")


def _write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _dedent(text):
    return textwrap.dedent(text).lstrip("\n")


def _mutated_text(root, m):
    lines = (Path(root) / m["file"]).read_text(encoding="utf-8").split("\n")
    lines[m["line"] - 1:m["line"]] = m["after"].split("\n")
    return "\n".join(lines)


def _js_regexes(line):
    return [(body, flags) for body, flags in _JS_REGEX.findall(line)]


def _node_regexes_compile(pairs):
    """True for each (body, flags) node can compile, by a real node process."""
    script = ("const pairs = JSON.parse(process.argv[1]); const out = pairs.map(([b, f]) => { try { "
              "new RegExp(b, f); return true; } catch (e) { return false; } }); console.log(JSON.stringify(out));")
    done = subprocess.run([support.NODE, "-e", script, json.dumps(pairs)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
    return json.loads(done.stdout)


def _write_slug_js(root, test_text):
    _write(root, "src/slugify.mjs", SLUGIFY_JS)
    _write(root, "test/slugify.test.mjs", test_text)
    _write(root, "package.json", '{"name": "slug", "type": "module", "private": true}\n')
    return Path(root)


def _write_slug_py(root, test_text):
    _write(root, "slug.py", PY_SLUG)
    _write(root, "tests/__init__.py", "")
    _write(root, "tests/test_slug.py", test_text)
    return Path(root)


@unittest.skipUnless(support.NODE, "node is not installed on this computer, so the JavaScript check cannot run")
class SlugifyJavaScript(unittest.TestCase):
    """The exact module from the report: at least 5 valid breaks, the strong check passes the rule, the weak
    one is missed, no break stops the file loading beyond one, and every regex break is a valid regex."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-d-slug-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _check(self):
        return support.node_check("test/slugify.test.mjs", "src/slugify.mjs")

    def test_many_breaks_and_all_of_them_load(self):
        root = _write_slug_js(self.tmp / "loads", SLUGIFY_STRONG)
        found = mutate.generate(["src/slugify.mjs", "test"], root, seed="all", limit=None)
        self.assertGreaterEqual(len(found), 5, [m["description"] for m in found])
        kinds = {m["operator"] for m in found}
        for kind in ("return-value", "string", "regex", "chain-call"):
            self.assertIn(kind, kinds)
        not_loading = []
        for m in found:
            self.assertEqual(m["file"], "src/slugify.mjs")
            path = _write(self.tmp / "each", "m.mjs", _mutated_text(root, m))
            done = subprocess.run([support.NODE, "--check", str(path)], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            if done.returncode != 0:
                not_loading.append(m["description"])
        self.assertLessEqual(len(not_loading), 1, not_loading)
        print("\n[small code] slugify.mjs: %d possible breaks (%s); %d stop the file loading"
              % (len(found), ", ".join(sorted(kinds)), len(not_loading)))

    def test_regex_breaks_stay_valid_in_node_and_python(self):
        root = _write_slug_js(self.tmp / "re", SLUGIFY_STRONG)
        found = [m for m in mutate.generate(["src/slugify.mjs"], root, seed="all", limit=None)
                 if m["operator"] == "regex"]
        self.assertGreaterEqual(len(found), 4, [m["description"] for m in found])
        pairs = []
        for m in found:
            got = _js_regexes(m["after"])
            self.assertEqual(len(got), 2, m["after"])
            self.assertNotEqual(got, _js_regexes(m["before"]), m["description"])
            pairs.extend([list(p) for p in got])
            for body, _flags in got:
                re.compile(body)
        self.assertTrue(all(_node_regexes_compile(pairs)), pairs)

    def test_strong_check_catches_and_weak_check_is_missed(self):
        numbers = []
        for name, test_text, want in (("strong", SLUGIFY_STRONG, "caught"), ("weak", SLUGIFY_WEAK, "missed")):
            for seed, limit in (("all", None), ("gate-1", 8), ("gate-2", 8)):
                root = _write_slug_js(self.tmp / ("%s-%s" % (name, seed)), test_text)
                before = support.snapshot(root)
                report = mutate.run_breaks(["src/slugify.mjs", "test"], root, self._check(), seed=seed, limit=limit)
                self.assertEqual(support.snapshot(root), before, "the owner's folder must not change")
                self.assertEqual(report["baseline"]["result"], "pass")
                self.assertEqual(report["control"]["result"], "pass")
                b = report["badge"]
                self.assertEqual(b["status"], want, b["message"])
                self.assertGreaterEqual(b["valid"], 5 if limit is None else 3, b["message"])
                self.assertLessEqual(b["discarded"], 1, b["discarded_why"])
                if want == "caught":
                    self.assertGreaterEqual(b["caught"], 0.8 * b["valid"])
                if limit is None:
                    numbers.append("%s check: caught %d of %d valid, %d thrown out"
                                   % (name, b["caught"], b["valid"], b["discarded"]))
        print("\n[small code] slugify.mjs, every break: " + "; ".join(numbers))


class ShortPythonFunction(unittest.TestCase):
    """The same for a short Python function with a regex string, string literals and chained calls."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-d-pyslug-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_breaks_are_many_and_valid(self):
        root = _write_slug_py(self.tmp / "valid", PY_SLUG_STRONG)
        found = mutate.generate(["slug.py", "tests"], root, seed="all", limit=None)
        self.assertGreaterEqual(len(found), 5, [m["description"] for m in found])
        for m in found:
            self.assertEqual(m["file"], "slug.py")
            compile(_mutated_text(root, m), "slug.py", "exec")
        regexes = [m for m in found if m["operator"] == "regex"]
        self.assertTrue(regexes)
        for m in regexes:
            body = re.search(r'r"([^"]*)"', m["after"]).group(1)
            self.assertNotEqual(body, "[^a-z0-9]+")
            re.compile(body)
        self.assertNotIn("import", " ".join(m["after"] for m in found if m["line"] == 1))

    def test_strong_check_catches_and_weak_check_is_missed(self):
        numbers = []
        for name, test_text, want in (("strong", PY_SLUG_STRONG, "caught"), ("weak", PY_SLUG_WEAK, "missed")):
            for seed, limit in (("all", None), ("gate-1", 8)):
                root = _write_slug_py(self.tmp / ("%s-%s" % (name, seed)), test_text)
                report = mutate.run_breaks(["slug.py"], root, support.python_check("tests.test_slug", ("slug.py",)),
                                           seed=seed, limit=limit)
                self.assertEqual(report["baseline"]["result"], "pass")
                b = report["badge"]
                self.assertEqual(b["status"], want, b["message"])
                self.assertGreaterEqual(b["valid"], 5, b["message"])
                self.assertLessEqual(b["discarded"], 1, b["discarded_why"])
                if want == "caught":
                    self.assertGreaterEqual(b["caught"], 0.8 * b["valid"])
                if limit is None:
                    numbers.append("%s check: caught %d of %d valid, %d thrown out"
                                   % (name, b["caught"], b["valid"], b["discarded"]))
        print("\n[small code] slug.py, every break: " + "; ".join(numbers))


class StringsThatMustStay(unittest.TestCase):
    """Import and module paths, lookup keys, object keys, log and error messages are never changed."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-d-keep-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _text_breaks(self, rel):
        return [m for m in mutate.generate([rel], self.root, seed="all", limit=None)
                if m["operator"] in ("string", "regex")]

    def _assert_kept(self, breaks, protected, changed):
        for m in breaks:
            for text in protected:
                if text in m["before"]:
                    self.assertIn(text, m["after"], "%s changed %s" % (m["description"], text))
        afters = {m["line"] for m in breaks}
        for line in changed:
            self.assertIn(line, afters, "a plain value string on line %d should be changed" % line)

    def test_python(self):
        _write(self.root, "keep.py", _dedent('''
            """A docstring is not a value."""
            import logging
            from os import path as ospath

            log = logging.getLogger("keep")
            SETTINGS = {"mode": "fast", "name": "box"}
            helper = __import__("json")


            def describe(item, options):
                mode = item["mode"]
                name = options.get("name", "nobody")
                size = getattr(item, "size", 0)
                if "colour" in options:
                    log.info("has a colour %s", name)
                print("checking", name)
                if not mode:
                    raise ValueError("no mode given")
                with open(ospath.join("a", "b"), "r", encoding="utf-8") as handle:
                    handle.read()
                sep = "-"
                return sep.join([mode, name])
            '''))
        breaks = self._text_breaks("keep.py")
        self._assert_kept(breaks, ['"keep"', '"mode"', '"name"', '"json"', '"size"', '"colour"',
                                   '"has a colour %s"', '"checking"', '"no mode given"', '"utf-8"',
                                   '"""A docstring is not a value."""'], changed=[21])
        self.assertNotIn(1, {m["line"] for m in breaks})
        values = {m["line"] for m in breaks}
        self.assertIn(6, values, "the values in a dict literal are plain values")
        self.assertIn(12, values, "a default value is a plain value")

    def test_javascript(self):
        _write(self.root, "keep.mjs", _dedent('''
            'use strict';
            import fs from "node:fs";
            import { join } from './paths.mjs';
            export * from "./more.mjs";
            const extra = require("./extra.cjs");
            const later = () => import("./later.mjs");
            const table = { "key": "value", other: 'shown' };

            export function label(item, map) {
              const kind = item["kind"];
              const size = map.get("size");
              console.log("label for", kind);
              if (!kind) {
                throw new Error("no kind");
              }
              const el = document.querySelector("#main");
              return kind + ":" + size;
            }
            '''))
        breaks = self._text_breaks("keep.mjs")
        self._assert_kept(breaks, ["'use strict'", '"node:fs"', "'./paths.mjs'", '"./more.mjs"', '"./extra.cjs"',
                                   '"./later.mjs"', '"key"', '"kind"', '"size"', '"label for"', '"no kind"',
                                   '"#main"'], changed=[7, 17])

    def test_go_ruby_java(self):
        _write(self.root, "keep.go", _dedent('''
            package keep

            import (
            \t"fmt"
            \t"os"
            )

            type Item struct {
            \tName string `json:"name"`
            }

            func Label(m map[string]string) string {
            \thome := os.Getenv("HOME")
            \tkind := m["kind"]
            \tif kind == "" {
            \t\treturn fmt.Sprintf("%s-%s", home, "none")
            \t}
            \treturn kind + ":" + home
            }
            '''))
        _write(self.root, "keep.rb", _dedent('''
            require "json"
            require_relative "helpers"

            def label(h)
              kind = h["kind"]
              size = h.fetch("size")
              opts = { "mode" => "fast" }
              puts "label"
              kind + ":" + size.to_s
            end
            '''))
        _write(self.root, "Keep.java", _dedent('''
            import java.util.Map;

            class Keep {
                static String label(Map<String, String> m) {
                    String kind = m.get("kind");
                    System.out.println("label");
                    return kind + ":" + m.getOrDefault("size", "0");
                }
            }
            '''))
        go = self._text_breaks("keep.go")
        self._assert_kept(go, ['"fmt"', '"os"', '`json:"name"`', '"HOME"', '"kind"'], changed=[16, 18])
        self.assertEqual([m for m in go if m["line"] in (4, 5, 9)], [])
        rb = self._text_breaks("keep.rb")
        self._assert_kept(rb, ['"json"', '"helpers"', '"kind"', '"size"', '"mode"', '"label"'], changed=[7, 9])
        java = self._text_breaks("Keep.java")
        self._assert_kept(java, ['"kind"', '"label"', '"size"'], changed=[7])


class EveryLanguageOperators(unittest.TestCase):
    """The new kinds of break in each language, and the cases they must leave alone."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-d-ops-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _pairs(self, rel, text):
        _write(self.root, rel, _dedent(text))
        got = mutate.generate([rel], self.root, seed="all", limit=None)
        return got, {(m["operator"], m["after"]) for m in got}

    def test_python(self):
        got, pairs = self._pairs("p.py", '''
            def pick(items, i, n):
                first = items[i]
                part = items[:n]
                rest = items[i:]
                total = n*2+i
                if i<n:
                    return items.copy().pop()
                return divmod(i, n)
            ''')
        for expected in [
            ("index", "    first = items[i + 1]"),
            ("slice", "    part = items[1:n]"),
            ("slice", "    part = items[:n + 1]"),
            ("slice", "    rest = items[i + 1:]"),
            ("arithmetic", "    total = n/2+i"),
            ("arithmetic", "    total = n*2-i"),
            ("comparison", "    if i>=n:"),
            ("chain-call", "        return items.pop()"),
            ("return-value", "        return None"),
            ("argument-swap", "    return divmod(n, i)"),
        ]:
            self.assertIn(expected, pairs, expected)
        self.assertFalse([m for m in got if m["line"] == 1 and m["operator"] == "argument-swap"],
                         "a def line is not a call")

    def test_javascript_and_typescript(self):
        _, pairs = self._pairs("j.js", '''
            const big = (a, b) => a>b;
            function f(xs, i) {
              i++;
              const name = xs.at(i).trim().toUpperCase();
              const k = xs.slice(i, i+2);
              return xs[i]-1;
            }
            ''')
        for expected in [
            ("comparison", "const big = (a, b) => a<=b;"),
            ("chain-call", "  const name = xs.at(i).toUpperCase();"),
            ("chain-call", "  const name = xs.at(i).trim();"),
            ("slice", "  const k = xs.slice(i + 1, i+2);"),
            ("arithmetic", "  const k = xs.slice(i, i-2);"),
            ("index", "  return xs[i + 1]-1;"),
            ("arithmetic", "  return xs[i]+1;"),
            ("return-value", "  return 0;"),
        ]:
            self.assertIn(expected, pairs, expected)
        self.assertFalse([p for p in pairs if p[0] == "arithmetic" and "i--" in p[1]], "increments are left alone")
        got, tpairs = self._pairs("t.ts", '''
            export function g(xs: Array<number>, m: Map<string, number>): string {
              const n = xs.length;
              return m.get("k")!.toFixed(n).trim();
            }
            ''')
        self.assertEqual([m for m in got if m["line"] == 1], [], "generics are not comparisons")
        self.assertIn(("return-value", '  return "";'), tpairs)
        self.assertIn(("chain-call", '  return m.get("k")!.toFixed(n);'), tpairs)

    def test_go_java_ruby_return_values(self):
        _, go = self._pairs("g.go", '''
            package g

            func Name(n int) (string, error) {
            \treturn "n", nil
            }

            func Count(xs []int) int {
            \treturn len(xs)
            }

            func Ok(a, b int) bool {
            \treturn a<b
            }
            ''')
        self.assertIn(("return-value", '\treturn "", nil'), go)
        self.assertIn(("return-value", "\treturn 0"), go)
        self.assertIn(("return-value", "\treturn false"), go)
        self.assertIn(("comparison", "\treturn a>=b"), go)
        _, java = self._pairs("J.java", '''
            import java.util.List;

            class J {
                static List<String> names(List<String> xs) {
                    return xs.subList(0, 2);
                }

                static String first(String s) {
                    return s.trim().toLowerCase();
                }

                static int count(int[] xs, int i) {
                    return xs[i];
                }
            }
            ''')
        self.assertIn(("return-value", "        return null;"), java)
        self.assertIn(("return-value", '        return "";'), java)
        self.assertIn(("return-value", "        return 0;"), java)
        self.assertIn(("chain-call", "        return s.toLowerCase();"), java)
        self.assertIn(("index", "        return xs[i + 1];"), java)
        self.assertIn(("argument-swap", "        return xs.subList(2, 0);"), java)
        _, rb = self._pairs("r.rb", '''
            def tag(s)
              return s.strip.downcase if s
              ""
            end
            ''')
        self.assertIn(("chain-call", "  return s.downcase if s"), rb)
        self.assertIn(("return-value", '  return "" if s'), rb)

    def test_comments_are_never_changed(self):
        got, _ = self._pairs("c.js", '''
            // return a.trim().toLowerCase().replace(/x+/g, "-");
            /* items[i] and f(a, b) and a<b */
            export const x = 1;
            ''')
        self.assertEqual([m for m in got if m["line"] in (1, 2)], [])

    def test_same_seed_same_breaks(self):
        _write(self.root, "src/slugify.mjs", SLUGIFY_JS)
        _write(self.root, "slug.py", PY_SLUG)
        files = ["src/slugify.mjs", "slug.py"]
        first = mutate.generate(files, self.root, seed="run-7", limit=8)
        self.assertEqual(first, mutate.generate(files, self.root, seed="run-7", limit=8))
        self.assertEqual(len(first), 8)
        self.assertEqual({m["file"] for m in first}, set(files), "spread across files")
        self.assertGreaterEqual(len({m["operator"] for m in first}), 4, "spread across kinds")
        others = [mutate.generate(files, self.root, seed="run-%d" % n, limit=8) for n in range(5)]
        self.assertTrue(any(o != first for o in others))


class TooSmallToTest(unittest.TestCase):
    """A goal whose files give fewer than 3 breaks: couldn't tell, with what to do, at plan time and at the gate."""

    TINY = "def final_price(amount, member):\n    return amount\n"
    TINY_TEST = '''import unittest

from price import final_price


class PriceTest(unittest.TestCase):
    def test_G1_1_the_amount_comes_back(self):
        self.assertEqual(final_price(50, True), 50)
'''

    def test_contracts_check_warns_when_the_files_are_too_small(self):
        from tests_v2 import v3b_support as sup
        project = sup.Project("fx-d-small-", pieces=("price",))
        self.addCleanup(project.close)
        data = json.loads((project.repo / "plan" / "CONTRACTS.json").read_text())
        data["contracts"][0]["subject"]["files"] = ["price.py"]
        (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data))
        quiet = project.factory("contracts", "check")
        self.assertEqual(quiet.returncode, 0, quiet.stderr)
        self.assertNotIn("too small", quiet.stdout, "no warning before the files exist")
        (project.repo / "price.py").write_text(self.TINY)
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("G1.1", done.stdout)
        self.assertIn("too small for Factory to test the check", done.stdout)
        self.assertIn("add the goal's other files to subject.files, or waive the break check for this goal "
                      "with a reason", done.stdout)
        as_json = json.loads(project.factory("contracts", "check", "--json").stdout.splitlines()[0])
        self.assertTrue(any("too small" in w for w in as_json["warnings"]), as_json)
        (project.repo / "price.py").write_text(sup.PRICE_GOOD)
        again = project.factory("contracts", "check")
        self.assertNotIn("too small", again.stdout)
        data["contracts"][0]["faults"]["code_break"] = "n/a"
        (project.repo / "price.py").write_text(self.TINY)
        (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data))
        waived = project.factory("contracts", "check")
        self.assertNotIn("too small", waived.stdout, "no warning when the break check is waived")

    def test_the_gate_says_the_code_is_too_small(self):
        from tests_v2 import v3b_support as sup
        project = sup.Project("fx-d-small-", pieces=("price",), price_test=self.TINY_TEST)
        self.addCleanup(project.close)
        (project.fixture / "maker" / "Price" / "price.py").write_text(self.TINY)
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        result = project.kind("goal_result", goal="G1.1")[-1]
        self.assertEqual(result["result"], "couldnt_tell", result)
        self.assertNotIn("Caught Factory's code changes", result["badges"])
        words = " ".join(result["reasons"]) + " " + result.get("reason_plain", "")
        self.assertIn("the code for this goal is too small for Factory to test the check: add the goal's other "
                      "files to subject.files, or waive the break check for this goal with a reason", words)


if __name__ == "__main__":
    unittest.main()
