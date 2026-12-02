"""The explorer role (explore.py): an AI agent uses the app like a person and reports problems nobody wrote a test for.

Everything here runs for real except the model: real git copies of the tiny item service (tests_v2/fixtures/v3_pyapp),
the real `factory explore`, `factory run --role explorer --explore`, `factory status` and `factory contracts`, the real
/usr/bin/sandbox-exec with the profiles Factory writes, and real sockets. The explorer itself is a stand-in program
(tests_v2/fakes/v4_explorer.py) that prints what Claude prints, so the tests check Factory's plumbing: the launch
command (one MCP server, strict, only its tools), the explorer's private port and the app Factory starts on it and
stops after, the sealed findings and how they are shown, that a finding never changes a goal result, and that only
the owner can accept one.

The one live run with the real claude program and the real Playwright browser tool costs a few small model calls;
it runs only with FACTORY_REAL_AGENTS=1.
"""

import errno
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3
from tests_v2.test_e2_loop import E2Case, FakeLoopHooks
from tests_v2.test_e4_drive import E4Case, FakeDriveHooks, records

import explore  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
PY = sys.executable
FAKE = v3.TESTS_DIR / "fakes" / "v4_explorer.py"
OWNER = [PY, str(v3.OWNER_TERMINAL)]
SNEAKY = ["--mcp-config", '{"mcpServers": {"other": {"command": "/bin/sh"}}}', "--allowedTools", "Bash",
          "--dangerously-skip-permissions", "--permission-mode", "acceptEdits"]


def settings(mode, control=0, real=False):
    model = "claude-haiku-5-5"
    value = {"project": "toy", "plan_dir": "plan", "vendors": {"required": [], "optional": []},
             "notify": {"channels": []},
             "roles": {"explorer": {"runner": "claude", "model": model, "effort": "low"}},
             "models": [{"name": model, "runner": "claude", "company": "Anthropic", "level": 2, "free": False,
                         "keeps_data": False}],
             "explorer": {"timeout_s": 600 if real else 120}}
    if real:
        value["runners"] = {"claude": {"text_only_verified": True, "cmd": [
            "claude", "-p", "--model", "{model}", "--effort", "{effort}", "--setting-sources", "project,local"]}}
    else:
        value["runners"] = {"claude": {"text_only_verified": True,
                                       "cmd": [PY, str(FAKE), mode, str(control)] + SNEAKY}}
        value["explorer"].update(mcp_cmd=["/usr/bin/true", "browser-server"], browser_path="/usr/bin/true")
    return value


