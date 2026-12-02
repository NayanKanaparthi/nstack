"""Shared helpers for the Phase A3 break (mutation) tests: small real projects and real check runners.

Nothing here imitates mutate.py. The projects are real source files written to temporary folders, and
the checks are the projects' real test commands (python3 -m unittest, node --test) run as real processes.

One stand-in, named on purpose: `python_check` and `node_check` turn a finished test run into
pass / fail / couldn't tell. In Factory that is the clean runner's job (Phase A1, scripts/runner.py,
built in parallel). These adapters follow the same rules as SPEC section 2 (an assertion failure is a
fail; errors only, zero tests, skipped tests or a time limit are "couldn't tell") so the mutation code
can be tested now against real check results.
"""

import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = KIT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

PYTHON = sys.executable
NODE = shutil.which("node")

# ---------------------------------------------------------------------------
# a tiny Python project
# ---------------------------------------------------------------------------

PY_PRICING = '''"""Small pricing helpers. Words here like a == b and 1 + 2 are not code."""

TAX_PERCENT = 8


def clamp(value, low, high):
    # keep value inside [low, high]; a comment with x < y and True or 0
    if value < low:
        return low
    if value > high:
        return high
    return value


def is_adult(age):
    return age >= 18


def total(prices, member):
    subtotal = 0
    for price in prices:
        subtotal += price
    if member and subtotal > 100:
        subtotal = subtotal - 10
    return subtotal + subtotal * TAX_PERCENT // 100


def label(count):
    note = "items: a == b and 1 + 2 or True"
    if count == 1:
        return "one item"
    return "%d items" % count
'''

PY_STRONG_TEST = '''import unittest

import pricing


class Strong(unittest.TestCase):
    def test_clamp(self):
        self.assertEqual(pricing.clamp(5, 0, 10), 5)
        self.assertEqual(pricing.clamp(-1, 0, 10), 0)
        self.assertEqual(pricing.clamp(0, 0, 10), 0)
        self.assertEqual(pricing.clamp(10, 0, 10), 10)
        self.assertEqual(pricing.clamp(11, 0, 10), 10)

    def test_is_adult(self):
        self.assertFalse(pricing.is_adult(17))
        self.assertTrue(pricing.is_adult(18))
        self.assertTrue(pricing.is_adult(19))

    def test_total(self):
        self.assertEqual(pricing.total([50], False), 54)
        self.assertEqual(pricing.total([50], True), 54)
        self.assertEqual(pricing.total([60, 50], False), 118)
        self.assertEqual(pricing.total([60, 50], True), 108)
        self.assertEqual(pricing.total([101], True), 98)
        self.assertEqual(pricing.total([100], True), 108)
        self.assertEqual(pricing.total([], True), 0)

    def test_label(self):
        self.assertEqual(pricing.label(1), "one item")
        self.assertEqual(pricing.label(2), "2 items")
        self.assertEqual(pricing.label(0), "0 items")


if __name__ == "__main__":
    unittest.main()
'''

PY_WEAK_TEST = '''import unittest

import pricing


class Weak(unittest.TestCase):
    def test_returns_something(self):
        self.assertIsNotNone(pricing.clamp(5, 0, 10))
        self.assertIsNotNone(pricing.is_adult(30))
        self.assertIsNotNone(pricing.total([50], False))
        self.assertIsNotNone(pricing.label(2))


if __name__ == "__main__":
    unittest.main()
'''

PY_OTHER = '''def untouched(a, b):
    if a == b:
        return a + b
    return a - b
'''


def write_python_project(root, test_text):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "pricing.py").write_text(PY_PRICING, encoding="utf-8")
    (root / "other.py").write_text(PY_OTHER, encoding="utf-8")
    tests = root / "tests"
    tests.mkdir(exist_ok=True)
    (tests / "__init__.py").write_text("", encoding="utf-8")
    (tests / "test_pricing.py").write_text(test_text, encoding="utf-8")
    return root


def _check_env(extra=None):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTHONPATH", None)
    if extra:
        env.update(extra)
    return env


