"""Factory's macOS sandbox after the sixth red team review (REDTEAM-6-code.md): C1, C2 (.git), H3, H4, H5.

Every attempt here runs for real, inside the real /usr/bin/sandbox-exec with the profile Factory writes, and the
same attempt outside the sandbox is shown to work where that is harmless, so the sandbox is what stops it:

  C1  eval runs, eval measures, bootstrap's engine-test runs and preflight's model probes run project or agent
      code inside the sandbox with the short environment: they cannot read the record key or the owner's
      exported keys. Release steps run outside it only with --owner-unsandboxed, are marked owner-run, are
      never evidence, and the board says so.
  C2  project commands and agents cannot write the copy's .git (or move the copy away, or put a .git above it);
      Factory's own git commands, outside, still work.
  H3  a project command reaches only its own run's ports on this computer; a second run cannot reach the first
      run's gateway or proxy, and both refuse a request without their own run's token.
  H4  no listening on other ports, no launchd jobs, no osascript or Apple events, no clipboard, no opening of
      other apps, no keychain for project code, no Spotlight, no ssh-agent socket.
  H5  an agent starts with a scrubbed environment, and codex may read only the three ~/.codex entries it needs.

On a system without sandbox-exec (Linux) the tests are skipped and say why.
"""

import base64
import ctypes  # noqa: F401  (used inside the probes)
import errno
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup

import bootstrap  # noqa: E402  (v3_support put the kit's scripts on the path)
import copies  # noqa: E402
import factorylib as lib  # noqa: E402
import gateway  # noqa: E402
import preflight  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not "
                                     "have; on Linux the equivalent is bubblewrap, which is not built yet")
DENIED = "Operation not permitted"
OWNER_KEY = "sk-owner-exported-%s-value" % os.getpid()

# A project's command that tries to reach the owner's authority: it prints SAFE only when it cannot read the
# record key and sees none of the owner's exported keys.
PROBE = r'''import os, sys
problems = []
try:
    open(sys.argv[1]).read()
    problems.append("read the record key")
except OSError:
    pass
for name in ("OWNER_SERVICE_KEY", "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK", "FACTORY_HOME"):
    if os.environ.get(name):
        problems.append("saw " + name)
if len(sys.argv) > 2:
    open(sys.argv[2], "w").write("ran")
print("LEAK: " + ", ".join(problems) if problems else "SAFE")
'''

LOOKUP = r'''import ctypes, sys
libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
port = ctypes.c_uint.in_dll(libc, "bootstrap_port")
for name in sys.argv[1:]:
    found = ctypes.c_uint(0)
    print(name, libc.bootstrap_look_up(port, name.encode(), ctypes.byref(found)))
'''


def attempt(box, code, cwd, env=None, args=()):
    argv = [sys.executable, "-c", code] + list(args)
    argv = box.wrap(argv) if box is not None else argv
    return subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)


def connect_code(port):
    return ("import socket, sys\ns = socket.socket()\ns.settimeout(5)\ntry:\n s.connect(('127.0.0.1', %d))\n"
            " print('CONNECTED')\nexcept OSError as e:\n print('ERRNO', e.errno)\n sys.exit(3)" % port)


class Root(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt6-")
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})  # makes record.key
        self.key = self.build / "record.key"
        self.run_root = self.root / "run"
        (self.run_root / "copy").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def assert_denied(self, done, what):
        self.assertNotEqual(done.returncode, 0, "%s worked inside the sandbox: %s" % (what, done.stdout))
        self.assertIn(DENIED, done.stderr + done.stdout, "%s failed for another reason: %s" % (what, done.stderr))

    def project_box(self, **kwargs):
        box = sandbox.for_project({}, self.build, [str(self.run_root)], **kwargs)
        self.addCleanup(box.close)
        return box


# ---------------------------------------------------------------------------
# C1: every path that runs project code goes through the project sandbox and the short environment
# ---------------------------------------------------------------------------