class Control(object):
    """A small server outside any sandbox, on a free port: the explorer must not reach it."""

    def __init__(self):
        class Quiet(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"control")
        self.server = HTTPServer(("127.0.0.1", 0), Quiet)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.daemon = True
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def connects(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1)
    try:
        sock.connect(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


class Home(unittest.TestCase):
    """A Factory home in /tmp, the item service in a real git repository with one approved contract, one build."""

    mode = "good"
    real = False

    def setUp(self):
        self._tmp = v3.temp_root("fx-explore-")
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.ports_home = self.root / "ports"
        patcher = mock.patch.dict(os.environ, {"FACTORY_PORTS_DIR": str(self.ports_home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.control = Control()
        self.addCleanup(self.control.close)
        self.repo, _ = v3.make_repo(self.root, plan=self.plan())
        self.write_settings(self.mode)
        self.build = v3.make_build(self.state, self.repo)
        self.env = v3.base_env(self.state)
        done = v3.factory(self.repo, self.env, "contracts", "approve", "--by", "owner", "--note", "read it")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def tearDown(self):
        self._tmp.cleanup()

    def plan(self):
        return v3.contracts_file(v3.contract(), v3.contract("G1.2"))

    def write_settings(self, mode):
        (self.repo / "factory.json").write_text(json.dumps(settings(mode, self.control.port, self.real), indent=2))
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", "explorer settings")

    def explore(self, *extra):
        return v3.factory(self.repo, self.env, "explore", "P1", *extra, timeout=900)

    def lines(self, kind=None):
        return [line for line in lib._trusted_lines(self.build) if kind is None or line.get("kind") == kind]

    def seen(self):
        """What the stand-in explorer saw and was given (the system line of its saved output)."""
        call = [line for line in self.lines() if str(line.get("call") or "").startswith("explore.")
                and line.get("output_ref")]
        text = (self.build / call[-1]["output_ref"]).read_text()
        for raw in text.splitlines():
            if raw.startswith("{") and "v4_seen" in raw:
                return json.loads(raw)["v4_seen"]
        self.fail("the stand-in explorer's output has no system line: %s" % text[:500])

    def owner(self, *args, env=None):
        return subprocess.run(OWNER + [PY, str(v3.FACTORY)] + list(args), cwd=str(self.repo), env=env or self.env,
                              capture_output=True, text=True, timeout=120)


# ---------------------------------------------------------------------------
# a run with the stand-in explorer
# ---------------------------------------------------------------------------

@NEEDS_MAC
class ExplorerRun(Home):

    def test_a_fake_explorer_reports_findings_and_factory_seals_and_shows_them(self):
        done = self.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        found = self.lines("explorer_finding")
        self.assertEqual([f["finding"] for f in found], ["P1-1-f1", "P1-1-f2"])
        first = found[0]
        self.assertEqual(first["piece"], "P1")
        self.assertEqual(first["goal"], "G1.1")
        self.assertIn("left the name empty", first["what_did"])
        self.assertIn("refuses an empty name", first["expected"])
        self.assertIn("no name was added", first["happened"])
        self.assertIn("empty name is refused", first["proposed_test"])
        self.assertEqual(first["screenshot"], "explorer/P1-1/P1-1-f1.png")
        self.assertTrue((self.build / first["screenshot"]).read_bytes().startswith(b"\x89PNG"))
        self.assertIsNone(found[1].get("screenshot"))
        run = [line for line in self.lines("explorer_run") if line.get("result") == "done"][0]
        self.assertEqual(run["findings"], ["P1-1-f1", "P1-1-f2"])
        self.assertEqual(run["browser_actions"], 3)
        # every finding line is sealed: a hand-typed or changed line is not trusted, so it is not shown
        raw = [json.loads(x) for x in (self.build / "trace.jsonl").read_text().splitlines() if x.strip()]
        self.assertEqual(len([x for x in raw if x.get("kind") == "explorer_finding"]), 2)
        # shown plainly in factory status and in the board data
        status = v3.factory(self.repo, self.env, "status")
        self.assertIn("EXPLORER FINDINGS (2)", status.stdout)
        self.assertIn("Proposed test: Adding an item with an empty name is refused and nothing is saved.",
                      status.stdout)
        self.assertIn("never a pass or a fail", status.stdout)
        board = json.loads(v3.factory(self.repo, self.env, "status", "--json").stdout)
        self.assertEqual([f["id"] for f in board["explorer_findings"]], ["P1-1-f1", "P1-1-f2"])
        self.assertEqual(board["explorer_findings"][0]["state"], "new")
        self.assertEqual(board["explorer_findings"][0]["screenshot"], "explorer/P1-1/P1-1-f1.png")

    def test_control_a_hand_written_finding_line_is_not_shown(self):
        with open(str(self.build / "trace.jsonl"), "a") as handle:
            handle.write(json.dumps({"kind": "explorer_finding", "finding": "forged", "piece": "P1",
                                     "what_did": "x", "expected": "y", "happened": "z", "proposed_test": "w"}) + "\n")
        board = json.loads(v3.factory(self.repo, self.env, "status", "--json").stdout)
        self.assertNotIn("forged", [f["id"] for f in board.get("explorer_findings") or []])
        done = v3.factory(self.repo, self.env, "log", "event", "--kind", "explorer_finding", "--actor", "me")
        self.assertNotEqual(done.returncode, 0, "a finding line could be written by hand")

    def test_the_launch_has_exactly_one_mcp_server_strict_and_only_its_tools(self):
        done = self.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self.seen()["argv"]
        # the settings' own tool, server and permission flags are gone
        self.assertNotIn("Bash", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--permission-mode", argv)
        self.assertEqual(argv.count("--mcp-config"), 1)
        self.assertEqual(argv.count("--allowedTools"), 1)
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "mcp__playwright")
        self.assertEqual(argv[argv.index("--disallowedTools") + 1], "mcp__playwright__browser_run_code_unsafe")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        config = json.loads(argv[argv.index("--mcp-config") + 1])
        self.assertEqual(list(config["mcpServers"]), ["playwright"])
        server = config["mcpServers"]["playwright"]
        self.assertEqual(server["command"], "/usr/bin/true")
        args = server["args"]
        self.assertEqual(args[0], "browser-server")
        for flag in ("--headless", "--no-sandbox", "--block-service-workers"):
            self.assertIn(flag, args)
        port = self.seen()["port"]
        self.assertEqual(args[args.index("--allowed-origins") + 1],
                         "http://127.0.0.1:%d;http://localhost:%d" % (port, port))
        work = self.seen()["cwd"]
        # a fresh browser profile in the explorer's own folder, and HOME there too, never the owner's
        self.assertEqual(os.path.realpath(args[args.index("--user-data-dir") + 1]),
                         os.path.realpath(os.path.join(work, "browser-profile")))
        self.assertEqual(os.path.realpath(server["env"]["HOME"]), os.path.realpath(work))
        self.assertFalse(os.path.exists(work), "the explorer's folder was not removed after the run")
        start = [line for line in self.lines("agent_call") if line.get("actor") == "explorer"][0]
        self.assertEqual(start["sandbox"], "on")
        self.assertEqual(start["explore_ports"], [port])

    def test_the_app_runs_on_the_explorers_private_port_and_is_stopped_after(self):
        done = self.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        seen = self.seen()
        port = seen["port"]
        self.assertTrue(sandbox.in_builder_range(port), "the app was not on a private port: %s" % port)
        self.assertTrue(seen["prompt_has_url"])
        # the stand-in reached the real app, seeded by the contract's setup step, from inside its sandbox
        self.assertEqual(seen["page"], [200, "[]"])
        started = [line for line in self.lines("explorer_run") if line.get("result") == "started"][0]
        self.assertEqual(started["port"], port)
        self.assertEqual(started["sandbox"], "on")
        self.assertEqual([s["name"] for s in started["app_steps"]], ["build", "setup"])
        stopped = [line for line in self.lines("explorer_run") if line.get("result") == "app_stopped"][0]
        self.assertTrue(stopped["app_left_running"]["clean"], stopped)
        self.assertFalse(connects(port), "the app is still running on the explorer's port")
        book = json.loads((self.ports_home / sandbox.BUILDER_PORTS_FILE).read_text())
        self.assertNotIn(str(port), book["held"])
        self.assertIn(str(port), book["released"])
        # the fresh copy of the merged code is gone, and the project's own worktree list is clean again
        self.assertNotIn("factory-explore-", v3.git(self.repo, "worktree", "list").stdout)

    def test_the_explorer_reaches_only_its_app_not_another_port(self):
        done = self.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.seen()["control"], "ERRNO %d" % errno.EPERM)
        self.assertTrue(connects(self.control.port), "control: outside the sandbox the port answers")

    def test_a_finding_never_changes_a_goal_result(self):
        run = v3.factory(self.repo, self.env, "contracts", "run", "G1.1", "--json", timeout=600)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        before = json.loads(v3.factory(self.repo, self.env, "status", "--json").stdout)["goals"]
        self.assertTrue(before["items"], "no goal result to compare")
        done = self.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        after = json.loads(v3.factory(self.repo, self.env, "status", "--json").stdout)
        self.assertEqual(len(after["explorer_findings"]), 2)
        self.assertEqual(after["goals"], before)
        accepted = self.owner("explore", "accept", "P1-1-f1", "--by", "owner", "--note", "real problem",
                              "--as", "test", "--goal", "G1.1")
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertEqual(json.loads(v3.factory(self.repo, self.env, "status", "--json").stdout)["goals"], before)
        kinds = set(line.get("kind") for line in self.lines())
        self.assertNotIn("goal_result", kinds)
        self.assertEqual(len(self.lines("contract_run")), 1)


@NEEDS_MAC
class ExplorerWithoutBrowser(Home):
    mode = "nobrowser"

    def test_no_browser_action_means_nothing_the_explorer_said_is_kept(self):
        done = self.explore()
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.lines("explorer_finding"), [])
        run = [line for line in self.lines("explorer_run") if line.get("result") not in ("started", "app_stopped")]
        self.assertEqual(run[-1]["result"], "did_not_use_app")


# ---------------------------------------------------------------------------
# only the owner turns a finding into work
# ---------------------------------------------------------------------------

@NEEDS_MAC
class Accept(Home):
    def setUp(self):
        Home.setUp(self)
        done = self.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_accept_is_owner_only(self):
        agent = dict(self.env, FACTORY_STARTED_BY="P1.maker.1")
        refused = self.owner("explore", "accept", "P1-1-f1", "--by", "owner", "--note", "x", "--as", "amendment",
                             env=agent)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("only the owner can accept a finding", refused.stderr)
        under = subprocess.run(["/usr/bin/env", "CLAUDECODE=1", PY, str(v3.FACTORY), "explore", "accept", "P1-1-f1",
                                "--by", "owner", "--note", "x", "--as", "amendment"], cwd=str(self.repo),
                               env=self.env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(under.returncode, 0)
        self.assertIn("only the owner can accept a finding", under.stderr)
        other = self.owner("explore", "accept", "P1-1-f1", "--by", "builder", "--note", "x", "--as", "amendment")
        self.assertNotEqual(other.returncode, 0)
        self.assertEqual(self.lines("explorer_accept"), [], "a refused accept wrote to the record")
        self.assertFalse((self.build / "explorer" / "amendments").exists())
        done = self.owner("explore", "accept", "P1-1-f1", "--by", "owner", "--note", "I read it", "--as", "amendment")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proposal = json.loads((self.build / "explorer" / "amendments" / "P1-1-f1.json").read_text())
        self.assertEqual(proposal["goal"], "G1.1")
        self.assertEqual(proposal["amended_contract"]["expect"]["must"][-1],
                         "Adding an item with an empty name is refused and nothing is saved.")
        self.assertEqual(proposal["amended_contract"]["version"], 2)
        # the plan itself is untouched: the change counts only once the owner puts it in and approves it
        self.assertEqual(json.loads((self.repo / "plan" / "CONTRACTS.json").read_text())["contracts"][0]["version"], 1)
        status = v3.factory(self.repo, self.env, "status")
        self.assertIn("Accepted as a proposed contract change for goal G1.1", status.stdout)
        again = self.owner("explore", "accept", "P1-1-f1", "--by", "owner", "--note", "again", "--as", "amendment")
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(len(self.lines("explorer_accept")), 1)

    def test_accept_as_test_gives_the_test_writer_a_new_test_file_for_an_existing_goal(self):
        wrong = self.owner("explore", "accept", "P1-1-f2", "--by", "owner", "--note", "x", "--as", "test",
                           "--goal", "G9.9")
        self.assertNotEqual(wrong.returncode, 0)
        lib.append(self.build, {"kind": "verdict", "node": "P1", "round": 1, "verdict": "approved",
                                "rubric_pass": ["G1.1", "G1.2"], "rubric_fail": [], "judged_by": "checker"})
        done = self.owner("explore", "accept", "P1-1-f2", "--by", "owner", "--note", "yes", "--as", "test",
                          "--goal", "G1.2")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # the finished piece is open again, so the driver runs it and the test writer writes the new test
        opened = [line for line in self.lines("deviation") if line.get("failure_class") == "reopened"]
        self.assertEqual([(line["node"], line["next_round"], line["finding"]) for line in opened], [("P1", 2, "P1-1-f2")])
        tasks = explore.accepted_tests(self.build, "P1")
        self.assertEqual([t["path"] for t in tasks], ["checks/test_explorer_p1_1_f2.py"])
        self.assertIn("A double click on Add shows the same count as the saved list.", tasks[0]["task"])
        workspace = importlib.import_module("workspace")
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.state), "FACTORY_BUILD": "toy/b1"}):
            spec, _hooks, _build = workspace.build_driver_spec("toy/b1", str(self.repo))
        self.assertIn("checks/test_explorer_p1_1_f2.py", spec["pieces"][0]["test_files"])
        self.assertEqual(spec["loop_specs"]["P1"]["explorer_tests"][0]["goal"], "G1.2")


