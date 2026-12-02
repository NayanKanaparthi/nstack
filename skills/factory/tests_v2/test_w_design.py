"""The design step (design.py): a designer before the builder, a design reviewer after the goals pass.

What is real here: `factory run --role ... --design` (the command Factory builds, the agent sandbox, the agent
relay), the brief's checks and its place in the piece's copy, the real goal loop (loop.run_piece), the real app
started from a real copy on a private port inside the project sandbox, the record and its seals, the owner-only
commands run from an owner terminal (owner_terminal.py), and the driver's view of a piece sent back.
What stands in: the claude program (a small script named claude that prints what a designer or a reviewer would)
and, in one test, the screenshot program, so these tests need no network, no money and no browser. One test takes a
real headless screenshot with Playwright when it is installed. The real run (FACTORY_REAL_AGENTS=1) uses the real
claude, the real Screenrove library and a real reviewer from another company.
"""

import errno
import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3
from tests_v2.test_e2_loop import E2Case, FakeLoopHooks

import design  # noqa: E402  (v3_support put the kit's scripts on the path)
import drive  # noqa: E402
import factorylib as lib  # noqa: E402
import sandbox  # noqa: E402
import workspace  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
PY = sys.executable

LINKS = ["https://screenrove.com/sanity/product/sanity-product-overview",
         "https://screenrove.com/plane/product/plane-product-cycles",
         "https://screenrove.com/checkly/product/checkly-product-check",
         "https://screenrove.com/vercel/product/vercel-product-deployments"]
BRIEF = """# Design brief: Tasks page
## References
1. Sanity, Project overview: %s
   Take: a big plain title with a small status tag next to it.
2. Plane, Cycles: %s
   Take: a count per state with small colour keys.
3. Checkly, Check detail: %s
   Take: solid state icons and quiet rows.
## Layout
One column, 720px wide, the add button at the top right of the list.
## Type scale
13, 14, 16, 20 and 28 px; two weights.
## Spacing
A 4px grid: 8, 12, 16, 24 and 32.
## Colours
Ink #0f0f10, hairlines #e1e2e3, one link colour #006399; colour only for status.
## States
Empty: one line and the add button. Loading: a quiet line. Error: a calm card with one sentence.
## Avoid
Glows, gradients, glass panels, everything in rounded pills, too many cards, generic hero copy.
""" % tuple(LINKS[:3])
REVIEW = {"answers": {"hierarchy": "The title is clear and the add button is the one main action.",
                      "spacing": "Rows line up on a 16px rhythm.", "type": "Three sizes, used the same way.",
                      "colour": "Colour is only on status dots.", "states": design.NOT_SHOWN,
                      "ai_signs": "A soft gradient behind the header on the home page."},
          "brief_followed": "Mostly; the header gradient is not in the brief.",
          "fix_first": ["Remove the header gradient."]}

FAKE_CLAUDE = r'''#!%(python)s
import json, os, sys
args = sys.argv[1:]
capture = args[args.index("--capture") + 1]
prompt = sys.stdin.read()
record = {"argv": args, "cwd": os.getcwd(), "files": sorted(os.listdir(".")),
          "https_proxy": os.environ.get("HTTPS_PROXY"), "prompt": prompt}
with open(capture, "a") as handle:
    handle.write(json.dumps(record) + "\n")
if "--mcp-config" in args:
    links = %(links)r
    print(json.dumps({"type": "system", "subtype": "init"}))
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__screenrove__search_screens", "input": {"q": "task list"}}]}}))
    print(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "\n".join(links)}]}]}}))
    print(json.dumps({"type": "result", "subtype": "success", "result": %(brief)r}))
else:
    print("Here is my review.")
    print(json.dumps(%(review)r))
'''

WEB_APP = r'''import http.server, os
HERE = os.path.dirname(os.path.abspath(__file__))
class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = open(os.path.join(HERE, "index.html"), "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
http.server.HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Page).serve_forever()
'''
INDEX = "<!doctype html><html><head><link rel=stylesheet href=style.css></head><body><h1>Tasks</h1></body></html>\n"

FAKE_SHOT = r'''import json, socket, sys, urllib.request
url, out, other, capture = sys.argv[1:5]
body = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5).read()
probe = socket.socket()
probe.settimeout(3)
try:
    probe.connect(("127.0.0.1", int(other)))
    reached = "CONNECTED"
except OSError as exc:
    reached = exc.errno
with open(out, "wb") as handle:
    handle.write(b"\x89PNG\r\n\x1a\n" + body[:64])
with open(capture, "a") as handle:
    handle.write(json.dumps({"url": url, "other": reached, "body": body.decode()[:200]}) + "\n")
'''

GRAPH = """nodes:
  - id: P1
    name: Tasks page
    plain_name: Tasks page
    purpose: Shows the team's tasks.
    depends_on: []
    owns_files: [index.html, style.css]
    test_files: []
    check_cmd: "python3 -c pass"
    criteria: [G1.1]
  - id: P2
    name: Tasks service
    plain_name: Tasks service
    purpose: Stores the tasks.
    depends_on: []
    owns_files: [service.py]
    test_files: []
    check_cmd: "python3 -c pass"
    criteria: [G2.1]
"""
GOALS = """# GOALS

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | The page lists the tasks. | x |
| G2.1 | The service stores a task. | x |
"""


