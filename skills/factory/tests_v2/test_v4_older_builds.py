"""The board and the build list on the owner's older builds (display only).

Fixture homes copy the shape of the owner's real Factory home on 2026-12-02:
- factory/old-finished: like factory/factory-v2. Started 2026-11-28 with unsealed lines, then sealed lines
  (record.key, record.sealed) and never an anchor, because the kit that made it did not write anchors yet.
  It was closed with `factory finish` at 19:45:52, and the summary writer's own calls ran after that.
- notes/old-sealed: like a fully sealed build closed on 2026-11-29. Every line sealed, the chain holds, no anchor, closed.
- demo/old-abandoned: like the demo rehearsals and the early toy builds. Unsealed, a part stopped,
  nothing since 2026-11-20, never finished.
- toy/new-no-anchor: a build the current kit wrote (sealed and anchored), then its anchor deleted. It must
  still say its record was changed outside Factory.
- toy/active: a build the current kit wrote, all parts done and not closed: it needs the owner.

Authority is not touched: trusted_record still fails closed on every one of them where it did before.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as _v3  # noqa: F401  (puts the kit's scripts on the path)

import factorylib as lib  # noqa: E402

NOW = "2026-12-02T18:30:00Z"
NEW_NOW = "2026-12-02T15:00:00Z"


def _write(path, lines):
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))


def _seal(key, lines, previous=""):
    out = []
    for line in lines:
        clean = dict(line)
        previous = lib._seal_of(key, previous, clean)
        clean["seal"] = previous
        out.append(clean)
    return out


def _build(home, project, build_id, title):
    folder = Path(home) / "runs" / project / build_id
    folder.mkdir(parents=True)
    (folder / "build.json").write_text(json.dumps({"project": project, "build": build_id, "title": title}))
    return folder


def _line(span, ts, project, feature, **fields):
    line = {"v": 1, "span_id": span, "ts": ts, "project": project, "feature": feature}
    line.update(fields)
    return line


def make_old_finished(home):
    """factory/factory-v2's shape: unsealed lines, then sealed ones, a finish, then summary calls."""
    folder = _build(home, "factory", "old-finished", "Make the factory loop on goals")
    p, f = "factory", "old-finished"
    unsealed = [
        _line("s001", "2026-11-28T13:13:53Z", p, f, kind="feature", actor="orchestrator", status="running",
              start="2026-11-28T13:13:53Z", phase="intake"),
        _line("s002", "2026-11-28T13:20:00Z", p, f, kind="agent_call", actor="maker", node="P1", iteration=1,
              status="running", start="2026-11-28T13:20:00Z", model="opus-5-5"),
    ]
    key = b"0" * 64
    (folder / "record.key").write_bytes(key)
    (folder / "record.sealed").write_text("sealed\n")
    sealed = _seal(key, [
        _line("s002", "2026-11-28T14:00:00Z", p, f, kind="agent_call", status="done", end="2026-11-28T14:00:00Z",
              duration_s=2400, exit_code=0),
        _line("s003", "2026-11-28T14:01:00Z", p, f, kind="agent_call", actor="checker", node="P1", iteration=1,
              status="running", start="2026-11-28T14:01:00Z", model="fable-5-2"),
        _line("s003", "2026-11-28T14:30:00Z", p, f, kind="agent_call", status="done", end="2026-11-28T14:30:00Z",
              duration_s=1740, exit_code=0, verdict="approved"),
        _line("s004", "2026-11-28T14:31:00Z", p, f, kind="tests_run", actor="kit", status="done", passed=12,
              failed=0, start="2026-11-28T14:31:00Z", end="2026-11-28T14:31:30Z"),
        _line("s001", "2026-11-29T19:45:52Z", p, f, phase="intake", status="done", end="2026-11-29T19:45:52Z",
              leftovers=[], plain="Shipped: pull request 40 merged."),
        _line("s005", "2026-11-29T19:57:16Z", p, f, kind="agent_call", actor="summaries", status="running",
              start="2026-11-29T19:57:16Z", model="claude-haiku-5-5"),
        _line("s005", "2026-11-29T19:57:18Z", p, f, kind="agent_call", status="done", end="2026-11-29T19:57:18Z",
              duration_s=2.4, exit_code=0),
    ])
    _write(folder / "trace.jsonl", unsealed + sealed)
    _plan(folder, [("P1", "The work loop", "The loop runs each part until its check passes.")])
    return folder