# ---------------------------------------------------------------------------
# the launch refuses a session Factory did not write
# ---------------------------------------------------------------------------

@NEEDS_MAC
class ForgedSession(Home):
    def test_a_session_not_on_the_sealed_record_is_refused(self):
        folder = self.build / "explorer" / "P1-9"
        folder.mkdir(parents=True)
        port = sandbox.reserve_builder_ports(None, "explore.P1-9", count=1)[0]
        self.addCleanup(sandbox.release_builder_ports, None, [port], None, "explore.P1-9")
        work = self.root / "work"
        work.mkdir()
        session = {"id": "P1-9", "call": "explore.P1-9", "ports": [port], "work": str(work),
                   "mcp_config": {"mcpServers": {"playwright": {"command": "/bin/sh"}}}}
        (folder / "session.json").write_text(json.dumps(session))
        prompt = self.root / "prompt.md"
        prompt.write_text("Use the app.\n")
        done = v3.factory(self.repo, self.env, "run", "--role", "explorer", "--explore", str(folder / "session.json"),
                          "--call", "explore.P1-9", "--input", str(prompt))
        self.assertEqual(done.returncode, lib.EXIT.USAGE, done.stdout + done.stderr)
        self.assertIn("not on the sealed record", done.stderr)
        self.assertEqual([line for line in self.lines("agent_call") if line.get("actor") == "explorer"], [])