def models(builder="builder-model", reviewer="reviewer-model", reviewer_company="OtherCo"):
    return [{"name": builder, "runner": "claude", "company": "Anthropic", "level": 3, "free": False,
             "keeps_data": False},
            {"name": "designer-model", "runner": "claude", "company": "Anthropic", "level": 3, "free": False,
             "keeps_data": False},
            {"name": reviewer, "runner": "claude", "company": reviewer_company, "level": 3, "free": False,
             "keeps_data": False}]


def wait_until(test, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.1)
    return test()


def connects(port):
    sock = socket.socket()
    sock.settimeout(1)
    try:
        sock.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


class DesignHome(unittest.TestCase):
    """A real Factory home, a real git project with one web piece (P1) and one service piece (P2), a build, and a
    stand-in claude that records what it was started with."""

    def setUp(self):
        self._tmp = v3.temp_root("factory-wd-")
        self.root = Path(os.path.realpath(self._tmp.name))
        self.state = self.root / "state"
        self.capture = self.root / "capture.jsonl"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.claude = self.bin / "claude"
        self.claude.write_text(FAKE_CLAUDE % {"python": PY, "links": LINKS, "brief": BRIEF, "review": REVIEW})
        self.claude.chmod(0o755)
        self.repo = self.root / "repo"
        (self.repo / "plan").mkdir(parents=True)
        (self.repo / "web.py").write_text(WEB_APP)
        (self.repo / "index.html").write_text(INDEX)
        (self.repo / "style.css").write_text("body { font: 15px/1.5 system-ui; color: #1d1d1f; }\n")
        (self.repo / "service.py").write_text("TASKS = []\n")
        (self.repo / "plan" / "GRAPH.yaml").write_text(GRAPH)
        (self.repo / "plan" / "GOALS.md").write_text(GOALS)
        self.write_contracts()
        self.write_settings()
        v3.git(self.repo, "init", "-q")
        v3.git(self.repo, "config", "user.name", "wd fixture")
        v3.git(self.repo, "config", "user.email", "wd" + chr(64) + "example.invalid")
        v3.git(self.repo, "config", "commit.gpgsign", "false")
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", "fixture")
        self.commit = v3.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.build = v3.make_build(self.state, self.repo)
        v3.let_stand_ins_write(self.state, self.root)
        self.env = v3.base_env(self.state)
        self.patch = mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.state), "FACTORY_BUILD": "toy/b1",
                                                  "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                                                  "PYTHONDONTWRITEBYTECODE": "1"})
        self.patch.start()
        os.environ.pop("FACTORY_STARTED_BY", None)

    def tearDown(self):
        self.patch.stop()
        self._tmp.cleanup()

    def write_contracts(self, web_extra=None):
        web = {"goal": "G1.1", "subject": {"kind": "web", "start_cmd": "python3 web.py",
                                           "ready": {"url": "http://127.0.0.1:$FACTORY_PORT/"}},
               "design_pages": ["/", "/?empty=1"]}
        web.update(web_extra or {})
        api = {"goal": "G2.1", "subject": {"kind": "api", "start_cmd": "python3 service.py"}}
        (self.repo / "plan" / "CONTRACTS.json").write_text(json.dumps({"version": 1, "contracts": [web, api]}))

    def write_settings(self, reviewer="reviewer-model", reviewer_company="OtherCo", design_settings=None):
        cmd = [str(self.claude), "--capture", str(self.capture), "-p", "--model", "{model}", "--permission-mode",
               "acceptEdits", "--mcp-config", "/somewhere/else.json", "--add-dir", "/"]
        value = {"project": "toy", "plan_dir": "plan", "vendors": {"required": [], "optional": []},
                 "notify": {"channels": []},
                 "roles": {"maker": {"runner": "claude", "model": "builder-model", "effort": "high"},
                           "designer": {"runner": "claude", "model": "designer-model", "effort": "medium"},
                           "design-reviewer": {"runner": "claude", "model": reviewer, "effort": "medium"}},
                 "models": models(reviewer=reviewer, reviewer_company=reviewer_company),
                 "runners": {"claude": {"cmd": cmd, "text_only_cmd": cmd, "text_only_verified": True}}}
        if design_settings is not None:
            value["design"] = design_settings
        (self.repo / "factory.json").write_text(json.dumps(value, indent=2) + "\n")

    def cfg(self):
        return lib.load_config_full(self.repo)[0]

    def hooks(self):
        loop_specs = {
            "P1": {"plain_name": "Tasks page", "purpose": "Shows the team's tasks.",
                   "criteria": {"G1.1": "The page lists the tasks."}, "owns_files": ["index.html", "style.css"],
                   "test_files": []},
            "P2": {"plain_name": "Tasks service", "purpose": "Stores the tasks.",
                   "criteria": {"G2.1": "The service stores a task."}, "owns_files": ["service.py"], "test_files": []}}
        spec = {"repo": str(self.repo), "build_dir": str(self.build), "loop_specs": loop_specs}
        build = lib.Build("toy", "b1", self.build)
        hooks = workspace.RealHooks(spec, build, self.cfg())
        for piece in ("P1", "P2"):
            hooks.create_worktree(piece, self.commit, str(self.root / "copies" / piece))
        return hooks

    def captured(self):
        if not self.capture.is_file():
            return []
        return [json.loads(x) for x in self.capture.read_text().splitlines() if x.strip()]

    def lines(self, kind=None):
        return [l for l in v3.record_lines(self.build) if kind is None or l.get("kind") == kind]


