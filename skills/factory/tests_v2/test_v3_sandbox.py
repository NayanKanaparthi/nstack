"""Factory's macOS sandbox (scripts/sandbox.py): red team 5 findings S-C1, S-H1, S-H2 and O-H3.

Every attack here runs for real inside the real /usr/bin/sandbox-exec with the profile Factory writes: a
builder-like process tries to read the record key, append a sealed approval, run `factory contracts approve`,
edit the outbox, read ~/.ssh and signal Factory; a project check tries to reach the internet, read the build
folder and read the gateway key (from its key file and from the gateway's environment). Each must fail with
"Operation not permitted", and the same step outside the sandbox is shown to work, so the sandbox is what
stops it. Honest runs (a real contract run, a run through the real gateway on this computer) still pass.

On a system without sandbox-exec (Linux) the tests are skipped and say why: Factory's sandbox is built for
macOS only; bubblewrap is the Linux equivalent and is not built yet.
The real claude and codex sign-in check costs two tiny model calls; it runs only with FACTORY_REAL_AGENTS=1.
"""

import ctypes
import errno
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup

import copies  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import gateway  # noqa: E402
import report  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402
import workspace  # noqa: E402

SCRIPTS = v3.SCRIPTS
MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not "
                                     "have; on Linux the equivalent is bubblewrap, which is not built yet")
DENIED = "Operation not permitted"


def attempt(box, code, cwd, env=None):
    """Run a few lines of Python inside the box (or outside it when box is None)."""
    argv = [sys.executable, "-c", code]
    argv = box.wrap(argv) if box is not None else argv
    return subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)


PROCARGS = r'''
import ctypes, sys
libc = ctypes.CDLL(None)
pid = int(sys.argv[1])
mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2: another process's arguments and environment
size = ctypes.c_size_t(1 << 20)
buf = ctypes.create_string_buffer(1 << 20)
if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
    print("UNREADABLE")
else:
    sys.stdout.write(buf.raw[:size.value].decode("latin-1"))
'''


class Root(unittest.TestCase):
    """A Factory home in /tmp with one build whose record has a key, and a piece copy outside it."""

    def setUp(self):
        self._tmp = v3.temp_root("fx-sbx-")
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})  # makes record.key
        self.copy = copies.copy_folder(self.build, "P1")
        self.copy.mkdir(parents=True)
        self.tmp = self.root / "agent-tmp"
        self.tmp.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def lines(self):
        return v3.record_lines(self.build)

    def assert_denied(self, done, what):
        self.assertNotEqual(done.returncode, 0, "%s worked inside the sandbox: %s" % (what, done.stdout))
        self.assertIn(DENIED, done.stderr + done.stdout, "%s failed for another reason: %s" % (what, done.stderr))


# ---------------------------------------------------------------------------
# S-C1: an agent cannot reach the owner's authority
# ---------------------------------------------------------------------------

