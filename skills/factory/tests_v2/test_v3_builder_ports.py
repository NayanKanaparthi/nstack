"""A builder's private ports (sandbox.reserve_builder_ports, FACTORY_BUILDER_PORTS): a builder may start the app it
is building and try it, on ports no other agent, run or build can reach.

Everything here runs for real: the real /usr/bin/sandbox-exec with the profiles Factory writes, real sockets, a
real `python3 -m http.server`, real curl and the real `factory run` that launches a builder call. A builder starts a
tiny server on its first private port and fetches it; a second builder running at the same time, a test writer or
checker, and a project command (even one handed that port) cannot connect to it, also not through this computer's
network address; a builder cannot listen on a port outside its own set; and what a builder left running (in its
process group, or escaped with setsid) is stopped by Factory when the call ends. The same connection from outside the
sandbox works, so the sandbox is what stops it.

The live check with the real claude program costs one small model call; it runs only with FACTORY_REAL_AGENTS=1.
"""

import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3

import copies  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
PY = sys.executable

CONNECT = r'''
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(5)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
    print("CONNECTED")
except OSError as exc:
    print("ERRNO %s" % exc.errno)
'''

LISTEN = r'''
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind((sys.argv[1], int(sys.argv[2])))
    s.listen(1)
    print("LISTENING")
except OSError as exc:
    print("ERRNO %s" % exc.errno)
'''

# A builder as `factory run` starts it: it starts the app on its first private port and leaves it running, starts a
# second server that leaves its process group (setsid) on its second port, fetches the first with curl, and tries to
# listen outside its set. It never stops what it started.
BUILDER = r'''
import json, os, socket, subprocess, sys, time
ports = [int(p) for p in os.environ.get("FACTORY_BUILDER_PORTS", "").split(",") if p.strip()]
out = {"ports": ports, "curl": None, "pids": [], "outside": {}}
if ports:
    inside = subprocess.Popen([sys.executable, "-m", "http.server", str(ports[0]), "--bind", "127.0.0.1"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    away = subprocess.Popen([sys.executable, "-m", "http.server", str(ports[1]), "--bind", "127.0.0.1"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    out["pids"] = [inside.pid, away.pid]
    for _ in range(100):
        done = subprocess.run(["/usr/bin/curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--noproxy", "*",
                               "http://127.0.0.1:%d/" % ports[0]], capture_output=True, text=True)
        if done.stdout.strip() == "200":
            out["curl"] = 200
            break
        time.sleep(0.1)
for port in [int(x) for x in sys.argv[1:]]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        out["outside"][str(port)] = "LISTENING"
    except OSError as exc:
        out["outside"][str(port)] = exc.errno
    s.close()
with open("builder-report.json", "w") as handle:
    json.dump(out, handle)
print(json.dumps(out))
'''


def lan_address():
    """This computer's own non-loopback IPv4 address, or None."""
    for address in sorted(sandbox.interface_addresses()):
        if "." in address and not address.startswith("127.") and address != "0.0.0.0" \
                and not address.startswith("169.254."):
            return address
    return None


def wait_until(test, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.05)
    return test()


def connects(host, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1)
    try:
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