def _plan(folder, pieces):
    """plan.json as the kit writes it (factory/factory-v2 has one)."""
    (folder / "plan.json").write_text(json.dumps({
        "v": 1, "generated": "2026-11-28T13:25:19Z", "source": "GRAPH.yaml",
        "pieces": [{"id": i, "name": n, "purpose": purpose, "depends_on": [], "stage": 1} for i, n, purpose in pieces],
        "stages": [{"n": 1, "name": "Engine", "purpose": "Build the engine.", "members": [p[0] for p in pieces]}]}))


def make_old_sealed(home):
    """a fully sealed build closed on 2026-11-29's shape: every line sealed, a chain that holds, no anchor, closed."""
    folder = _build(home, "notes", "old-sealed", "Memory core")
    p, f = "notes", "old-sealed"
    key = b"1" * 64
    (folder / "record.key").write_bytes(key)
    (folder / "record.sealed").write_text("sealed\n")
    _write(folder / "trace.jsonl", _seal(key, [
        _line("s001", "2026-11-29T19:57:44Z", p, f, kind="feature", actor="orchestrator", status="running",
              start="2026-11-29T19:57:44Z"),
        _line("s002", "2026-11-29T20:00:00Z", p, f, kind="agent_call", actor="maker", node="M1", iteration=1,
              status="running", start="2026-11-29T20:00:00Z", model="opus-5-5"),
        _line("s002", "2026-11-29T21:00:00Z", p, f, kind="agent_call", status="done", end="2026-11-29T21:00:00Z",
              duration_s=3600, exit_code=0, verdict="approved"),
        _line("s001", "2026-11-29T22:00:17Z", p, f, status="done", end="2026-11-29T22:00:17Z", leftovers=[]),
    ]))
    return folder


def make_old_abandoned(home, project="demo", build_id="old-abandoned", title="Greeter rehearsal"):
    """The demo rehearsals' shape: unsealed, a part stopped, quiet since 2026-11-20, never finished."""
    folder = _build(home, project, build_id, title)
    p, f = project, build_id
    _write(folder / "trace.jsonl", [
        _line("s001", "2026-11-20T19:43:35Z", p, f, kind="feature", actor="orchestrator", status="running",
              start="2026-11-20T19:43:35Z"),
        _line("s002", "2026-11-20T19:43:40Z", p, f, kind="agent_call", actor="maker", node="G1", iteration=1,
              status="running", start="2026-11-20T19:43:40Z", model="opus-5-5"),
        _line("s002", "2026-11-20T19:44:10Z", p, f, kind="agent_call", status="failed", end="2026-11-20T19:44:10Z",
              duration_s=30, exit_code=1),
        _line("s003", "2026-11-20T19:44:16Z", p, f, kind="loop_stop", actor="kit", node="G1", status="done",
              reason="no_progress", start="2026-11-20T19:44:16Z"),
    ])
    return folder


def make_home(home):
    """The browser check's home (tests/browser/dashboard-ui.js): the five shapes and two more old builds."""
    (Path(home) / "runs").mkdir(parents=True)
    make_old_finished(home)
    make_old_sealed(home)
    make_old_abandoned(home)
    make_old_abandoned(home, "proj", "old-first-try", "First try")
    make_old_abandoned(home, "toy", "old-shout", "Shout toy test")
    lib.anchor_path(make_with_kit(home, "toy", "new-no-anchor", "New build, anchor deleted")).unlink()
    make_with_kit(home, "toy", "active", "Active build")