# ---------------------------------------------------------------------------
# 1. the designer: exactly one reference server, inside the sandbox
# ---------------------------------------------------------------------------

@NEEDS_MAC
class DesignerLaunch(DesignHome):

    def test_the_designer_gets_only_the_reference_server_and_its_tools(self):
        hooks = self.hooks()
        text = hooks.design_brief("P1")
        self.assertIn("Design brief: Tasks page", text or "")
        runs = self.captured()
        self.assertEqual(len(runs), 1, runs)
        argv = runs[0]["argv"]
        # one MCP setting, given for this call only, holding the reference server and nothing else
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(argv.count("--mcp-config"), 1, argv)
        self.assertNotIn("/somewhere/else.json", argv)
        self.assertEqual(json.loads(argv[argv.index("--mcp-config") + 1]),
                         {"mcpServers": {"screenrove": {"type": "http", "url": "https://screenrove.com/mcp"}}})
        # the allowed tools are that server's own, and no built-in tool is left
        self.assertEqual(argv.count("--allowedTools"), 1, argv)
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertTrue(allowed and all(t.startswith("mcp__screenrove__") for t in allowed), allowed)
        self.assertEqual(set(allowed), {"mcp__screenrove__" + t for t in design.REFERENCE_SERVERS["screenrove"]["tools"]})
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        for flag in ("--permission-mode", "--add-dir", "--settings", "--dangerously-skip-permissions"):
            self.assertNotIn(flag, argv)
        # in an empty folder (never the copy), inside the sandbox, reaching the web only through the agent relay
        self.assertEqual(runs[0]["files"], [])
        self.assertNotEqual(os.path.realpath(runs[0]["cwd"]), os.path.realpath(str(self.root / "copies" / "P1")))
        self.assertTrue((runs[0]["https_proxy"] or "").startswith("http://127.0.0.1:"), runs[0]["https_proxy"])
        start = [l for l in self.lines("agent_call") if l.get("call") == "P1.designer.1"][0]
        self.assertEqual((start["sandbox"], start["design"], start["references_mcp"]), ("on", "designer", "screenrove"))
        # the relay lets the designer reach the reference host and never this computer
        box = sandbox.for_agent(self.cfg(), self.build, str(self.root / "copies" / "P1"), str(self.root), "claude")
        try:
            self.assertTrue(box.proxy.allowed("screenrove.com", 443))
            sock, _why, refused = box.proxy.connect_out("127.0.0.1", 80)
            self.assertIsNone(sock)
            self.assertTrue(refused)
        finally:
            box.close()

    def test_mobbin_is_selectable_and_gets_only_its_own_tools(self):
        self.write_settings(design_settings={"references_mcp": "mobbin"})
        server = design.references_server(self.cfg())
        self.assertEqual(server["url"], "https://api.mobbin.com/mcp")
        argv = design.designer_argv(["claude", "-p", "--mcp-config", "x.json"], server)
        self.assertEqual(json.loads(argv[argv.index("--mcp-config") + 1]),
                         {"mcpServers": {"mobbin": {"type": "http", "url": "https://api.mobbin.com/mcp"}}})
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertTrue(all(t.startswith("mcp__mobbin__") for t in allowed), allowed)
        self.assertNotIn("x.json", argv)

    def test_a_reference_server_factory_would_start_as_a_program_is_refused(self):
        for value in ({"name": "local", "command": "node", "args": ["server.js"], "tools": ["a"]},
                      {"name": "plain", "url": "http://example.com/mcp", "tools": ["a"]},
                      {"name": "local", "type": "stdio", "url": "https://example.com/mcp", "tools": ["a"]},
                      "figma"):
            with self.subTest(value=value):
                with self.assertRaises(design.Problem):
                    design.references_server({"design": {"references_mcp": value}})
        # the launch is refused too, and nothing is started
        self.write_settings(design_settings={"references_mcp": {"name": "local", "command": "node", "tools": ["a"]}})
        prompt = self.root / "p.md"
        prompt.write_text("brief please\n")
        done = subprocess.run([PY, str(v3.FACTORY), "run", "--role", "designer", "--design", "references", "--call",
                               "P1.designer.9", "--input", str(prompt), "--build", "toy/b1"], cwd=str(self.repo),
                              env=self.env, capture_output=True, text=True, timeout=120)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("never a program Factory starts", done.stderr)
        self.assertEqual(self.captured(), [])


# ---------------------------------------------------------------------------
# 2. the brief: in the copy, Factory's own file, in every builder prompt
# ---------------------------------------------------------------------------

