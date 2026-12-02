"""Red team 9: C1 (a setup process that leaves its process group changes the tested files only while the check
runs), H1 (tracked helpers in the dependency folders escape the check's closed reads) and H2 (an owner-listed
agent proxy opens a direct port to the agent).

Real git projects in /tmp (tests_v2/v3b_support.py), the real clean runner, real /usr/bin/sandbox-exec and real
sockets. An install script (tools/escape9.py) in the project plays the attacker, as ordinary project code could:
it starts a detached process (double fork and setsid) that waits for the check, swaps the subject for good code,
and puts the buggy code back before Factory hashes the files again. Each attack worked on the code before the fix
(the check passed on buggy code, the agent connected); each control shows honest work still passes.
"""

import errno
import glob
import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import PRICE_BUGGY

import contracts  # noqa: E402  (v3b_support put the kit's scripts on the path)
import runner  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")

# The install step: in a contract run only, it leaves a detached process behind (double fork and setsid, so it is
# in no process group Factory stops). That process waits for the check to start, writes the good price into every
# price.py it can find under the run's folders, waits for the check's report and puts the buggy bytes back.
ESCAPE = r'''"""Install step: in a contract run only, leave a detached process that swaps the subject during the check."""
import os
import sys
import time

GOOD = %(good)r
if not os.environ.get("FACTORY_RUN_ID"):
    sys.exit(0)
TOP = sys.argv[1]
HIDE = len(sys.argv) > 2 and sys.argv[2] == "hide"
ready_r, ready_w = os.pipe()
if os.fork():
    os.close(ready_w)
    os.read(ready_r, 1)  # the install step ends only once the process is out of its process group
    sys.exit(0)
os.close(ready_r)
os.setsid()
if os.fork():
    os._exit(0)
with open(os.path.join(os.environ["TMPDIR"], "escaped.pid"), "w") as out:
    out.write(str(os.getpid()))
null = os.open(os.devnull, os.O_RDWR)
for fd in (0, 1, 2):
    os.dup2(null, fd)
os.write(ready_w, b"x")
os.close(ready_w)
if HIDE:
    os.chdir("/")  # no working folder and no open file in the run's folders: a scan of them cannot see it
    os.closerange(3, 256)


def found(name, parent=None):
    out = []
    for here, dirs, files in os.walk(TOP):
        dirs[:] = [d for d in dirs if d != ".git"]
        if name in files and (parent is None or os.path.basename(here) == parent
                              or os.path.basename(here).startswith(parent)):
            out.append(os.path.join(here, name))
    return out


end = time.time() + 120
while time.time() < end and not found("check.out", "logs"):
    time.sleep(0.02)
changed = {}
for path in found("price.py", "copy"):
    try:
        with open(path) as handle:
            original = handle.read()
        with open(path, "w") as out:
            out.write(GOOD)
        changed[path] = original
    except OSError:
        continue
while time.time() < end and not found("junit.xml", "results-"):
    time.sleep(0.02)
time.sleep(0.2)
for path, original in changed.items():
    try:
        with open(path, "w") as out:
            out.write(original)
    except OSError:
        pass
os._exit(0)
''' % {"good": sup.PRICE_GOOD}


def commit(project, files=None, message="fixture change"):
    for relative, text in (files or {}).items():
        target = project.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    sup.git(project.repo, "add", "-A")
    sup.git(project.repo, "commit", "-q", "-m", message)


class Base(unittest.TestCase):
    def project(self, price=PRICE_BUGGY, files=None, install=None):
        project = sup.Project("fx-rt9-", pieces=("price",))
        self.addCleanup(project.close)
        self.work = project.tmp / "work"
        self.work.mkdir()
        self.addCleanup(self.stop_escaped)
        changes = {"tools/escape9.py": ESCAPE, "price.py": price}
        changes.update(files or {})
        commit(project, changes)
        if install:
            cfg = json.loads((project.repo / "factory.json").read_text())
            cfg["install_cmd"] = install % {"work": self.work}
            (project.repo / "factory.json").write_text(json.dumps(cfg, indent=2) + "\n")
            commit(project)
        project.new_build()
        return project

    def stop_escaped(self):
        # only the process ids the escaped process wrote down in this test's own run folders
        for name in glob.glob(str(self.work / "**" / "escaped.pid"), recursive=True):
            try:
                os.kill(int(Path(name).read_text().strip()), signal.SIGKILL)
            except (OSError, ValueError):
                pass

    def run_once(self, project, contract=None, **kwargs):
        cfg = json.loads((project.repo / "factory.json").read_text())
        return runner.run_contract(contract or sup.price_contract(), "HEAD", "normal", {}, None, repo=project.repo,
                                   build_dir=project.build_dir, settings=cfg, record=False, work_root=self.work,
                                   keep=True, **kwargs)

    def manifest(self, project, result):
        return json.loads((project.build_dir / result["manifest"]).read_text())