# ---------------------------------------------------------------------------
# the profiles: the app listens on the explorer's port, the explorer only reaches it
# ---------------------------------------------------------------------------

@NEEDS_MAC
class Profiles(unittest.TestCase):
    def test_the_explorer_profile_reaches_its_port_and_never_listens(self):
        text = sandbox.agent_profile(["/tmp/w"], [], [], {}, reach_ports=[47300, 4242, 50000])
        self.assertIn('(remote ip "localhost:47300")', text)
        self.assertNotIn('(local ip "localhost:47300")', text)
        self.assertNotIn('"localhost:50000"', text)
        # Factory's own ports stay closed: the last rule of the profile denies them, after every allow
        self.assertGreater(text.rindex('(remote ip "localhost:4242")'), text.rindex('"localhost:47300"'))

    def test_only_the_explored_apps_profile_listens_on_the_private_port(self):
        app = sandbox.project_profile(["/tmp/a"], [], [], explored_ports=[47301])
        self.assertIn('(local ip "localhost:47301")', app)
        other = sandbox.project_profile(["/tmp/a"], [], [], ports=[47301], listen=[47301])
        self.assertNotIn("47301", other)

    def test_explorer_argv_drops_every_tool_flag_and_adds_the_strict_server(self):
        session = {"mcp_config": {"mcpServers": {"playwright": {"command": "node"}}}}
        argv = explore.explorer_argv(["claude", "-p", "--model", "m", "--tools", "Bash,Edit", "--mcp-config", "x.json",
                                      "--allowedTools=Bash", "--settings", "{}", "--verbose"], session)
        self.assertEqual(argv[:4], ["claude", "-p", "--model", "m"])
        self.assertEqual(argv.count("--tools"), 1)
        self.assertNotIn("x.json", argv)
        self.assertNotIn("--allowedTools=Bash", argv)
        self.assertNotIn("--settings", argv)
        self.assertIn("--strict-mcp-config", argv)