@NEEDS_MAC
class BriefInTheCopy(DesignHome):

    def test_the_designer_writes_the_brief_into_the_copy_and_it_is_not_the_pieces_change(self):
        hooks = self.hooks()
        hooks.design_brief("P1")
        copy = Path(hooks.worktrees["P1"])
        written = (copy / "DESIGN.md").read_text()
        self.assertTrue(written.startswith("# Design brief: Tasks page"), written)
        line = self.lines("design_brief")[-1]
        self.assertEqual(line["result"], "done", line)
        self.assertEqual(line["copy_file"], "DESIGN.md")
        self.assertEqual(sorted(line["confirmed"]), sorted(LINKS[:3]))
        self.assertEqual(line["queries"][0]["tool"], "search_screens")
        self.assertEqual(lib.hashlib.sha256((self.build / line["file"]).read_bytes()).hexdigest(), line["sha256"])
        # the existing look went to the designer
        self.assertIn("system-ui", self.captured()[0]["prompt"])
        # Factory's file is never the piece's own change, never in the tested tree, never merged
        self.assertNotIn("DESIGN.md", hooks.changed_paths("P1", str(copy)))
        self.assertEqual(hooks.outside_paths("P1"), [])
        self.assertIn("DESIGN.md", hooks.install_output("P1"))
        # a later start reuses it: no second designer call
        again = self.hooks()
        self.assertIn("Design brief", again.design_brief("P1"))
        self.assertEqual(len(self.captured()), 1)

    def test_a_project_design_file_is_never_overwritten(self):
        (self.repo / "DESIGN.md").write_text("our own design notes\n")
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", "own design")
        self.commit = v3.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        hooks = self.hooks()
        hooks.design_brief("P1")
        copy = Path(hooks.worktrees["P1"])
        self.assertEqual((copy / "DESIGN.md").read_text(), "our own design notes\n")
        self.assertTrue((copy / "DESIGN.factory.md").read_text().startswith("# Design brief"))


