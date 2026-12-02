"""Factory v4: what Factory records about each agent call while it runs (steps.py).

agent_step lines (one per tool use), refusal lines (the agent relay's refusals, and tool steps that failed with
"Operation not permitted"), and the owner's request (owner_request), all through Factory's sealed append. The
parsing tests read small real streams recorded once from `claude -p --output-format stream-json --verbose` and
`codex exec --json` (claude 2.1.331, codex-cli 0.144.1), with paths and ids replaced (fixtures/steps). The other
tests use fake agent programs named claude and codex that print the same events, so no model is called.
"""

import json
import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))

import factorylib as lib  # noqa: E402
import sandbox  # noqa: E402

try:
    import steps  # noqa: E402
except ImportError:  # the tests are written before the code: every test then fails on its first use
    steps = None

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "steps"
PY = sys.executable
MAC = sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec")
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
FAKE_KEY = "sk-ant-api03-" + "Zq9" * 12  # shaped like a key, never a real one


def read_stream(name, translate, cwd="/tmp/factory-copy", piece=700):
    """(text written, steps, refusals) for a fixture fed to a StepReader in pieces, as a pipe would."""
    got, refused = [], []
    reader = steps.StepReader(translate, cwd, got.append, refused.append)
    data = (FIXTURES / name).read_text()
    out = ""
    for start in range(0, len(data), piece):
        out += reader.push(data[start:start + piece])
    out += reader.close()
    return out, got, refused


def plain(items):
    return [(s["tool"], s["target"], s["result"]) for s in items]


# ---------------------------------------------------------------------------
# the real recorded streams
# ---------------------------------------------------------------------------

class RealStreams(unittest.TestCase):
    def test_a_real_claude_stream_json_gives_one_step_per_tool_use_and_its_plain_answer(self):
        out, got, refused = read_stream("claude_stream_json.jsonl", "claude")
        self.assertEqual(out, "hello\n", "the answer must reach Factory as `claude -p` prints it without events")
        self.assertEqual(plain(got), [("read", "note.txt", "ok"), ("write", "out.txt", "ok"),
                                      ("search", "*.txt", "ok"), ("shell", "ls", "refused")])
        for step in got:
            self.assertIsInstance(step["duration_s"], float)
            self.assertGreaterEqual(step["duration_s"], 0)
        self.assertEqual(refused, [{"what": "sandbox", "target": "/Library/Application Support/com.apple.TCC",
                                    "likely": True, "tool": "shell"}])

    def test_a_real_codex_exec_json_stream_gives_one_step_per_item_and_its_last_message(self):
        out, got, refused = read_stream("codex_exec_json.jsonl", "codex")
        self.assertEqual(out, "hello\n")
        self.assertEqual(plain(got), [("shell", "cat", "ok"), ("write", "out2.txt", "ok"), ("shell", "ls", "failed")])
        self.assertEqual(refused, [], "a missing folder is a failure, not a refusal")

    def test_a_stream_the_command_asked_for_itself_is_kept_raw_and_its_steps_are_still_recorded(self):
        raw = (FIXTURES / "claude_stream_json.jsonl").read_text()
        out, got, _refused = read_stream("claude_stream_json.jsonl", None)
        self.assertEqual(out, raw, "the researcher reads its own events: they must stay as printed")
        self.assertEqual(len(got), 4)

    def test_the_fixtures_hold_no_key_no_home_path_and_no_real_session_id(self):
        for path in FIXTURES.iterdir():
            text = path.read_text()
            self.assertEqual(lib.redact_count(text)[1], 0, path.name)
            self.assertNotIn(os.path.expanduser("~"), text, path.name)
            self.assertNotIn("/" + "Us" + "ers/", text, path.name)
            for found in set(__import__("re").findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                                      text)):
                self.assertTrue(found.startswith("00000000-0000-4000-8000-"), found)


# ---------------------------------------------------------------------------
# the flags, the targets, the limits
# ---------------------------------------------------------------------------