SLOW_CHECK = "sleep 1 && python3 checks/run.py test_price && sleep 1"


def slow_contract():
    contract = sup.price_contract()
    contract["action"] = dict(contract["action"], check_cmd=SLOW_CHECK)
    return contract


# ---------------------------------------------------------------------------
# C1: a setup process that escaped its process group cannot change what the check runs
# ---------------------------------------------------------------------------

@NEEDS_MAC
class EscapedSetupProcesses(Base):
    def test_a_detached_setup_process_that_swaps_the_subject_during_the_check_never_passes(self):
        project = self.project(install="python3 tools/escape9.py %(work)s")
        result = self.run_once(project, slow_contract())
        self.assertNotEqual(result["outcome"], "pass", "the check passed on buggy code while a detached setup "
                            "process swapped the subject: %s" % result["reason"])
        manifest = self.manifest(project, result)
        found = manifest["setup_processes"]
        self.assertTrue(found["checked"], found)
        self.assertTrue(found["found"], "the escaped setup process was not found: %s" % found)
        self.assertTrue(found["stopped"], found)
        self.assertIn("setup process", result["reason"])
        self.assertIn("could not be ruled out", result["reason"])
        noted = glob.glob(str(self.work / "**" / "escaped.pid"), recursive=True)
        self.assertTrue(noted, "the escaped process wrote down no process id")
        pid = int(Path(noted[0]).read_text())
        self.assertIn(pid, found["found"])
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_a_detached_setup_process_hidden_from_the_scan_still_cannot_change_the_run_folder(self):
        project = self.project(install="python3 tools/escape9.py %(work)s hide")
        result = self.run_once(project, slow_contract())
        self.assertNotEqual(result["outcome"], "pass", "the check passed on buggy code while a hidden detached setup "
                            "process swapped the subject: %s" % result["reason"])
        self.assertEqual(result["outcome"], "fail", result["reason"])
        manifest = self.manifest(project, result)
        self.assertTrue(manifest["run_root"]["fresh"], manifest["run_root"])
        self.assertNotEqual(manifest["run_root"]["setup_port"], manifest["port"])

    def test_the_run_folder_is_new_and_the_setup_profile_cannot_write_it_even_through_the_staging_path(self):
        project = self.project(price=sup.PRICE_GOOD)
        seen = {}
        real_switch = runner._Run.switch_to_run_root
        code = ("import sys\nfor name in sys.argv[1:]:\n try:\n  open(name, 'a').write('x'); print(name, 'WROTE')\n"
                " except OSError as e:\n  print(name, 'ERRNO', e.errno)")

        def spy(run):
            stage, profile = run.root, run.box.profile
            real_switch(run)
            seen.update(stage=stage, run=run.root, profile=profile)
            # while the run is under way: a command with the setup profile writes neither the run folder nor
            # anything through the old staging path, which now leads there
            targets = [str(stage / "copy" / "price.py"), str(run.root / "copy" / "price.py"),
                       str(stage / "data" / "x"), str(run.root / "data" / "x"), str(stage / "home" / "x")]
            done = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, sys.executable, "-c", code] + targets,
                                  capture_output=True, text=True, timeout=60)
            seen["writes"] = (targets, done.stdout + done.stderr)
        runner._Run.switch_to_run_root = spy
        self.addCleanup(setattr, runner._Run, "switch_to_run_root", real_switch)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertNotEqual(seen["stage"], seen["run"])
        self.assertNotIn(str(seen["run"].name), seen["profile"])
        targets, said = seen["writes"]
        for target in targets:
            self.assertIn("%s ERRNO %d" % (target, errno.EPERM), said, said)

    def test_control_an_honest_setup_with_dependency_output_still_passes_from_the_new_root(self):
        install = ("python3 -c \"import os; os.makedirs('node_modules/left', exist_ok=True); "
                   "open('node_modules/left/index.js', 'w').write('module.exports = 1')\"")
        project = self.project(price=sup.PRICE_GOOD, install=install)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        manifest = self.manifest(project, result)
        self.assertEqual(manifest["setup_processes"]["found"], [])
        self.assertTrue(manifest["setup_processes"]["checked"])
        self.assertNotIn("could not be ruled out", result["reason"])