class BriefInBuilderPrompt(E2Case):

    def test_the_brief_reaches_the_builder_prompt_in_every_round(self):
        (self.repo / "one.txt").write_text("one\n")
        brief_block = "\n".join(design.builder_lines(BRIEF))

        class Hooks(FakeLoopHooks):
            asked = []

            def design_brief(inner, node):
                inner.asked.append(node)
                return brief_block

        hooks = Hooks(self.tmp, checks=[self.check(["Gx.1"], ["Gx.2"]), self.check(["Gx.1", "Gx.2"])],
                      checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        result = self.execute(hooks)
        builders = [c for c in hooks.launches if c["role"] == "builder"]
        self.assertEqual(len(builders), 2, result)
        for call in builders:
            self.assertIn("Design brief (Factory's designer wrote it", call["prompt"])
            self.assertIn(LINKS[0], call["prompt"])
            self.assertIn("## Avoid", call["prompt"])
        self.assertEqual(hooks.asked, ["P"])  # the designer is asked once, before the first builder

    def test_control_a_piece_with_no_brief_gets_no_design_words(self):
        (self.repo / "one.txt").write_text("one\n")
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
                              checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        self.execute(hooks)
        builder = [c for c in hooks.launches if c["role"] == "builder"][0]
        self.assertNotIn("Design brief", builder["prompt"])


# ---------------------------------------------------------------------------
# 3. screenshots of the real app on a private port, inside the sandbox
# ---------------------------------------------------------------------------

@NEEDS_MAC
class Screenshots(DesignHome):

    def outside_listener(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        self.addCleanup(sock.close)
        return sock.getsockname()[1]

    def test_screenshots_are_taken_on_a_private_port_inside_the_sandbox(self):
        other = self.outside_listener()
        shot = self.root / "shot.py"
        shot.write_text(FAKE_SHOT)
        shots_capture = self.root / "shots.jsonl"
        self.write_settings(design_settings={"screenshot_cmd": [PY, str(shot), "{url}", "{out}", str(other),
                                                                str(shots_capture)]})
        hooks = self.hooks()
        copy = hooks.worktrees["P1"]
        contract = json.loads((self.repo / "plan" / "CONTRACTS.json").read_text())["contracts"][0]
        out = self.root / "kept"
        out.mkdir()
        taken = design.take_screenshots(self.cfg(), self.build, copy, contract["subject"], ["/", "/?empty=1"], out)
        port = taken["port"]
        self.assertEqual(taken["problems"], [])
        self.assertTrue(taken["sandboxed"])
        self.assertNotIn(port, sandbox.NEVER_PORTS)
        self.assertFalse(sandbox.in_builder_range(port))
        seen = [json.loads(x) for x in shots_capture.read_text().splitlines()]
        self.assertEqual([s["url"] for s in seen], ["http://127.0.0.1:%d/" % port, "http://127.0.0.1:%d/?empty=1" % port])
        self.assertTrue(all("Tasks" in s["body"] for s in seen), seen)  # the real app from the copy answered
        # the screenshot program could reach that port and no other one on this computer
        self.assertTrue(all(s["other"] == errno.EPERM for s in seen), seen)
        self.assertEqual(len(taken["shots"]), 2)
        for item in taken["shots"]:
            data = Path(item["file"]).read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG"))
            self.assertEqual(lib.hashlib.sha256(data).hexdigest(), item["sha256"])
        # the app Factory started is stopped by its process group when the screenshots are done
        self.assertTrue(wait_until(lambda: not connects(port), 5), "the app is still listening")

    @unittest.skipUnless(shutil.which("playwright"), "Playwright's command is not installed")
    def test_a_real_headless_playwright_screenshot_of_the_running_app(self):
        hooks = self.hooks()
        contract = json.loads((self.repo / "plan" / "CONTRACTS.json").read_text())["contracts"][0]
        out = self.root / "kept"
        out.mkdir()
        taken = design.take_screenshots(self.cfg(), self.build, hooks.worktrees["P1"], contract["subject"], ["/"], out)
        if taken["problems"] and "Executable doesn't exist" in " ".join(taken["problems"]):
            self.skipTest("Playwright's browser is not installed")
        self.assertEqual(taken["problems"], [])
        data = Path(taken["shots"][0]["file"]).read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(data), 2000)


# ---------------------------------------------------------------------------
# 4. the review: a recorded finding with its screenshots, never a pass or fail
# ---------------------------------------------------------------------------

@NEEDS_MAC
class ReviewRecorded(DesignHome):

    def approve_round(self):
        lib.append(self.build, {"kind": "verdict", "node": "P1", "round": 1, "verdict": "approved",
                                "judged_by": "checker", "rubric_pass": ["G1.1"], "rubric_fail": [],
                                "start": lib.now()})

    def test_the_review_is_recorded_with_its_screenshots_and_changes_no_goal_result(self):
        shot = self.root / "shot.py"
        shot.write_text(FAKE_SHOT)
        self.write_settings(design_settings={"screenshot_cmd": [PY, str(shot), "{url}", "{out}", "1",
                                                                str(self.root / "shots.jsonl")]})
        hooks = self.hooks()
        hooks.design_brief("P1")
        self.approve_round()
        before = [l for l in self.lines() if l.get("kind") in ("verdict", "goal_result", "contract_run")]
        line = hooks.design_review("P1", 1)
        self.assertEqual(line["result"], "recorded", line)
        self.assertIsNone(line["verdict"])
        self.assertEqual(line["note_to_owner"], design.NEEDS_PERSON)
        recorded = self.lines("design_review")[-1]
        self.assertEqual(recorded["answers"][5]["answer"], REVIEW["answers"]["ai_signs"])
        self.assertEqual(recorded["fix_first"], REVIEW["fix_first"])
        self.assertEqual((recorded["model"], recorded["builder_model"]), ("reviewer-model", "builder-model"))
        self.assertEqual([s["page"] for s in recorded["shots"]], ["/", "/?empty=1"])
        for item in recorded["shots"]:
            self.assertEqual(lib.hashlib.sha256((self.build / item["file"]).read_bytes()).hexdigest(), item["sha256"])
        # the reviewer saw only the screenshots, in its own folder, with the brief in its prompt
        review_run = self.captured()[-1]
        self.assertEqual(review_run["files"], ["01-home.png", "02-empty-1.png"])
        self.assertIn("--tools", review_run["argv"])
        self.assertEqual(review_run["argv"][review_run["argv"].index("--tools") + 1], "Read")
        self.assertIn("## Avoid", review_run["prompt"])
        # nothing about the goals changed, and the look waits for a person
        after = [l for l in self.lines() if l.get("kind") in ("verdict", "goal_result", "contract_run")]
        self.assertEqual(before, after)
        lines, owner_lines = design.record_view(self.build)
        self.assertEqual(design.piece_state(lines, "P1", owner_lines)["label"], design.NEEDS_PERSON)
        self.assertIn("P1 look: Needs a person to check: the look", design.loop_lines(self.build))

    def test_the_reviewer_is_never_the_builders_model(self):
        self.write_settings(reviewer="builder-model")
        shot = self.root / "shot.py"
        shot.write_text(FAKE_SHOT)
        cfg = self.cfg()
        cfg["design"] = {"screenshot_cmd": [PY, str(shot), "{url}", "{out}", "1", str(self.root / "s.jsonl")]}
        hooks = self.hooks()
        hooks.cfg = cfg
        self.approve_round()
        line = hooks.design_review("P1", 1)
        self.assertEqual(line["result"], "skipped")
        self.assertIn("builder's own model", line["note"])
        self.assertFalse([r for r in self.captured() if "--mcp-config" not in r["argv"]])

    def test_a_reviewer_from_the_builders_company_is_noted_when_another_company_is_listed(self):
        self.write_settings(reviewer_company="Anthropic")
        cfg = self.cfg()
        cfg["models"].append({"name": "other", "runner": "codex", "company": "OpenAI", "level": 4, "free": False,
                              "keeps_data": False})
        self.assertIn("OpenAI", design.other_company_note(cfg))
        self.write_settings()
        self.assertIsNone(design.other_company_note(self.cfg()))


class ReviewReading(unittest.TestCase):

    def test_the_reviewers_own_answer_is_read_never_the_template_its_prompt_shows(self):
        """Codex prints the prompt it was given before its answer: the template's placeholders are never findings."""
        prompt = design.reviewer_prompt(BRIEF, [{"page": "/", "file": "/x/01-home.png"}])
        raw = "user\n" + prompt + "\ncodex\n" + json.dumps(REVIEW) + "\ntokens used: 1234\n"
        read = design.read_review(design._answer_of(raw))
        self.assertTrue(read["readable"])
        self.assertEqual(read["answers"][0]["answer"], REVIEW["answers"]["hierarchy"])
        self.assertEqual(read["fix_first"], REVIEW["fix_first"])
        only_template = design.read_review(design._answer_of("user\n" + prompt))
        self.assertFalse(only_template["readable"])


class ReviewNeverChangesTheVerdict(E2Case):

    def test_a_failing_design_review_never_changes_the_approved_verdict(self):
        (self.repo / "one.txt").write_text("one\n")
        for behaviour in ("raises", "harsh"):
            with self.subTest(behaviour=behaviour):
                class Hooks(FakeLoopHooks):
                    reviewed = []

                    def design_review(inner, node, round_number):
                        inner.reviewed.append((node, round_number))
                        if behaviour == "raises":
                            raise RuntimeError("the browser crashed")
                        return {"answers": [{"item": "ai_signs", "answer": "glows everywhere"}], "verdict": "fail"}

                hooks = Hooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"])],
                              checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
                result = self.execute(hooks)
                verdict = [r for r in result["records"] if r["kind"] == "verdict"][-1]
                self.assertEqual((verdict["verdict"], verdict["rubric_pass"]), ("approved", ["Gx.1", "Gx.2"]))
                self.assertEqual(result["piece_state"], "approved")
                self.assertEqual(hooks.reviewed, [("P", 1)])


# ---------------------------------------------------------------------------
# 5. the owner approves the look, or sends it back
# ---------------------------------------------------------------------------

class OwnerCommands(DesignHome):

    def ready_for_a_look(self):
        lib.append(self.build, {"kind": "design_brief", "node": "P1", "result": "done", "start": lib.now()})
        lib.append(self.build, {"kind": "verdict", "node": "P1", "round": 2, "verdict": "approved",
                                "judged_by": "checker", "rubric_pass": ["G1.1"], "rubric_fail": [], "start": lib.now()})
        lib.append(self.build, {"kind": "design_review", "node": "P1", "round": 2, "result": "recorded",
                                "verdict": None, "file": "design/P1/review-1.md", "answers": [
                                    {"item": "ai_signs", "answer": "A gradient behind the header."}],
                                "fix_first": ["Remove the header gradient."], "start": lib.now()})

    def design(self, *args, owner=True, env=None):
        argv = [PY, str(v3.FACTORY), "design"] + list(args)
        if owner:
            argv = [PY, str(v3.OWNER_TERMINAL)] + argv
        return subprocess.run(argv, cwd=str(self.repo), env=env or self.env, capture_output=True, text=True,
                              timeout=60)

    def look(self):
        lines, owner_lines = design.record_view(self.build)
        return design.piece_state(lines, "P1", owner_lines)

    def test_approve_is_owner_only(self):
        self.ready_for_a_look()
        refusals = [
            (dict(self.env, CLAUDECODE="1"), ["approve", "P1", "--note", "fine"], False, "started by an agent"),
            (dict(self.env, FACTORY_STARTED_BY="drive"), ["approve", "P1", "--note", "fine"], True, "started by an agent"),
            (self.env, ["approve", "P1", "--note", "fine", "--by", "builder"], True, "only the owner"),
            (self.env, ["approve", "P1"], True, "needs --note"),
            (self.env, ["approve", "P2", "--note", "fine"], True, "has not taken the design step"),
        ]
        for env, args, owner, words in refusals:
            with self.subTest(args=args, words=words):
                done = self.design(*args, owner=owner, env=env)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn(words, done.stderr)
                self.assertIn("Nothing was written", done.stderr)
        # while the build's driver runs
        handle = open(str(self.build / "driver.lock"), "w")
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            done = self.design("approve", "P1", "--note", "fine")
            self.assertIn("the driver of this build is running", done.stderr)
        finally:
            handle.close()
        # while an agent call of the build is open
        lib.append(self.build, {"kind": "agent_call", "actor": "maker", "node": "P1", "call": "P1.maker.3",
                                "status": "running", "pid": os.getpid(), "start": lib.now()})
        done = self.design("approve", "P1", "--note", "fine")
        self.assertIn("an agent call of this build is still open", done.stderr)
        self.assertEqual(self.lines("design_approval"), [])
        self.assertEqual(self.look()["label"], design.NEEDS_PERSON)
        lib.append(self.build, {"kind": "agent_call", "span_id": self.lines("agent_call")[-1]["span_id"],
                                "status": "done", "end": lib.now()})
        # the owner, in the owner's own terminal
        done = self.design("approve", "P1", "--note", "Looked at both screenshots; calm and clear.")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.lines("design_approval")[-1]["by"], "owner")
        self.assertEqual(self.look()["state"], "approved")
        status = self.design("status", owner=False)
        self.assertIn("P1: The owner approved the look: Looked at both screenshots", status.stdout)
        # a new approved round after that needs a person again
        lib.append(self.build, {"kind": "verdict", "node": "P1", "round": 3, "verdict": "approved",
                                "judged_by": "checker", "rubric_pass": ["G1.1"], "rubric_fail": [], "start": lib.now()})
        self.assertEqual(self.look()["label"], design.NEEDS_PERSON)

    def test_a_hand_typed_approval_never_approves_the_look(self):
        self.ready_for_a_look()
        with open(str(self.build / "trace.jsonl"), "a") as handle:
            handle.write(json.dumps({"kind": "design_approval", "node": "P1", "by": "owner", "note": "typed"}) + "\n")
        self.assertEqual(self.look()["label"], design.NEEDS_PERSON)
        done = self.design("status", owner=False)
        self.assertIn("P1: Needs a person to check: the look", done.stdout)

    def test_fix_sends_the_findings_back_as_a_new_round(self):
        self.ready_for_a_look()
        refused = self.design("fix", "P1", owner=False, env=dict(self.env, CLAUDECODE="1"))
        self.assertIn("only the owner can send the look back", refused.stderr)
        done = self.design("fix", "P1", "--note", "Fewer cards, please.")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("round 3", done.stdout)
        reopen = self.lines("deviation")[-1]
        self.assertEqual((reopen["failure_class"], reopen["next_round"]), ("reopened", 3))
        self.assertIn("Remove the header gradient.", reopen["reason"])
        self.assertIn("Fewer cards, please.", reopen["reason"])
        self.assertEqual(self.look()["label"], design.SENT_BACK)
        # the driver builds the piece again, and its builder hears why
        driver = drive._Driver({"pieces": [{"id": "P1", "depends_on": []}], "existing_records": self.lines(),
                                "build_dir": str(self.build)}, object())
        self.assertFalse(driver.is_approved("P1"))
        self.assertTrue(driver.startable("P1"))
        again = self.design("fix", "P1")
        self.assertIn("already sent back", again.stderr)