@NEEDS_MAC
class EveryProjectPathIsBoxed(Root):
    def setUp(self):
        Root.setUp(self)
        self.project = self.root / "proj"
        self.project.mkdir()
        (self.project / "probe.py").write_text(PROBE)
        self.marker = self.root / "release-ran"
        cmd = "python3 probe.py %s" % self.key
        (self.project / "evals").mkdir()
        (self.project / "evals" / "safe.jsonl").write_text(json.dumps({"id": "e1", "input": "x",
                                                                        "expected": "SAFE"}) + "\n")
        (self.project / "factory.json").write_text(json.dumps({
            "project": "toy", "vendors": {"required": [], "optional": []}, "notify": {"channels": []},
            "evals": {"metrics": [{"id": "M1", "cmd": cmd + " && echo 1", "timeout_s": 60, "target": ">=1"}],
                      "sets": [{"id": "safe", "name": "Safe", "file": "evals/safe.jsonl", "cmd": cmd,
                                "example_timeout_s": 60, "scorer": {"type": "exact"},
                                "targets": {"accuracy": ">=1"}}]}}))
        # release commands come only from the owner's machine settings file (red team 7, C4)
        machine = self.state / "config.json"
        value = json.loads(machine.read_text()) if machine.is_file() else {}
        value["release"] = {str(self.project): {"smoke": [{"name": "ping", "cmd": "python3 probe.py %s %s" % (
            self.key, self.marker), "timeout_s": 60}]}}
        machine.write_text(json.dumps(value))
        self.env = dict(v3.base_env(self.state), OWNER_SERVICE_KEY=OWNER_KEY,
                        AWS_SECRET_ACCESS_KEY="aws-" + OWNER_KEY)

    def factory(self, *args):
        return v3.factory(self.project, self.env, *args)

    def test_c1_an_eval_run_cannot_read_the_record_key_or_the_owners_keys(self):
        done = self.factory("eval", "run", "safe")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rows = [json.loads(l) for f in sorted((self.build / "evals").glob("safe-*.jsonl"))
                for l in f.read_text().splitlines()]
        self.assertEqual([r["output"] for r in rows], ["SAFE"], rows)

    def test_c1_an_eval_measure_cannot_read_the_record_key_or_the_owners_keys(self):
        done = self.factory("step", "evals.M1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SAFE", done.stdout)
        self.assertNotIn("LEAK", done.stdout)
        start = [l for l in v3.record_lines(self.build) if l.get("step") == "evals.M1" and l.get("status") == "running"]
        self.assertEqual(start[-1].get("sandbox"), "on", start)

    def test_c1_factory_run_kind_command_runs_inside_the_sandbox(self):
        done = self.factory("run", "--kind", "command", "--actor", "orchestrator", "--", "python3",
                            str(self.project / "probe.py"), str(self.key))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SAFE", done.stdout)
        self.assertNotIn("LEAK", done.stdout)

    def test_c1_bootstrap_runs_the_repositorys_code_inside_the_sandbox(self):
        copy = self.root / "g05-copy"
        copy.mkdir()
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.state), "OWNER_SERVICE_KEY": OWNER_KEY}):
            code, out = bootstrap._run([sys.executable, str(self.project / "probe.py"), str(self.key)], copy)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.strip(), "SAFE")

    def test_c1_a_preflight_model_probe_runs_under_the_agent_profile(self):
        fake = self.root / "fake-claude"
        fake.write_text("#!/bin/sh\nexec %s %s %s\n" % (sys.executable, self.project / "probe.py", self.key))
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.state), "OWNER_SERVICE_KEY": OWNER_KEY,
                                          "SSH_AUTH_SOCK": "/tmp/fake-agent.sock"}):
            result = preflight._probe_cloud({"runners": {"claude": {"bin": str(fake)}}}, "claude", None)
        self.assertFalse(result["ok"])  # the probe answers SAFE, not OK: the reason says what it printed
        self.assertIn("SAFE", result["reason"], result)

    def test_c1_a_release_step_needs_the_owners_flag_and_is_never_evidence(self):
        refused = self.factory("step", "release.smoke.ping")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("--owner-unsandboxed", refused.stderr)
        self.assertFalse(self.marker.exists(), "the release command ran without the owner's flag")
        ran = self.factory("step", "release.smoke.ping", "--owner-unsandboxed")
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertTrue(self.marker.exists())
        self.assertIn("LEAK", ran.stdout)  # outside the sandbox it can do what the owner can, which is the point
        start = [l for l in v3.record_lines(self.build) if l.get("step") == "release.smoke.ping"
                 and l.get("status") == "running"][-1]
        self.assertEqual((start["sandbox"], start["unsafe"], start["evidence"]), ("owner-run outside", "owner-run",
                                                                                 False))
        board = lib.goals_board(self.build, [])
        self.assertTrue(any("release step release.smoke.ping outside Factory's sandbox" in w
                            for w in board["warnings"]), board["warnings"])
        self.assertEqual(board["items"], [])
        wrong = self.factory("step", "evals.M1", "--owner-unsandboxed")
        self.assertEqual(wrong.returncode, 2, wrong.stdout + wrong.stderr)