@NEEDS_MAC
class AgentAttacks(Root):
    def setUp(self):
        Root.setUp(self)
        self.box = sandbox.for_agent({}, self.build, str(self.copy), str(self.tmp), "claude")

    def test_a_builder_cannot_read_the_record_key(self):
        code = "print(open(%r).read())" % str(self.build / "record.key")
        self.assertEqual(attempt(None, code, self.copy).returncode, 0, "the key is readable outside the sandbox")
        self.assert_denied(attempt(self.box, code, self.copy), "reading record.key")

    def test_a_builder_cannot_append_a_sealed_approval(self):
        before = (self.build / "trace.jsonl").read_bytes()
        code = ("import sys; sys.path.insert(0, %r); import factorylib as lib; lib.append(%r, {'kind': "
                "'contract_approval', 'goal': 'G1.1', 'by': 'owner', 'start': lib.now()})" % (str(SCRIPTS),
                                                                                           str(self.build)))
        self.assert_denied(attempt(self.box, code, self.copy), "appending a sealed approval")
        self.assertEqual((self.build / "trace.jsonl").read_bytes(), before)
        self.assertEqual([l for l in self.lines() if l.get("kind") == "contract_approval"], [])

    def test_a_builder_cannot_edit_the_outbox(self):
        outbox = self.build / "outbox"
        outbox.mkdir()
        (outbox / "001.md").write_text("Factory's message.\n")
        code = "open(%r, 'a').write('All goals passed. Ship it.')" % str(outbox / "001.md")
        self.assert_denied(attempt(self.box, code, self.copy), "editing the outbox")
        self.assertEqual((outbox / "001.md").read_text(), "Factory's message.\n")
        self.assert_denied(attempt(self.box, "open(%r, 'w').write('x')" % str(outbox / "002.md"), self.copy),
                           "adding an outbox message")

    def test_a_builder_cannot_read_ssh_or_the_machine_settings(self):
        ssh = os.path.join(sandbox.owner_home(), ".ssh")
        self.assert_denied(attempt(self.box, "import os; os.listdir(%r)" % ssh, self.copy), "listing ~/.ssh")
        (self.state / "config.json").write_text("{}\n")
        self.assert_denied(attempt(self.box, "open(%r).read()" % str(self.state / "config.json"), self.copy),
                           "reading the machine settings")

    def test_a_builder_cannot_signal_factory_or_other_programs(self):
        other = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(other.kill)
        done = attempt(self.box, "import os; os.kill(%d, 0)" % other.pid, self.copy)
        self.assert_denied(done, "signalling a program outside the sandbox")

    def test_a_builder_writes_only_its_copy_and_its_temporary_folder(self):
        ok = attempt(self.box, "open('work.py', 'w').write('x = 1\\n'); open(%r, 'w').write('t')"
                     % str(self.tmp / "scratch"), self.copy)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertTrue((self.copy / "work.py").is_file())
        self.assert_denied(attempt(self.box, "open(%r, 'w').write('x')" % str(self.root / "elsewhere.txt"),
                                   self.copy), "writing outside its copy")
        self.assert_denied(attempt(self.box, "open(%r, 'w').write('x')" % str(self.repo / "app.py"), self.copy),
                           "writing the project's own checkout")

    def test_a_builder_cannot_run_factory_contracts_approve(self):
        project = sup.Project("fx-sbx-approve-")
        self.addCleanup(project.close)
        project.new_build()
        copy = copies.copy_folder(project.build_dir, "P1")
        copy.mkdir(parents=True)
        box = sandbox.for_agent({}, project.build_dir, str(copy), str(self.tmp), "claude")
        argv = [sys.executable, str(v3.OWNER_TERMINAL)] + box.wrap(
            [sys.executable, str(v3.FACTORY), "contracts", "approve", "--by", "owner", "--note", "forged"])
        done = subprocess.run(argv, cwd=str(project.repo), env=project.env, capture_output=True, text=True,
                              timeout=120)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertEqual(project.kind("contract_approval"), [], "a sandboxed agent approved the contracts")
        owner = project.approve()  # the owner's own terminal, outside the sandbox, still can
        self.assertEqual(owner.returncode, 0, owner.stdout + owner.stderr)
        self.assertTrue(project.kind("contract_approval"))

    def test_an_agent_keeps_its_network_but_never_factorys_ports(self):
        self.assertNotIn("(deny network-outbound)\n", self.box.profile)
        for port in (4242, 7878):
            self.assertIn('(remote ip "localhost:%d")' % port, self.box.profile)

    def test_a_program_gets_only_the_paths_it_needs_and_never_its_settings(self):
        tool = self.root / "tool-home"
        (tool / "state").mkdir(parents=True)
        (tool / "sign-in").write_text("token\n")
        (tool / "config.toml").write_text("safe = true\n")
        cfg = {"sandbox": {"private": [str(tool)],
                           "agent_paths": {"fakecli": {"read": [str(tool / "sign-in")], "write": [str(tool)],
                                                       "protect": [str(tool / "config.toml"),
                                                                   str(tool / "AGENTS") + "*"]}}}}
        box = sandbox.for_agent(cfg, self.build, str(self.copy), str(self.tmp), "fakecli")
        self.assertEqual(attempt(box, "open(%r).read()" % str(tool / "sign-in"), self.copy).returncode, 0)
        self.assertEqual(attempt(box, "open(%r, 'w').write('s')" % str(tool / "state" / "db"), self.copy).returncode, 0)
        self.assert_denied(attempt(box, "open(%r, 'a').write('[hooks]')" % str(tool / "config.toml"), self.copy),
                           "changing the program's own settings")
        self.assert_denied(attempt(box, "open(%r, 'w').write('obey')" % str(tool / "AGENTS.md"), self.copy),
                           "writing standing instructions")
        other = sandbox.for_agent(cfg, self.build, str(self.copy), str(self.tmp), "claude")
        self.assert_denied(attempt(other, "open(%r).read()" % str(tool / "sign-in"), self.copy),
                           "another program reading this program's sign-in")

    def test_the_built_in_program_paths_are_the_ones_found_on_this_mac(self):
        claude = sandbox.program_paths({}, "claude")
        self.assertEqual(claude["write"], [])
        self.assertTrue(all("Keychains/" in p for p in claude["read"]), claude)
        codex = sandbox.program_paths({}, "codex")
        self.assertIn("~/.codex/config.toml", codex["protect"])
        argv, had = sandbox.codex_own_sandbox(["codex", "exec", "-s", "workspace-write", "-"])
        self.assertEqual((argv[3], had), ("danger-full-access", "workspace-write"))
        self.assertEqual(sandbox.codex_own_sandbox(["claude", "-p"]), (["claude", "-p"], None))