class FlagsAndTargets(unittest.TestCase):
    def test_claude_and_codex_get_their_event_flags_and_nothing_else_changes(self):
        self.assertEqual(steps.stream_flags(["claude", "-p", "--model", "m", "--tools", ""]),
                         (["claude", "-p", "--model", "m", "--tools", "", "--output-format", "stream-json",
                           "--verbose"], "claude"))
        self.assertEqual(steps.stream_flags(["codex", "exec", "-m", "m", "-s", "workspace-write", "-"]),
                         (["codex", "exec", "--json", "-m", "m", "-s", "workspace-write", "-"], "codex"))
        self.assertEqual(steps.stream_flags(["/opt/bin/claude", "-p", "--output-format", "stream-json", "--verbose"]),
                         (["/opt/bin/claude", "-p", "--output-format", "stream-json", "--verbose"], None))
        self.assertEqual(steps.stream_flags(["codex", "exec", "--json", "-"]), (["codex", "exec", "--json", "-"], None))
        for argv in (["claude"], ["ollama", "run", "qwen3:14b"], ["opencode", "run", "-m", "x"], [PY, "agent.py"]):
            self.assertEqual(steps.stream_flags(argv), (argv, None), argv)

    def test_targets_are_short_relative_and_redacted(self):
        home = os.path.realpath(os.path.expanduser("~"))
        copy = "/tmp/factory-copy"
        self.assertEqual(steps.path_target(copy + "/src/app.py", copy), "src/app.py")
        self.assertEqual(steps.path_target(home + "/.ssh/config", copy), "~/.ssh/config")
        self.assertEqual(steps.command_word("API_TOKEN=%s curl -s https://x.example/y" % FAKE_KEY), "curl")
        self.assertEqual(steps.command_word("/bin/zsh -lc 'cd app && npm test'"), "cd")
        self.assertEqual(steps.claude_step("WebFetch", {"url": "https://docs.example.com/a?token=%s" % FAKE_KEY}),
                         ("fetch", "docs.example.com"))
        self.assertEqual(steps.claude_step("mcp__files__read_text", {"x": 1}), ("other", "files read_text"))
        self.assertEqual(steps.claude_step("Glob", {"pattern": "token=%s" % FAKE_KEY})[1], "token=[REDACTED]")
        long_target = steps.path_target(copy + "/" + "a" * 300 + "/b.py", copy)
        self.assertLessEqual(len(long_target), steps.TARGET_LIMIT)
        self.assertTrue(long_target.endswith("/b.py"))

    def test_steps_past_the_limit_are_counted_not_written(self):
        written = []
        recorder = steps.Recorder("unused", "maker", "P1.maker.1", append=lambda _b, f: written.append(f),
                                  step_limit=3)
        for number in range(5):
            recorder.step({"tool": "read", "target": "f%d.py" % number, "result": "ok", "duration_s": 0.1})
        self.assertEqual([w["target"] for w in written], ["f0.py", "f1.py", "f2.py"])
        self.assertEqual(recorder.closing_fields(), {"steps_recorded": 3, "steps_left_out": 2})
        self.assertEqual(set(written[0]), {"kind", "call", "actor", "tool", "target", "result", "duration_s"})

    def test_a_tool_use_that_never_ends_is_written_as_failed_when_the_stream_ends(self):
        got = []
        reader = steps.StepReader("claude", "/c", got.append, None)
        reader.push(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "sleep 99"}}]}}) + "\n")
        self.assertEqual(got, [])
        self.assertEqual(reader.close(), "", "no result event: nothing is said for the agent")
        self.assertEqual(plain(got), [("shell", "sleep", "failed")])

    def test_an_event_line_too_long_to_parse_still_closes_its_step(self):
        got = []
        with mock.patch.object(steps, "LINE_LIMIT", 2000), mock.patch.object(steps, "EDGE", 300):
            reader = steps.StepReader("claude", "/c", got.append, None)
            reader.push(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "toolu_big", "name": "Read", "input": {"file_path": "/c/big.txt"}}]}}) + "\n")
            line = json.dumps({"type": "user", "message": {"content": [
                {"tool_use_id": "toolu_big", "type": "tool_result", "content": "x" * 10000}]}}) + "\n"
            out = "".join(reader.push(line[i:i + 512]) for i in range(0, len(line), 512)) + reader.close()
        self.assertEqual(out, "")
        self.assertEqual(plain(got), [("read", "big.txt", "ok")])

    def test_text_that_is_not_an_event_passes_through_unchanged(self):
        reader = steps.StepReader("codex", "/c", None, None)
        text = "2026-12-01T10:00:00Z WARN a warning on stderr\n{not json\n"
        self.assertEqual(reader.push(text) + reader.close(), text)

    def test_a_codex_failure_still_says_its_error_so_a_usage_limit_is_seen(self):
        reader = steps.StepReader("codex", "/c", None, None)
        out = reader.push('{"type":"turn.failed","error":{"message":"You have hit your usage limit."}}\n')
        self.assertIn("usage limit", out)