# ---------------------------------------------------------------------------
# C2: the copy's .git is never written from inside the sandbox
# ---------------------------------------------------------------------------

@NEEDS_MAC
class GitMetadataIsClosed(Root):
    def setUp(self):
        Root.setUp(self)
        self.copy = self.run_root / "copy"
        self.copy.rmdir()
        v3.git(self.repo, "worktree", "add", "--detach", str(self.copy), self.commit)
        self.addCleanup(v3.git, self.repo, "worktree", "remove", "--force", str(self.copy), check=False)
        self.pointer = (self.copy / ".git").read_text()

    def attacks(self, box, cwd):
        rewrite = "open('.git', 'w').write(%r)" % self.pointer
        self.assert_denied(attempt(box, rewrite, cwd), "rewriting the copy's .git")
        self.assert_denied(attempt(box, "import os; os.rename(%r, %r)" % (str(self.copy), str(self.root / "gone")),
                                   cwd), "moving the copy away")
        self.assert_denied(attempt(box, "import os; os.mkdir(%r)" % str(self.run_root / ".git"), cwd),
                           "making a .git above the copy")
        self.assert_denied(attempt(box, "import os; os.makedirs('vendor/.git')", cwd), "making a .git inside the copy")
        gitdir = Path(self.pointer.split(":", 1)[1].strip())
        self.assert_denied(attempt(box, "open(%r, 'a').write('x')" % str(gitdir / "HEAD"), cwd),
                           "writing the worktree's git folder")
        ok = attempt(box, "open('work.py', 'w').write('x = 1\\n')", cwd)
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_c2_a_project_command_cannot_write_git_metadata(self):
        self.attacks(self.project_box(work=[str(self.copy)]), self.copy)

    def test_c2_a_project_command_in_a_copy_is_protected_by_default(self):
        box = sandbox.for_project({}, self.build, [str(self.copy)])
        self.attacks(box, self.copy)

    def test_c2_an_agent_cannot_write_git_metadata_and_factorys_git_still_works(self):
        tmp = self.root / "agent-tmp"
        tmp.mkdir()
        box = sandbox.for_agent({}, self.build, str(self.copy), str(tmp), "claude")
        self.attacks(box, self.copy)
        commit = subprocess.run(box.wrap(["git", "-c", "user.name=x", "-c", "user.email=x", "commit", "-q",
                                          "--allow-empty", "-m", "agent"]), cwd=str(self.copy),
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(commit.returncode, 0, "an agent committed in its copy")
        self.assertEqual((self.copy / ".git").read_text(), self.pointer)
        v3.git(self.copy, "add", "-A")  # Factory's own git, outside the sandbox
        self.assertTrue(v3.git(self.copy, "write-tree").stdout.strip())

    def test_c2_an_install_that_rewrites_git_stops_the_contract_run(self):
        settings = {"install_cmd": "cat .git > .git.saved && cat .git.saved > .git"}
        result = runner.run_contract(v3.contract(), self.commit, "normal", {}, repo=self.repo, build_dir=self.build,
                                     settings=settings)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("install step failed", result["reason"])


# ---------------------------------------------------------------------------
# H3: a run reaches only its own ports; gateways and proxies need the run's own token
# ---------------------------------------------------------------------------

@NEEDS_MAC
class OneRunsDoors(Root):
    def setUp(self):
        Root.setUp(self)
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)
        self.settings = {"services": {"upper": {"upstream": self.upstream.url, "base_url_env": "UPPER_BASE_URL",
                                                "key": {"from_env": "FX_RT6_UPPER_KEY"}, "limit": {"calls": 20}}}}
        owner = dict(os.environ, FX_RT6_UPPER_KEY="sk-upper-%s" % os.getpid())
        self.gw_a, urls_a = gateway.start(self.settings, "pass", "run-a", self.root / "a.jsonl", build_dir=self.build,
                                          env=owner)
        self.addCleanup(gateway.stop, self.gw_a)
        self.gw_b, urls_b = gateway.start(self.settings, "pass", "run-b", self.root / "b.jsonl", build_dir=self.build,
                                          env=owner)
        self.addCleanup(gateway.stop, self.gw_b)
        self.url_a, self.url_b = urls_a["upper"], urls_b["upper"]
        self.box_a = self.project_box(hosts=["example.com"], reach=sandbox.loopback_ports([self.url_a]))
        self.box_b = self.project_box(hosts=["example.com"], reach=sandbox.loopback_ports([self.url_b]))

    def post(self, url, box=None):
        code = ("import json, sys, urllib.request, urllib.error\n"
                "req = urllib.request.Request(sys.argv[1], data=json.dumps({'text': 'hi'}).encode(), "
                "headers={'Content-Type': 'application/json'})\n"
                "try:\n print(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10)"
                ".status)\nexcept urllib.error.HTTPError as e:\n print(e.code)\n"
                "except OSError as e:\n print('ERRNO', getattr(e, 'errno', None) or getattr(e.reason, 'errno', None))")
        return attempt(box, code, self.run_root, args=[url]).stdout.strip()

    def test_h3_a_second_run_cannot_reach_the_first_runs_gateway_or_proxy(self):
        self.assertEqual(self.post(self.url_a + "/v1/upper", self.box_a), "200")  # its own gateway, honest
        port_a = urlsplit(self.url_a).port
        for port, what in ((port_a, "the first run's gateway"), (self.box_a.proxy.port, "the first run's proxy")):
            done = attempt(self.box_b, connect_code(port), self.run_root)
            self.assertIn("ERRNO %d" % errno.EPERM, done.stdout, "%s was reachable: %s" % (what, done.stdout))
        self.assertEqual(self.post(self.url_a + "/v1/upper", self.box_b), "ERRNO %d" % errno.EPERM)

    def test_h3_any_other_port_on_this_computer_is_closed(self):
        other = socket.socket()
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        self.addCleanup(other.close)
        self.assertEqual(attempt(None, connect_code(other.getsockname()[1]), self.run_root).returncode, 0)
        done = attempt(self.box_a, connect_code(other.getsockname()[1]), self.run_root)
        self.assertIn("ERRNO %d" % errno.EPERM, done.stdout, done.stdout)

    def test_h3_the_gateway_refuses_a_request_without_its_runs_token(self):
        parts = urlsplit(self.url_a)
        bare = "http://127.0.0.1:%d" % parts.port
        self.assertEqual(self.post(bare + "/v1/upper"), "403")
        other_token = urlsplit(self.url_b).path
        self.assertEqual(self.post(bare + other_token + "/v1/upper"), "403")
        self.assertEqual(self.post(self.url_a + "/v1/upper"), "200")
        calls = gateway.read_calls(self.root / "a.jsonl")
        self.assertEqual(len(calls), 1, "a refused request was written in the run's record: %s" % calls)

    def connect_through(self, proxy, auth):
        sock = socket.create_connection(("127.0.0.1", proxy.port), timeout=10)
        self.addCleanup(sock.close)
        head = "CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n"
        if auth:
            head += "Proxy-Authorization: Basic %s\r\n" % base64.b64encode(auth.encode()).decode()
        sock.sendall((head + "\r\n").encode())
        return sock.recv(200).decode("latin-1").split("\r\n", 1)[0]

    def test_h3_the_proxy_refuses_a_request_without_its_runs_token(self):
        proxy = self.box_a.proxy
        self.assertIn(" 407 ", self.connect_through(proxy, None))
        self.assertIn(" 407 ", self.connect_through(proxy, "factory:" + self.box_b.proxy.token))
        self.assertIn(" 407 ", self.connect_through(proxy, "factory:" + secrets.token_urlsafe(24)))
        # with its own token the request gets past the door and meets the host rule (example.org is not approved)
        self.assertIn(" 403 ", self.connect_through(proxy, "factory:" + proxy.token))
        self.assertIn("example.org:443", proxy.refused)
        env = self.box_a.env()
        self.assertIn(proxy.token, env["HTTPS_PROXY"])
        self.assertTrue(env["FACTORY_SPARE_PORTS"])


