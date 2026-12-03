"""A second newcomer found the dashboard contradicting itself.

A build whose pieces were all done said "The build is moving on its own" over a line saying the
build was not closed. A build whose only piece stopped at launch said "Nothing needs you" and
"Quiet" while the terminal said it waited for the owner. The stopped piece's drawer said the
reason was not written down although the note was there. The summary writer kept a finished
build "Working" with its clock running and filled the activity list. The plan was folded while
the page said to select a piece. The build list words had no explanation, and model output
showed raw terminal codes. These tests pin the fixes on the board and in the page script.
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

T0 = "2026-11-29T20:30:00Z"
ESC = "\x1b"
LAUNCH_NOTE = ("launch of test-writer for A ended with exit 2: factory: role test-writer has no effort "
               "in the settings. Set roles.test-writer.effort.")


def _load():
    spec = importlib.util.spec_from_file_location("factorylib_d8", str(SCRIPTS / "factorylib.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


def _at(minute, second=0):
    return "2026-11-29T20:%02d:%02dZ" % (30 + minute, second)


def _line(span, at, **fields):
    line = {"v": 1, "span_id": span, "ts": at, "project": "app", "feature": "b", "phase": "intake"}
    line.update(fields)
    return line


def _call(span, node, actor, model, start, end, plain=None, source="agent", status="done",
          open_extra=None, **extra):
    begin = _line(span, start, kind="agent_call", actor=actor, status="running", start=start,
                  call="%s.%s.%s" % (node, actor, span), node=node)
    if model:
        begin["model"] = model
    begin.update(open_extra or {})
    close = _line(span, end, kind="agent_call", status=status, end=end, node=node)
    if plain is not None:
        close.update({"plain": plain, "plain_source": source})
    close.update(extra)
    return [begin, close]


def _feature():
    return [_line("s001", T0, kind="feature", actor="orchestrator", status="running", start=T0)]


PLAN = {
    "v": 1, "generated": T0, "source": "GRAPH.yaml",
    "pieces": [
        {"id": "A", "name": "Math helpers", "tech_name": "Math helpers",
         "purpose": "Gives double and clamp number helpers.", "depends_on": [], "stage": 1},
        {"id": "B", "name": "Report line", "tech_name": "Report line",
         "purpose": "Builds a one line report using the math helpers.", "depends_on": ["A"], "stage": 2},
    ],
    "stages": [
        {"n": 1, "name": "Helpers", "purpose": "Build the number helpers.", "members": ["A"]},
        {"n": 2, "name": "Report", "purpose": "Build the report line.", "members": ["B"]},
    ],
}


def launch_failed_lines():
    """The newcomer's first build: the test writer could not start, the loop stopped the piece."""
    lines = _feature()
    lines.append(_line("s002", _at(0, 57), kind="drive_start", node="A", round=1, start=_at(0, 57)))
    lines.append(_line("s003", _at(0, 57), kind="agent_call", actor="test-writer", node="A",
                       call="A.test-writer.1", status="failed", failure_class="env-tooling",
                       notes=LAUNCH_NOTE, start=_at(0, 57), end=_at(0, 57)))
    lines.append(_line("s004", _at(0, 58), kind="loop_stop", node="A", reason="launch_failed",
                       detail=LAUNCH_NOTE, round=0, group=["A", "B"], start=_at(0, 58)))
    # the summary writer then rewrites the note and falls back to the fixed sentence
    lines += _call("s005", "", "summaries", "qwen3:14b", _at(0, 58), _at(1, 33),
                   "A summary writer rewrote one note.", "auto",
                   open_extra={"runner": "ollama", "call": "plain.s003.1"})
    lines.append(_line("s003", _at(2, 26), status="failed", plain_source="fallback", plain_flag="",
                       plain="This step ended early. The reason was not written down. "
                             "Turn on technical details to read the original note."))
    return lines