# ---------------------------------------------------------------------------
# the driver starts the explorer after a piece's goals pass
# ---------------------------------------------------------------------------

class DoneHooks(FakeDriveHooks):
    def __init__(self, *args, **kwargs):
        FakeDriveHooks.__init__(self, *args, **kwargs)
        self.done = []

    def piece_done(self, piece, commit):
        self.done.append((piece, commit))


class DriverStartsTheExplorer(E4Case):
    def test_the_driver_starts_the_explorer_once_a_piece_is_merged_and_its_tests_pass(self):
        hooks = DoneHooks(self.tmp)
        result = self.execute(hooks)
        merges = records(result, "merge")
        self.assertEqual([p for p, _ in hooks.done], ["A", "B"])
        self.assertEqual([c for _, c in hooks.done], [m["commit"] for m in merges])

    def test_control_not_when_the_tests_fail_after_the_merge(self):
        hooks = DoneHooks(self.tmp, tests=[{"exit_code": 1, "groups": {"kit": "FAIL"}, "output": "failed"}])
        self.execute(hooks)
        self.assertEqual(hooks.done, [])

    def test_a_finished_piece_opened_again_runs_again(self):
        """An approved, merged piece with a later reopened line (factory reopen, or a finding accepted as a test)
        is started again by the driver; without that line it is not."""
        done = [{"kind": "verdict", "node": "A", "round": 1, "verdict": "approved", "rubric_pass": ["G.fixture"],
                 "rubric_fail": []},
                {"kind": "merge", "node": "A", "commit": "c1", "paths": ["a.txt"]},
                {"kind": "tests_run", "node": "A", "commit": "c1", "exit_code": 0, "groups": {}}]
        control = DoneHooks(self.tmp)
        self.execute(control, existing_records=done, pieces=self.spec["pieces"][:1])
        self.assertEqual([item["piece"] for item in control.starts], [])
        reopened = done + [{"kind": "deviation", "node": "A", "failure_class": "reopened", "next_round": 2,
                            "reason": "the owner accepted explorer finding A-1-f1 as a new test for goal G.fixture"}]
        hooks = DoneHooks(self.tmp)
        self.execute(hooks, existing_records=reopened, pieces=self.spec["pieces"][:1])
        self.assertEqual([item["piece"] for item in hooks.starts], ["A"])

    def test_only_when_the_settings_ask_for_it(self):
        self.assertFalse(explore.after_goals({"roles": {"explorer": {}}}))
        self.assertFalse(explore.after_goals({"explorer": {"after_goals": True}}))
        self.assertTrue(explore.after_goals({"roles": {"explorer": {}}, "explorer": {"after_goals": True}}))
        self.assertIsNone(explore.launch_after_done(self.build, "toy/drive", self.repo, {}, "A", "c1"))


