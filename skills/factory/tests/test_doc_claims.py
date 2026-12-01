"""Issue 3: the docs may only claim what a test proves.

README, SKILL, PROCESS and REFERENCE label every rule `[enforced by code]` or `[on trust]`. The
rule list (rules.json) maps each labelled sentence to a rule. This check fails when a labelled
sentence has no rule, when it claims an on-trust rule as enforced, when a line states a rule with
no label, when an enforced rule names a test that does not exist or is always skipped, and when an
on-trust rule is missing from Known limits in REFERENCE.md.
"""

import importlib
import json
import re
import sys
import unittest
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = KIT_DIR / "scripts"


def rules_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.import_module("rules")


def docs():
    return {name: (KIT_DIR / name).read_text(encoding="utf-8") for name in rules_module().DOCS}


def find_test(name):
    """(module name, class, method name or None) for a test named in rules.json, or None."""
    pattern = re.compile(r"^\s*(def|class)\s+%s\s*\(" % re.escape(name), re.M)
    for folder in ("tests", "tests_v2"):
        for path in sorted((KIT_DIR / folder).glob("test_*.py")):
            source = path.read_text(encoding="utf-8", errors="replace")
            match = pattern.search(source)
            if not match:
                continue
            always_skipped = bool(re.search(r"@unittest\.skip\([^)]*\)\s*\n\s*def\s+%s\s*\(" % re.escape(name), source))
            module = importlib.import_module("%s.%s" % (folder, path.stem))
            if match.group(1) == "class":
                return module, getattr(module, name, None), None, always_skipped
            for value in vars(module).values():
                if isinstance(value, type) and issubclass(value, unittest.TestCase) and name in vars(value):
                    return module, value, name, always_skipped
            return module, None, name, always_skipped
    return None


class DocClaims(unittest.TestCase):
    def test_the_docs_pass_the_doc_check(self):
        """Every labelled sentence in the four docs is backed by the rule list, with no problem left."""
        problems = rules_module().check_docs()
        self.assertEqual(problems, [], "\n".join(problems))

    def test_every_enforced_rule_names_tests_that_load_and_are_not_always_skipped(self):
        """An enforced rule names tests the test runner really collects; at least one of them is not skipped."""
        data = rules_module().load(KIT_DIR / "rules.json")
        loader = unittest.TestLoader()
        for rule in data["rules"]:
            if rule["status"] != "enforced":
                continue
            runnable = 0
            for name in rule["tests"]:
                with self.subTest(rule=rule["id"], test=name):
                    found = find_test(name)
                    self.assertIsNotNone(found, "rule %s names a test that does not exist: %s" % (rule["id"], name))
                    _module, case, method, always_skipped = found
                    self.assertTrue(isinstance(case, type) and issubclass(case, unittest.TestCase),
                                    "rule %s names %s, which is not in a test class" % (rule["id"], name))
                    if method is not None:
                        self.assertIn(method, loader.getTestCaseNames(case))
                    else:
                        self.assertTrue(loader.getTestCaseNames(case), "the test class %s has no tests" % name)
                    if not always_skipped:
                        runnable += 1
            self.assertGreater(runnable, 0, "every test of rule %s is always skipped" % rule["id"])

    def test_doc_check_names_a_sentence_that_claims_an_on_trust_rule_as_enforced(self):
        """Issue 3 test: add a sentence that claims an on-trust rule as enforced; the check fails and names it."""
        rules = rules_module()
        texts = docs()
        sentence = "Maker and checker are never the same session."
        texts["README.md"] += "\n%s [enforced by code]\n" % sentence
        problems = rules.check_docs(texts=texts)
        self.assertEqual(len(problems), 1, "\n".join(problems))
        self.assertIn("claims an on-trust rule (maker-checker-apart) as enforced by code", problems[0])
        self.assertIn(sentence, problems[0])
        self.assertIn("README.md line", problems[0])

        texts = docs()
        texts["SKILL.md"] += "\nThe kit encrypts every log line before it is written. [enforced by code]\n"
        problems = rules.check_docs(texts=texts)
        self.assertEqual(len(problems), 1, "\n".join(problems))
        self.assertIn("no rule in rules.json claims it", problems[0])
        self.assertIn("The kit encrypts every log line before it is written.", problems[0])

        texts = docs()
        texts["PROCESS.md"] += "\nThe reviewer always comes from a different company than the maker.\n"
        problems = rules.check_docs(texts=texts)
        self.assertEqual(len(problems), 1, "\n".join(problems))
        self.assertIn("states a rule with no [enforced by code] or [on trust] label", problems[0])

        texts = docs()
        texts["REFERENCE.md"] = texts["REFERENCE.md"].replace(
            "7. A wait timer runs whenever an agent runs.\n", "")
        problems = rules.check_docs(texts=texts)
        self.assertTrue(any("on-trust rule wait-timer is not listed under Known limits" in p for p in problems),
                        "\n".join(problems))

        data = json.loads((KIT_DIR / "rules.json").read_text())
        for rule in data["rules"]:
            if rule["id"] == "release-needs-yes":
                rule["tests"] = ["test_release_is_safe_because_we_said_so"]
        problems = rules.check_docs(data=data)
        self.assertEqual(problems, ["rules.json: rule release-needs-yes names a test that does not exist: "
                                    "test_release_is_safe_because_we_said_so"])

    def test_the_readme_locked_tests_sentence_is_backed_by_the_hand_lock_tests(self):
        """Issue 16 done-when: the README's locked-tests sentence is backed by the lock tests of both paths."""
        data = rules_module().load(KIT_DIR / "rules.json")
        rule = next(r for r in data["rules"] if r["id"] == "locked-tests")
        self.assertEqual(rule["status"], "enforced")
        self.assertIn("If a builder changes or deletes one, that part stops.", rule["claims"])
        for name in ("test_hand_lock_one_changed_byte_stops_tests_fast_before_anything_runs",
                     "test_G4_1_changed_or_missing_locked_test_stops_before_any_agent"):
            self.assertIn(name, rule["tests"])
        readme = (KIT_DIR / "README.md").read_text()
        self.assertIn("If a builder changes or deletes one, that part stops. [enforced by code]", readme)


if __name__ == "__main__":
    unittest.main()
