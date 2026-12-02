"""The dashboard speaks to people who build with AI but are not programmers.

A newcomer found the page contradicting itself: a stuck piece was called "A deadline" while the
page said no deadline was set, a blue pill looked like a button and did nothing, a build that had
not moved for a day said "Nothing needs you", the attempt drawer said "A checker reviews it next"
on a piece that had stopped, the test writer was counted as an attempt, the bar was half full at
0 of 2 pieces done, and a finished build still read "Intake". These tests pin the fixes on the
board the page draws from, and the fixed words in the page script.
"""

import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = KIT_DIR / "scripts"
DASHBOARD = KIT_DIR / "dashboard"

T0 = "2026-11-29T19:53:00Z"
OLD_FALLBACK = ("This step finished. Its original note is too technical to show here; "
                "turn on technical details to read it.")


def _load():
    spec = importlib.util.spec_from_file_location("factorylib_d6", str(SCRIPTS / "factorylib.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


def _at(minute, second=0):
    return "2026-11-29T19:%02d:%02dZ" % (53 + minute, second) if 53 + minute < 60 else \
        "2026-11-29T20:%02d:%02dZ" % (53 + minute - 60, second)


def _call(span, node, actor, model, start, end, plain=None, source="agent", **extra):
    begin = {"v": 1, "span_id": span, "ts": start, "project": "toy", "feature": "b", "phase": "intake",
             "kind": "agent_call", "actor": actor, "status": "running", "start": start,
             "call": "%s.%s.%s" % (node, actor, span), "node": node, "model": model}
    close = {"v": 1, "span_id": span, "ts": end, "project": "toy", "feature": "b", "phase": "intake",
             "kind": "agent_call", "status": "done", "end": end, "model": model, "node": node}
    if plain is not None:
        close.update({"plain": plain, "plain_source": source})
    close.update(extra)
    return [begin, close]


def _verdict(span, node, at, verdict, call=None):
    line = {"v": 1, "span_id": span, "ts": at, "project": "toy", "feature": "b", "phase": "intake",
            "kind": "verdict", "node": node, "verdict": verdict, "status": "done", "start": at, "end": at}
    if call:
        line["call"] = call
    return line


PLAN = {
    "v": 1, "generated": T0, "source": "GRAPH.yaml",
    "pieces": [
        {"id": "A", "name": "Shout helper", "tech_name": "Shout helper",
         "purpose": "A small function that turns a greeting into capital letters.", "depends_on": [], "stage": 1},
        {"id": "B", "name": "Shout flag", "tech_name": "Shout flag",
         "purpose": "Lets a person ask the greeting program to shout.", "depends_on": ["A"], "stage": 2},
    ],
    "stages": [
        {"n": 1, "name": "Helper", "purpose": "Build the function that makes capitals.", "members": ["A"]},
        {"n": 2, "name": "Flag", "purpose": "Wire it to the command line.", "members": ["B"]},
    ],
}


def stuck_lines():
    """The newcomer's own stuck build: tests, two builder tries that fail their checks, then a stop."""
    lines = [{"v": 1, "span_id": "s001", "ts": T0, "project": "toy", "feature": "b", "kind": "feature",
              "actor": "orchestrator", "status": "running", "start": T0, "phase": "intake"}]
    lines += _call("s003", "A", "test-writer", "gpt-5.6-sol", _at(0, 16), _at(0, 43),
                   "The test for the shout helper is written.")
    lines += _call("s008", "A", "maker", "claude-sonnet-5-5", _at(1), _at(1, 9), OLD_FALLBACK, "fallback")
    lines.append(_verdict("s010", "A", _at(1, 10), "rejected"))
    lines += _call("s011", "A", "maker", "claude-sonnet-5-5", _at(1, 20), _at(1, 27), OLD_FALLBACK, "fallback")
    lines.append(_verdict("s013", "A", _at(1, 28), "rejected"))
    lines.append({"v": 1, "span_id": "s015", "ts": _at(1, 30), "project": "toy", "feature": "b",
                  "phase": "intake", "kind": "wait", "actor": "orchestrator", "status": "running",
                  "waiting_on": "human", "start": _at(1, 30), "gate": "A stopped", "node": "A",
                  "question": "Shout helper stopped because it used all its attempts.",
                  "recommend": "Give it more rounds or stop it."})
    return lines


class _Case(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-d6-")
        self.home = Path(self._tmp.name) / "factory-home"
        self.lib = _load()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()
        self._tmp.cleanup()

    def make(self, name, lines, stop_times=None, plan=True):
        build = self.home / "runs" / "toy" / name
        build.mkdir(parents=True)
        (build / "build.json").write_text(json.dumps({
            "project": "toy", "build": name, "title": "Add a shout flag", "started": T0,
            "stop_times": stop_times or []}) + "\n")
        if plan:
            (build / "plan.json").write_text(json.dumps(PLAN) + "\n")
        (build / "expected.jsonl").write_text(
            "".join(json.dumps({"call": "%s.checker.1" % p, "node": p, "actor": "checker"}) + "\n"
                    for p in ("A", "B")))
        with open(str(build / "trace.jsonl"), "w") as out:
            for line in lines:
                out.write(json.dumps(line) + "\n")
        return build

    def piece(self, board, piece_id):
        return next(p for p in board["plan"]["pieces"] if p["id"] == piece_id)


class StuckQuestionLabel(_Case):
    """1. A stop question is about a stuck piece, never a deadline."""

    def test_stop_question_reads_a_piece_is_stuck(self):
        board = self.lib.board(self.make("stuck", stuck_lines()), _at(5))
        owner = board["owner"]
        item = owner["items"][0]
        self.assertEqual(item["gate_label"], "A piece is stuck")
        self.assertEqual(item["kind"], "stuck")
        self.assertEqual(owner["sentence"], "0 of 2 pieces are done. One piece is stuck and needs your decision.")
        self.assertEqual(owner["deadline_text"], "No deadline is set.")
        self.assertNotIn("deadline", item["gate_label"].lower())
        self.assertNotIn("deadline", owner["sentence"].lower())
        plains = [r["plain"] for r in board["recent"]]
        self.assertIn("A decision is needed from you: a piece is stuck.", plains)

    def test_deadline_label_only_for_real_deadlines(self):
        lib = self.lib
        self.assertEqual(lib.question_label("A stopped"), "A piece is stuck")
        self.assertEqual(lib.question_label("Shout helper stopped"), "A piece is stuck")
        self.assertEqual(lib.question_label("GATE B"), "Release decision")
        self.assertEqual(lib.question_label("STOP-1", deadline_names={"STOP-1"}), "A deadline")
        self.assertEqual(lib.question_label("STOP-1"), "A decision")
        self.assertEqual(lib.question_label("XYZ-9", {"XYZ-9": "Budget check"}), "Budget check")


class AnswerHowIsText(_Case):
    """2. How to answer is a plain sentence, not a button that does nothing."""

    STUCK_HOW = ("To answer, go back to your Claude Code chat and say what you want, for example: "
                 "give it more tries, stop it, or change what done means.")

    def test_board_gives_the_sentence(self):
        board = self.lib.board(self.make("stuck", stuck_lines()), _at(5))
        self.assertEqual(board["owner"]["items"][0]["how"], self.STUCK_HOW)
        lines = stuck_lines()
        lines[-1] = dict(lines[-1], gate="GATE B", node=None)
        other = self.lib.board(self.make("release", lines), _at(5))
        self.assertEqual(other["owner"]["items"][0]["how"],
                         "To answer, go back to your Claude Code chat and say what you want.")

    def test_page_draws_text_not_a_pill(self):
        """The simple dashboard's stuck screen keeps how to answer as a sentence (fx2-answer fs-how)."""
        app = (DASHBOARD / "app.js").read_text()
        css = (DASHBOARD / "style.css").read_text()
        self.assertNotIn("Reply in your Claude Code session", app)
        self.assertNotIn("'fx2-cta'", app)
        self.assertIn("h('p', 'fx2-answer fs-how'", app)
        for selector in (r"\.fx2-answer\{([^}]*)\}", r"\.fs-how\{([^}]*)\}"):
            rule = re.search(selector, css)
            self.assertIsNotNone(rule, "the answer sentence has no style")
            for button_look in ("cursor:pointer", "border-radius:999px", "background:var(--fx2-blue)"):
                self.assertNotIn(button_look, rule.group(1))

    def test_stuck_screen_says_how_to_answer_and_offers_no_answer_button(self):
        board = self.lib.board(self.make("stuck", stuck_lines()), _at(5))
        stuck = board["simple"]["stuck"]
        self.assertEqual(stuck["kind"], "stuck")
        self.assertEqual(stuck["how"], self.STUCK_HOW)
        self.assertEqual(stuck["question"], "Shout helper stopped because it used all its attempts.")
        self.assertTrue(stuck["question_exempt"], "the question is Factory's own words, shown as given")
        self.assertEqual(stuck["suggested"]["answer"], "Give it more rounds or stop it.")
        self.assertEqual(board["simple"]["word"], "Stuck")


class StalledBuild(_Case):
    """3. A build that stopped moving says so, with what to do next."""

    def lines(self):
        lines = [{"v": 1, "span_id": "s001", "ts": T0, "project": "toy", "feature": "b", "kind": "feature",
                  "actor": "orchestrator", "status": "running", "start": T0, "phase": "intake"}]
        lines += _call("s002", "A", "maker", "claude-sonnet-5-5", _at(1), _at(4), "The helper is built.")
        return lines

    def test_quiet_for_longer_than_the_stale_timer_is_stalled(self):
        build = self.make("stalled", self.lines())
        board = self.lib.board(build, "2026-11-30T10:00:00Z")
        calm = board["owner"]["calm"]
        self.assertEqual(calm["title"], "Stalled: nothing is running")
        self.assertEqual(calm["text"], "Last activity Nov 29, 2:57 pm.")
        self.assertEqual(calm["hint"], "To continue, ask Claude to run the build again (factory drive).")
        self.assertTrue(board["owner"]["stalled"])
        self.assertNotIn("Nothing needs you", json.dumps(board["owner"]))
        rows = self.lib.list_builds(self.home, "2026-11-30T10:00:00Z")
        self.assertEqual(rows[0]["state_word"], "Stalled")

    def test_all_pieces_done_but_not_closed_reads_all_done(self):
        lines = [{"v": 1, "span_id": "s001", "ts": T0, "project": "toy", "feature": "b", "kind": "feature",
                  "actor": "orchestrator", "status": "running", "start": T0, "phase": "intake"}]
        for n, piece in enumerate(("A", "B")):
            lines += _call("m%d" % n, piece, "maker", "claude-sonnet-5-5", _at(n * 4), _at(n * 4 + 1), "Built.")
            lines += _call("c%d" % n, piece, "checker", "claude-haiku-5-5", _at(n * 4 + 2), _at(n * 4 + 3),
                           "The checker approved it.", verdict="approved")
        self.make("alldone", lines)
        rows = self.lib.list_builds(self.home, _at(10))
        self.assertEqual(rows[0]["state_word"], "All done")
        self.assertEqual(self.lib.plain_label_check("All done"), [])

    def test_recent_quiet_or_finished_is_not_stalled(self):
        build = self.make("recent", self.lines())
        recent = self.lib.board(build, _at(10))
        self.assertFalse(recent["owner"]["stalled"])
        self.assertEqual(recent["owner"]["calm"]["title"], "Nothing needs you")
        # a question still waiting on the owner is not a stall, however long it waits
        stuck = self.lib.board(self.make("stuck", stuck_lines()), "2026-11-30T01:00:00Z")
        self.assertFalse(stuck["owner"]["stalled"])


class DrawerTellsWhatHappened(_Case):
    """4. The drawer numbers tries apart from tests and reviews, and Then matches the record."""

    def test_stuck_piece_drawer(self):
        board = self.lib.board(self.make("stuck", stuck_lines()), _at(5))
        a = self.piece(board, "A")
        self.assertEqual([c["label"] for c in a["calls"]], ["Tests written", "Try 1", "Try 2"])
        self.assertEqual(a["attempts"], 2)
        self.assertEqual([c["who"] for c in a["calls"]],
                         ["Test writer, GPT 5.6", "Builder, Claude Sonnet 5.5", "Builder, Claude Sonnet 5.5"])
        self.assertEqual([c["then"] for c in a["calls"]], [
            "The builder worked on it next.",
            "It did not pass its checks, so another try followed.",
            "It did not pass its checks, so the build paused to ask for your decision.",
        ])
        for call in a["calls"]:
            self.assertNotIn("A checker reviews it next", call["then"])
            self.assertNotIn("too technical", call["plain"])
        self.assertEqual(a["calls"][1]["plain"],
                         "No summary for this step yet. Turn on technical details to read the original note.")

    def test_approved_review_followed_by_more_work_is_not_sent_back(self):
        lines = [{"v": 1, "span_id": "s001", "ts": T0, "project": "toy", "feature": "b", "kind": "feature",
                  "actor": "orchestrator", "status": "running", "start": T0, "phase": "intake"}]
        lines += _call("s002", "A", "maker", "claude-sonnet-5-5", _at(1), _at(2), "The helper is built.")
        lines += _call("s003", "A", "checker", "claude-haiku-5-5", _at(3), _at(4), "The checker approved it.")
        lines.append(_verdict("s004", "A", _at(4), "approved", call="A.checker.s003"))
        lines += _call("s005", "A", "maker", "claude-sonnet-5-5", _at(5), _at(6), "The helper was changed.")
        lines += _call("s006", "A", "checker", "claude-haiku-5-5", _at(7), _at(8), "The checker found a gap.")
        lines.append(_verdict("s007", "A", _at(8), "rejected", call="A.checker.s006"))
        board = self.lib.board(self.make("reopened", lines), _at(9))
        calls = self.piece(board, "A")["calls"]
        self.assertEqual([c["label"] for c in calls], ["Try 1", "Review 1", "Try 2", "Review 2"])
        self.assertEqual(calls[1]["then"], "Approved. Later the piece was opened again for more work.")
        self.assertEqual(calls[3]["then"],
                         "Sent back to the builder for fixes. The builder has not started again yet.")

    def test_model_names_with_the_claude_prefix(self):
        self.assertEqual(self.lib.model_name("claude-sonnet-5-5"), "Claude Sonnet 5.5")
        self.assertEqual(self.lib.model_name("claude-haiku-5-5"), "Claude Haiku 5.5")
        self.assertEqual(self.lib.who_label("maker", "claude-sonnet-5-5"), "Builder, Claude Sonnet 5.5")


class PlainerWords(_Case):
    """5. Fixed words are short and plain."""

    def test_fixed_words(self):
        lib = self.lib
        self.assertEqual(lib.BUILT_LABEL, "Built, not reviewed yet")
        self.assertEqual(lib.PLAIN_MISSING_TEXT, "No summary for this step yet.")
        self.assertEqual(lib.OTHER_WORK_NAME, "Work outside the plan")
        lines = [{"v": 1, "span_id": "s001", "ts": T0, "project": "toy", "feature": "b", "kind": "feature",
                  "actor": "orchestrator", "status": "running", "start": T0, "phase": "intake"}]
        for n in range(20):
            lines += _call("m%02d" % n, "A", "maker", "claude-sonnet-5-5", _at(0, n * 2), _at(0, n * 2 + 1),
                           "The builder tried again.")
        board = self.lib.board(self.make("many", lines), _at(2))
        self.assertEqual(self.piece(board, "A")["attempt_label"], "Try 20")

    def test_old_words_are_gone_from_page_and_board(self):
        texts = (SCRIPTS / "factorylib.py").read_text() + (DASHBOARD / "app.js").read_text()
        for old in ("Built, waiting for a check", "No plain summary has been written for this step yet.\"",
                    "Attempt %d of this piece", "Attempt 2 of this piece", "\"Other work\"",
                    "Another attempt follow", "Reply in your Claude Code session", "finished this attempt",
                    "No factory builds yet"):
            self.assertNotIn(old, texts.replace('"No plain summary has been written for this step yet.": ', ""))
        self.assertNotIn(chr(0x2014), texts)

    def test_new_owner_sentences_pass_the_plain_check(self):
        lib = self.lib
        sentences = [
            lib.BUILT_NOW_TEXT, lib.TESTS_ONLY_NOW_TEXT, lib.PLAIN_MISSING_TEXT, lib.PLAIN_FALLBACK_DONE,
            lib.PLAIN_FALLBACK_EARLY, lib.OTHER_WORK_PURPOSE,
            "0 of 2 pieces are done. One piece is stuck and needs your decision.",
            "Last activity Nov 29, 2:57 pm.",
            "Building: 6 of 17 pieces done, 8 not reviewed yet, none running right now.",
            "This page shows one build: what needs you, how far along it is, and every piece the AI is building.",
            "The builder worked on it next.", "It did not pass its checks, so another try followed.",
            "It did not pass its checks, so the build paused to ask for your decision.",
            "The build paused here to ask for your decision.", "Another try followed.",
            "Approved. Later the piece was opened again for more work.",
            "Sent back to the builder for fixes. The builder has not started again yet.",
            "Waiting for a checker. None has started yet.", "The tests were written again.",
            "Nothing else ran on this piece after this.", "The builder fixes it next.",
            "The test writer is writing the tests first.", "The test writer is updating the tests.",
            "Next: the builder starts once the tests are written.", "This try ended early. The reason was not written down.",
            "You answered the question about a stuck piece.", "A builder finished a try on the helper.",
        ]
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                self.assertEqual(lib.plain_check(sentence), [])
        for word in ("Try 20", "Tests written", "Tests written again", "Writing tests", "Built, not reviewed yet",
                     "Work outside the plan", "A piece is stuck", "Try, ended early", "Tests, ended early",
                     "Stalled", "1 try", "3 tries"):
            with self.subTest(word=word):
                self.assertEqual(lib.plain_label_check(word), [])


class ProgressDatesAndPhase(_Case):
    """6. The bar counts done pieces only, old dates carry a year, the phase reads true."""

    def test_answer_counts_done_parts_only(self):
        """The simple dashboard has no bar: the big answer counts done parts only (0 of 2 while one is built)."""
        lines = stuck_lines()[:3] + [
            {"v": 1, "span_id": "s020", "ts": _at(2), "project": "toy", "feature": "b", "phase": "intake",
             "kind": "agent_call", "actor": "maker", "status": "running", "start": _at(2), "node": "A",
             "call": "A.maker.s020", "model": "claude-sonnet-5-5"}]
        board = self.lib.board(self.make("building", lines), _at(3))
        self.assertEqual(board["simple"]["answer"]["text"], "0 of 2 parts are done. 1 is being worked on now.")
        self.assertEqual(self.lib.plain_check(board["simple"]["answer"]["text"]), [])
        self.assertEqual(board["simple"]["word"], "Working")
        app = (DASHBOARD / "app.js").read_text()
        self.assertNotIn("fx2-bar", app)

    def test_year_shows_when_not_this_year(self):
        lib = self.lib
        epoch = lib.to_epoch("2026-11-29T19:57:00Z")
        self.assertEqual(lib._day_label(epoch, lib.to_epoch("2026-11-30T10:00:00Z")), "Nov 29")
        self.assertEqual(lib._day_label(epoch, lib.to_epoch("2027-01-02T10:00:00Z")), "Nov 29, 2026")
        build = self.make("old", stuck_lines()[:3])
        board = lib.board(build, "2027-01-02T10:00:00Z")
        self.assertEqual(board["build"]["state_label"], "No activity since Nov 29, 2026")
        self.assertIn("Last activity Nov 29, 2026, 2:53 pm.", board["owner"]["calm"]["text"])
        self.assertEqual(board["owner"]["started_label"], "Nov 29, 2026, 2:53 pm")

    def test_started_label_has_the_day_when_not_today(self):
        build = self.make("yday", stuck_lines())
        same = self.lib.board(build, _at(5))
        self.assertEqual(same["owner"]["started_label"], "2:53 pm")
        later = self.lib.board(build, "2026-11-30T15:00:00Z")
        self.assertEqual(later["owner"]["started_label"], "Nov 29, 2:53 pm")

    def test_phase_never_stuck_at_intake(self):
        building = self.lib.board(self.make("stuck", stuck_lines()), _at(5))
        self.assertEqual(building["build"]["phase"], "intake")
        self.assertEqual(building["build"]["phase_label"], "Building")
        lines = stuck_lines()[:-1] + [
            {"v": 1, "span_id": "s001", "ts": _at(3), "end": _at(3), "status": "done"}]
        finished = self.lib.board(self.make("done", lines), _at(5))
        self.assertEqual(finished["build"]["state"], "done")
        self.assertEqual(finished["build"]["phase_label"], "Finished")
        empty = self.lib.board(self.make("fresh", stuck_lines()[:1]), _at(0, 30))
        self.assertEqual(empty["build"]["phase_label"], "Intake")


class PageExplainsItself(_Case):
    """7. One line says what the page is, and the empty page says what to tell Claude."""

    def test_asked_and_empty_words(self):
        """The simple dashboard opens with what the owner asked; when Factory did not save it, it says so."""
        app = (DASHBOARD / "app.js").read_text()
        self.assertIn("'No builds yet. In Claude Code, say: Use the factory to build <what you want>.'", app)
        self.assertIn("label(h('b', '', 'You asked: '))", app)
        self.assertIn("exempt(fx(h('span', '', a.text), 'asked-text'), 'owner-request')", app)
        board = self.lib.board(self.make("plain", stuck_lines()), _at(5))
        asked = board["simple"]["asked"]
        self.assertIsNone(asked["text"])
        self.assertEqual(asked["missing"], "Factory did not save your own words for this build.")
        self.assertEqual(self.lib.plain_check(asked["missing"]), [])

    def test_a_request_typed_into_an_unsealed_record_is_not_shown(self):
        """Only trusted (sealed, anchored) lines feed the board: a hand-written owner_request line is ignored."""
        lines = stuck_lines() + [{"v": 1, "span_id": "s099", "ts": _at(2), "project": "toy", "feature": "b",
                                  "kind": "owner_request", "text": "Typed by hand, not by Factory."}]
        board = self.lib.board(self.make("typed", lines), _at(5))
        self.assertIsNone(board["simple"]["asked"]["text"])
        self.assertNotIn("Typed by hand", json.dumps(board["simple"]))


if __name__ == "__main__":
    unittest.main()