def free_ephemeral():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Home(unittest.TestCase):
    """A Factory home in /tmp with one build and two piece copies outside it."""

    def setUp(self):
        self._tmp = v3.temp_root("fx-bports-")
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root, plan=v3.contracts_file(v3.contract()))
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.runs = self.state / "runs"
        self.copy_a = copies.copy_folder(self.build, "P1")
        self.copy_b = copies.copy_folder(self.build, "P2")
        for folder in (self.copy_a, self.copy_b, self.root / "tmp-a", self.root / "tmp-b", self.root / "tmp-c"):
            folder.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def run_in(self, box, code, *args, cwd=None):
        done = subprocess.run(box.wrap([PY, "-c", code] + [str(a) for a in args]), cwd=str(cwd or self.root),
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return (done.stdout.strip() or done.stderr.strip()).splitlines()[-1] if (done.stdout or done.stderr) else ""


# ---------------------------------------------------------------------------
# the profiles: a builder reaches its own ports, nobody else does
# ---------------------------------------------------------------------------

@NEEDS_MAC
class BuilderPortsInTheSandbox(Home):
    def setUp(self):
        Home.setUp(self)
        self.ports_a = sandbox.reserve_builder_ports(self.runs, "P1.maker.1")
        self.ports_b = sandbox.reserve_builder_ports(self.runs, "P2.maker.1")
        self.addCleanup(sandbox.release_builder_ports, self.runs, self.ports_a + self.ports_b)
        self.box_a = sandbox.for_agent({}, self.build, str(self.copy_a), str(self.root / "tmp-a"), "claude",
                                       builder_ports=self.ports_a)
        self.box_b = sandbox.for_agent({}, self.build, str(self.copy_b), str(self.root / "tmp-b"), "claude",
                                       builder_ports=self.ports_b)
        self.checker = sandbox.for_agent({}, self.build, str(self.copy_a), str(self.root / "tmp-c"), "claude")
        for box in (self.box_a, self.box_b, self.checker):
            self.addCleanup(box.close)
        self.first = self.ports_a[0]
        # builder A starts its app (a tiny http server) on its first private port, inside its own sandbox
        env = sandbox.agent_env({}, "python3", str(self.root / "tmp-a"), box=self.box_a)
        self.server = subprocess.Popen(self.box_a.wrap([PY, "-m", "http.server", str(self.first), "--bind",
                                                        "127.0.0.1"]), cwd=str(self.copy_a), env=env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_server)
        self.assertTrue(wait_until(lambda: connects("127.0.0.1", self.first)),
                        "the builder's server did not start inside its sandbox")

    def stop_server(self):
        if self.server.poll() is None:
            self.server.kill()
        self.server.wait(timeout=10)

    def test_each_builder_gets_its_own_free_private_ports_in_its_environment(self):
        self.assertEqual(len(self.ports_a), sandbox.BUILDER_PORT_COUNT)
        self.assertFalse(set(self.ports_a) & set(self.ports_b), "two builders got the same private port")
        for port in self.ports_a + self.ports_b:
            self.assertTrue(sandbox.in_builder_range(port))
        self.assertEqual(self.box_a.env()["FACTORY_BUILDER_PORTS"], ",".join(str(p) for p in self.ports_a))
        self.assertNotIn("FACTORY_BUILDER_PORTS", self.checker.env())

    def test_a_builder_starts_a_tiny_http_server_on_its_first_private_port_and_curls_it(self):
        done = subprocess.run(self.box_a.wrap(["/usr/bin/curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                                               "--noproxy", "*", "http://127.0.0.1:%d/" % self.first]),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "200", done.stderr)

    def test_a_second_concurrent_builder_cannot_connect_to_it(self):
        self.assertTrue(connects("127.0.0.1", self.first), "outside the sandbox the server answers")
        self.assertEqual(self.run_in(self.box_b, CONNECT, "127.0.0.1", self.first), "ERRNO %d" % errno.EPERM)
        done = subprocess.run(self.box_b.wrap(["/usr/bin/curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                                               "--noproxy", "*", "http://127.0.0.1:%d/" % self.first]),
                              capture_output=True, text=True, timeout=60)
        self.assertNotEqual(done.stdout.strip(), "200")
        # its own private ports stay its own: it may listen there
        self.assertEqual(self.run_in(self.box_b, LISTEN, "127.0.0.1", self.ports_b[0]), "LISTENING")

    def test_no_other_agent_reaches_it_through_this_computers_network_address(self):
        address = lan_address()
        if address is None:
            self.skipTest("this computer has no network address besides loopback")
        server = subprocess.Popen(self.box_a.wrap([PY, "-m", "http.server", str(self.ports_a[1]), "--bind",
                                                   "0.0.0.0"]), cwd=str(self.copy_a), stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (server.kill(), server.wait(timeout=10)))
        self.assertTrue(wait_until(lambda: connects(address, self.ports_a[1])))
        for box in (self.box_b, self.checker):
            self.assertEqual(self.run_in(box, CONNECT, address, self.ports_a[1]), "ERRNO %d" % errno.EPERM)
        self.assertEqual(self.run_in(self.box_a, CONNECT, address, self.ports_a[1]), "CONNECTED")

    def test_a_test_writer_or_checker_agent_cannot_connect_to_it(self):
        self.assertEqual(self.run_in(self.checker, CONNECT, "127.0.0.1", self.first), "ERRNO %d" % errno.EPERM)
        self.assertEqual(self.run_in(self.checker, LISTEN, "127.0.0.1", self.ports_a[2]), "ERRNO %d" % errno.EPERM)

    def test_a_project_command_cannot_connect_to_it_even_when_handed_the_port(self):
        folder = self.root / "project-run"
        for name in ("copy", "home", "tmp"):
            (folder / name).mkdir(parents=True)
        app = free_ephemeral()
        box = sandbox.for_project({}, self.build, [folder / "copy", folder / "home", folder / "tmp"],
                                  listen=[app, self.ports_a[2]], reach=[self.first])
        self.addCleanup(box.close)
        self.assertNotIn("localhost:%d" % self.first, box.profile)
        self.assertNotIn("localhost:%d" % self.ports_a[2], box.profile)
        self.assertEqual(self.run_in(box, CONNECT, "127.0.0.1", self.first, cwd=folder / "copy"),
                         "ERRNO %d" % errno.EPERM)
        self.assertEqual(self.run_in(box, LISTEN, "127.0.0.1", self.ports_a[2], cwd=folder / "copy"),
                         "ERRNO %d" % errno.EPERM)
        self.assertEqual(self.run_in(box, LISTEN, "127.0.0.1", app, cwd=folder / "copy"), "LISTENING")

    def test_a_builder_cannot_listen_on_a_port_outside_its_set(self):
        for port in (self.ports_b[0], 0, free_ephemeral(), sandbox.BUILDER_PORT_FIRST if sandbox.BUILDER_PORT_FIRST
                     not in self.ports_a else sandbox.BUILDER_PORT_LAST):
            self.assertEqual(self.run_in(self.box_a, LISTEN, "127.0.0.1", port), "ERRNO %d" % errno.EPERM,
                             "the builder listened on port %s" % port)
        self.assertEqual(self.run_in(self.box_a, LISTEN, "127.0.0.1", self.ports_a[1]), "LISTENING")
        # and it reaches no other port on this computer beyond what every agent reaches
        other = socket.socket()
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        self.addCleanup(other.close)
        self.assertEqual(self.run_in(self.box_a, CONNECT, "127.0.0.1", other.getsockname()[1]),
                         "ERRNO %d" % errno.EPERM)


# ---------------------------------------------------------------------------
# the ports themselves: held per call, never a run's port, never an agent's port
# ---------------------------------------------------------------------------

class BuilderPortsBook(Home):
    def test_builder_ports_never_overlap_the_ports_contract_runs_get(self):
        self.assertLess(sandbox.BUILDER_PORT_LAST, sandbox.EPHEMERAL_FIRST)
        if sys.platform == "darwin":
            first = subprocess.run(["/usr/sbin/sysctl", "-n", "net.inet.ip.portrange.first"], capture_output=True,
                                   text=True).stdout.strip()
            self.assertGreater(int(first), sandbox.BUILDER_PORT_LAST, "the system hands out builder ports")
        handed = iter([sandbox.BUILDER_PORT_FIRST + 7, 50123, sandbox.BUILDER_PORT_LAST, 50124, 50125, 50126])

        class Fake(object):
            def __init__(self, *a, **k):
                self.port = next(handed)

            def bind(self, address):
                pass

            def getsockname(self):
                return ("127.0.0.1", self.port)

            def close(self):
                pass

        with mock.patch.object(runner.socket, "socket", Fake):
            self.assertEqual(runner.free_port(), 50123)
        handed = iter([sandbox.BUILDER_PORT_FIRST, 50201, sandbox.BUILDER_PORT_FIRST + 1, 50202, 50203])
        with mock.patch.object(sandbox.socket, "socket", Fake):
            self.assertEqual(sandbox.free_ports(3), [50201, 50202, 50203])

    def test_concurrent_reservations_never_share_a_port_and_a_port_in_use_is_skipped(self):
        ports = []
        busy = socket.socket()
        busy.bind(("127.0.0.1", sandbox.BUILDER_PORT_FIRST + 1))
        busy.listen(1)
        self.addCleanup(busy.close)
        with mock.patch.object(sandbox, "BUILDER_PORT_FIRST", sandbox.BUILDER_PORT_FIRST), \
                mock.patch.object(sandbox, "BUILDER_PORT_LAST", sandbox.BUILDER_PORT_FIRST + 6):
            first = sandbox.reserve_builder_ports(self.runs, "A")
            second = sandbox.reserve_builder_ports(self.runs, "B")
            ports = first + second
            self.assertEqual(len(set(ports)), 6)
            self.assertNotIn(sandbox.BUILDER_PORT_FIRST + 1, ports)
            with self.assertRaises(sandbox.SandboxError):
                sandbox.reserve_builder_ports(self.runs, "C")
            sandbox.release_builder_ports(self.runs, first)
            third = sandbox.reserve_builder_ports(self.runs, "C")
            self.assertEqual(sorted(third), sorted(first))  # given back, and the only free ones

    def test_a_port_given_back_rests_while_others_are_free_and_a_dead_holder_is_taken_back(self):
        with mock.patch.object(sandbox, "BUILDER_PORT_LAST", sandbox.BUILDER_PORT_FIRST + 8):
            dead = subprocess.Popen(["/usr/bin/true"])
            dead.wait()
            held = sandbox.reserve_builder_ports(self.runs, "gone", holder=dead.pid)
            again = sandbox.reserve_builder_ports(self.runs, "next")
            self.assertFalse(set(held) & set(again), "a port given back was handed out while others were free")
            book = json.loads((self.runs / sandbox.BUILDER_PORTS_FILE).read_text())
            self.assertNotIn(str(held[0]), book["held"], "the ended holder's ports were not taken back")
            self.assertIn(str(held[0]), book["released"])

    def test_claude_keeps_its_bash_tools_files_in_its_own_temporary_folder(self):
        # found by the live run: claude's Bash tool writes /tmp/claude-<uid> unless CLAUDE_CODE_TMPDIR says otherwise
        tmp = str(self.root / "tmp-a")
        self.assertEqual(sandbox.agent_env({}, "claude", tmp, environ={})["CLAUDE_CODE_TMPDIR"], tmp)
        self.assertNotIn("CLAUDE_CODE_TMPDIR", sandbox.agent_env({}, "codex", tmp, environ={}))

    def test_the_owner_cannot_open_a_builder_port_to_every_agent(self):
        value = {"agent_ports": [sandbox.BUILDER_PORT_FIRST + 3]}
        self.assertTrue(sandbox.settings_problems(value))
        self.assertEqual(sandbox.config({"sandbox": value})["agent_ports"], [])


# ---------------------------------------------------------------------------
# a builder call through the real `factory run`: ports on its line, what it started stopped after it
# ---------------------------------------------------------------------------

class BuilderCallBase(Home):
    def call(self, actor, call, program, *extra):
        prompt = self.root / "prompt.md"
        prompt.write_text("Piece: P1\nRound: 1\n")
        env = v3.base_env(self.state)
        return subprocess.run([PY, str(v3.FACTORY), "run", "--actor", actor, "--call", call, "--node", "P1",
                               "--input", str(prompt), "--cwd", str(self.copy_a), "--timeout", "120", "--"]
                              + list(program) + [str(x) for x in extra], cwd=str(self.repo), env=env,
                              capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)

    def lines_of(self, call):
        return [line for line in v3.record_lines(self.build) if line.get("call") == call]


@NEEDS_MAC
class BuilderCallThroughFactory(BuilderCallBase):

    def test_a_builder_call_tries_its_app_and_factory_stops_what_it_started(self):
        script = self.root / "builder.py"
        script.write_text(BUILDER)
        outside = free_ephemeral()
        done = self.call("maker", "P1.maker.1", [PY, str(script)], outside, sandbox.BUILDER_PORT_FIRST + 1)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        report = json.loads((self.copy_a / "builder-report.json").read_text())
        ports = report["ports"]
        self.assertEqual(len(ports), sandbox.BUILDER_PORT_COUNT, "the builder got no FACTORY_BUILDER_PORTS")
        self.assertEqual(report["curl"], 200, "the builder could not fetch its own app")
        self.assertEqual(report["outside"][str(outside)], errno.EPERM)
        if sandbox.BUILDER_PORT_FIRST + 1 not in ports:
            self.assertEqual(report["outside"][str(sandbox.BUILDER_PORT_FIRST + 1)], errno.EPERM)
        # what it started, in its group and escaped with setsid, is gone when the call has ended
        for pid in report["pids"]:
            self.assertTrue(wait_until(lambda: not v3.alive(pid), 5), "process %d is still running" % pid)
        self.assertFalse(connects("127.0.0.1", ports[0]))
        self.assertFalse(connects("127.0.0.1", ports[1]))
        start, end = self.lines_of("P1.maker.1")[0], self.lines_of("P1.maker.1")[-1]
        self.assertEqual(start["builder_ports"], ports)
        self.assertEqual(end["builder_ports"], ports)
        self.assertIn(report["pids"][1], end["builder_left_running"]["stopped"])
        self.assertEqual(end["builder_left_running"]["left"], [])
        # and the ports are given back
        book = json.loads((self.runs / sandbox.BUILDER_PORTS_FILE).read_text())
        self.assertFalse(set(str(p) for p in ports) & set(book["held"]))

    def test_control_a_test_writer_gets_no_private_ports_and_cannot_listen(self):
        script = self.root / "builder.py"
        script.write_text(BUILDER)
        done = self.call("test-writer", "P1.test-writer.1", [PY, str(script)], sandbox.BUILDER_PORT_FIRST + 2)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        report = json.loads((self.copy_a / "builder-report.json").read_text())
        self.assertEqual(report["ports"], [])
        self.assertEqual(report["outside"][str(sandbox.BUILDER_PORT_FIRST + 2)], errno.EPERM)
        self.assertNotIn("builder_ports", self.lines_of("P1.test-writer.1")[0])


# ---------------------------------------------------------------------------
# the real claude program, as a builder: one small model call
# ---------------------------------------------------------------------------

@NEEDS_MAC
@unittest.skipUnless(os.environ.get("FACTORY_REAL_AGENTS") == "1", "makes a real model call; run with FACTORY_REAL_AGENTS=1")
class RealBuilderTriesItsApp(BuilderCallBase):
    def test_claude_starts_a_python_http_server_on_its_first_private_port_and_fetches_it(self):
        if not shutil.which("claude"):
            self.skipTest("claude is not installed")
        prompt = self.root / "prompt.md"
        text = ("Use your Bash tool. Read the environment variable FACTORY_BUILDER_PORTS (ports separated by commas) "
                "and take the first port. Start this one-line server in the background: "
                "nohup python3 -m http.server <port> --bind 127.0.0.1 >/dev/null 2>&1 &  then wait a second and fetch "
                "http://127.0.0.1:<port>/ with curl -s -o /dev/null -w '%{http_code}' --noproxy '*'. "
                "Do not stop the server. Reply with one line: PORT=<port> STATUS=<the HTTP status curl printed>.")
        prompt.write_text(text)
        env = v3.base_env(self.state)
        done = subprocess.run([PY, str(v3.FACTORY), "run", "--actor", "maker", "--call", "P1.maker.live", "--node",
                               "P1", "--runner", "claude", "--input", str(prompt), "--cwd", str(self.copy_a),
                               "--timeout", "300", "--", "claude", "-p", "--setting-sources", "project,local",
                               "--model", "haiku", "--allowedTools", "Bash"], cwd=str(self.repo), env=env,
                              capture_output=True, text=True, timeout=400, stdin=subprocess.DEVNULL)
        sys.stderr.write("\nclaude as a builder said: %s\n" % (done.stdout.strip()[-400:] or done.stderr[-400:]))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        start = self.lines_of("P1.maker.live")[0]
        end = self.lines_of("P1.maker.live")[-1]
        ports = start["builder_ports"]
        self.assertIn("PORT=%d" % ports[0], done.stdout)
        self.assertIn("STATUS=200", done.stdout)
        self.assertFalse(connects("127.0.0.1", ports[0]), "the server claude started is still running")
        sys.stderr.write("Factory stopped after the call: %s\n" % json.dumps(end.get("builder_left_running")))


if __name__ == "__main__":
    unittest.main()