# ---------------------------------------------------------------------------
# fake agents through the real `factory run`
# ---------------------------------------------------------------------------

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
sys.stdin.read()
if "--output-format" not in args or args[args.index("--output-format") + 1] != "stream-json" or "--verbose" not in args:
    print("PLAIN ANSWER, no events were asked for")
    sys.exit(0)
here = os.getcwd()
home = os.path.expanduser("~")
def say(event):
    print(json.dumps(event), flush=True)
def use(ident, name, data):
    say({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": ident, "name": name, "input": data}]}})
def result(ident, text, error=False):
    item = {"type": "tool_result", "tool_use_id": ident, "content": text}
    if error:
        item["is_error"] = True
    say({"type": "user", "message": {"role": "user", "content": [item]}})
say({"type": "system", "subtype": "init", "cwd": here, "tools": ["Read", "Bash", "WebFetch"]})
use("toolu_1", "Read", {"file_path": os.path.join(here, "app.py")})
time.sleep(0.3)
result("toolu_1", "1\tprint('the whole file, never recorded')")
use("toolu_2", "Bash", {"command": "API_TOKEN=%s cat %s/.ssh/id_rsa" % (os.environ.get("FAKE_KEY", "k"), home)})
result("toolu_2", "Exit code 1\ncat: %s/.ssh/id_rsa: Operation not permitted" % home, error=True)
use("toolu_3", "WebFetch", {"url": "https://docs.example.com/page?x=1"})
result("toolu_3", "the page")
say({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "DONE: the answer"}]}})
say({"type": "result", "subtype": "success", "is_error": False, "result": "DONE: the answer\nsecond line"})
'''

FAKE_CODEX = r'''#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
sys.stdin.read()
if args[:2] != ["exec", "--json"]:
    print("PLAIN CODEX ANSWER")
    sys.exit(0)
sys.stderr.write("2026-12-01T10:00:00Z WARN codex: a line on stderr\n")
sys.stderr.flush()
def say(event):
    print(json.dumps(event), flush=True)
say({"type": "thread.started", "thread_id": "00000000-0000-4000-8000-000000000009"})
say({"type": "turn.started"})
say({"type": "item.started", "item": {"id": "item_1", "type": "command_execution",
     "command": "/bin/zsh -lc 'python3 -m unittest -q'", "aggregated_output": "", "exit_code": None,
     "status": "in_progress"}})
say({"type": "item.completed", "item": {"id": "item_1", "type": "command_execution",
     "command": "/bin/zsh -lc 'python3 -m unittest -q'", "aggregated_output": "OK\n", "exit_code": 0,
     "status": "completed"}})
say({"type": "item.completed", "item": {"id": "item_2", "type": "file_change",
     "changes": [{"path": "tests/test_app.py", "kind": "update"}], "status": "completed"}})
