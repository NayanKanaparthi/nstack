"""Issue 35: an owner instruction cannot grow in scope unseen.

Real processes: the real `factory decide`, `factory decide confirm` (run as from the owner's own terminal),
`factory run --role`, `factory status` and `factory report --for owner`, on a real sealed record. The AI tool is the
stand-in of tests_v2/fakes/x1_usage_agent.py (no model is called).
"""

import json
import subprocess
import unittest

from tests_v2.test_x1_spend import FACTORY, PYTHON, SpendCase

import decide  # noqa: E402  (v3_support put the kit's scripts on the path)

WORDS = "use the cheaper model for builders"


class DecideCase(SpendCase):
    def setUp(self):
        SpendCase.setUp(self)
        self.config["roles"] = {
            "maker": {"runner": "claude", "model": "alternate", "effort": "high"},
            "planner": {"runner": "claude", "model": "alternate", "effort": "medium"},
        }
        self.write_config()

    def decide(self, *args):
        return self.factory("decide", *args)


class ScopeStaysWithTheWords(DecideCase):
    def test_the_cheaper_model_for_builders_does_not_cover_the_planner_and_a_ready_question_is_printed(self):
        done = self.decide(WORDS, "--roles", "maker,planner")
        self.assertNotEqual(done.returncode, 0, "a role the words do not name was accepted")
        self.assertIn("Question for the owner", done.stdout)
        self.assertIn("do not name the planner", done.stdout)
        self.assertIn("factory decide confirm decision-1 --role planner", done.stdout)
        self.assertIn("refused", done.stderr)
        line = self.lines("owner_decision")[-1]
        self.assertEqual(line["words"], WORDS)
        self.assertEqual((line["roles"], line["refused_roles"]), (["maker"], ["planner"]))

    def test_the_role_word_table(self):
        self.assertEqual(decide.roles_named("use the cheaper model for builders"), ["maker"])
        self.assertEqual(decide.roles_named("let the planner think longer"), ["planner"])
        self.assertEqual(decide.roles_named("the plan reviewer may use the small model"), ["plan-reviewer"])
        self.assertEqual(decide.roles_named("save money"), [])
        self.assertEqual(sorted(decide.roles_named("cheaper models for every role")), sorted(decide.ROLE_WORDS))

    def test_a_launch_relying_on_a_decision_is_refused_for_a_role_it_does_not_cover(self):
        self.decide(WORDS, "--roles", "maker,planner")
        refused = self.run_role("planner", "--override-model", "smallest", "--reason", "the owner said so",
                                "--decision", "decision-1")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("does not cover the planner", refused.stderr)
        self.assertIn("Should this also apply to the planner?", refused.stderr)
        self.assertEqual(self.starts(), [])
        allowed = self.run_role("maker", "--override-model", "smallest", "--reason", "cheaper, the owner said so",
                                "--decision", "decision-1")
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        self.assertEqual([s["model"] for s in self.starts()], ["smallest"])

    def test_a_settings_entry_relying_on_a_decision_is_refused_until_the_owner_confirms(self):
        self.decide(WORDS, "--roles", "maker,planner")
        self.config["roles"]["planner"]["decision"] = "decision-1"
        self.write_config()
        refused = self.run_role("planner")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("does not cover the planner", refused.stderr)
        self.assertEqual(self.starts(), [])
        # an agent cannot widen it
        env = dict(self.env, FACTORY_STARTED_BY="drive")
        sneaky = subprocess.run([PYTHON, str(FACTORY), "decide", "confirm", "decision-1", "--role", "planner"],
                                cwd=str(self.project), env=env, capture_output=True, text=True, timeout=120)
        self.assertNotEqual(sneaky.returncode, 0)
        self.assertEqual(self.lines("owner_decision_confirm"), [])
        # the owner can
        confirmed = self.decide("confirm", "decision-1", "--role", "planner")
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        launched = self.run_role("planner")
        self.assertEqual(launched.returncode, 0, launched.stdout + launched.stderr)

    def test_status_and_the_owner_report_echo_what_was_recorded(self):
        self.decide(WORDS, "--roles", "maker,planner")
        status = self.factory("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn('"%s" covers the builder' % WORDS, status.stdout)
        self.assertIn("not covered, waiting for you: the planner", status.stdout)
        data = json.loads(self.factory("status", "--json").stdout)
        self.assertTrue(any(WORDS in text for text in data["owner_decisions"]))
        report = self.factory("report", "--for", "owner")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("What the owner decided, as recorded:", report.stdout)
        self.assertIn('"%s" covers the builder' % WORDS, report.stdout)


if __name__ == "__main__":
    unittest.main()
