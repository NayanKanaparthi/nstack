"""Issue 13: saving usage is the owner's setting, and running out of usage is the owner's question.

Real processes: the real `factory run --role`, the real record, the real `factory gate open` question, the real
owner commands (`factory spend set` and `factory spend answer`, run as from the owner's own terminal) and the real
preflight. The only stand-in is tests_v2/fakes/x1_usage_agent.py playing the AI tool, named claude so the real
preflight probe runs it inside Factory's real sandbox: a model whose name starts with "spent" answers with Claude
Code's usage limit message and exits 1, the others answer normally.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_support

TESTS_DIR = Path(__file__).resolve().parent
FACTORY = TESTS_DIR.parent / "scripts" / "factory.py"
FAKE = TESTS_DIR / "fakes" / "x1_usage_agent.py"
PYTHON = sys.executable
MARK = "a usage question is open for the owner"


class SpendCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="fx-x1-", dir="/tmp")
        self.tmp = Path(self._temporary.name)
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        for folder in (self.state, self.project, self.tmp / "home"):
            folder.mkdir()
        self.capture = self.tmp / "capture.jsonl"
        self.agent = self.tmp / "claude-standin.py"
        shutil.copy(str(FAKE), str(self.agent))
        os.chmod(str(self.agent), 0o755)
        (self.tmp / "X1_CAPTURE").write_text(str(self.capture))
        self.prompt = self.tmp / "prompt.txt"
        self.prompt.write_text("Please build the fixture.\n")
        self.env = dict(os.environ)
        for name in ("FACTORY_STARTED_BY", "FACTORY_ROUND"):
            self.env.pop(name, None)
        self.env.update({"HOME": str(self.tmp / "home"), "FACTORY_HOME": str(self.state), "FACTORY_BUILD": "toy/x1",
                         "FACTORY_OSASCRIPT_BIN": "/usr/bin/true", "PYTHONDONTWRITEBYTECODE": "1"})
        self.build = v3_support.make_build(self.state, self.project, "toy", "x1")
        v3_support.let_stand_ins_write(self.state, self.tmp)
        # the probe's program is the stand-in, never a real AI tool on this computer
        self.env["FACTORY_CLAUDE_BIN"] = str(self.agent)
        self.config = {
            "project": "toy", "plan_dir": ".",
            "roles": {
                "maker": {"runner": "claude", "model": "spent-pro", "effort": "high",
                          "fallback": [{"runner": "claude", "model": "alternate"}]},
                "checker": {"runner": "claude", "model": "spent-pro", "effort": "low"},
            },
            "models": [
                {"name": "spent-pro", "runner": "claude", "company": "Fixture Co", "level": 3, "free": False,
                 "keeps_data": False},
                {"name": "alternate", "runner": "claude", "company": "Fixture Co", "level": 2, "free": False,
                 "keeps_data": False},
                {"name": "smallest", "runner": "claude", "company": "Fixture Co", "level": 1, "free": False,
                 "keeps_data": False},
            ],
            "runners": {"claude": {"cmd": [PYTHON, str(self.agent), str(self.capture), "{model}"],
                                   "retains_data": False}},
            "vendors": {"required": [], "optional": []}, "notify": {"channels": []},
            "timers": {"default_cmd_timeout_s": 60, "kill_grace_s": 0.2},
        }
        self.write_config()

    def tearDown(self):
        self._temporary.cleanup()

    def write_config(self):
        (self.project / "factory.json").write_text(json.dumps(self.config, indent=2) + "\n")

    def factory(self, *args, timeout=180):
        return subprocess.run(v3_support.owner_argv([PYTHON, str(FACTORY)] + list(args)), cwd=str(self.project),
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)

    def run_role(self, role, *extra):
        return self.factory("run", "--role", role, "--input", str(self.prompt), "--call", "%s.x" % role, *extra)

    def starts(self, kind="launch"):
        if not self.capture.exists():
            return []
        return [json.loads(l) for l in self.capture.read_text().splitlines() if json.loads(l)["kind"] == kind]

    def lines(self, kind=None):
        found = v3_support.record_lines(self.build)
        return [l for l in found if kind is None or l.get("kind") == kind]

    def usage_questions(self):
        opened = {}
        for line in self.lines():
            if (line.get("kind") == "wait" and line.get("gate") == "usage limit") or line.get("span_id") in opened:
                opened.setdefault(line["span_id"], {}).update(line)
        return opened


class UsageStopsAreQuestions(SpendCase):
    def test_a_usage_limit_opens_one_question_and_launches_nothing_lower(self):
        done = self.run_role("checker")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([s["model"] for s in self.starts()], ["spent-pro"], "something other was launched")
        self.assertIn(MARK, done.stderr)
        questions = self.usage_questions()
        self.assertEqual(len(questions), 1, questions)
        question = list(questions.values())[0]
        self.assertEqual(question.get("status"), "running")
        for words in ("usage limit", "Wait", "once", "raise the limit", "stop"):
            self.assertIn(words, question["question"])
        # The reset time must be named; near midnight it is "resets tomorrow at".
        self.assertRegex(question["question"], r"resets (tomorrow )?at \d{1,2}:\d{2} [AP]M")
        stop = self.lines("usage_stop")[-1]
        self.assertEqual((stop["role"], stop["model"], stop["question"]), ("checker", "spent-pro",
                                                                           question["span_id"]))
        closing = [l for l in self.lines("agent_call") if l.get("stop_reason")]
        self.assertEqual(closing[-1]["stop_reason"], "usage_limit")
        # asked again before the owner answers: nothing is launched and no second question is opened
        again = self.run_role("checker")
        self.assertNotEqual(again.returncode, 0)
        self.assertIn(MARK, again.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(len(self.usage_questions()), 1)

    def test_the_picker_never_moves_down_from_a_spent_model_and_a_fallback_is_used_once_on_the_owners_answer(self):
        done = self.run_role("maker")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.starts(), [], "a model was launched although the main one is out of usage")
        self.assertEqual([p["model"] for p in self.starts("probe")], ["spent-pro"], "the smaller model was tried")
        self.assertIn(MARK, done.stderr)
        question = list(self.usage_questions().values())[0]
        self.assertIn("allow the fallback alternate once", question["question"])
        # the owner's answer: the named fallback, once
        answered = self.factory("spend", "answer", question["span_id"], "--choice", "fallback")
        self.assertEqual(answered.returncode, 0, answered.stderr)
        self.assertEqual(self.usage_questions()[question["span_id"]]["status"], "done")
        answer = self.lines("spend_answer")[-1]
        self.assertEqual((answer["choice"], answer["model"], answer["by"]), ("fallback", "alternate", "owner"))
        once = self.run_role("maker")
        self.assertEqual(once.returncode, 0, once.stdout + once.stderr)
        self.assertEqual([s["model"] for s in self.starts()], ["alternate"])
        self.assertEqual(len(self.lines("spend_fallback_used")), 1)
        # only once: the next launch goes back to the role's own model, which is still spent, so it asks again
        after = self.run_role("maker")
        self.assertNotEqual(after.returncode, 0)
        self.assertEqual([s["model"] for s in self.starts()], ["alternate"])
        self.assertEqual(len(self.usage_questions()), 2)

    def test_a_wait_answer_holds_the_role_until_the_time_given(self):
        self.run_role("checker")
        question = list(self.usage_questions().values())[0]
        answered = self.factory("spend", "answer", question["span_id"], "--choice", "wait", "--until", "2h")
        self.assertEqual(answered.returncode, 0, answered.stderr)
        held = self.run_role("checker")
        self.assertNotEqual(held.returncode, 0)
        self.assertIn("wait until", held.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_only_the_owner_answers_and_an_agent_cannot(self):
        self.run_role("checker")
        question = list(self.usage_questions().values())[0]
        env = dict(self.env, FACTORY_STARTED_BY="drive")
        done = subprocess.run([PYTHON, str(FACTORY), "spend", "answer", question["span_id"], "--choice", "stop"],
                              cwd=str(self.project), env=env, capture_output=True, text=True, timeout=120)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("agent", done.stderr)
        self.assertEqual(self.lines("spend_answer"), [])


class LoweringNeedsTheOwnersRules(SpendCase):
    def setUp(self):
        SpendCase.setUp(self)
        self.config["roles"]["maker"] = {"runner": "claude", "model": "alternate", "effort": "high"}
        self.write_config()

    def test_an_override_to_save_usage_is_refused_without_rules_and_below_the_floor(self):
        refused = self.run_role("maker", "--override-model", "smallest", "--reason", "to save usage")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("spending rules", refused.stderr)
        self.assertEqual(self.starts(), [])
        # the owner's rules let the builder go down, but never below its floor
        rules = self.factory("spend", "set", "--mode", "save", "--lower", "checker=alternate", "--note", "agreed")
        self.assertEqual(rules.returncode, 0, rules.stderr)
        still = self.run_role("maker", "--override-model", "smallest", "--reason", "to save usage")
        self.assertNotEqual(still.returncode, 0, "a role the rules do not list was lowered")
        self.config["roles"]["checker"] = {"runner": "claude", "model": "alternate", "effort": "low"}
        self.write_config()
        below = self.run_role("checker", "--override-model", "smallest", "--reason", "cheaper, saves credits")
        self.assertNotEqual(below.returncode, 0, "a role was lowered below its floor")
        self.assertEqual(self.starts(), [])

    def test_the_owners_save_rules_allow_the_listed_role_down_to_its_floor(self):
        rules = self.factory("spend", "set", "--mode", "save", "--lower", "maker=smallest", "--note", "agreed")
        self.assertEqual(rules.returncode, 0, rules.stderr)
        done = self.run_role("maker", "--override-model", "smallest", "--reason", "to save usage")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([s["model"] for s in self.starts()], ["smallest"])

    def test_a_settings_change_after_approval_that_lowers_a_role_is_refused(self):
        rules = self.factory("spend", "set", "--mode", "keep", "--note", "keep every model")
        self.assertEqual(rules.returncode, 0, rules.stderr)
        self.assertEqual(self.lines("spend_rules")[-1]["roles_at_approval"]["maker"]["model"], "alternate")
        self.config["roles"]["maker"]["model"] = "smallest"
        self.write_config()
        done = self.run_role("maker")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("at plan approval", done.stderr)
        self.assertEqual(self.starts(), [])

    def test_spending_rules_are_the_owners_only(self):
        env = dict(self.env, FACTORY_STARTED_BY="drive")
        done = subprocess.run([PYTHON, str(FACTORY), "spend", "set", "--mode", "save", "--lower", "maker=smallest",
                               "--note", "x"], cwd=str(self.project), env=env, capture_output=True, text=True,
                              timeout=120)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.lines("spend_rules"), [])


class PreflightHeadroom(SpendCase):
    def test_preflight_says_plainly_where_remaining_usage_cannot_be_read(self):
        self.config["services"] = {"upper": {"upstream": "https://example.com", "base_url_env": "UPPER_BASE_URL",
                                             "limit": {"calls": 5}}}
        self.write_config()
        env = dict(self.env)
        env.pop("FACTORY_BUILD", None)
        done = subprocess.run([PYTHON, str(FACTORY), "preflight", "--only", "headroom", "--json"],
                              cwd=str(self.project), env=env, capture_output=True, text=True, timeout=120)
        rows = {r["name"]: r for r in json.loads(done.stdout)["checks"]}
        self.assertIn("cannot be read", rows["headroom:claude"]["detail"])
        self.assertIn("never moves a role to a smaller model", rows["headroom:claude"]["detail"])
        self.assertIn("cannot be read", rows["headroom:service:upper"]["detail"])


if __name__ == "__main__":
    unittest.main()