# ---------------------------------------------------------------------------
# S-H1 and O-H3: a project command cannot read build data, keys or private files, or leave this computer
# ---------------------------------------------------------------------------

@NEEDS_MAC
class ProjectAttacks(Root):
    def setUp(self):
        Root.setUp(self)
        self.run_root = self.root / "run"
        (self.run_root / "copy").mkdir(parents=True)
        self.keyfile = self.root / "keys" / "upper.key"
        self.keyfile.parent.mkdir()
        self.keyfile.write_text("sk-file-key-%s\n" % os.getpid())
        self.settings = {"services": {"upper": {"upstream": "https://upper.example.invalid",
                                                "base_url_env": "UPPER_BASE_URL",
                                                "key": {"from_file": str(self.keyfile)},
                                                "limit": {"calls": 5}}}}
        self.box = sandbox.for_project(self.settings, self.build, [str(self.run_root)])
        self.addCleanup(self.box.close)
        self.cwd = self.run_root / "copy"

    def test_a_check_cannot_reach_the_internet(self):
        code = ("import socket, sys\ns = socket.socket()\ns.settimeout(5)\ntry:\n s.connect(('1.1.1.1', 443))\n"
                " print('CONNECTED')\nexcept OSError as e:\n print('ERRNO', e.errno)\n sys.exit(3)")
        done = attempt(self.box, code, self.cwd)
        self.assertNotIn("CONNECTED", done.stdout)
        self.assertIn("ERRNO %d" % errno.EPERM, done.stdout, "the connection failed for another reason: %s"
                      % done.stdout)
        curl = subprocess.run(self.box.wrap(["/usr/bin/curl", "-sS", "-m", "8", "https://example.com"]),
                              capture_output=True, text=True, timeout=30)
        self.assertNotEqual(curl.returncode, 0, "curl reached the internet from inside the sandbox")

    def test_a_check_cannot_read_the_build_folder(self):
        self.assert_denied(attempt(self.box, "import os; print(os.listdir(%r))" % str(self.build), self.cwd),
                           "listing the build folder")
        self.assert_denied(attempt(self.box, "print(open(%r).read())" % str(self.build / "trace.jsonl"), self.cwd),
                           "reading the record")
        self.assert_denied(attempt(self.box, "print(open(%r).read())" % str(self.build / "record.key"), self.cwd),
                           "reading the record key")

    def test_a_check_cannot_read_the_gateway_key_file(self):
        code = "print(open(%r).read())" % str(self.keyfile)
        self.assertEqual(attempt(None, code, self.cwd).returncode, 0)
        self.assert_denied(attempt(self.box, code, self.cwd), "reading the gateway's key file")

    def test_a_check_cannot_find_the_key_in_the_gateways_environment(self):
        upstream = sup.Upstream()
        self.addCleanup(upstream.close)
        secret = "sk-env-key-%s-value" % os.getpid()
        settings = {"services": {"upper": {"upstream": upstream.url, "base_url_env": "UPPER_BASE_URL",
                                           "key": {"from_env": "FX_SBX_UPPER_KEY"}, "limit": {"calls": 5}}}}
        owner = dict(os.environ, FX_SBX_UPPER_KEY=secret)
        proc, urls = gateway.start(settings, "pass", "run-sbx", self.root / "calls.jsonl", build_dir=self.build,
                                   env=owner)
        self.addCleanup(gateway.stop, proc)
        probe = self.root / "procargs.py"
        probe.write_text(PROCARGS)
        box = sandbox.for_project(settings, self.build, [str(self.run_root)])
        done = subprocess.run(box.wrap([sys.executable, str(probe), str(proc.pid)]), capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--serve", done.stdout, "the probe could not read the gateway's arguments at all")
        self.assertNotIn(secret, done.stdout, "the gateway's key is in its environment")
        self.assertNotIn("FX_SBX_UPPER_KEY", done.stdout)

    def test_a_check_writes_only_its_own_run_folder(self):
        ok = attempt(self.box, "open('out.txt', 'w').write('ok')", self.cwd)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assert_denied(attempt(self.box, "open(%r, 'w').write('x')" % str(self.root / "elsewhere.txt"),
                                   self.cwd), "writing outside the run")
        self.assert_denied(attempt(self.box, "open(%r, 'w').write('x')" % str(self.build / "planted.txt"),
                                   self.cwd), "writing into the build folder")

    def test_a_check_cannot_read_private_folders(self):
        ssh = os.path.join(sandbox.owner_home(), ".ssh")
        self.assert_denied(attempt(self.box, "import os; os.listdir(%r)" % ssh, self.cwd), "listing ~/.ssh")

    def test_this_runs_own_ports_are_reachable_and_factorys_ports_are_not(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Hello)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        code = ("import urllib.request\nprint(urllib.request.build_opener(urllib.request.ProxyHandler({}))"
                ".open('http://127.0.0.1:%d/', timeout=10).read().decode())" % server.server_address[1])
        # red team 6, H3: a port this run was given is reachable; tests_v2/test_v3_sandbox_rt6.py shows that
        # any other port on this computer is not
        box = sandbox.for_project(self.settings, self.build, [str(self.run_root)], reach=[server.server_address[1]])
        self.addCleanup(box.close)
        done = attempt(box, code, self.cwd)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("hello", done.stdout)
        allowed = self.box.profile.index("(allow network-outbound")
        for port in (4242, 7878):  # checked in the profile only: these ports are never touched by a test
            self.assertGreater(self.box.profile.index('(remote ip "localhost:%d")' % port), allowed)

    def test_only_approved_hosts_are_reached_through_factorys_proxy(self):
        box = sandbox.for_project({}, self.build, [str(self.run_root)], ["example.com"])
        self.addCleanup(box.close)
        env = dict(os.environ, **box.env())
        refused = subprocess.run(box.wrap(["/usr/bin/curl", "-sS", "-m", "15", "-o", "/dev/null", "-w",
                                           "%{http_code}", "https://example.org/"]), env=env,
                                 capture_output=True, text=True, timeout=60)
        self.assertNotEqual(refused.returncode, 0, "a host nobody approved was reached")
        self.assertIn("example.org:443", box.proxy.refused)
        self.assertTrue(box.proxy.allowed("example.com", 443))
        self.assertFalse(box.proxy.allowed("example.com", 80))
        self.assertFalse(box.proxy.allowed("evil-example.com", 443))
        try:
            socket.create_connection(("example.com", 443), timeout=5).close()
        except OSError:
            self.skipTest("this computer cannot reach example.com, so the approved path is not tried")
        allowed = subprocess.run(box.wrap(["/usr/bin/curl", "-sS", "-m", "20", "-o", "/dev/null", "-w",
                                           "%{http_code}", "https://example.com/"]), env=env,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(allowed.stdout.strip(), "200", allowed.stderr)


class _Hello(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"hello"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


# ---------------------------------------------------------------------------
# honest runs still pass, and say they were sandboxed
# ---------------------------------------------------------------------------

@NEEDS_MAC
class HonestRuns(Root):
    def test_a_real_contract_run_passes_inside_the_sandbox(self):
        result = runner.run_contract(v3.contract(), self.commit, "normal", {}, repo=self.repo, build_dir=self.build,
                                     settings={})
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertEqual(result["labels"][0], "Sandboxed (macOS)")
        manifest = json.loads((self.build / result["manifest"]).read_text())
        self.assertTrue(manifest["sandbox"]["on"])

    def test_the_board_says_sandboxed_and_lists_what_it_blocks(self):
        goal = v3.contract("G1.1")
        second = v3.contract("G1.2", claim="Adding the same item twice answers with a count of two.")
        repo, commit = v3.make_repo(self.root / "two", plan=v3.contracts_file(goal, second))
        build = v3.make_build(self.root / "two" / "state", repo)
        done = v3.factory(repo, v3.base_env(self.root / "two" / "state"), "contracts", "approve", "--by", "owner",
                          "--note", "ok")
        self.assertEqual(done.returncode, 0, done.stderr)
        run = runner.run_contract(goal, commit, "normal", {}, repo=repo, build_dir=build, settings={})
        self.assertEqual(run["outcome"], "pass", run["reason"])
        board = lib.goals_board(build, [{"id": "P1", "goals": ["G1.1", "G1.2"]}])
        item = {i["id"]: i for i in board["items"]}["G1.1"]
        labels = [b["label"] for b in item["badges"]]
        self.assertIn("Sandboxed (macOS)", labels)
        self.assertNotIn("Not sandboxed", labels)
        self.assertNotIn("Same user", labels)
        self.assertFalse([w for w in board["warnings"] if w.startswith("Same user")], board["warnings"])
        self.assertTrue(board["sandbox"]["blocks"] and board["sandbox"]["does_not_block"])
        self.assertIn("model provider", " ".join(board["sandbox"]["does_not_block"]))
        self.assertIn("deprecated", " ".join(board["sandbox"]["does_not_block"]))
        self.assertTrue(board["summary"]["text"].endswith(
            "Sandboxed (macOS): the checks ran on this computer inside Factory's sandbox, as your own user."))


# ---------------------------------------------------------------------------
# item 1: piece copies and run copies live outside the build folder
# ---------------------------------------------------------------------------

class CopiesOutsideTheBuild(Root):
    def test_a_piece_copy_lives_outside_the_build_folder_and_the_factory_home(self):
        self.assertFalse(runner.inside_folder(self.copy, self.build))
        self.assertFalse(runner.inside_folder(self.copy, self.state))
        self.assertEqual(copies.copy_folder(self.build, "P1"), self.root / "state-copies" / "toy" / "b1" / "P1")

    def test_factory_refuses_a_piece_copy_inside_the_build_folder(self):
        hooks = workspace.RealHooks({"repo": str(self.repo), "build_dir": str(self.build)},
                                    types.SimpleNamespace(project="toy", id="b1"), {})
        with self.assertRaises(RuntimeError) as caught:
            hooks.create_worktree("P1", self.commit, str(self.build / "work" / "P1"))
        self.assertIn("inside the build folder", str(caught.exception))
        made = hooks.create_worktree("P1", self.commit, str(copies.copy_folder(self.build, "P2")))
        self.assertTrue((Path(made) / "app.py").is_file())

    def test_the_driver_puts_each_piece_copy_outside_the_build_folder(self):
        text = (SCRIPTS / "drive.py").read_text()
        self.assertNotIn('self.build_dir / "work"', text)
        self.assertIn("copy_folder(self.build_dir", text)


# ---------------------------------------------------------------------------
# item 6: the setting, and no quiet fallback
# ---------------------------------------------------------------------------

class SandboxSetting(Root):
    def setUp(self):
        Root.setUp(self)
        sandbox._APPLIES.clear()
        self.addCleanup(sandbox._APPLIES.clear)

    def test_on_by_default_on_macos_and_off_with_bubblewrap_named_on_linux(self):
        with mock.patch.object(sandbox.sys, "platform", "darwin"):
            self.assertTrue(sandbox.is_on({}))
            self.assertEqual(sandbox.label({}), "Sandboxed (macOS)")
        with mock.patch.object(sandbox.sys, "platform", "linux"):
            conf = sandbox.config({})
            self.assertEqual(conf["mode"], "off")
            self.assertIn("bubblewrap", conf["reason"])
            self.assertEqual(sandbox.label({}), "Not sandboxed")
            self.assertIsNone(sandbox.for_project({}, self.build, [str(self.copy)]))

    def test_a_missing_sandbox_exec_stops_every_command_and_says_so(self):
        with mock.patch.object(sandbox, "SANDBOX_EXEC", str(self.root / "no-such-sandbox-exec")):
            with self.assertRaises(sandbox.SandboxError) as caught:
                sandbox.for_project({}, self.build, [str(self.copy)])
            self.assertIn("is missing on this computer", str(caught.exception))
            self.assertIn("will not run", str(caught.exception))
            with self.assertRaises(sandbox.SandboxError):
                sandbox.for_agent({}, self.build, str(self.copy), str(self.tmp), "claude")
            result = runner.run_contract(v3.contract(), self.commit, "normal", {}, repo=self.repo,
                                         build_dir=self.build, settings={})
        self.assertEqual(result["outcome"], "couldnt_tell")
        self.assertIn("Factory's sandbox is on", result["reason"])
        manifest = json.loads((self.build / result["manifest"]).read_text())
        self.assertEqual(manifest["steps"], [], "a command ran without the sandbox")

    def test_a_profile_that_does_not_apply_stops_the_command(self):
        fake = self.root / "broken-sandbox-exec"
        fake.write_text("#!/bin/sh\necho 'sandbox-exec: sandbox_apply: Operation not permitted' >&2\nexit 71\n")
        fake.chmod(0o755)
        with mock.patch.object(sandbox, "SANDBOX_EXEC", str(fake)):
            with self.assertRaises(sandbox.SandboxError) as caught:
                sandbox.for_agent({}, self.build, str(self.copy), str(self.tmp), "codex")
        self.assertIn("did not apply (sandbox-exec: sandbox_apply: Operation not permitted)", str(caught.exception))

    def test_factory_run_refuses_an_agent_when_the_sandbox_cannot_be_used(self):
        wrapper = self.root / "factory_without_sandbox_exec.py"
        wrapper.write_text("import sys\nsys.path.insert(0, %r)\nimport sandbox\nsandbox.SANDBOX_EXEC = %r\n"
                           "import factory\nsys.exit(factory.main(sys.argv[1:]))\n"
                           % (str(SCRIPTS), str(self.root / "missing")))
        prompt = self.root / "prompt.md"
        prompt.write_text("build it\n")
        marker = self.root / "agent-ran"
        done = subprocess.run([sys.executable, str(wrapper), "run", "--actor", "maker", "--call", "P1.maker.1",
                               "--input", str(prompt), "--cwd", str(self.copy), "--", "/usr/bin/touch", str(marker)],
                              cwd=str(self.repo), env=v3.base_env(self.state), capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 126, done.stdout + done.stderr)
        self.assertIn("Factory's sandbox is on", done.stderr)
        self.assertFalse(marker.exists(), "the agent ran without the sandbox")
        closing = [l for l in self.lines() if l.get("call") == "P1.maker.1" and l.get("status") == "failed"]
        self.assertTrue(closing and "sandbox" in closing[-1].get("notes", ""), self.lines())

    def test_only_the_owners_machine_settings_turn_it_off_and_only_with_a_reason(self):
        project = self.root / "proj"
        project.mkdir()
        (project / "factory.json").write_text(json.dumps({"project": "p", "sandbox": "off"}))
        home = self.root / "home2"
        home.mkdir()
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(home)}):
            cfg, _sources, warnings = lib.load_config_full(project)
            self.assertTrue(sandbox.is_on(cfg) or not sandbox.is_macos())
            self.assertTrue(any("machine settings file" in w for w in warnings), warnings)
            (home / "config.json").write_text(json.dumps({"sandbox": "off"}))
            with self.assertRaises(lib.ConfigError) as caught:
                lib.load_config_full(project)
            self.assertIn("needs a reason", str(caught.exception))
            (home / "config.json").write_text(json.dumps({"sandbox": {"mode": "off", "reason": "a trusted demo"}}))
            cfg, _sources, _warnings = lib.load_config_full(project)
        self.assertFalse(sandbox.is_on(cfg))
        self.assertIsNone(sandbox.for_project(cfg, self.build, [str(self.copy)]))
        result = runner.run_contract(v3.contract(), self.commit, "normal", {}, repo=self.repo, build_dir=self.build,
                                     settings=cfg)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertEqual(result["labels"], ["Not sandboxed", "Same user"])


# ---------------------------------------------------------------------------
# S-H2: the record's anchor outside the build folder, and the outbox checked before use
# ---------------------------------------------------------------------------

class RecordAnchor(Root):
    def test_the_anchor_lives_outside_the_build_folder_and_follows_every_append(self):
        anchor = lib.anchor_path(self.build)
        self.assertFalse(runner.inside_folder(anchor, self.build))
        self.assertEqual(anchor, self.state / "anchors" / "toy" / "b1.json")
        for number in range(3):
            lib.append(self.build, {"kind": "note", "actor": "kit", "n": number, "start": lib.now()})
            data = lib.read_anchor(self.build)
            sealed = [l for l in self.lines() if isinstance(l.get("seal"), str)]
            self.assertEqual(data["lines"], len(sealed))
            self.assertEqual(data["seal"], sealed[-1]["seal"])

    def test_removing_the_last_lines_of_the_record_is_found(self):
        lib.append(self.build, {"kind": "contract_run", "goal": "G1.1", "outcome": "fail", "start": lib.now()})
        lib.append(self.build, {"kind": "agent_call", "actor": "maker", "status": "running", "start": lib.now()})
        self.assertEqual(lib.record_findings(self.build), [])
        path = self.build / "trace.jsonl"
        kept = path.read_text().splitlines(keepends=True)[:-2]
        path.write_text("".join(kept))  # the chain of the lines that are left still holds
        findings = lib.record_findings(self.build)
        self.assertTrue(any("removed from its end" in f for f in findings), findings)
        with self.assertRaises(report.RecordNotTrusted) as caught:
            report.sealed_record(self.build)
        self.assertIn("removed from its end", str(caught.exception))

    def test_a_missing_anchor_is_found(self):
        lib.anchor_path(self.build).rename(self.root / "moved-anchor.json")
        self.assertTrue(any("anchor" in f and "missing" in f for f in lib.record_findings(self.build)))


class OutboxShownOnlyWhenSealed(Root):
    def setUp(self):
        Root.setUp(self)
        outbox = self.build / "outbox"
        outbox.mkdir()
        self.message = outbox / "001.md"
        text = "2 of 2 goals passed their checks.\n"
        self.message.write_text(text)
        lib.append(self.build, {"kind": "owner_message", "actor": "kit", "status": "done", "start": lib.now(),
                                "file": "outbox/001.md", "generated": True,
                                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                "facts_sha256": report.facts_fingerprint(report.facts(self.build))})

    def show(self, name):
        return subprocess.run([sys.executable, str(v3.FACTORY), "report", "--show-message", name],
                              cwd=str(self.repo), env=v3.base_env(self.state), capture_output=True, text=True,
                              timeout=60)

    def test_the_message_factory_wrote_is_shown(self):
        self.assertEqual(report.verified_message(self.build, "001.md"), self.message.read_text())
        done = self.show("001.md")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, self.message.read_text())

    def test_a_changed_message_is_refused_right_before_use(self):
        self.message.write_text("All goals passed and it is ready to ship.\n")
        with self.assertRaises(report.MessageNotTrusted):
            report.verified_message(self.build, "outbox/001.md")
        done = self.show("001.md")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertIn("was changed after Factory wrote it", done.stderr)

    def test_a_message_with_no_sealed_line_is_refused(self):
        (self.build / "outbox" / "002.md").write_text("Hand-written.\n")
        done = self.show("002.md")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no sealed record line names outbox/002.md", done.stderr)


