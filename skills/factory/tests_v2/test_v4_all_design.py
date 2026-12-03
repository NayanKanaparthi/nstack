"""Where the design step (fv4-w-design) meets the rest of fv4-all.

- issue 21: the screenshot sandbox may still read the Playwright tools it runs, wherever the owner keeps them;
- issue 13: a design reviewer stopped by a usage limit opens the owner's question like every other call;
- issue 35: the owner's words can name the designer and the design reviewer;
- issue 27: the design brief is never merged, and the project's own DESIGN.md is never replaced;
- the dashboard: design calls are never builder tries and never change a piece's state;
- fv4-int's owner_request: the designer gets the owner's real words, the same ones factory status shows.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3  # noqa: F401  (puts the kit's scripts on the path)
from tests_v2.test_v4_finished_honest import NOW, Shop, _at

import decide  # noqa: E402
import design  # noqa: E402
import factorylib as lib  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec")


class DecisionsNameTheDesignRoles(unittest.TestCase):
    def test_the_owner_s_words_can_name_the_designer_and_the_design_reviewer(self):
        self.assertEqual(decide.roles_named("the designer may use the smaller model"), ["designer"])
        self.assertEqual(decide.roles_named("let the design reviewer use the smaller model"), ["design-reviewer"])
        self.assertEqual(decide.roles_named("the designers and the design reviewers may think longer"),
                         ["designer", "design-reviewer"])
        for role in ("designer", "design-reviewer"):
            self.assertIn(role, decide.roles_named("every role may use the smaller model"))
        self.assertEqual(decide.roles_named("use the cheaper model for builders"), ["maker"])  # the control


class _ShopWithDesign(Shop):
    """The basket build where D had a designer call before its builder and a design review after its approval."""

    def part(self, node, minute, verdict, attempt=1):
        if node == "D":
            self.add(_at(minute - 3), kind="agent_call", actor="designer", node="D", call="design.D.brief-1",
                     status="running", start=_at(minute - 3), model="claude-sonnet-5-5", span_id="d-brief")
            self.add(_at(minute - 2), span_id="d-brief", kind="agent_call", status="done", end=_at(minute - 2),
                     exit_code=0)
        Shop.part(self, node, minute, verdict, attempt)
        if node == "D":
            self.add(_at(minute + 4), kind="agent_call", actor="design-reviewer", node="D",
                     call="design.D.review-1", status="running", start=_at(minute + 4), model="gpt-5.6-sol",
                     span_id="d-review")
            self.add(_at(minute + 5), span_id="d-review", kind="agent_call", status="done", end=_at(minute + 5),
                     exit_code=0)


class DesignCallsOnTheBoard(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-alldesign-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"

    def tearDown(self):
        self._tmp.cleanup()

    def test_design_calls_are_never_builder_tries_and_leave_a_done_part_done(self):
        shop = _ShopWithDesign(self.home, "basket", gate_b_recorded=True, b_redone=True)
        board = lib.board(shop.folder, NOW)
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertEqual(pieces["D"]["state"], "done")
        labels = {row["key"]: row["label"] for row in pieces["D"]["calls"]}
        self.assertEqual(labels["d-brief"], "Design brief")
        self.assertEqual(labels["d-review"], "Design review")
        self.assertEqual([r["label"] for r in pieces["D"]["calls"] if r["key"] not in ("d-brief", "d-review")],
                         ["Try 1", "Review 1"])
        self.assertNotIn("Try 2", json.dumps(pieces["D"]))


class OwnerWordsReachTheDesigner(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-alldesign-words-", dir="/tmp")
        root = Path(self._tmp.name)
        self.state = root / "state"
        self.repo = root / "repo"
        self.repo.mkdir()
        self.folder = self.state / "runs" / "toy" / "b1"
        self.folder.mkdir(parents=True)
        (self.folder / "build.json").write_text(json.dumps({"project": "toy", "build": "b1", "id": "b1",
                                                            "title": "Tasks"}))
        (self.folder / "trace.jsonl").write_text("")
        self.patch = mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.state)})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self._tmp.cleanup()

    def test_the_designer_gets_the_words_factory_saved_from_the_owner(self):
        import importlib
        factory = importlib.import_module("factory")
        words = "A calm tasks page my team can scan in five seconds."
        self.assertTrue(factory._save_request(self.folder, words))
        # a later line of the same kind never replaces the owner's first words (fv4-int keeps the first)
        lib.append(self.folder, {"kind": "owner_request", "actor": "owner", "text": "something else"})
        self.assertEqual(factory.owner_request(self.folder), words)
        self.assertEqual(design.owner_words(self.folder), words)

    def test_control_without_the_line_the_build_title_is_used(self):
        self.assertEqual(design.owner_words(self.folder), "The build is called: Tasks")


class PlaywrightToolsStayReadable(unittest.TestCase):
    def test_the_screenshot_sandbox_may_read_the_playwright_tools_it_runs(self):
        module = os.path.expanduser("~/Desktop/some-project/node_modules/playwright")
        browsers = os.path.expanduser("~/Documents/pw-browsers")
        cfg = {"design": {"playwright_module": module, "node": "/usr/local/bin/node"}}
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": browsers}):
            paths = design.tool_read_paths(cfg)
        self.assertIn(module, paths)
        self.assertIn(browsers, paths)
        self.assertIn("/usr/local/bin", paths)

    @NEEDS_MAC
    def test_a_project_sandbox_given_tool_folders_may_read_them_inside_the_personal_areas(self):
        import tempfile
        folder = tempfile.mkdtemp(prefix="fx-alldesign-box-", dir="/tmp")
        self.addCleanup(lambda: os.rmdir(folder))
        build_folder = tempfile.mkdtemp(prefix="fx-alldesign-build-", dir="/tmp")
        self.addCleanup(lambda: os.rmdir(build_folder))
        build = Path(build_folder)
        module = os.path.realpath(os.path.expanduser("~/Desktop")) + "/some-project/node_modules/playwright"
        box = sandbox.for_project({"sandbox": {"mode": "on"}}, build, [folder], what="the screenshots",
                                  read=[module])
        try:
            self.assertIn('(subpath "%s")' % module, box.profile)
            part = box.variant([folder], what="the check")
            self.assertIn('(subpath "%s")' % module, part.profile)
        finally:
            box.close()

    @NEEDS_MAC
    def test_the_design_step_gives_its_screenshot_sandbox_the_tool_folders(self):
        from tests_v2.test_w_design import DesignHome, FAKE_SHOT, PY

        class Run(DesignHome):
            def runTest(self):
                pass

        case = Run()
        case.addCleanup = self.addCleanup
        case.setUp()
        self.addCleanup(case.tearDown)
        shot = case.root / "shot.py"
        shot.write_text(FAKE_SHOT)
        module = os.path.expanduser("~/Desktop/some-project/node_modules/playwright")
        case.write_settings(design_settings={"screenshot_cmd": [PY, str(shot), "{url}", "{out}", "1",
                                                                str(case.root / "shots.jsonl")],
                                             "playwright_module": module})
        real = sandbox.for_project
        seen = []

        def spy(*args, **kwargs):
            seen.append(kwargs)
            return real(*args, **kwargs)

        with mock.patch.object(sandbox, "for_project", side_effect=spy):
            case.hooks().design_brief("P1")
        shots = [k for k in seen if "screenshots" in str(k.get("what"))]
        self.assertTrue(shots, seen)
        self.assertTrue(all(module in (k.get("read") or []) for k in shots), shots)


@NEEDS_MAC
class DesignReviewerUsageLimit(unittest.TestCase):
    def test_a_design_reviewer_stopped_by_a_usage_limit_opens_the_owner_s_question(self):
        from tests_v2.test_w_design import ReviewRecorded, FAKE_SHOT, PY

        class Run(ReviewRecorded):
            def runTest(self):
                pass

        case = Run()
        case.addCleanup = self.addCleanup
        case.setUp()
        self.addCleanup(case.tearDown)
        shot = case.root / "shot.py"
        shot.write_text(FAKE_SHOT)
        case.write_settings(design_settings={"screenshot_cmd": [PY, str(shot), "{url}", "{out}", "1",
                                                                str(case.root / "shots.jsonl")]})
        hooks = case.hooks()
        hooks.design_brief("P1")
        # from now on the stand-in model is out of usage, the way Claude Code says it
        text = case.claude.read_text().replace(
            'else:\n    print("Here is my review.")',
            'else:\n    print("Claude AI usage limit reached|1796300000")\n    sys.exit(1)\n    print("Here is my review.")')
        case.claude.write_text(text)
        case.approve_round()
        hooks.design_review("P1", 1)
        stops = case.lines("usage_stop")
        self.assertEqual([(s["role"], s["node"]) for s in stops], [("design-reviewer", "P1")], case.lines())


@NEEDS_MAC
class TheBriefIsNeverMerged(unittest.TestCase):
    def project(self, before=None):
        from tests_v2 import v3b_support as sup
        project = sup.Project("fx-alldesign-keep-", pieces=("price",))
        self.addCleanup(project.close)
        for relative, text in (before or {}).items():
            (project.repo / relative).write_text(text)
        sup.git(project.repo, "add", "-A")
        sup.git(project.repo, "commit", "-q", "--allow-empty", "-m", "the project before the build")
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project, sup

    def brief_line(self, project, name):
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(project.state)}):
            lib.append(project.build_dir, {"kind": "design_brief", "node": "P1", "result": "written",
                                           "copy_file": name, "start": lib.now()})

    def test_the_brief_beside_the_owner_s_design_file_is_not_merged_and_the_file_is_kept(self):
        mine = "# Our own design notes, here before the build\n"
        project, sup = self.project({"DESIGN.md": mine})
        self.brief_line(project, "DESIGN.factory.md")
        from tests_v2.test_v3_rt3_merge import probe
        out = probe(project, files={"price.py": sup.PRICE_GOOD, "DESIGN.factory.md": "# Design brief\n"}, gate=True)
        self.assertEqual(len(out["merged"]), 1, out)
        self.assertNotIn("DESIGN.factory.md", out["merged"][0]["paths"])
        self.assertFalse(project.main_has("DESIGN.factory.md"))
        self.assertEqual(sup.git(project.repo, "show", "HEAD:DESIGN.md").stdout, mine)

    def test_control_a_change_to_the_owner_s_design_file_is_refused(self):
        mine = "# Our own design notes, here before the build\n"
        project, sup = self.project({"DESIGN.md": mine})
        self.brief_line(project, "DESIGN.factory.md")
        from tests_v2.test_v3_rt3_merge import probe
        out = probe(project, files={"price.py": sup.PRICE_GOOD, "DESIGN.md": "# replaced\n"}, gate=True)
        self.assertEqual(out["merged"], [], out)
        self.assertIn("DESIGN.md (replaced)", " ".join(out["verdicts"][-1]["sent_back"]))
        self.assertEqual(sup.git(project.repo, "show", "HEAD:DESIGN.md").stdout, mine)


# ---------------------------------------------------------------------------
# the look on the dashboard (also the browser check's home: make_look_home)
# ---------------------------------------------------------------------------

def _png(width, height, rows):
    """A small real PNG: `rows` is a list of (r, g, b) bands from top to bottom."""
    import struct
    import zlib
    raw = b""
    band = max(1, height // max(1, len(rows)))
    for y in range(height):
        r, g, b = rows[min(len(rows) - 1, y // band)]
        raw += b"\x00" + bytes((r, g, b)) * width

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


LOOK_ANSWERS = [
    {"item": "hierarchy", "answer": "The page title is clear, and Add to basket is the one main button."},
    {"item": "spacing", "answer": "The rows line up, but the totals box sits 6 pixels lower than the list."},
    {"item": "type", "answer": "Three text sizes, used the same way on both pages."},
    {"item": "colour", "answer": "Colour is used only for the total and the main button."},
    {"item": "states", "answer": "The empty basket is shown with one line; loading is not shown in the pictures."},
    {"item": "ai_signs", "answer": "A soft shadow under every card; nothing else."}]


class LookShop(Shop):
    """The basket build where part D (Show totals with tax) is a web part that took the design step: a designer call
    before its builder, a design review after its approval, two real pictures of its pages."""

    def __init__(self, home, build_id, approved=False, finding=False, **kwargs):
        Shop.__init__(self, home, build_id, gate_b_recorded=True, b_redone=True, **kwargs)
        self.add(_at(51), kind="verdict", node="D", round=1, verdict="approved", judged_by="checker",
                 rubric_pass=["G1.1"], rubric_fail=[], start=_at(51))
        self.add(_at(51), kind="design_brief", node="D", result="written", copy_file="DESIGN.md",
                 file="design/D/brief-1.md", start=_at(51))
        shots = []
        for index, (page, bands) in enumerate((("/", [(250, 250, 250), (32, 32, 32), (250, 250, 250)]),
                                               ("/?empty=1", [(250, 250, 250), (230, 230, 230)]))):
            name = "design/D/shots-1/%02d-%s.png" % (index + 1, "home" if page == "/" else "empty-1")
            data = _png(160, 100, bands)
            target = self.folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            shots.append({"page": page, "file": name, "sha256": lib.hashlib.sha256(data).hexdigest()})
        self.add(_at(52), kind="design_review", node="D", round=1, result="recorded", verdict=None,
                 note_to_owner=design.NEEDS_PERSON, shots=shots, answers=LOOK_ANSWERS,
                 fix_first=["Line the totals box up with the list."],
                 design_notes=["The main button Add to basket has text contrast 3.1 to 1 on one page, under 4.5 to 1."],
                 file="design/D/review-1.md", model="gpt-5.6-sol", start=_at(52))
        if approved:
            self.add(_at(53), kind="design_approval", node="D", by="owner",
                     note="I looked at both pages; the totals box is fine for now.", start=_at(53))
        if finding:
            self.add(_at(54), kind="explorer_finding", finding="D-1-f1", piece="D", goal=None, session="D-1",
                     what_did="Added the same item twice.", expected="Two rows.", happened="One row with count 1.",
                     proposed_test="Adding an item twice shows two rows.", start=_at(54))

    def part(self, node, minute, verdict, attempt=1):
        if node == "D":
            self.add(_at(minute - 3), kind="agent_call", actor="designer", node="D", call="design.D.brief-1",
                     status="running", start=_at(minute - 3), model="claude-sonnet-5-5", span_id="d-brief")
            self.add(_at(minute - 2), span_id="d-brief", kind="agent_call", status="done", end=_at(minute - 2),
                     exit_code=0)
        Shop.part(self, node, minute, verdict, attempt)
        if node == "D":
            self.add(_at(minute + 4), kind="agent_call", actor="design-reviewer", node="D",
                     call="design.D.review-1", status="running", start=_at(minute + 4), model="gpt-5.6-sol",
                     span_id="d-review")
            self.add(_at(minute + 5), span_id="d-review", kind="agent_call", status="done", end=_at(minute + 5),
                     exit_code=0)


def make_look_home(home):
    """The browser check's home (tests/browser/dashboard-ui.js, T-DB-120 to T-DB-122): shop/look waits for the
    owner's look and has an explorer finding nobody acted on; shop/look-ok has the owner's approval."""
    LookShop(home, "look", finding=True)
    LookShop(home, "look-ok", approved=True)


class TheLookOnTheBoard(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-alldesign-look-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_closed_build_whose_look_waits_for_the_owner_says_needs_you(self):
        shop = LookShop(self.home, "look")
        simple = lib.board(shop.folder, NOW)["simple"]
        self.assertEqual((simple["word"], simple["line"]),
                         ("Needs you", "Finished, but the look of Show totals with tax needs you to check it."))
        look = simple["looks"][0]
        self.assertEqual((look["id"], look["word"], look["line"]),
                         ("D", "Needs a person to check", "Needs a person to check: the look"))
        self.assertEqual([n["about"] for n in look["review_notes"]][:2], ["What matters most", "Spacing and lining up"])
        self.assertEqual(look["check_notes"], ["The main button Add to basket has text contrast 3.1 to 1 on one "
                                               "page, under 4.5 to 1."])
        self.assertEqual([s["page"] for s in look["shots"]], ["/", "/?empty=1"])
        self.assertNotIn("pass", json.dumps(look).lower().replace("never a pass", ""))
        step = simple["next"]["actions"][0]
        self.assertEqual(step["title"], "Look at the pages of Show totals with tax, then approve the look or send it back.")
        self.assertEqual([c["text"] for c in step["commands"]],
                         ['factory design approve D --note "What I looked at"', "factory design fix D"])
        self.assertIsNone(simple["next"]["text"])
        # the headline does not sound finished, and it is in the Needs you colour, never green
        self.assertEqual(simple["answer"]["text"], "All 3 parts are done. The look still needs you.")
        self.assertEqual({p["tone"] for p in simple["answer"]["parts"]}, {"needs"})
        for text in [simple["line"], look["line"], step["title"], simple["answer"]["text"]] + look["facts"] + [c["label"] for c in step["commands"]]:
            self.assertEqual(lib.plain_check(text), [], text)

    def test_after_the_owner_approves_it_says_you_approved_the_look_with_the_note(self):
        shop = LookShop(self.home, "look-ok", approved=True)
        simple = lib.board(shop.folder, NOW)["simple"]
        self.assertEqual(simple["word"], "Done")
        look = simple["looks"][0]
        self.assertEqual((look["word"], look["line"], look["owner_note"]),
                         ("You approved", "You approved the look",
                          "I looked at both pages; the totals box is fine for now."))
        self.assertNotIn("commands", look)

    def test_a_closed_build_with_an_explorer_finding_nobody_acted_on_says_needs_you(self):
        shop = Shop(self.home, "found", gate_b_recorded=True, b_redone=True)
        self.assertEqual(lib.board(shop.folder, NOW)["simple"]["word"], "Done")  # the control
        shop.add(_at(54), kind="explorer_finding", finding="D-1-f1", piece="D", goal=None, session="D-1",
                 what_did="Added the same item twice.", expected="Two rows.", happened="One row with count 1.",
                 proposed_test="Adding an item twice shows two rows.", start=_at(54))
        simple = lib.board(shop.folder, NOW)["simple"]
        self.assertEqual((simple["word"], simple["line"]),
                         ("Needs you", "Finished, but the explorer found 1 thing you have not looked at."))
        self.assertEqual(simple["next"]["actions"][0]["say"],
                         "Show me what the explorer found in this build and help me decide on each one.")
        # once the owner accepts it, the build is done again
        shop.add(_at(55), kind="explorer_accept", finding="D-1-f1", piece="D", route="amendment", goal="G1.1",
                 by="owner", note="read it", file="explorer/amendments/D-1-f1.json", start=_at(55))
        self.assertEqual(lib.board(shop.folder, NOW)["simple"]["word"], "Done")

    def test_a_look_picture_is_served_only_when_the_sealed_review_names_it_unchanged(self):
        shop = LookShop(self.home, "look")
        rel = "design/D/shots-1/01-home.png"
        status, body = lib.look_shot_bytes(shop.folder, rel)
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertEqual(lib.look_shot_bytes(shop.folder, "design/D/shots-1/other.png")[0], 404)
        self.assertEqual(lib.look_shot_bytes(shop.folder, "design/../trace.jsonl")[0], 404)
        (shop.folder / rel).write_bytes(_png(10, 10, [(1, 2, 3)]))
        self.assertEqual(lib.look_shot_bytes(shop.folder, rel)[0], 409)


# ---------------------------------------------------------------------------
# the build list grouped under each project (display only; also the browser check's home: make_projects_home)
# ---------------------------------------------------------------------------

def make_projects_home(home):
    """Three projects with builds shown and one whose only build is hidden (T-DB-123): shop (one build needs you,
    one done), notes (one done, its plain name recorded in its settings) and toy (one done, one hidden); maps has
    only a hidden build, so it gets no heading."""
    Shop(home, "basket")                                                    # needs you: a gap
    Shop(home, "basket-2", gate_b_recorded=True, b_redone=True)             # done
    Shop(home, "memory", gate_b_recorded=True, b_redone=True, project="notes", title="Notes memory",
         extra_meta={"project_name": "Notes app"})
    Shop(home, "shout", gate_b_recorded=True, b_redone=True, project="toy", title="Shout page")
    Shop(home, "shout-old", gate_b_recorded=True, b_redone=True, project="toy", title="Shout page, first go")
    Shop(home, "routes", gate_b_recorded=True, b_redone=True, project="maps", title="Routes")
    (Path(home) / "config.json").write_text(json.dumps({"hidden_builds": ["toy/shout-old", "maps/routes"]}) + "\n")


class BuildListByProject(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-alldesign-projects-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"
        make_projects_home(self.home)

    def tearDown(self):
        self._tmp.cleanup()

    def test_each_build_carries_its_project_s_plain_name(self):
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.home)}):
            builds = {"%s/%s" % (b["project"], b["id"]): b for b in lib.list_builds(self.home, NOW)}
        self.assertEqual(builds["notes/memory"]["project_name"], "Notes app")   # recorded in its settings
        self.assertEqual(builds["shop/basket"]["project_name"], "Shop")          # else the id with a capital
        self.assertEqual(builds["maps/routes"]["project_name"], "Maps")
        self.assertTrue(builds["maps/routes"]["hidden"])
        self.assertEqual(lib.project_plain_of("memory-core"), "Memory core")
        # a recorded name that is not a plain label is not shown
        self.assertEqual(lib.project_plain_of("x", {"project_name": "x" * 80}), "X")


class NeedsYouIsNeverGreen(unittest.TestCase):
    """Wherever the build's word and its headline could disagree: a build that needs the owner (or is stuck) never
    has a green headline, and a closed one never says it is finished."""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-alldesign-green-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_needs_you_build_has_a_green_or_finished_headline(self):
        builds = [Shop(self.home, "basket"), Shop(self.home, "gate", b_redone=True),
                  Shop(self.home, "part", gate_b_recorded=True), LookShop(self.home, "look", finding=True),
                  LookShop(self.home, "found-only", approved=True, finding=True)]
        seen = {}
        for shop in builds:
            simple = lib.board(shop.folder, NOW)["simple"]
            seen[shop.folder.name] = simple["answer"]["text"]
            self.assertEqual(simple["word_key"], "needs", shop.folder.name)
            self.assertNotIn("works", [p.get("tone") for p in simple["answer"]["parts"]], shop.folder.name)
            self.assertNotIn("The build is closed", simple["answer"]["text"], shop.folder.name)
        self.assertEqual(seen["look"], "All 3 parts are done. The look and what the explorer found still need you.")
        self.assertEqual(seen["found-only"], "All 3 parts are done. What the explorer found still needs you.")
        # the control: a Done build keeps its green, finished headline
        done = lib.board(Shop(self.home, "done", gate_b_recorded=True, b_redone=True).folder, NOW)["simple"]
        self.assertEqual((done["word_key"], done["answer"]["text"], done["answer"]["parts"][0]["tone"]),
                         ("done", "All 3 parts are done. The build is closed.", "works"))


if __name__ == "__main__":
    unittest.main()