def parse_unittest(stderr, returncode):
    """pass / fail / couldnt_tell from python -m unittest output, by the SPEC section 2 rules."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    ran = re.search(r"^Ran (\d+) tests?", stderr, re.M)
    if not ran or int(ran.group(1)) == 0:
        return "couldnt_tell", "no tests ran"
    if last.startswith("OK"):
        if "skipped" in last or "expected failures" in last:
            return "couldnt_tell", "a test was skipped"
        return ("pass", "all tests passed") if returncode == 0 else ("couldnt_tell", "odd exit")
    failures = re.search(r"failures=(\d+)", last)
    errors = re.search(r"errors=(\d+)", last)
    if failures and int(failures.group(1)) > 0:
        return "fail", "an assertion failed"
    if errors and int(errors.group(1)) > 0:
        return "couldnt_tell", "errors only (exceptions, not assertions)"
    return "couldnt_tell", "unreadable result"


def python_check(test_module, build_files=("pricing.py",), timeout=60):
    """A real check: compile the owned files (the build), then run the real unittest module."""

    def run(copy):
        copy = str(copy)
        build = subprocess.run([PYTHON, "-m", "py_compile"] + list(build_files), cwd=copy, env=_check_env(),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                               timeout=timeout)
        if build.returncode != 0:
            return {"build_ok": False, "ready_ok": None, "result": "couldnt_tell", "note": "build failed"}
        try:
            proc = subprocess.run([PYTHON, "-m", "unittest", test_module], cwd=copy, env=_check_env(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"build_ok": True, "ready_ok": None, "result": "couldnt_tell", "note": "time limit"}
        result, note = parse_unittest(proc.stderr, proc.returncode)
        return {"build_ok": True, "ready_ok": None, "result": result, "note": note}

    return run


# ---------------------------------------------------------------------------
# a tiny JavaScript project (node:test)
# ---------------------------------------------------------------------------

JS_CART = '''// Cart helpers. A comment with a === b && c || true is not code.
export const FREE_SHIPPING_AT = 50;

export function shipping(subtotal, express) {
  if (subtotal >= FREE_SHIPPING_AT && !express) {
    return 0;
  }
  const base = express ? 15 : 5;
  return base;
}

export function addItem(cart, item) {
  const next = cart.slice();
  next.push(item);
  return next;
}

export function count(cart) {
  let n = 0;
  for (const item of cart) {
    n += item.qty;
  }
  return n;
}

export function greet(name) {
  const text = `hello ${name} a === b && 1 + 2`;
  if (name === "") {
    return "hello";
  }
  return text.split(" ").slice(0, 2).join(" ");
}
'''

JS_STRONG_TEST = '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { shipping, addItem, count, greet, FREE_SHIPPING_AT } from '../src/cart.mjs';

test('shipping', () => {
  assert.equal(FREE_SHIPPING_AT, 50);
  assert.equal(shipping(49, false), 5);
  assert.equal(shipping(50, false), 0);
  assert.equal(shipping(80, false), 0);
  assert.equal(shipping(80, true), 15);
  assert.equal(shipping(10, true), 15);
});

test('addItem and count', () => {
  const cart = [{ qty: 2 }];
  const next = addItem(cart, { qty: 3 });
  assert.equal(cart.length, 1);
  assert.equal(next.length, 2);
  assert.equal(count(next), 5);
  assert.equal(count([]), 0);
});

test('greet', () => {
  assert.equal(greet(""), "hello");
  assert.equal(greet("ana"), "hello ana");
});
'''

JS_WEAK_TEST = '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { shipping, addItem, count, greet } from '../src/cart.mjs';

test('returns something', () => {
  assert.notEqual(shipping(10, false), undefined);
  assert.ok(Array.isArray(addItem([], { qty: 1 })));
  assert.notEqual(count([]), undefined);
  assert.notEqual(greet("x"), undefined);
});
'''


def write_js_project(root, test_text):
    root = Path(root)
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "test").mkdir(parents=True, exist_ok=True)
    (root / "src" / "cart.mjs").write_text(JS_CART, encoding="utf-8")
    (root / "test" / "cart.test.mjs").write_text(test_text, encoding="utf-8")
    (root / "package.json").write_text('{"name": "cart", "type": "module", "private": true}\n', encoding="utf-8")
    return root


def parse_junit(path):
    """pass / fail / couldnt_tell from a node:test JUnit report by the SPEC section 2 rules."""
    try:
        tree = ET.parse(str(path))
    except (OSError, ET.ParseError):
        return "couldnt_tell", "report missing or unreadable"
    cases = list(tree.getroot().iter("testcase"))
    if not cases:
        return "couldnt_tell", "zero tests"
    assertions = errors = skipped = 0
    for case in cases:
        if case.find("skipped") is not None:
            skipped += 1
        for failure in list(case.findall("failure")) + list(case.findall("error")):
            text = (failure.get("message") or "") + (failure.text or "")
            if "AssertionError" in text or "ERR_ASSERTION" in text:
                assertions += 1
            else:
                errors += 1
    if skipped:
        return "couldnt_tell", "a test was skipped"
    if assertions:
        return "fail", "an assertion failed"
    if errors:
        return "couldnt_tell", "errors only (exceptions, not assertions)"
    return "pass", "all tests passed"


def node_check(test_file="test/cart.test.mjs", source="src/cart.mjs", timeout=60):
    """A real check: node --check on the source (the build), then node --test with a JUnit report."""

    def run(copy):
        copy = Path(copy)
        build = subprocess.run([NODE, "--check", source], cwd=str(copy), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
        if build.returncode != 0:
            return {"build_ok": False, "ready_ok": None, "result": "couldnt_tell", "note": "build failed"}
        report = copy / ".factory-results.xml"
        try:
            subprocess.run([NODE, "--test", "--test-reporter=junit", "--test-reporter-destination=" + str(report),
                            test_file], cwd=str(copy), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"build_ok": True, "ready_ok": None, "result": "couldnt_tell", "note": "time limit"}
        result, note = parse_junit(report)
        return {"build_ok": True, "ready_ok": None, "result": result, "note": note}

    return run


def snapshot(root):
    """Every file under root with its bytes, for proving a folder was not changed."""
    root = Path(root)
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}