# ---------------------------------------------------------------------------
# 6. a piece that is not web skips the design step
# ---------------------------------------------------------------------------

@NEEDS_MAC
class NonWebSkips(DesignHome):

    def test_a_non_web_piece_skips_design(self):
        hooks = self.hooks()
        self.assertIsNone(hooks.design_brief("P2"))
        self.assertIsNone(hooks.design_review("P2", 1))
        self.assertEqual(self.captured(), [])
        self.assertEqual([l for l in self.lines() if str(l.get("kind", "")).startswith("design")], [])
        self.assertFalse(os.path.exists(os.path.join(hooks.worktrees["P2"], "DESIGN.md")))
        # "design": false turns a web goal off too, and "design": true turns any goal on
        self.assertFalse(design.is_design_contract({"goal": "G", "design": False, "subject": {"kind": "web"}}))
        self.assertTrue(design.is_design_contract({"goal": "G", "design": True, "subject": {"kind": "cli"}}))
        self.assertEqual(design.contract_problems({"design": "yes", "design_pages": ["home"]}),
                         ['"design" must be true or false',
                          '"design_pages" must list page paths that start with /, for example ["/", "/settings"]'])
        # and the design step is off when the settings say so
        self.write_settings(design_settings={"on": False})
        off = self.hooks()
        self.assertIsNone(off.design_brief("P1"))
        self.assertEqual(self.captured(), [])