def all_done_lines(summary_running=True):
    """The newcomer's second build: both pieces approved, the summary writer still busy."""
    lines = _feature()
    for n, piece in enumerate(("A", "B")):
        base = n * 2
        lines += _call("t%d" % n, piece, "test-writer", "gpt-5.6-sol", _at(base, 0), _at(base, 20))
        lines += _call("m%d" % n, piece, "maker", "claude-haiku-5-5", _at(base, 21), _at(base, 40))
        lines += _call("c%d" % n, piece, "checker", "claude-haiku-5-5", _at(base, 41), _at(base, 50),
                       verdict="approved")
    lines += _call("p1", "", "summaries", "qwen3:14b", _at(4, 0), _at(4, 30), "A summary writer rewrote one note.",
                   "auto", open_extra={"runner": "ollama"})
    if summary_running:
        lines.append(_line("p2", _at(4, 31), kind="agent_call", actor="summaries", status="running",
                           start=_at(4, 31), model="qwen3:14b", runner="ollama", call="plain.s010.2"))
    return lines


class _Case(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-d8-")
        self.home = Path(self._tmp.name) / "factory-home"
        self.lib = _load()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()
        self._tmp.cleanup()

    def make(self, name, lines, outputs=None):
        build = self.home / "runs" / "app" / name
        (build / "messages").mkdir(parents=True)
        (build / "build.json").write_text(json.dumps({
            "project": "app", "build": name, "title": "Toy math", "started": T0, "stop_times": []}) + "\n")
        (build / "plan.json").write_text(json.dumps(PLAN) + "\n")
        (build / "expected.jsonl").write_text(
            "".join(json.dumps({"call": "%s.checker.1" % p, "node": p, "role": "checker"}) + "\n"
                    for p in ("A", "B")))
        with open(str(build / "trace.jsonl"), "w") as out:
            for line in lines:
                out.write(json.dumps(line) + "\n")
        for span, text in (outputs or {}).items():
            (build / "messages" / (span + ".out.md")).write_text(text)
            stamp = self.lib.to_epoch(_at(0, 1))
            os.utime(str(build / "messages" / (span + ".out.md")), (stamp, stamp))
        return build

    def piece(self, board, piece_id):
        return next(p for p in board["plan"]["pieces"] if p["id"] == piece_id)

    def row(self, name):
        return next(r for r in self.lib.list_builds(self.home, _at(9)) if r["id"] == name)


class AllDoneTopCard(_Case):
    """1. All pieces done but not closed: the top card says the last step is the owner's."""

    def test_top_card_agrees_with_the_line_below(self):
        board = self.lib.board(self.make("toy2", all_done_lines()), _at(5))
        owner = board["owner"]
        self.assertFalse(owner["needs_you"])
        self.assertEqual(owner["sentence"], "All 2 pieces are done. The build has not been closed yet.")
        self.assertEqual(owner["calm"]["title"], "All done. The last step is yours.")
        self.assertEqual(owner["calm"]["text"], "All pieces are done.")
        self.assertEqual(owner["calm"]["hint"], "Ask Claude to close the build (factory finish).")
        self.assertNotIn("moving on its own", json.dumps(owner))
        self.assertNotIn("Nothing needs you", json.dumps(owner))
        self.assertEqual(self.lib.plain_check(owner["calm"]["text"]), [])
        self.assertEqual(self.lib.plain_check(owner["calm"]["title"]), [])

    def test_closed_build_still_reads_finished(self):
        lines = all_done_lines(summary_running=False) + [
            _line("s001", _at(6), status="done", end=_at(6), leftovers=[])]
        board = self.lib.board(self.make("closed", lines), _at(7))
        self.assertEqual(board["owner"]["calm"]["title"], "Nothing needs you")
        self.assertEqual(board["owner"]["calm"]["text"], "This build is finished. Nothing is left to decide.")
        self.assertEqual(self.row("closed")["state_word"], "Finished")

    def test_simple_page_says_the_next_step_is_to_close_the_build(self):
        """The simple dashboard turns the all-done card into one next step with words to say to Claude."""
        board = self.lib.board(self.make("toy3", all_done_lines()), _at(5))
        simple = board["simple"]
        self.assertEqual(simple["next"]["actions"], [{"title": "Close the build.", "say": "Close the build."}])
        self.assertEqual(simple["word"], "Needs you")
        self.assertEqual(simple["line"], "All 2 parts are done. Ask Claude to close the build.")
        self.assertEqual(simple["answer"]["text"], "2 of 2 parts are done. The build is not closed yet.")
        self.assertFalse(simple["now"]["running"], "the summary writer alone does not make the build busy")
        lines = all_done_lines(summary_running=False) + [
            _line("s001", _at(6), status="done", end=_at(6), leftovers=[])]
        closed = self.lib.board(self.make("closed2", lines), _at(7))["simple"]
        self.assertEqual(closed["word"], "Done")
        self.assertEqual(closed["next"]["text"], "Nothing. This build is done.")
        self.assertEqual(closed["answer"]["text"], "All 2 parts are done. The build is closed.")
        app = (DASHBOARD / "app.js").read_text()
        self.assertIn("exempt(fx(h('span', '', '\u201c' + a.say + '\u201d'), 'say-words'), 'say-to-claude')", app)


class StoppedPieceNeedsYou(_Case):
    """2. A stopped piece with no question open needs the owner, with its reason and what to say."""

    def test_launch_failure_shows_the_needs_you_card(self):
        board = self.lib.board(self.make("toy", launch_failed_lines()), _at(3))
        owner = board["owner"]
        self.assertTrue(owner["needs_you"])
        self.assertIsNone(owner["calm"])
        self.assertEqual(len(owner["items"]), 1)
        item = owner["items"][0]
        self.assertEqual(item["kind"], "stopped")
        self.assertEqual(item["gate_label"], "A piece is stuck")
        self.assertEqual(item["question"], "Math helpers stopped because it could not start. "
                                           "The test writer has no effort setting in the settings file.")
        self.assertEqual(item["note"], "role test-writer has no effort in the settings. Set roles.test-writer.effort.")
        self.assertEqual(item["how"], "Fix what it says, then tell Claude to try again.")
        self.assertEqual(item["when_text"], "Stopped at 3:30 pm.")
        self.assertEqual(self.lib.plain_check(item["question"]), [])
        self.assertEqual(owner["sentence"], "0 of 2 pieces are done. 1 piece ended early, so it needs another try.")
        self.assertNotIn("Nothing needs you", json.dumps(owner))
        self.assertEqual(self.row("toy")["state_word"], "Needs you")

    def test_any_stop_reason_needs_you(self):
        for reason, words in (("usage_limit", "it ran out of usage"), ("stuck", "it got stuck"),
                              ("error", "it hit an error"), ("on_purpose", "it was stopped on purpose")):
            with self.subTest(reason=reason):
                lines = _feature() + _call("s002", "A", "maker", "claude-haiku-5-5", _at(0, 10), _at(0, 40),
                                           status="stopped", stop_reason=reason)
                board = self.lib.board(self.make("stop-" + reason, lines), _at(2))
                item = board["owner"]["items"][0]
                self.assertEqual(item["kind"], "stopped")
                self.assertEqual(item["question"], "Math helpers stopped because %s." % words)
                self.assertEqual(self.row("stop-" + reason)["state_word"], "Needs you")

    def test_loop_stop_without_a_question_needs_you(self):
        lines = _feature()
        lines += _call("m1", "A", "maker", "claude-haiku-5-5", _at(0, 10), _at(0, 40))
        lines += _call("c1", "A", "checker", "claude-haiku-5-5", _at(0, 41), _at(0, 50), verdict="rejected")
        lines.append(_line("s009", _at(0, 51), kind="loop_stop", node="A", reason="round_limit",
                           group=["A", "B"], start=_at(0, 51)))
        board = self.lib.board(self.make("limit", lines), _at(2))
        a = self.piece(board, "A")
        self.assertEqual(a["state"], "stopped")
        self.assertEqual(a["now"], "It stopped because it used all its tries.")
        self.assertEqual(board["owner"]["items"][0]["question"],
                         "Math helpers stopped because it used all its tries.")
        # a later drive or reopen settles the stop
        lines.append(_line("s010", _at(1), kind="deviation", node="A", failure_class="reopened", start=_at(1)))
        board = self.lib.board(self.make("limit-reopened", lines), _at(2))
        self.assertNotEqual(self.piece(board, "A")["state"], "stopped")
        self.assertFalse(board["owner"]["needs_you"])

    def test_open_question_and_running_work_win(self):
        lines = launch_failed_lines() + [
            _line("s010", _at(2, 40), kind="wait", actor="orchestrator", status="running", waiting_on="human",
                  start=_at(2, 40), gate="A stopped", node="A",
                  question="Math helpers stopped because its launch failed.", recommend="Fix the settings.")]
        board = self.lib.board(self.make("asked", lines), _at(3))
        self.assertEqual([i["kind"] for i in board["owner"]["items"]], ["stuck"])
        lines = launch_failed_lines() + _call("s011", "B", "maker", "claude-haiku-5-5", _at(2, 50), _at(9))
        lines = lines[:-1]  # the builder on B is still running
        board = self.lib.board(self.make("busy", lines), _at(3))
        self.assertFalse(board["owner"]["needs_you"])

    def test_page_draws_the_note_and_when(self):
        """The stuck screen shows the note as given and when it stopped."""
        app = (DASHBOARD / "app.js").read_text()
        self.assertIn("'The note it left'", app)
        self.assertIn("exempt(fx(h('div', 'fs-r', k.note), 'stop-note'), 'stop-note')", app)
        self.assertIn("if (str(k.when, '')) card.appendChild(label(fx(h('div', 'fs-when', k.when), 'stuck-when')));", app)

    def test_stuck_screen_asks_one_plain_question(self):
        board = self.lib.board(self.make("toy", launch_failed_lines()), _at(3))
        stuck = board["simple"]["stuck"]
        self.assertEqual(stuck["kind"], "stopped")
        self.assertEqual(stuck["happened"], "1 part stopped before the end. It stopped because it could not start. "
                                            "The test writer has no effort setting in the settings file.")
        self.assertEqual(stuck["question"], "Should Factory try the part again?")
        self.assertEqual(stuck["suggested"]["answer"], "Yes, once the cause is fixed.")
        self.assertEqual(stuck["say"], "Fix what stopped Math helpers. Then try it again.")
        self.assertEqual(stuck["stop_say"], "Stop this build for now.")
        self.assertEqual(stuck["when"], "Stopped at 3:30 pm.")
        self.assertEqual(stuck["note"], "role test-writer has no effort in the settings. Set roles.test-writer.effort.")
        for text in (stuck["happened"], stuck["question"], stuck["suggested"]["reason"]):
            self.assertEqual(self.lib.plain_check(text), [], text)
        self.assertEqual(self.lib.plain_label_check(stuck["when"]), [])
        self.assertEqual(self.row("toy")["simple_word"], "Stuck")

    def test_usage_limit_never_claims_more_parts_than_it_stopped(self):
        lines = _feature() + _call("s002", "A", "checker", "claude-haiku-5-5", _at(0, 10), _at(0, 40),
                                   status="stopped", stop_reason="usage_limit")
        stuck = self.lib.board(self.make("limit1", lines), _at(2))["simple"]["stuck"]
        self.assertEqual(stuck["happened"], "Factory uses one AI to build each part and a second AI to test it. "
                                            "The second AI used up its usage limit. So 1 part stopped before the end.")
        self.assertEqual(stuck["question"], "Should Factory wait for the limit to reset, and then try the part again?")
        self.assertEqual(stuck["say"], "Wait for the limit to reset. Then try Math helpers again.")
        self.assertEqual(self.lib.plain_check(stuck["happened"]), [])


class DrawerShowsTheReason(_Case):
    """3. The drawer gives the reason in plain words whenever the record has one."""

    def test_launch_failure_reason_in_the_drawer(self):
        board = self.lib.board(self.make("toy", launch_failed_lines()), _at(3))
        call = self.piece(board, "A")["calls"][0]
        self.assertEqual(call["plain"], "This step ended early because it could not start. "
                                        "The test writer has no effort setting in the settings file.")
        self.assertNotIn("not written down", call["plain"])
        self.assertEqual(call["note"], "role test-writer has no effort in the settings. Set roles.test-writer.effort.")
        self.assertEqual(self.lib.plain_check(call["plain"]), [])
        self.assertEqual(self.piece(board, "A")["now"],
                         "It stopped because it could not start. "
                         "The test writer has no effort setting in the settings file.")
        plains = [r["plain"] for r in board["recent"]]
        self.assertIn("A test writer did not finish Math helpers because it could not start.", plains)

    def test_note_without_a_known_reason_is_still_shown(self):
        lines = _feature() + _call("s002", "A", "maker", "claude-haiku-5-5", _at(0, 10), _at(0, 40),
                                   status="failed", notes="the build tool printed something odd")
        board = self.lib.board(self.make("odd", lines), _at(2))
        call = self.piece(board, "A")["calls"][0]
        self.assertEqual(call["plain"], "This step ended early. The note it left is shown below.")
        self.assertEqual(call["note"], "the build tool printed something odd")
        self.assertEqual(self.piece(board, "A")["now"], "It ended early. Open it to read the note it left.")
        self.assertEqual(self.lib.plain_check(self.piece(board, "A")["now"]), [])

    def test_not_written_down_only_when_truly_absent(self):
        lines = _feature() + _call("s002", "A", "maker", "claude-haiku-5-5", _at(0, 10), _at(0, 40),
                                   status="failed")
        board = self.lib.board(self.make("bare", lines), _at(2))
        a = self.piece(board, "A")
        self.assertIsNone(a["calls"][0]["note"])
        self.assertEqual(a["now"], "This try ended early. The reason was not written down.")
        self.assertIn("the reason was not written down", " ".join(r["plain"] for r in board["recent"]))

    def test_model_or_runner_from_either_line(self):
        lines = _feature()
        tests = _call("s002", "A", "test-writer", None, _at(0, 10), _at(0, 40))
        tests[1]["model"] = "gpt-5.6-sol"  # only the closing line names the model
        lines += tests
        lines += _call("s003", "A", "maker", None, _at(0, 41), _at(0, 50), open_extra={"runner": "codex"})
        lines += _call("s004", "A", "checker", None, _at(0, 51), _at(0, 55), runner="claude")
        lines += _call("s005", "A", "checker", None, _at(0, 56), _at(0, 58))
        board = self.lib.board(self.make("models", lines), _at(2))
        who = [c["who"] for c in self.piece(board, "A")["calls"]]
        self.assertEqual(who, ["Test writer, GPT 5.6", "Builder, Codex", "Checker, Claude",
                               "Checker, Model not recorded"])


class SummaryWriterIsNotWork(_Case):
    """4. The summary writer never makes a build look busy, keeps its clock or shows as activity."""

    def test_running_summary_call_is_not_working(self):
        build = self.make("toy2", all_done_lines(summary_running=True))
        board = self.lib.board(build, _at(5))
        self.assertNotEqual(board["build"]["state"], "running")
        self.assertNotEqual(board["build"]["state_label"], "Working")
        # the clock stops at the last real work (the checker at 20:32:50), not at now
        self.assertEqual(board["build"]["elapsed_s"], 170)
        self.assertEqual(board["owner"]["elapsed_label"], "2 min")
        later = self.lib.board(build, _at(20))
        self.assertEqual(later["build"]["elapsed_s"], 170)
        self.assertEqual(self.row("toy2")["state_word"], "All done")
        texts = json.dumps(board["recent"])
        self.assertNotIn("summary writer", texts.lower())
        self.assertNotIn("Summaries", texts)
        self.assertEqual(len(board["recent"]), 6)

    def test_summary_call_alone_never_reads_working(self):
        lines = _feature() + [_line("p1", _at(0, 5), kind="agent_call", actor="summaries", status="running",
                                    start=_at(0, 5), model="qwen3:14b", call="plain.s001.1")]
        board = self.lib.board(self.make("helper", lines), _at(0, 20))
        self.assertNotEqual(board["build"]["state"], "running")
        self.assertNotIn("moving on its own", json.dumps(board["owner"]))
        self.assertEqual(board["recent"], [])
        self.assertEqual(self.row("helper")["state_word"], "Quiet")

    def test_stuck_summary_call_is_not_an_unfinished_step(self):
        build = self.make("toy2", all_done_lines(summary_running=True))
        board = self.lib.board(build, "2026-11-30T09:00:00Z")
        self.assertFalse(any("started and never finished" in w for w in board["warnings"]))


class PlanOpenByDefault(_Case):
    """5. The finished plan starts open, so the page's hint to select a piece is true."""

    def test_plan_sits_behind_how_it_was_built_and_keeps_its_fold(self):
        """The simple dashboard lists the parts on the first screen (each opens its tries); the plan of
        stages moves behind "Show how it was built" (Level 3) and stays open across updates once opened."""
        app = (DASHBOARD / "app.js").read_text()
        block = app[app.index("function howBuiltBlock"):app.index("function buildView")]
        self.assertIn("d.open = !!st.folds.howBuilt;", block)
        self.assertIn("st.folds.howBuilt = d.open;", block)
        self.assertIn("var HOW_BUILT = 'Show how it was built';", app)
        self.assertIn("row.addEventListener('click', function () { openDrawer('piece', it.id); });", app)


class BuildListWordsExplained(_Case):
    """6. The word guide explains every word the build list uses, one plain line each."""

    def test_every_list_word_has_one_plain_line(self):
        """The simple build list uses four words (Working, Needs you, Stuck, Done), each explained, then the three
        for older builds (Old, not finished; Made with an older Factory)."""
        app = (DASHBOARD / "app.js").read_text()
        block = app[app.index("var BUILD_WORDS = ["):app.index("var MEANING")]
        rows = re.findall(r"\['([^']+)', '([^']+)'\]", block)
        self.assertEqual([r[0] for r in rows], ["Working", "Needs you", "Stuck", "Done", "Old, not finished",
                                                "Made with an older Factory"])
        for word, line in rows:
            with self.subTest(word=word):
                self.assertEqual(self.lib.plain_label_check(word), [])
                self.assertEqual(self.lib.plain_check(line), [])
                self.assertEqual(len(self.lib.plain_sentences(line)) <= 2, True)
        self.assertIn("rows(BUILD_WORDS);", app)
        self.assertIn("BUILD_WORDS.forEach(function (row) {", app)
        # every word the board can give a build in the list is explained
        self.assertEqual(set(self.lib.SIMPLE_BUILD_WORDS.values()) | {self.lib.OLDER_LABEL},
                         {r[0] for r in rows})
        self.assertIn("pill(b.simple_key, b.simple_word)", app)


class TerminalCodesRemoved(_Case):
    """7. Text from a model never shows terminal escape codes or spinner frames."""

    def test_clean_display(self):
        clean = self.lib.clean_display
        self.assertEqual(clean("the" + ESC + "[?25l" + ESC + "[?25h role"), "the role")
        self.assertEqual(clean("the[?25l[?25h role's"), "the role's")
        self.assertEqual(clean(ESC + "[?2026h" + ESC + "[1G⠙ " + ESC + "[K\rThinking..."), "Thinking...")
        self.assertEqual(clean(ESC + "[31mred" + ESC + "[0m text"), "red text")
        self.assertEqual(clean(ESC + "]0;title\x07Done."), "Done.")
        self.assertEqual(clean("⠋⠙⠹ Working\x08 on it"), "Working on it")
        self.assertEqual(clean("Keep [Key] and [1] as written."), "Keep [Key] and [1] as written.")
        self.assertEqual(clean("Line one.\nLine two."), "Line one.\nLine two.")

    def test_board_text_is_clean(self):
        dirty = "The" + ESC + "[?25l" + ESC + "[?25h helper " + ESC + "[1m⠹ is built."
        lines = _feature()
        lines += _call("s002", "A", "maker", "claude-haiku-5-5", _at(0, 10), _at(0, 40), dirty, "auto",
                       last="checked" + ESC + "[K the" + ESC + "[?25h tests")
        lines.append(_line("s003", _at(0, 41), kind="agent_call", actor="checker", node="A", status="running",
                           start=_at(0, 41), model="claude-haiku-5-5", call="A.checker.1"))
        lines.append(_line("s004", _at(0, 42), kind="wait", actor="orchestrator", status="running",
                           waiting_on="human", start=_at(0, 42), gate="GATE B",
                           question="Ship" + ESC + "[?25l it?", recommend="Yes" + ESC + "[0m."))
        build = self.make("dirty", lines, outputs={"s003": "⠋ reading" + ESC + "[K\n" + ESC + "[?25lall good"})
        board = self.lib.board(build, _at(1))
        call = self.piece(board, "A")["calls"][0]
        self.assertEqual(call["plain"], "The helper is built.")
        self.assertEqual(call["raw_note"], "checked the tests")
        checker = next(a for a in board["agents"] if a["key"] == "s003")
        self.assertEqual(checker["last"], "all good")
        self.assertEqual(board["waiting_on_you"][0]["question"], "Ship it?")
        self.assertEqual(board["waiting_on_you"][0]["recommend"], "Yes.")
        everything = json.dumps(board)
        self.assertNotIn("\\u001b", everything)
        self.assertNotIn("[?25", everything)
        self.assertNotIn("⠹", everything)


if __name__ == "__main__":
    unittest.main()
