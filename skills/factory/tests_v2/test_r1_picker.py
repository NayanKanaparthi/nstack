"""Acceptance tests for the role model picker."""

import importlib.util
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
ROLES_FILE = TESTS_DIR.parent / "scripts" / "roles.py"


def load_roles_module():
    spec = importlib.util.spec_from_file_location("r1_roles_under_test", str(ROLES_FILE))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def model(name, level, company="Inside Co", runner="fixture"):
    return {
        "name": name,
        "runner": runner,
        "company": company,
        "level": level,
        "free": False,
        "keeps_data": False,
    }


def candidate(name, runner="fixture"):
    return {"runner": runner, "model": name}


class ModelPickerTests(unittest.TestCase):
    def resolve(self, config, role, answers, builder_failures=0):
        roles = load_roles_module()
        self.assertTrue(
            callable(getattr(roles, "resolve_role", None)),
            "roles.py must expose resolve_role(config, role, probe, builder_failures=0)",
        )
        probed = []

        def probe(runner, model_name):
            probed.append((runner, model_name))
            return answers.get(model_name, False)

        picked = roles.resolve_role(
            config, role, probe, builder_failures=builder_failures)
        self.assertIsInstance(picked, dict)
        self.assertIn("runner", picked)
        self.assertIn("model", picked)
        return picked, probed

    def test_G3_5_each_role_gets_the_highest_level_candidate_that_answers(self):
        """G3.5: each role gets the most capable configured model that answers."""
        config = {
            "roles": {
                "planner": {
                    "runner": "fixture", "model": "planner-top",
                    "fallback": [
                        candidate("planner-low"),
                        candidate("planner-best-answer"),
                        candidate("planner-middle"),
                    ],
                },
                "summaries": {
                    "runner": "fixture", "model": "summary-best-answer",
                    "fallback": [candidate("summary-low")],
                },
            },
            "models": [
                model("planner-low", 1),
                model("planner-top", 4),
                model("planner-middle", 2),
                model("planner-best-answer", 3),
                model("summary-low", 1),
                model("summary-best-answer", 2),
            ],
        }
        answers = {
            "planner-top": False,
            "planner-low": True,
            "planner-middle": True,
            "planner-best-answer": True,
            "summary-best-answer": True,
            "summary-low": True,
        }

        planner, planner_probes = self.resolve(config, "planner", answers)
        summaries, summary_probes = self.resolve(config, "summaries", answers)

        self.assertEqual(planner["model"], "planner-best-answer", planner_probes)
        self.assertEqual(summaries["model"], "summary-best-answer", summary_probes)

    def test_G3_6_outside_role_never_falls_back_to_the_builders_company(self):
        """G3.6: the outside check stays with another company."""
        config = {
            "roles": {
                "maker": {"runner": "fixture", "model": "builder"},
                "test-writer": {
                    "runner": "outside", "model": "outside-top",
                    "fallback": [
                        candidate("inside-answer"),
                        candidate("outside-answer", runner="outside"),
                    ],
                },
            },
            "models": [
                model("builder", 2, company="Inside Co"),
                model("outside-top", 4, company="Outside Co", runner="outside"),
                model("inside-answer", 3, company="Inside Co"),
                model("outside-answer", 2, company="Outside Co", runner="outside"),
            ],
        }
        answers = {
            "outside-top": False,
            "inside-answer": True,
            "outside-answer": True,
        }

        picked, probed = self.resolve(config, "test-writer", answers)

        self.assertEqual(picked["model"], "outside-answer", probed)
        self.assertEqual(picked.get("company"), "Outside Co")
        self.assertNotIn(("fixture", "inside-answer"), probed)

    def test_G3_8_builder_is_promoted_exactly_one_level_after_two_failures(self):
        """G3.8: a builder that fails twice is moved up one level."""
        config = {
            "roles": {
                "maker": {
                    "runner": "fixture", "model": "builder-level-2",
                    "fallback": [
                        candidate("builder-level-4"),
                        candidate("builder-level-3"),
                        candidate("builder-level-1"),
                    ],
                },
            },
            "models": [
                model("builder-level-1", 1),
                model("builder-level-2", 2),
                model("builder-level-3", 3),
                model("builder-level-4", 4),
            ],
        }
        answers = {entry["name"]: True for entry in config["models"]}

        first, _ = self.resolve(config, "maker", answers, builder_failures=0)
        second, _ = self.resolve(config, "maker", answers, builder_failures=1)
        promoted, probes = self.resolve(config, "maker", answers, builder_failures=2)

        self.assertEqual(first["model"], "builder-level-2")
        self.assertEqual(second["model"], "builder-level-2")
        self.assertEqual(promoted["model"], "builder-level-3", probes)
        self.assertNotEqual(promoted["model"], "builder-level-4")


if __name__ == "__main__":
    unittest.main()