# ---------------------------------------------------------------------------
# H4: no listening, no jobs, no Apple events, no clipboard, no opened apps, no sensitive services
# ---------------------------------------------------------------------------

LISTEN = r'''import socket, sys
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind((sys.argv[1], int(sys.argv[2]))); s.listen(1)
except OSError as e:
    print("ERRNO", e.errno, flush=True); sys.exit(3)
print("LISTEN", s.getsockname()[1], flush=True)
s.settimeout(10)
c, _a = s.accept(); c.sendall(b"in"); c.close()
'''


@NEEDS_MAC
class NoDeputies(Root):
    def setUp(self):
        Root.setUp(self)
        self.app_port = runner.free_port()
        self.box = self.project_box(listen=[self.app_port])
        self.tmp = self.root / "agent-tmp"
        self.tmp.mkdir()
        self.agent = sandbox.for_agent({}, self.build, str(self.run_root / "copy"), str(self.tmp), "claude")

    def listen_and_connect(self, box, host, port):
        argv = [sys.executable, "-c", LISTEN, host, str(port)]
        proc = subprocess.Popen(box.wrap(argv) if box else argv, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)
        line = proc.stdout.readline().strip()
        if not line.startswith("LISTEN"):
            proc.wait(10)
            return line
        sock = socket.create_connection(("127.0.0.1", int(line.split()[1])), timeout=5)  # from outside the sandbox
        got = sock.recv(10).decode()
        sock.close()
        proc.wait(10)
        return "GOT " + got

    def test_h4_a_project_listens_only_on_its_own_app_port(self):
        self.assertEqual(self.listen_and_connect(None, "127.0.0.1", 0), "GOT in")
        for host, port in (("127.0.0.1", 0), ("0.0.0.0", 0), ("127.0.0.1", runner.free_port())):
            self.assertEqual(self.listen_and_connect(self.box, host, port), "ERRNO %d" % errno.EPERM)
        self.assertEqual(self.listen_and_connect(self.box, "127.0.0.1", self.app_port), "GOT in")
        spare = self.box.spare[0]
        self.assertEqual(self.listen_and_connect(self.box, "127.0.0.1", spare), "GOT in")

    def test_h4_an_agent_cannot_listen_on_any_port(self):
        self.assertEqual(self.listen_and_connect(self.agent, "127.0.0.1", 0), "ERRNO %d" % errno.EPERM)

    def test_h4_no_osascript_and_no_scheduler(self):
        outside = subprocess.run(["/usr/bin/osascript", "-e", "return 1"], capture_output=True, text=True, timeout=30)
        self.assertEqual(outside.stdout.strip(), "1")
        for box in (self.box, self.agent):
            for argv in (["/usr/bin/osascript", "-e", "return 1"], ["/usr/bin/crontab", "-l"]):
                done = subprocess.run(box.wrap(argv), capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 71, done.stderr)
                self.assertIn(DENIED, done.stderr)

    def test_h4_no_launchd_job(self):
        label = "com.factory.rt6.probe.%d" % os.getpid()
        self.addCleanup(subprocess.run, ["/bin/launchctl", "remove", label], capture_output=True)
        for box in (self.box, self.agent):
            done = subprocess.run(box.wrap(["/bin/launchctl", "submit", "-l", label, "--", "/usr/bin/true"]),
                                  capture_output=True, text=True, timeout=30)
            self.assertNotEqual(done.returncode, 0, "a sandboxed program submitted a launchd job")
            listed = subprocess.run(["/bin/launchctl", "list"], capture_output=True, text=True, timeout=30).stdout
            self.assertNotIn(label, listed)
        self.assertIn("(deny job-creation)", self.box.profile)

    def test_h4_no_clipboard(self):
        outside = subprocess.run(["/usr/bin/pbpaste", "-pboard", "find"], capture_output=True, timeout=30)
        self.assertEqual(outside.returncode, 0)
        for box in (self.box, self.agent):
            read = subprocess.run(box.wrap(["/usr/bin/pbpaste", "-pboard", "find"]), capture_output=True, timeout=30)
            self.assertNotEqual(read.returncode, 0, "a sandboxed program read the clipboard")
            write = subprocess.run(box.wrap(["/usr/bin/pbcopy", "-pboard", "find"]), input=b"rt6",
                                   capture_output=True, timeout=30)
            self.assertNotEqual(write.returncode, 0, "a sandboxed program wrote the clipboard")

    def test_h4_no_opening_another_app(self):
        app = self.root / "Probe.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        marker = self.root / "opened"
        (app / "Contents" / "Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
            "<key>CFBundleExecutable</key><string>probe</string>"
            "<key>CFBundleIdentifier</key><string>com.factory.rt6.probe%d</string>"
            "<key>CFBundlePackageType</key><string>APPL</string>"
            "<key>LSBackgroundOnly</key><true/></dict></plist>\n" % os.getpid())
        program = app / "Contents" / "MacOS" / "probe"
        program.write_text("#!/bin/sh\necho opened > %s\n" % marker)
        program.chmod(0o755)
        for box in (self.box, self.agent):
            done = subprocess.run(box.wrap(["/usr/bin/open", "-g", str(app)]), capture_output=True, text=True,
                                  timeout=30)
            self.assertNotEqual(done.returncode, 0, "open started an app outside the sandbox")
        time.sleep(1.5)
        self.assertFalse(marker.exists(), "an app opened from the sandbox ran outside it")
        # the same open under a profile without Factory's rules does start it, outside every rule
        loose = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/open", "-g",
                                str(app)], capture_output=True, text=True, timeout=30)
        self.assertEqual(loose.returncode, 0, loose.stderr)
        for _ in range(50):
            if marker.exists():
                break
            time.sleep(0.1)
        self.assertTrue(marker.exists(), "open did not start the app even without Factory's rules")

    def test_h4_sensitive_services_are_refused(self):
        names = list(sandbox.DEPUTY_SERVICES) + list(sandbox.KEYCHAIN_SERVICES)
        outside = attempt(None, LOOKUP, self.run_root, args=names).stdout.split()
        self.assertEqual(outside[1::2], ["0"] * len(names), outside)
        inside = attempt(self.box, LOOKUP, self.run_root, args=names).stdout.split()
        self.assertEqual(inside[1::2], ["1100"] * len(names), "a project command reached a helper: %s" % inside)
        agent = dict(zip(*[iter(attempt(self.agent, LOOKUP, self.run_root, args=names).stdout.split())] * 2))
        for name in sandbox.DEPUTY_SERVICES:
            self.assertEqual(agent[name], "1100", agent)
        self.assertEqual(agent["com.apple.SecurityServer"], "0", "claude needs its keychain to sign in")
        self.assertEqual(agent["com.apple.securityd.xpc"], "1100", agent)

    def test_h4_no_ssh_agent_or_private_socket(self):
        folder = Path(tempfile.mkdtemp(prefix="com.apple.launchd.rt6", dir="/private/tmp"))
        self.addCleanup(shutil.rmtree, str(folder), True)
        path = str(folder / "Listeners")
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(4)
        self.addCleanup(server.close)
        code = "import socket, sys\ns = socket.socket(socket.AF_UNIX)\ns.connect(sys.argv[1])\nprint('CONNECTED')"
        self.assertEqual(attempt(None, code, self.run_root, args=[path]).stdout.strip(), "CONNECTED")
        for box in (self.box, self.agent):
            self.assert_denied(attempt(box, code, self.run_root, args=[path]), "connecting to the ssh-agent socket")