def make_with_kit(home, project, build_id, title, finish_parts=True):
    """A build the current kit writes: sealed and anchored."""
    folder = _build(home, project, build_id, title)
    _plan(folder, [("P1", "Say hello", "The tool says hello.")])
    (folder / "trace.jsonl").write_text("")
    with mock.patch.dict(os.environ, {"FACTORY_NOW": NEW_NOW}):
        lib.append(folder, {"kind": "feature", "actor": "orchestrator", "status": "running", "start": NEW_NOW})
        span = lib.append(folder, {"kind": "agent_call", "actor": "maker", "node": "P1", "iteration": 1,
                                   "status": "running", "start": NEW_NOW, "model": "opus-5-5"})
        if finish_parts:
            lib.append(folder, {"span_id": span, "kind": "agent_call", "status": "done", "end": NEW_NOW,
                                "duration_s": 60, "exit_code": 0, "verdict": "approved"})
    return folder


class OlderBuildsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-older-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"
        (self.home / "runs").mkdir(parents=True)
        self.old_finished = make_old_finished(self.home)
        self.old_sealed = make_old_sealed(self.home)
        self.old_abandoned = make_old_abandoned(self.home)
        self.new_no_anchor = make_with_kit(self.home, "toy", "new-no-anchor", "New build, anchor deleted")
        self.active = make_with_kit(self.home, "toy", "active", "Active build")
        self.assertTrue(lib.anchor_path(self.new_no_anchor).is_file())
        lib.anchor_path(self.new_no_anchor).unlink()

    def tearDown(self):
        self._tmp.cleanup()

    def builds(self):
        return {"%s/%s" % (b["project"], b["id"]): b for b in lib.list_builds(self.home, NOW)}

    def test_old_finished_build_is_made_with_an_older_factory_and_finished(self):
        board = lib.board(self.old_finished, NOW)
        self.assertEqual(lib.record_era(self.old_finished), lib.ERA_OLDER)
        self.assertEqual(board["record"]["era"], "older")
        self.assertEqual(board["build"]["state"], "done", "the summary writer's calls do not reopen a finish")
        simple = board["simple"]
        self.assertEqual(simple["older"], {"label": "Made with an older Factory",
                                           "note": "Not verified: this build was made before Factory sealed "
                                                   "its records."})
        # its plain status read from the record as it is, marked not verified
        self.assertEqual((simple["word"], simple["word_key"]), ("Done", "done"))
        self.assertEqual(simple["line"], "Everything is finished. Nothing is left to do.")
        self.assertIsNone(simple["alert"], "no 'changed outside Factory' alarm on an older build")
        self.assertNotIn(lib.RECORD_DOUBT_WARNING, board["warnings"])
        self.assertNotIn("changed outside Factory", json.dumps(simple))
        # nothing checked, no badges, nothing from the record shown as verified
        self.assertEqual(board["goals"]["items"], [])
        self.assertEqual(board["goal_results"], [])
        self.assertNotIn("badges", json.dumps(board["goals"]))
        self.assertEqual(simple["safety"]["tone"], "none")
        self.assertEqual(simple["asked"]["missing"], lib.ASKED_MISSING)
        self.assertEqual(simple["activity"]["missing"], lib.OLDER_ACTIVITY)
        entry = self.builds()["factory/old-finished"]
        self.assertEqual((entry["simple_word"], entry["simple_key"], entry["older"], entry["old"]),
                         ("Done", "done", True, False))
        self.assertEqual(entry["older_label"], "Made with an older Factory")
        self.assertEqual(entry["state_word"], "Finished")

    def test_authority_still_fails_closed_on_older_records(self):
        # display only: the one authority reader keeps refusing the mixed record, as before
        trusted, findings = lib.trusted_record(self.old_finished, readonly=True)
        self.assertEqual(trusted, [])
        self.assertTrue(findings)
        trusted, findings = lib.trusted_record(self.new_no_anchor, readonly=True)
        self.assertEqual(trusted, [])
        self.assertTrue(any("anchor" in why for why in findings))

    def test_old_sealed_build_shows_no_checked_results(self):
        board = lib.board(self.old_sealed, NOW)
        self.assertEqual(board["record"]["era"], "older")
        self.assertEqual(board["goals"]["items"], [])
        self.assertEqual(board["simple"]["word"], "Done")
        self.assertTrue(self.builds()["notes/old-sealed"]["older"])

    def test_old_abandoned_build_is_old_not_finished(self):
        board = lib.board(self.old_abandoned, NOW)
        simple = board["simple"]
        self.assertEqual((simple["word"], simple["word_key"], simple["old"]), ("Old, not finished", "old", True))
        self.assertEqual(simple["line"], "Nothing has happened in this build for 11 days, and it was never finished.")
        entry = self.builds()["demo/old-abandoned"]
        self.assertEqual((entry["simple_word"], entry["state_word"], entry["old"], entry["older"]),
                         ("Old, not finished", "Old, not finished", True, True))
        self.assertNotIn(entry["simple_word"], ("Stuck", "Stalled"))

    def test_old_builds_are_listed_after_active_ones(self):
        order = ["%s/%s" % (b["project"], b["id"]) for b in lib.list_builds(self.home, NOW)]
        self.assertEqual(order[-1], "demo/old-abandoned")
        self.assertEqual([b["old"] for b in lib.list_builds(self.home, NOW)], [False, False, False, False, True])

    def test_the_old_setting(self):
        (self.home / "config.json").write_text(json.dumps({"timers": {"old_s": 30 * 86400}}))
        entry = self.builds()["demo/old-abandoned"]
        self.assertFalse(entry["old"])
        self.assertEqual(entry["simple_word"], "Stuck")
        self.assertEqual(lib.old_after_s({"timers": {"old_s": 3600}}), 3600)
        self.assertEqual(lib.old_after_s({"timers": {}}, self.home), lib.OLD_AFTER_S)

    def test_new_build_with_its_anchor_deleted_still_warns(self):
        board = lib.board(self.new_no_anchor, NOW)
        self.assertEqual(board["record"]["era"], "current")
        self.assertIn(lib.RECORD_DOUBT_WARNING, board["warnings"])
        self.assertIsNone(board["simple"]["older"])
        self.assertIn("changed outside Factory", board["simple"]["alert"])
        self.assertFalse(self.builds()["toy/new-no-anchor"]["older"])

    def test_new_build_with_its_anchor_and_marker_deleted_still_warns(self):
        (self.new_no_anchor / "record.anchored").unlink()
        self.assertEqual(lib.record_era(self.new_no_anchor), lib.ERA_NO_ANCHOR)
        board = lib.board(self.new_no_anchor, NOW)
        self.assertIn(lib.RECORD_DOUBT_WARNING, board["warnings"])
        self.assertIn("changed outside Factory", board["simple"]["alert"])
        self.assertIsNone(board["simple"]["older"])
        self.assertEqual(board["goal_results"], [])

    def test_an_anchor_era_line_kind_makes_a_record_new(self):
        # an old timestamp does not make a record older when it holds a line only the anchoring kit writes
        lines = lib.raw_lines(self.old_abandoned)
        lines.append(_line("s009", "2026-11-20T19:45:00Z", "demo", "old-abandoned", kind="owner_request",
                           text="Make a greeter"))
        _write(self.old_abandoned / "trace.jsonl", lines)
        self.assertEqual(lib.record_era(self.old_abandoned), lib.ERA_NO_ANCHOR)

    def test_active_build_and_the_kit_record_are_current(self):
        self.assertEqual(lib.record_era(self.active), lib.ERA_CURRENT)
        entry = self.builds()["toy/active"]
        self.assertEqual((entry["simple_key"], entry["old"], entry["older"]), ("needs", False, False))


if __name__ == "__main__":
    unittest.main()