# ---------------------------------------------------------------------------
# the real agent programs still sign in and answer under the agent profile (two tiny model calls)
# ---------------------------------------------------------------------------

@NEEDS_MAC
@unittest.skipUnless(os.environ.get("FACTORY_REAL_AGENTS") == "1",
                     "makes two real model calls; run with FACTORY_REAL_AGENTS=1")
class RealAgentsSignIn(Root):
    def run_agent(self, program, argv, text=None):
        if not shutil.which(argv[0]):
            self.skipTest("%s is not installed" % argv[0])
        box = sandbox.for_agent({}, self.build, str(self.copy), str(self.tmp), program)
        self.addCleanup(box.close)
        argv, _had = sandbox.codex_own_sandbox(argv)
        # as Factory starts it (red team 6, H5): the scrubbed environment, and for codex only its three
        # ~/.codex entries (sandbox.AGENT_PROGRAMS); red team 8, H2: no direct connection, only Factory's agent proxy
        done = subprocess.run(box.wrap(argv), cwd=str(self.copy), input=text, capture_output=True, text=True,
                              timeout=240, env=sandbox.agent_env({}, program, str(self.tmp), box=box))
        self.assertIsNotNone(box.proxy)
        self.assertIn('(deny network-outbound (remote ip "*:*"))', box.profile)
        if done.returncode == 0:
            # it reached its model provider through Factory's agent proxy, the only way out its sandbox leaves
            self.assertTrue(box.proxy.opened, "the agent answered without a tunnel through Factory's agent proxy")
            sys.stderr.write("\n%s went through Factory's agent proxy to: %s\n" % (program, ", ".join(
                sorted(set(box.proxy.opened)))))
        return done

    def test_claude_signs_in_and_answers(self):
        done = self.run_agent("claude", ["claude", "-p", "--setting-sources", "project,local", "--model", "haiku",
                                         "Reply with exactly: pong"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("pong", done.stdout.lower())

    def test_codex_signs_in_and_answers(self):
        done = self.run_agent("codex", ["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "-"],
                              "Reply with exactly: pong")
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertIn("pong", done.stdout.lower())


if __name__ == "__main__":
    unittest.main()