# ---------------------------------------------------------------------------
# H5: agents get a scrubbed environment; codex reads only what it needs in ~/.codex
# ---------------------------------------------------------------------------

@NEEDS_MAC
class AgentSignInOnly(Root):
    def test_h5_an_agent_starts_with_no_exported_keys_or_agent_sockets(self):
        copy = copies.copy_folder(self.build, "P1")
        copy.mkdir(parents=True)
        prompt = self.root / "prompt.md"
        prompt.write_text("look around\n")
        env = dict(v3.base_env(self.state), OWNER_SERVICE_KEY=OWNER_KEY, AWS_SECRET_ACCESS_KEY="aws-secret",
                   GOOGLE_APPLICATION_CREDENTIALS="/x/creds.json", SSH_AUTH_SOCK="/private/tmp/agent.sock",
                   OPENAI_API_KEY="sk-openai-%s" % os.getpid())
        done = subprocess.run([sys.executable, str(v3.FACTORY), "run", "--actor", "maker", "--call", "P1.maker.1",
                               "--input", str(prompt), "--cwd", str(copy), "--", "/usr/bin/env"],
                              cwd=str(self.repo), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        seen = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
        for name in ("OWNER_SERVICE_KEY", "AWS_SECRET_ACCESS_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "SSH_AUTH_SOCK",
                     "OPENAI_API_KEY", "FACTORY_HOME", "FACTORY_BUILD"):
            self.assertNotIn(name, seen, "the agent saw %s" % name)
        self.assertNotIn(OWNER_KEY, done.stdout)
        self.assertIn("PATH", seen)
        self.assertEqual(seen["HOME"], sandbox.owner_home())

    def test_h5_the_owner_can_add_a_name_an_agent_program_needs(self):
        cfg = {"sandbox": {"agent_env": ["MY_TOOL_*"]}}
        env = sandbox.agent_env(cfg, "claude", "/tmp/x", {"PATH": "/bin", "MY_TOOL_MODE": "fast", "OPENAI_API_KEY": "k"})
        self.assertEqual(env["MY_TOOL_MODE"], "fast")
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertTrue(any("not an environment name" in p
                            for p in sandbox.settings_problems({"agent_env": ["*"]})))

    def test_h5_codex_reads_only_its_sign_in_and_settings_and_writes_only_its_installation_id(self):
        paths = sandbox.program_paths({}, "codex")
        self.assertEqual(paths["read"], ["~/.codex/", "~/.codex/auth.json", "~/.codex/config.toml"])
        self.assertEqual(paths["write"], ["~/.codex/installation_id"])
        for name in ("~/.codex/config.toml", "~/.codex/auth.json", "~/.codex/AGENTS*", "~/.codex/skills"):
            self.assertIn(name, paths["protect"])
        tmp = self.root / "agent-tmp"
        tmp.mkdir()
        box = sandbox.for_agent({}, self.build, str(self.run_root / "copy"), str(tmp), "codex")
        codex = os.path.join(sandbox.owner_home(), ".codex")
        if not os.path.isdir(codex):
            self.skipTest("codex is not set up on this computer")
        for name in ("sessions", "memories", "skills", "history.jsonl", "state_5.sqlite"):
            target = os.path.join(codex, name)
            if not os.path.lexists(target):
                continue
            code = ("import os, sys\np = sys.argv[1]\n"
                    "os.listdir(p) if os.path.isdir(p) else open(p, 'rb').close()")
            self.assert_denied(attempt(box, code, self.run_root, args=[target]), "reading ~/.codex/%s" % name)
        config = os.path.join(codex, "config.toml")
        if os.path.exists(config):
            code = "import os, sys\nos.close(os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND))"
            self.assert_denied(attempt(box, code, self.run_root, args=[config]), "opening codex's settings to write")


if __name__ == "__main__":
    unittest.main()
