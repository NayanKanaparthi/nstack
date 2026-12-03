"""A closed build never says Done while a part did not finish or a planned gate was never recorded.

The fixture is a small made-up build (shop/basket), not the owner's data, with the shape the owner hit:
- part C stopped (no progress); after it stopped, a later plan added part D with the same name, which was
  approved and merged: C was redone by D, so it shows "Replaced by a later try" and the pair counts as one part;
- part B was approved, then rejected, and stopped at its round limit; it was never redone: it did not finish;
- the build was closed with `factory finish`, and build.json names GATE B as a stop time, but the record never
  recorded GATE B (no wait for it, no gate-b phase).
The build list then says "Needs you" with "Finished, but 1 part did not finish ...", the page counts 2 of 3
parts done and 1 stopped, and "What should I do next?" names B with words to copy, and says the gate was never
recorded. Controls: a later part with the same name that was in the plan before the stop does not replace it;
a build with every part done and its gate recorded still says Done.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as _v3  # noqa: F401  (puts the kit's scripts on the path)

import factorylib as lib  # noqa: E402

NOW = "2026-06-02T18:00:00Z"


def _at(minute):
    return "2026-06-01T10:%02d:00Z" % minute


def _plan(folder, name, generated, pieces):
    (folder / name).write_text(json.dumps({
        "v": 1, "generated": generated, "source": "GRAPH.yaml",
        "pieces": [{"id": i, "name": n, "purpose": "The %s part." % n.lower(), "depends_on": [], "stage": 1}
                   for i, n in pieces],
        "stages": [{"n": 1, "name": "Build", "purpose": "Build it.", "members": [p[0] for p in pieces]}]}))


class Shop(object):
    """Writes the record through the kit itself (sealed and anchored), with fixed times."""

    def __init__(self, home, build_id, gate_b_recorded=False, b_redone=False, d_added_late=True, project="shop",
                 title="Basket with totals", extra_meta=None):
        self.folder = Path(home) / "runs" / project / build_id
        self.folder.mkdir(parents=True)
        (self.folder / "build.json").write_text(json.dumps(dict({
            "project": project, "build": build_id, "title": title, "started": _at(0),
            "stop_times": [{"label": "GATE B", "at": "2026-06-01T14:00:00Z", "plain": "Release decision"}]},
            **(extra_meta or {}))))
        (self.folder / "trace.jsonl").write_text("")
        _plan(self.folder, "plan.json", _at(1), [("A", "Add to basket"), ("B", "Basket total"),
                                                ("C", "Show totals with tax")]
              + ([("D", "Show totals with tax")] if not d_added_late else []))
        if d_added_late:
            _plan(self.folder, "plan-20260601T103500Z.json", _at(35),
                  [("A", "Add to basket"), ("B", "Basket total"), ("C", "Show totals with tax"),
                   ("D", "Show totals with tax")])
        self.add(_at(0), kind="feature", actor="orchestrator", status="running", start=_at(0), span_id="f1")
        self.add(_at(1), kind="phase", actor="orchestrator", status="running", start=_at(1), phase="gate-a",
                 span_id="ga")
        self.add(_at(1), kind="wait", actor="orchestrator", waiting_on="human", status="running", start=_at(1),
                 gate="GATE A", span_id="wa")
        self.add(_at(2), span_id="wa", status="done", end=_at(2), answer="Yes.")
        self.add(_at(2), span_id="ga", kind="phase", status="done", end=_at(2))
        self.part("A", 3, "approved")
        self.part("B", 10, "approved")
        self.add(_at(14), kind="merge", node="B", commit="b1", start=_at(14))
        self.part("B", 15, "rejected", attempt=2)
        if b_redone:
            self.part("B", 20, "approved", attempt=3)
        else:
            self.add(_at(20), kind="loop_stop", node="B", reason="round_limit", round=4, start=_at(20))
        self.add(_at(25), kind="agent_call", actor="maker", node="C", iteration=1, status="running",
                 start=_at(25), model="opus-5-5", span_id="c1")
        self.add(_at(30), span_id="c1", kind="agent_call", status="failed", end=_at(30), exit_code=1)
        self.add(_at(31), kind="loop_stop", node="C", reason="no_progress", round=2, start=_at(31))
        self.part("D", 40, "approved")
        self.add(_at(45), kind="merge", node="D", commit="d1", start=_at(45))
        if gate_b_recorded:
            self.add(_at(46), kind="wait", actor="orchestrator", waiting_on="human", status="running",
                     start=_at(46), gate="GATE B", span_id="wb")
            self.add(_at(47), span_id="wb", status="done", end=_at(47), answer="Release it.")
        self.add(_at(50), span_id="f1", status="done", end=_at(50), leftovers=[])

    def add(self, when, **fields):
        with mock.patch.dict(os.environ, {"FACTORY_NOW": when}):
            lib.append(self.folder, fields)

    def part(self, node, minute, verdict, attempt=1):
        maker, checker = "%s-m%d" % (node, attempt), "%s-c%d" % (node, attempt)
        self.add(_at(minute), kind="agent_call", actor="maker", node=node, iteration=attempt, status="running",
                 start=_at(minute), model="opus-5-5", span_id=maker)
        self.add(_at(minute + 1), span_id=maker, kind="agent_call", status="done", end=_at(minute + 1),
                 exit_code=0)
        self.add(_at(minute + 2), kind="agent_call", actor="checker", node=node, iteration=attempt,
                 status="running", start=_at(minute + 2), model="fable-5-2", span_id=checker)
        self.add(_at(minute + 3), span_id=checker, kind="agent_call", status="done", end=_at(minute + 3),
                 exit_code=0, verdict=verdict)


def make_home(home):
    """The browser check's home (tests/browser/dashboard-ui.js, T-DB-113): the basket build alone."""
    Shop(home, "basket")


class FinishedHonestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-honest-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"

    def tearDown(self):
        self._tmp.cleanup()

    def board(self, shop):
        return lib.board(shop.folder, NOW)

    def test_a_part_redone_by_a_later_part_of_the_same_name_is_replaced(self):
        board = self.board(Shop(self.home, "basket"))
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertEqual(pieces["C"]["state"], "replaced")
        self.assertEqual(pieces["C"]["state_label"], "Replaced by a later try")
        self.assertEqual(pieces["C"]["replaced_by"], "D")
        self.assertEqual(pieces["D"]["state"], "done")
        self.assertEqual(pieces["B"]["state"], "stopped")
        counts = board["owner"]["counts"]
        self.assertEqual((counts["total"], counts["done"], counts["stopped"], counts["replaced"]), (3, 2, 1, 1))
        items = {i["id"]: i for i in board["simple"]["list"]["items"]}
        self.assertEqual((items["C"]["kind"], items["C"]["word"]), ("replaced", "Replaced by a later try"))
        self.assertEqual(items["C"]["why"], "A later try of the same part took its place.")

    def test_a_closed_build_with_a_part_that_did_not_finish_never_says_done(self):
        simple = self.board(Shop(self.home, "basket"))["simple"]
        self.assertEqual((simple["word"], simple["word_key"]), ("Needs you", "needs"))
        self.assertEqual(simple["line"], "Finished, but 1 part did not finish, and a planned step was never "
                                         "recorded.")
        self.assertEqual(simple["answer"]["text"], "2 of 3 parts are done. 1 stopped before the end.")
        self.assertIsNone(simple["next"]["text"])
        self.assertEqual(simple["next"]["actions"], [
            {"title": "Look at Basket total. It did not finish.",
             "say": "Look at why Basket total did not finish, then run it again."},
            {"title": "This step was never recorded: Release decision.",
             "say": "Show me what this build changed so I can review it."}])
        self.assertNotIn("Nothing is left to do", json.dumps(simple))
        self.assertNotIn("This build is done", json.dumps(simple))
        entry = [b for b in lib.list_builds(self.home, NOW) if b["id"] == "basket"][0]
        self.assertEqual((entry["simple_word"], entry["simple_key"]), ("Needs you", "needs"))
        self.assertEqual(entry["simple_line"], simple["line"])

    def test_only_the_gate_missing(self):
        simple = self.board(Shop(self.home, "basket", b_redone=True))["simple"]
        self.assertEqual(simple["word_key"], "needs")
        self.assertEqual(simple["line"], "Finished, but a planned step was never recorded: Release decision.")
        # the headline never sounds finished next to Needs you (and is never green)
        self.assertEqual(simple["answer"]["text"], "All 3 parts are done. A planned step was never recorded.")
        self.assertNotIn("works", [p.get("tone") for p in simple["answer"]["parts"]])
        self.assertEqual([a["title"] for a in simple["next"]["actions"]],
                         ["This step was never recorded: Release decision."])

    def test_only_a_part_missing(self):
        simple = self.board(Shop(self.home, "basket", gate_b_recorded=True))["simple"]
        self.assertEqual(simple["line"], "Finished, but 1 part did not finish.")
        self.assertEqual([a["say"] for a in simple["next"]["actions"]],
                         ["Look at why Basket total did not finish, then run it again."])

    def test_control_everything_done_and_the_gate_recorded_still_says_done(self):
        simple = self.board(Shop(self.home, "basket", gate_b_recorded=True, b_redone=True))["simple"]
        self.assertEqual((simple["word"], simple["line"]), ("Done", "Everything is finished. Nothing is left to do."))
        self.assertEqual(simple["next"]["text"], "Nothing. This build is done.")

    def test_control_a_same_name_part_planned_before_the_stop_does_not_replace_it(self):
        board = self.board(Shop(self.home, "basket", d_added_late=False))
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertEqual(pieces["C"]["state"], "stopped")
        self.assertNotIn("replaced_by", {k for k, v in pieces["C"].items() if v})
        self.assertEqual(board["owner"]["counts"]["stopped"], 2)
        self.assertEqual(board["simple"]["line"], "Finished, but 2 parts did not finish, and a planned step was "
                                                  "never recorded.")


if __name__ == "__main__":
    unittest.main()