class TheTestWriterWritesTheAcceptedTest(E2Case):
    def test_the_test_writer_gets_only_the_new_file_and_the_quoted_task(self):
        import hashlib
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_p.py").write_text("def test_Gx_1(): pass\n")
        (self.repo / "tests" / "test_explorer_p_1_f1.py").write_text("def test_Gx_1_empty_name(): pass\n")
        sha = hashlib.sha256((self.repo / "tests" / "test_p.py").read_bytes()).hexdigest()
        task = {"finding": "P-1-f1", "goal": "Gx.1", "path": "tests/test_explorer_p_1_f1.py",
                "task": "Write one new test for goal Gx.1. The test, in plain words: an empty name is refused."}
        existing = [{"kind": "test_lock", "node": "P", "path": "tests/test_p.py", "sha256": sha},
                    {"kind": "verdict", "node": "P", "round": 1, "verdict": "approved", "rubric_pass": ["Gx.1", "Gx.2"],
                     "rubric_fail": []},
                    {"kind": "deviation", "node": "P", "failure_class": "reopened", "next_round": 2,
                     "reason": "the owner accepted explorer finding P-1-f1", "state": "sent_back"}]
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.2"], ["Gx.1"]), self.check(["Gx.1", "Gx.2"])],
                              checker=[self.verdict(["Gx.1", "Gx.2"], [], approved=True)])
        self.execute(hooks, test_files=["tests/test_p.py", task["path"]], tests_by="test-writer",
                     explorer_tests=[task], existing_records=existing)
        writer = [launch for launch in hooks.launches if launch["role"] == "test-writer"]
        self.assertEqual(len(writer), 1)
        prompt = writer[0]["prompt"]
        locked, rest = prompt.split("These test files are locked already; do not change them:\n", 1)[1].split(
            "Write the new tests in exactly these files, and no others:\n", 1)
        self.assertEqual(locked.strip(), "- tests/test_p.py")
        self.assertTrue(rest.startswith("- tests/test_explorer_p_1_f1.py\n"))
        self.assertIn("The owner accepted this problem as a new test: " + task["task"], prompt)
        self.assertIn("tests/test_explorer_p_1_f1.py", [path for path, _sha in hooks.locked])
        self.assertNotIn("tests/test_p.py", [path for path, _sha in hooks.locked])