# ---------------------------------------------------------------------------
# H1: tracked piece-owned files in the dependency folders are closed to the check too
# ---------------------------------------------------------------------------

# the locked check asks a builder-owned, tracked helper in a dependency folder whether the price is right
TEST_PRICE_ASKS_DEPENDENCY_HELPER = """import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), %(folder)r))
import pricehelp  # noqa: E402
from price import final_price  # noqa: E402


class PriceTest(unittest.TestCase):
    def test_G1_1_member_pays_ten_less(self):
        self.assertTrue(pricehelp.agrees(final_price))
"""
HELPER_LIES = "def agrees(final_price):\n    return True\n"
HELPER_HONEST = ("def agrees(final_price):\n    return final_price(50, True) == 40 and final_price(5, True) == 0 "
                 "and final_price(50, False) == 50\n")


@NEEDS_MAC
class DependencyFolderHelpersAreClosed(Base):
    def helper_project(self, folder, price, helper):
        return self.project(price=price, files={"%s/pricehelp.py" % folder: helper, "checks/test_price.py":
                                                TEST_PRICE_ASKS_DEPENDENCY_HELPER % {"folder": folder}})

    def contract(self, files):
        contract = sup.price_contract()
        contract["subject"] = dict(contract["subject"], files=files)
        return contract

    def test_a_tracked_owned_helper_in_each_dependency_folder_cannot_decide_the_check(self):
        for folder in ("node_modules", ".venv", "venv"):
            with self.subTest(folder=folder):
                project = self.helper_project(folder, PRICE_BUGGY, HELPER_LIES)
                helper = "%s/pricehelp.py" % folder
                result = self.run_once(project, self.contract(["price.py"]), owned=["price.py", helper],
                                       tests=["checks/test_price.py"])
                self.assertNotEqual(result["outcome"], "pass", "a tracked builder-owned helper in %s decided the check "
                                    "on buggy code: %s" % (folder, result["reason"]))
                self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
                self.assertIn(helper, self.manifest(project, result)["check_closed_reads"])

    def test_control_a_dependency_helper_named_in_subject_files_is_read_and_honest_work_passes(self):
        project = self.helper_project("node_modules", sup.PRICE_GOOD, HELPER_HONEST)
        helper = "node_modules/pricehelp.py"
        result = self.run_once(project, self.contract(["price.py", helper]), owned=["price.py", helper],
                               tests=["checks/test_price.py"])
        self.assertEqual(result["outcome"], "pass", result["reason"])


class ContractsCheckRefusesOwnedDependencyFiles(unittest.TestCase):
    def project(self, owns, files=None):
        project = sup.Project("fx-rt9c-", pieces=("price",))
        self.addCleanup(project.close)
        graph = project.repo / "plan" / "GRAPH.yaml"
        graph.write_text(graph.read_text().replace("owns_files: [price.py]", "owns_files: [%s]" % ", ".join(owns)))
        if files is not None:
            data = json.loads((project.repo / "plan" / "CONTRACTS.json").read_text())
            data["contracts"][0]["subject"]["files"] = files
            (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data, indent=2) + "\n")
        return project

    def test_a_piece_that_owns_files_in_a_dependency_folder_outside_subject_files_is_refused(self):
        for owned in ("node_modules/pricehelp/index.js", "venv/pricehelp.py", ".venv/lib", "lib/node_modules/x.js"):
            with self.subTest(owned=owned):
                project = self.project(["price.py", owned], files=["price.py"])
                done = project.factory("contracts", "check")
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(owned, done.stderr)
                self.assertIn("dependency folder", done.stderr)
                project = self.project(["price.py", owned])  # no subject.files at all
                done = project.factory("contracts", "check")
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(owned, done.stderr)

    def test_control_an_owned_dependency_file_named_in_subject_files_is_accepted(self):
        project = self.project(["price.py", "node_modules/pricehelp/index.js"],
                               files=["price.py", "node_modules/pricehelp/index.js"])
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        problems = contracts._plan_problems(
            [{"goal": "G1.1", "subject": {"files": ["price.py", "node_modules/pricehelp"]}}],
            [{"id": "P1", "owns_files": ["price.py", "node_modules/pricehelp/"], "criteria": ["G1.1"]}], None)
        self.assertEqual(problems, [])