# ---------------------------------------------------------------------------
# the real run: real claude, real Screenrove, a real reviewer from another company
# ---------------------------------------------------------------------------

REAL_OUT = os.environ.get("FACTORY_DESIGN_REAL_OUT") or "/tmp/factory-design-real"


@NEEDS_MAC
@unittest.skipUnless(os.environ.get("FACTORY_REAL_AGENTS") == "1", "makes real model calls; run with FACTORY_REAL_AGENTS=1")
class RealDesignRun(DesignHome):
    """One tiny web page: a plain first version from the builder with no brief (before), then the designer's brief
    from real Screenrove references, the builder again with the brief (after), and the reviewer on the screenshots.
    Screenshots and the brief are kept in FACTORY_DESIGN_REAL_OUT (default /tmp/factory-design-real)."""

    TASK = ("Build the Tasks page of a small team task tracker as one static page: index.html and style.css only, "
            "no scripts, no outside fonts or files. It shows the team's open tasks (about six, with owner, due date and "
            "a status of To do, In progress or Done), a button to add a task, and a short line saying how many are "
            "done. Write the two files in your working folder.")

    def real_settings(self):
        claude = shutil.which("claude")
        builder = [claude, "-p", "--model", "{model}", "--permission-mode", "acceptEdits",
                   "--setting-sources", "project,local"]
        value = {"project": "toy", "plan_dir": "plan", "vendors": {"required": [], "optional": []},
                 "notify": {"channels": []},
                 "roles": {"maker": {"runner": "claude", "model": "claude-haiku-5-5", "effort": "low"},
                           "designer": {"runner": "claude", "model": "claude-sonnet-5-5", "effort": "low"},
                           "design-reviewer": {"runner": "codex", "model": "gpt-5.6-sol", "effort": "low"}},
                 "models": [
                     {"name": "claude-haiku-5-5", "runner": "claude", "company": "Anthropic", "level": 2, "free": False,
                      "keeps_data": False},
                     {"name": "claude-sonnet-5-5", "runner": "claude", "company": "Anthropic", "level": 3,
                      "free": False, "keeps_data": False},
                     {"name": "gpt-5.6-sol", "runner": "codex", "company": "OpenAI", "level": 5, "free": False,
                      "keeps_data": False}],
                 "runners": {"claude": {"cmd": builder, "text_only_cmd": [claude, "-p", "--model", "{model}"],
                                        "text_only_verified": True},
                             "codex": {"cmd": ["codex", "exec", "-m", "{model}", "-c", "model_reasoning_effort={effort}",
                                               "-s", "workspace-write", "-"],
                                       "text_only_cmd": ["codex", "exec", "-m", "{model}", "-c",
                                                         "model_reasoning_effort={effort}", "--sandbox", "read-only",
                                                         "--skip-git-repo-check", "-"],
                                       "text_only_verified": True}}}
        (self.repo / "factory.json").write_text(json.dumps(value, indent=2) + "\n")
        (self.repo / "index.html").write_text("<!doctype html><title>Tasks</title>\n")
        (self.repo / "style.css").write_text("")
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", "real run settings")
        self.commit = v3.git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def build_page(self, hooks, piece_copy, with_brief, call):
        prompt = self.root / ("%s.md" % call)
        text = "Piece: Tasks page\nRound: 1\n\n" + self.TASK + "\n"
        if with_brief:
            text += "\n".join(design.builder_lines(with_brief)) + "\n"
        text += "\nChange only these files: index.html, style.css\n"
        prompt.write_text(text)
        env = dict(self.env, FACTORY_STARTED_BY="drive")
        done = subprocess.run([PY, str(v3.FACTORY), "run", "--role", "maker", "--node", "P1", "--call", call,
                               "--input", str(prompt), "--cwd", str(piece_copy), "--build", "toy/b1",
                               "--timeout", "900"], cwd=str(self.repo), env=env, capture_output=True, text=True,
                              timeout=1100, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 0, done.stdout[-800:] + done.stderr[-800:])

    def test_real_designer_builder_and_reviewer_on_a_tiny_page(self):
        for name in ("claude", "codex", "playwright"):
            if not shutil.which(name):
                self.skipTest("%s is not installed" % name)
        out = Path(REAL_OUT)
        out.mkdir(parents=True, exist_ok=True)
        self.real_settings()
        self.write_contracts({"subject": {"kind": "web"}, "design_pages": ["/"]})  # plain files, served as they are
        hooks = self.hooks()
        copy = Path(hooks.worktrees["P1"])
        cfg = self.cfg()
        subject = {"kind": "web"}
        # before: the builder alone, no brief
        before_copy = self.root / "before-copy"
        v3.git(self.repo, "worktree", "add", "-q", str(before_copy), self.commit)
        self.build_page(hooks, before_copy, None, "P1.maker.1")
        taken = design.take_screenshots(cfg, self.build, before_copy, subject, ["/"], out)
        self.assertEqual(taken["problems"], [])
        os.replace(taken["shots"][0]["file"], str(out / "before.png"))
        # the designer, with the real Screenrove library
        brief = hooks.design_brief("P1")
        line = self.lines("design_brief")[-1]
        sys.stderr.write("\ndesigner: %s; queries %s\n" % (line.get("note"), json.dumps(line.get("queries"))[:600]))
        self.assertIn(line["result"], ("done", "incomplete"), line)
        shutil.copyfile(str(copy / line["copy_file"]), str(out / "DESIGN.md"))
        # after: the builder with the brief
        self.build_page(hooks, copy, (copy / line["copy_file"]).read_text(), "P1.maker.2")
        self.assertIn("Design brief", brief)
        lib.append(self.build, {"kind": "verdict", "node": "P1", "round": 2, "verdict": "approved",
                                "judged_by": "checker", "rubric_pass": ["G1.1"], "rubric_fail": [], "start": lib.now()})
        review = hooks.design_review("P1", 2)
        sys.stderr.write("reviewer: %s %s\n" % (review.get("result"), json.dumps(review.get("answers"))[:1500]))
        shutil.copyfile(str(self.build / review["shots"][0]["file"]), str(out / "after.png"))
        shutil.copyfile(str(self.build / review["file"]), str(out / "review.md"))
        for line in self.lines("agent_call"):
            if line.get("call") == review.get("call") and line.get("output_ref"):
                shutil.copyfile(str(self.build / line["output_ref"]), str(out / "reviewer-output.txt"))
        self.assertIn(review["result"], ("recorded",), review)
        self.assertIsNone(review["verdict"])
        self.assertTrue(review["readable"], review)
        self.assertFalse([a for a in review["answers"] if a["answer"] in design.PLACEHOLDERS], review["answers"])
        for name in ("index.html", "style.css"):
            shutil.copyfile(str(before_copy / name), str(out / ("before-" + name)))
            shutil.copyfile(str(copy / name), str(out / ("after-" + name)))
        v3.git(self.repo, "worktree", "remove", "--force", str(before_copy))


if __name__ == "__main__":
    unittest.main()