say({"type": "item.completed", "item": {"id": "item_3", "type": "agent_message", "text": "CODEX ANSWER"}})
say({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
'''

RELAY_AGENT = r'''import os, socket, sys
from urllib.parse import urlsplit
proxy = urlsplit(os.environ["HTTPS_PROXY"])
s = socket.create_connection((proxy.hostname, proxy.port), timeout=10)
s.sendall(b"CONNECT 10.0.0.1:443 HTTP/1.1\r\nHost: 10.0.0.1:443\r\n\r\n")
head = b""
while b"\r\n\r\n" not in head:
    c = s.recv(1)
    if not c:
        break
    head += c
print("RELAY SAID", head.split(b"\r\n")[0].decode())
'''


class FakeAgents(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-v4steps-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, _commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.copy = self.root / "copy"
        self.copy.mkdir()
        (self.copy / "app.py").write_text("print('hi')\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        patcher = mock.patch.dict(os.environ, {"FACTORY_PORTS_DIR": str(self.root / "ports")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)
        return path

    def run_agent(self, call, program, actor="maker", runner=None):
        prompt = self.root / "prompt.md"
        prompt.write_text("Piece: P1\nRound: 1\n")
        env = v3.base_env(self.state)
        env["FAKE_KEY"] = FAKE_KEY
        env["FACTORY_PORTS_DIR"] = str(self.root / "ports")
        argv = [PY, str(v3.FACTORY), "run", "--actor", actor, "--call", call, "--node", "P1",
                "--input", str(prompt), "--cwd", str(self.copy), "--timeout", "120"]
        if runner:
            argv += ["--runner", runner]
        return subprocess.run(argv + ["--"] + [str(p) for p in program], cwd=str(self.repo), env=env,
                              capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)

    def lines(self, kind=None, call=None):
        return [line for line in v3.record_lines(self.build)
                if (kind is None or line.get("kind") == kind) and (call is None or line.get("call") == call)]

    def test_a_fake_claude_that_prints_tool_events_gets_one_sealed_step_line_per_tool_use(self):
        claude = self.fake("claude", FAKE_CLAUDE)
        done = self.run_agent("P1.maker.1", [claude, "-p"], runner="claude")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # the answer reaches Factory exactly as `claude -p` would print it: echo, output file and tail
        self.assertIn("DONE: the answer\nsecond line", done.stdout)
        self.assertNotIn('"type"', done.stdout)
        closing = self.lines("agent_call", "P1.maker.1")[-1]
        self.assertEqual((self.build / closing["output_ref"]).read_text(), "DONE: the answer\nsecond line\n")
        found = self.lines("agent_step", "P1.maker.1")
        self.assertEqual([(s["tool"], s["target"], s["result"]) for s in found],
                         [("read", "app.py", "ok"), ("shell", "cat", "refused"), ("fetch", "docs.example.com", "ok")])
        for step in found:
            self.assertEqual(step["actor"], "maker")
            self.assertIsInstance(step["duration_s"], (int, float))
            self.assertIn("ts", step)
            self.assertIn("seal", step, "every step line goes through Factory's sealed append")
        self.assertGreaterEqual(found[0]["duration_s"], 0.2)
        refusal = self.lines("refusal", "P1.maker.1")
        self.assertEqual(len(refusal), 1)
        self.assertEqual({k: refusal[0][k] for k in ("actor", "what", "target", "likely")},
                         {"actor": "maker", "what": "sandbox", "target": "~/.ssh/id_rsa", "likely": True})
        self.assertEqual(closing["steps_recorded"], 3)
        record = (self.build / "trace.jsonl").read_text()
        self.assertNotIn(FAKE_KEY, record)
        self.assertNotIn("the whole file, never recorded", record)
        trusted, findings = lib.trusted_record(self.build, readonly=True)
        self.assertEqual(findings, [])
        self.assertEqual(len([l for l in trusted if l.get("kind") == "agent_step"]), 3)

    def test_a_fake_codex_that_prints_json_events_gets_its_steps_and_its_answer(self):
        codex = self.fake("codex", FAKE_CODEX)
        done = self.run_agent("P1.test-writer.1", [codex, "exec", "-"], actor="test-writer", runner="codex")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        closing = self.lines("agent_call", "P1.test-writer.1")[-1]
        text = (self.build / closing["output_ref"]).read_text()
        self.assertIn("CODEX ANSWER\n", text)
        self.assertIn("WARN codex: a line on stderr", text, "what is not an event is kept as printed")
        self.assertNotIn("item.completed", text)
        self.assertEqual([(s["tool"], s["target"], s["result"]) for s in self.lines("agent_step", "P1.test-writer.1")],
                         [("shell", "python3", "ok"), ("edit", "tests/test_app.py", "ok")])

    def test_an_agent_without_events_keeps_its_output_and_adds_no_step_line(self):
        claude = self.fake("claude", "#!/bin/sh\necho OK\n")
        done = self.run_agent("P1.maker.2", [claude, "-p"], runner="claude")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        closing = self.lines("agent_call", "P1.maker.2")[-1]
        self.assertEqual((self.build / closing["output_ref"]).read_text(), "OK\n")
        self.assertEqual(self.lines("agent_step"), [])
        plain_program = self.fake("helper", "#!/bin/sh\necho plain\n")
        self.run_agent("P1.maker.3", [plain_program])
        self.assertNotIn("steps_recorded", self.lines("agent_call", "P1.maker.3")[-1])

    @NEEDS_MAC
    def test_the_relay_refusing_a_private_address_writes_a_refusal_line(self):
        script = self.root / "relay_agent.py"
        script.write_text(RELAY_AGENT)
        done = self.run_agent("P1.maker.4", [PY, script])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("RELAY SAID HTTP/1.1 403", done.stdout)
        found = self.lines("refusal", "P1.maker.4")
        self.assertEqual(len(found), 1, self.lines())
        self.assertEqual({k: found[0].get(k) for k in ("actor", "what", "target")},
                         {"actor": "maker", "what": "relay", "target": "10.0.0.1:443"})
        self.assertIn("private", found[0]["why"])
        self.assertIn("seal", found[0])
        self.assertEqual(self.lines("agent_call", "P1.maker.4")[-1]["refusals_recorded"], 1)


class RelayRefusalLine(unittest.TestCase):
    def test_the_agent_relay_tells_its_recorder_each_refusal(self):
        with v3.temp_root("fx-v4relay-") as tmp:
            root = Path(tmp)
            repo, _commit = v3.make_repo(root)
            build = v3.make_build(root / "state", repo)
            recorder = steps.Recorder(build, "checker", "P1.checker.1")
            proxy = sandbox.AgentProxy().start()
            try:
                proxy.on_refuse = recorder.relay
                for target in ("10.0.0.1:443", "169.254.169.254:80"):
                    sock = socket.create_connection(("127.0.0.1", proxy.port), timeout=10)
                    sock.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (target, target)).encode())
                    self.assertIn(b" 403 ", sock.recv(200))
                    sock.close()
                deadline = time.monotonic() + 10
                while len([l for l in v3.record_lines(build) if l.get("kind") == "refusal"]) < 2 \
                        and time.monotonic() < deadline:
                    time.sleep(0.05)
            finally:
                proxy.stop()
            found = [l for l in v3.record_lines(build) if l.get("kind") == "refusal"]
            self.assertEqual([(l["what"], l["target"], l["actor"], l["call"]) for l in found],
                             [("relay", "10.0.0.1:443", "checker", "P1.checker.1"),
                              ("relay", "169.254.169.254:80", "checker", "P1.checker.1")])


# ---------------------------------------------------------------------------
# the owner's request
# ---------------------------------------------------------------------------

class OwnerRequest(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-v4ask-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.work = self.root / "work"
        self.work.mkdir()
        self.env = v3.base_env(self.state, build="toy/ask")

    def factory(self, *args):
        return v3.factory(self.work, self.env, *args)

    def test_the_owners_request_is_sealed_once_and_shown_by_factory_status(self):
        words = ("Build me a small list app where I tick things off.\nMy test key is %s, keep it out." % FAKE_KEY)
        made = self.factory("new", "ask", "--project", "toy", "--title", "List app", "--request", words)
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        build = self.state / "runs" / "toy" / "ask"
        asked = [l for l in v3.record_lines(build) if l.get("kind") == "owner_request"]
        self.assertEqual(len(asked), 1)
        self.assertTrue(asked[0]["text"].startswith("Build me a small list app where I tick things off.\n"))
        self.assertNotIn(FAKE_KEY, (build / "trace.jsonl").read_text())
        self.assertIn("[REDACTED]", asked[0]["text"])
        trusted, findings = lib.trusted_record(build, readonly=True)
        self.assertEqual(findings, [])
        self.assertIn(asked[0]["text"], [l.get("text") for l in trusted if l.get("kind") == "owner_request"])
        status = self.factory("status")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn("YOU ASKED  Build me a small list app where I tick things off. My test key is [REDACTED]",
                      status.stdout)
        shown = json.loads(self.factory("status", "--json").stdout)
        self.assertEqual(shown["owner_request"], asked[0]["text"])
        # the first words stand: adopting the build again with other words keeps them
        again = self.factory("new", "ask", "--project", "toy", "--adopt", "--title", "List app", "--stop",
                             "GATE B=17:30", "--request", "Something else")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual([l["text"] for l in v3.record_lines(build) if l.get("kind") == "owner_request"],
                         [asked[0]["text"]])

    def test_an_empty_request_is_refused_and_a_build_without_one_shows_none(self):
        refused = self.factory("new", "ask", "--project", "toy", "--request", "   ")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertFalse((self.state / "runs" / "toy" / "ask" / "trace.jsonl").exists())
        made = self.factory("new", "ask", "--project", "toy")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.assertNotIn("YOU ASKED", self.factory("status").stdout)
        self.assertNotIn("owner_request", json.loads(self.factory("status", "--json").stdout))

    def test_a_request_line_typed_by_hand_is_not_shown(self):
        made = self.factory("new", "ask", "--project", "toy")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        build = self.state / "runs" / "toy" / "ask"
        with open(str(build / "trace.jsonl"), "a") as stream:
            stream.write(json.dumps({"v": 1, "span_id": "s999", "ts": lib.now(), "kind": "owner_request",
                                     "text": "words nobody sealed"}) + "\n")
        self.assertNotIn("words nobody sealed", self.factory("status").stdout)
        refused = self.factory("log", "event", "--kind", "owner_request")
        self.assertEqual(refused.returncode, 2, "only Factory writes the owner's request")


if __name__ == "__main__":
    unittest.main()