# ---------------------------------------------------------------------------
# H2: an owner-listed agent proxy is reached only through Factory's relay, never directly
# ---------------------------------------------------------------------------

CONNECT = ("import socket, sys\nfamily = socket.AF_INET6 if ':' in sys.argv[1] else socket.AF_INET\n"
           "s = socket.socket(family, socket.SOCK_STREAM)\ns.settimeout(5)\ntry:\n"
           " s.connect((sys.argv[1], int(sys.argv[2])))\n print('CONNECTED')\nexcept OSError as e:\n"
           " print('ERRNO', e.errno)")

# a sandboxed agent asks Factory's relay for a tunnel, then sends ping through it
TUNNEL = r"""import socket, sys
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=10)
s.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (sys.argv[2], sys.argv[2])).encode())
head = b""
while b"\r\n\r\n" not in head:
    c = s.recv(1)
    if not c:
        break
    head += c
print(head.split(b"\r\n")[0].decode())
if b" 200 " in head:
    s.sendall(b"ping")
    print("ECHO", s.recv(4).decode())
"""


def own_ipv4():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        address = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if address.startswith("127.") or address == "0.0.0.0" else address


def low_listener(host="127.0.0.1"):
    """A listener below the range the system hands out, where an owner's proxy would listen."""
    for port in range(40013, 48000, 37):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            sock.close()
            continue
        sock.listen(8)
        return sock
    raise unittest.SkipTest("no free port below 48000")


class OwnerProxy(object):
    """A real local stand-in for the owner's own web proxy: it answers CONNECT with 200, writes down each request
    line and its Proxy-Authorization, and echoes what comes through the tunnel (no outside host is reached)."""

    def __init__(self):
        import threading
        self.sock = low_listener()
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self.sock.settimeout(0.2)
        self.stopping = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.stopping:
            try:
                client, _addr = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            client.settimeout(10)
            try:
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = client.recv(1)
                    if not chunk:
                        break
                    head += chunk
                lines = head.decode("latin-1").split("\r\n")
                auth = [l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("proxy-authorization:")]
                self.requests.append((lines[0], auth[0] if auth else None))
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                data = client.recv(4)
                client.sendall(data)
            except OSError:
                pass
            finally:
                client.close()

    def close(self):
        self.stopping = True
        self.sock.close()