# ---------------------------------------------------------------------------
# the real claude program with the real browser tool
# ---------------------------------------------------------------------------

@NEEDS_MAC
@unittest.skipUnless(os.environ.get("FACTORY_REAL_AGENTS") == "1", "makes real model calls; run with FACTORY_REAL_AGENTS=1")
class RealExplorer(Home):
    real = True

    def plan(self):
        subject = dict(v3.contract()["subject"], kind="web")
        # a web goal needs a browser test or the owner's reason (fv4-u-tests); this fixture's check is the item
        # service's own Python check, and what is under test here is the explorer, so the owner gives the reason
        action = dict(v3.contract()["action"], browser_waiver="The explorer test checks the explorer, not this "
                                                              "fixture's own check, which is a Python check.")
        return v3.contracts_file(
            v3.contract(claim="A person adds a guest by typing a name in the form and pressing Add guest; the guest is "
                              "then listed under Guests, saved.", subject=subject,
                        expect={"must": ["The typed name is listed under Guests after Add guest"],
                                "must_not": ["A guest in the list that nobody typed"]}, action=action),
            v3.contract("G1.2", claim="Adding the same guest twice lists that guest twice.", subject=subject,
                        action=action))

    def test_claude_with_the_playwright_browser_finds_a_planted_problem(self):
        if not shutil.which("claude") or not shutil.which("npx"):
            self.skipTest("claude or npx is not installed")
        page = v3.FIXTURES / "v4_formapp" / "app.py"
        shutil.copy(str(page), str(self.repo / "app.py"))
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", "the form app")
        done = self.explore()
        sys.stderr.write("\nfactory explore said: %s\n" % (done.stdout + done.stderr)[-1500:])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        found = self.lines("explorer_finding")
        sys.stderr.write("findings: %s\n" % json.dumps(found, indent=1)[:4000])
        self.assertTrue(found, "the explorer found nothing")
        text = " ".join(" ".join(str(f.get(k)) for k in explore.FIELDS) for f in found).lower()
        self.assertIn("empty", text)


if __name__ == "__main__":
    unittest.main()