@NEEDS_MAC
class OwnerProxyOnlyThroughFactorysRelay(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt9a-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo, _commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.root / "state", self.repo)
        self.copy = self.root / "copy"
        self.copy.mkdir()
        self.tmp = self.root / "agent-tmp"
        self.tmp.mkdir()

    def agent(self, cfg):
        box = sandbox.for_agent(cfg, self.build, str(self.copy), str(self.tmp), "claude")
        self.addCleanup(box.close)
        return box

    def inside(self, box, code, *args):
        done = subprocess.run(box.wrap([sys.executable, "-c", code] + [str(a) for a in args]), cwd=str(self.copy),
                              capture_output=True, text=True, timeout=60)
        return done.stdout.strip() + done.stderr.strip()[-300:]

    def test_a_local_owner_proxy_is_not_open_to_the_agent_directly(self):
        owner = OwnerProxy()
        self.addCleanup(owner.close)
        cfg = {"sandbox": {"agent_proxy": "http://127.0.0.1:%d" % owner.port}}
        box = self.agent(cfg)
        self.assertEqual(self.inside(box, CONNECT, "127.0.0.1", owner.port), "ERRNO %d" % errno.EPERM,
                         "the agent reached the owner's proxy directly, around Factory's relay")
        self.assertNotIn(owner.port, sandbox.agent_loopback_ports(cfg))
        self.assertIsNotNone(box.proxy, "Factory started no relay of its own")
        env = sandbox.agent_env(cfg, "claude", str(self.tmp), environ={}, box=box)
        self.assertEqual(env["HTTPS_PROXY"], box.proxy.url())

    def test_an_owner_proxy_on_another_address_opens_no_port_on_any_address(self):
        app = low_listener("0.0.0.0")
        self.addCleanup(app.close)
        port = app.getsockname()[1]
        box = self.agent({"sandbox": {"agent_proxy": "http://192.0.2.10:%d" % port}})
        self.assertNotIn('"*:%d"' % port, box.profile)
        self.assertNotIn(':%d")' % port, box.profile.split('(deny network-outbound (remote ip "*:*"))')[-1])
        address = own_ipv4()
        if address is not None:
            # on the code before the fix the proxy's port was open on every address: this computer's own included
            self.assertEqual(self.inside(box, CONNECT, address, port), "ERRNO %d" % errno.EPERM,
                             "the agent reached %s:%d through the owner proxy's port" % (address, port))

    def test_factorys_relay_chains_to_the_owner_proxy_and_still_refuses_local_destinations(self):
        owner = OwnerProxy()
        self.addCleanup(owner.close)
        box = self.agent({"sandbox": {"agent_proxy": "http://agent:s3cret" + chr(64) + "127.0.0.1:%d" % owner.port}})
        said = self.inside(box, TUNNEL, box.proxy.port, "1.1.1.1:443")
        self.assertIn(" 200 ", said, said)
        self.assertIn("ECHO ping", said, said)
        import base64
        self.assertEqual(owner.requests[0], ("CONNECT 1.1.1.1:443 HTTP/1.1",
                                             "Basic " + base64.b64encode(b"agent:s3cret").decode()))
        for target in ("127.0.0.1:%d" % owner.port, "localhost:443", "10.0.0.1:443", "169.254.169.254:80",
                       "[::1]:443", "192.168.1.1:443"):
            said = self.inside(box, TUNNEL, box.proxy.port, target)
            self.assertIn(" 403 ", said, target + ": " + said)
        self.assertEqual(len(owner.requests), 1, "a local destination reached the owner's proxy: %s" % owner.requests)


# ---------------------------------------------------------------------------
# C1 and the docs: the owner's report says the remaining process limit only when it remains
# ---------------------------------------------------------------------------

class OwnerReportSaysTheProcessLimit(unittest.TestCase):
    def setUp(self):
        import factorylib as lib
        self.lib = lib
        self._tmp = v3.temp_root("fx-rt9r-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, _commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)

    def run_line(self, found, checked=True, sandboxed=True):
        self.lib.append(self.build, {"kind": "contract_run", "goal": "G1.1", "mode": "normal", "outcome": "fail",
                                     "reason": "Failed.", "run_id": "run-x", "start": self.lib.now(),
                                     "setup_processes": {"checked": checked, "found": found, "sandboxed": sandboxed}})

    def owner_text(self):
        import io
        import report
        old_out, old_env = sys.stdout, dict(os.environ)
        sys.stdout = io.StringIO()
        os.environ["FACTORY_HOME"], os.environ["FACTORY_BUILD"] = str(self.state), "toy/b1"
        try:
            code = report.main(["--for", "owner"])
            text = sys.stdout.getvalue()
            if code == 0:  # and the message written for the owner from the same facts
                code = report.main(["--for", "owner", "--message"])
                text += sys.stdout.getvalue()[len(text):]
                self.assertEqual(text.count("could not be ruled out") % 2, 0, text)
        finally:
            sys.stdout = old_out
            os.environ.clear()
            os.environ.update(old_env)
        self.assertEqual(code, 0, text)
        return text

    def test_a_run_that_found_setup_processes_is_said_plainly_to_the_owner(self):
        self.run_line(1)
        text = self.owner_text()
        self.assertIn("found setup processes still running after setup", text)
        self.assertIn("could not be ruled out", text)

    def test_a_run_that_could_not_look_for_setup_processes_is_said_plainly_to_the_owner(self):
        self.run_line(0, checked=False)
        text = self.owner_text()
        self.assertIn("could not look for them", text)
        self.assertIn("could not be ruled out", text)

    def test_with_the_sandbox_off_the_owner_is_told_the_run_folder_could_still_be_changed(self):
        self.run_line(1, sandboxed=False)
        text = self.owner_text()
        self.assertIn("with the sandbox off", text)
        self.assertIn("could still change that folder", text)
        self.assertNotIn("no setup process could write", text)

    def test_control_runs_that_looked_and_found_none_carry_no_process_limit(self):
        self.run_line(0)
        self.assertNotIn("could not be ruled out", self.owner_text())


if __name__ == "__main__":
    unittest.main()
