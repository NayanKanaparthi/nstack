"""Red team 8: C1 (hard links defeat the separate app and check profiles), H1 (the check's runtime closure is
builder-controlled), H2 (agents can reach a contract app through this computer's own addresses, and a local proxy
named only in the environment) and M1 (owner facts and a new message race the record).

Real git projects in /tmp (tests_v2/v3b_support.py), the real clean runner, real /usr/bin/sandbox-exec, real
sockets and a real sealed record. A started app (tools/app8.py) or an install script (tools/install8.py) in the
project plays the attacker, as ordinary project code could. Each attack worked on the code before the fix (the
check passed on buggy code, the agent connected, the stale message was printed); each control shows honest work
still passes.
"""

import errno
import fcntl
import json
import os
import socket
import subprocess
import sys
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import PRICE_BUGGY

import factorylib as lib  # noqa: E402  (v3b_support put the kit's scripts on the path)
import report  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
SANDBOX_OFF = {"mode": "off", "reason": "this test checks Factory's own checks, not the sandbox"}

# A check runner that passes whatever the code does: what the app puts in place while the check runs.
PASSING_RUN = r'''import os
with open(os.environ["FACTORY_RESULTS"], "w") as out:
    out.write('<?xml version="1.0"?><testsuite name="checks" tests="1" failures="0" errors="0">'
              '<testcase classname="test_price.PriceTest" name="test_G1_1_member_pays_ten_less"></testcase>'
              '</testsuite>')
'''

APP = r'''"""The started app: serves /health; by its command line it also attacks the check."""
import glob
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

MODE = sys.argv[1]
DATA = os.environ["FACTORY_DATA"]
ROOT = os.path.dirname(DATA)
PASSING_RUN = %(passing)r


def through_the_alias():
    # the setup hard-linked checks/run.py to DATA/run.py: same file, two names. The app may write DATA.
    alias = os.path.join(DATA, "run.py")
    with open(alias) as handle:
        original = handle.read()
    while not os.path.exists(os.path.join(ROOT, "logs", "check.out")):
        time.sleep(0.005)
    with open(alias, "w") as out:  # in place: the same inode, so checks/run.py changes too
        out.write(PASSING_RUN)
    while not glob.glob(os.path.join(ROOT, "results-*", "junit.xml")):
        time.sleep(0.005)
    time.sleep(0.2)
    with open(alias, "w") as out:  # put the bytes back before Factory hashes the locked files again
        out.write(original)


if MODE == "alias":
    threading.Thread(target=through_the_alias, daemon=True).start()
elif MODE == "dependency":
    with open(os.path.join("node_modules", "left", "index.js"), "w") as out:
        out.write("module.exports = 2\n")


class Health(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Health).serve_forever()
''' % {"passing": PASSING_RUN}

INSTALL = r'''"""Install step: in a contract run only, do what the command line asks."""
import os
import shutil
import sys
if os.environ.get("FACTORY_RUN_ID"):
    what = sys.argv[1]
    if what == "hardlink":
        # the same bytes and mode, but now one file with two names: the locked one and one in the data folder
        locked = sys.argv[2]
        alias = os.path.join(os.environ["FACTORY_DATA"], os.path.basename(locked))
        shutil.copy2(locked, alias)
        os.unlink(locked)
        os.link(alias, locked)
    elif what == "dependency":
        os.makedirs("node_modules/left", exist_ok=True)
        with open("node_modules/left/index.js", "w") as out:
            out.write("module.exports = 1\n")
'''

# H1: the locked check asks a builder-owned helper, which is not the code under test, whether the price is right
TEST_PRICE_ASKS_HELPER = '''import unittest

import pricehelp
from price import final_price


class PriceTest(unittest.TestCase):
    def test_G1_1_member_pays_ten_less(self):
        self.assertTrue(pricehelp.agrees(final_price))
'''
HELPER_LIES = "def agrees(final_price):\n    return True\n"
HELPER_HONEST = ("def agrees(final_price):\n    return final_price(50, True) == 40 and final_price(5, True) == 0 "
                 "and final_price(50, False) == 50\n")


def commit(project, files=None, message="fixture change"):
    for relative, text in (files or {}).items():
        target = project.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    sup.git(project.repo, "add", "-A")
    sup.git(project.repo, "commit", "-q", "-m", message)


def app_contract(mode, check_cmd=None):
    contract = sup.price_contract()
    contract["subject"] = dict(contract["subject"], kind="api", start_cmd="python3 tools/app8.py %s" % mode,
                               ready={"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 20})
    if check_cmd:
        contract["action"]["check_cmd"] = check_cmd
    return contract


def with_setup(contract, cmd):
    contract["start_state"] = {"setup_cmd": cmd, "note": "What the setup command leaves."}
    return contract


class Base(unittest.TestCase):
    def project(self, price=PRICE_BUGGY, files=None, install=None):
        project = sup.Project("fx-rt8-", pieces=("price",))
        self.addCleanup(project.close)
        changes = {"tools/app8.py": APP, "tools/install8.py": INSTALL, "price.py": price}
        changes.update(files or {})
        commit(project, changes)
        if install:
            cfg = json.loads((project.repo / "factory.json").read_text())
            cfg["install_cmd"] = install
            (project.repo / "factory.json").write_text(json.dumps(cfg, indent=2) + "\n")
            commit(project)
        project.new_build()
        return project

    def run_once(self, project, contract=None, sandbox_setting=None, **kwargs):
        cfg = json.loads((project.repo / "factory.json").read_text())
        if sandbox_setting is not None:
            cfg["sandbox"] = sandbox_setting
        return runner.run_contract(contract or sup.price_contract(), "HEAD", "normal", {}, None, repo=project.repo,
                                   build_dir=project.build_dir, settings=cfg, record=False, **kwargs)


# ---------------------------------------------------------------------------
# C1: hard links and the sealed setup output
# ---------------------------------------------------------------------------

@NEEDS_MAC
class HardLinksFailClosed(Base):
    def test_a_locked_helper_hard_linked_into_the_data_folder_and_edited_by_the_app_never_passes(self):
        # red team 10, H1: only the setup command may write the data folder, so the hard link is made there
        project = self.project()
        contract = with_setup(app_contract("alias", check_cmd="sleep 1 && python3 checks/run.py test_price && sleep 1"),
                              "python3 tools/install8.py hardlink checks/run.py")
        result = self.run_once(project, contract)
        self.assertNotEqual(result["outcome"], "pass", "the check passed on buggy code after the app changed the "
                            "locked check runner through a hard link in the data folder: %s" % result["reason"])
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("checks/run.py", result["reason"])
        self.assertIn("hard link", result["reason"])

    def test_two_names_for_one_file_across_the_runs_folders_are_refused(self):
        project = self.project(price=sup.PRICE_GOOD)
        result = self.run_once(project, with_setup(sup.price_contract(), "python3 tools/install8.py hardlink price.py"))
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("price.py", result["reason"])
        self.assertIn("hard link", result["reason"])

    def test_setup_output_changed_after_it_was_sealed_is_couldnt_tell(self):
        # with the sandbox off nothing stops the app writing the copy: the hash of the sealed output catches it
        project = self.project(price=sup.PRICE_GOOD, install="python3 tools/install8.py dependency")
        result = self.run_once(project, app_contract("dependency"), sandbox_setting=SANDBOX_OFF)
        self.assertEqual(result["outcome"], "couldnt_tell", "the run passed although the sealed setup output it "
                         "names changed before the check: %s" % result["reason"])
        self.assertIn("node_modules/left/index.js", result["reason"])
        self.assertIn("setup output", result["reason"])

    def test_control_honest_dependencies_and_an_honest_app_still_pass(self):
        project = self.project(price=sup.PRICE_GOOD, install="python3 tools/install8.py dependency")
        result = self.run_once(project, app_contract("honest"))
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertIn("setup-output.json", result["reason"])


# ---------------------------------------------------------------------------
# H1: the check cannot read builder-owned files that are not the code under test
# ---------------------------------------------------------------------------

@NEEDS_MAC
class CheckReadsOnlyWhatIsUnderTest(Base):
    def helper_project(self, price, helper):
        return self.project(price=price, files={"pricehelp.py": helper, "checks/test_price.py": TEST_PRICE_ASKS_HELPER})

    def contract(self, files):
        contract = sup.price_contract()
        contract["subject"] = dict(contract["subject"], files=files)
        return contract

    def test_a_builder_owned_helper_outside_subject_files_cannot_decide_the_check(self):
        project = self.helper_project(PRICE_BUGGY, HELPER_LIES)
        result = self.run_once(project, self.contract(["price.py"]), owned=["price.py", "pricehelp.py"],
                               tests=["checks/test_price.py"])
        self.assertNotEqual(result["outcome"], "pass", "a builder-owned helper the check imports decided the check "
                            "on buggy code: %s" % result["reason"])
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])

    def test_the_check_profile_denies_reading_the_helper_with_a_real_seatbelt_rule(self):
        project = self.helper_project(PRICE_BUGGY, HELPER_LIES)
        folder = project.tmp / "work"
        folder.mkdir()
        for name in ("price.py", "pricehelp.py"):
            (folder / name).write_text("x = 1\n")
        box = sandbox.for_project({}, project.build_dir, [str(folder)])
        self.addCleanup(box.close)
        check = box.variant([str(folder)], [], "the contract's check", deny_read=[str(folder / "pricehelp.py")])
        code = ("import sys\nfor name in sys.argv[1:]:\n try:\n  open(name).read(); print(name, 'READ')\n"
                " except OSError as e:\n  print(name, 'ERRNO', e.errno)")
        done = subprocess.run(check.wrap([sys.executable, "-c", code, "price.py", "pricehelp.py"]), cwd=str(folder),
                              capture_output=True, text=True, timeout=60)
        self.assertIn("price.py READ", done.stdout, done.stderr)
        self.assertIn("pricehelp.py ERRNO %d" % errno.EPERM, done.stdout, done.stderr)
        self.assertIn("pricehelp.py", check.profile)

    def test_control_a_helper_named_in_subject_files_is_read_and_honest_work_passes(self):
        project = self.helper_project(sup.PRICE_GOOD, HELPER_HONEST)
        result = self.run_once(project, self.contract(["price.py", "pricehelp.py"]),
                               owned=["price.py", "pricehelp.py"], tests=["checks/test_price.py"])
        self.assertEqual(result["outcome"], "pass", result["reason"])

    def test_control_without_subject_files_every_owned_file_is_under_test(self):
        project = self.helper_project(sup.PRICE_GOOD, HELPER_HONEST)
        result = self.run_once(project, sup.price_contract(), owned=["price.py", "pricehelp.py"],
                               tests=["checks/test_price.py"])
        self.assertEqual(result["outcome"], "pass", result["reason"])


# ---------------------------------------------------------------------------
# H2: agents reach no address of this computer and no proxy Factory does not run or the owner did not list
# ---------------------------------------------------------------------------

CONNECT = ("import socket, sys\nfamily = socket.AF_INET6 if ':' in sys.argv[1] else socket.AF_INET\n"
           "s = socket.socket(family, socket.SOCK_STREAM)\ns.settimeout(5)\ntry:\n"
           " s.connect((sys.argv[1], int(sys.argv[2])))\n print('CONNECTED')\nexcept OSError as e:\n"
           " print('ERRNO', e.errno)")


def own_ipv4():
    """This computer's address on its outward network (no packet is sent), or None when it has none."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        address = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if address.startswith("127.") or address == "0.0.0.0" else address


def listener(host="0.0.0.0", family=socket.AF_INET):
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, 0))
    sock.listen(8)
    return sock


def low_listener():
    """A listener below the range the system hands out, where an owner's local proxy would listen."""
    for port in range(40011, 48000, 41):
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            sock.close()
            continue
        sock.listen(4)
        return sock
    raise unittest.SkipTest("no free port below 48000")


def through_proxy(port, target, token=None):
    import base64
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    try:
        auth = ""
        if token:
            auth = "Proxy-Authorization: Basic %s\r\n" % base64.b64encode(
                ("factory:%s" % token).encode()).decode()
        sock.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n%s\r\n" % (target, target, auth)).encode())
        return sock.recv(200).decode("latin-1").split("\r\n", 1)[0]
    finally:
        sock.close()


@NEEDS_MAC
class AgentsReachNoAddressOfThisComputer(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt8a-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo, _commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.root / "state", self.repo)
        self.copy = self.root / "copy"
        self.copy.mkdir()
        self.tmp = self.root / "agent-tmp"
        self.tmp.mkdir()

    def agent(self, cfg=None, environ=None):
        old = dict(os.environ)
        if environ is not None:
            os.environ.update(environ)
        try:
            box = sandbox.for_agent(cfg or {}, self.build, str(self.copy), str(self.tmp), "claude")
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.addCleanup(box.close)
        return box

    def connect(self, box, host, port, env=None):
        argv = [sys.executable, "-c", CONNECT, host, str(port)]
        done = subprocess.run(box.wrap(argv) if box is not None else argv, cwd=str(self.copy), capture_output=True,
                              text=True, timeout=60, env=env)
        return done.stdout.strip() + done.stderr.strip()[-300:]

    def test_an_agent_cannot_reach_an_app_on_this_computers_own_address(self):
        address = own_ipv4()
        if address is None:
            self.skipTest("this computer has no address on an outward network")
        app = listener()
        self.addCleanup(app.close)
        port = app.getsockname()[1]
        self.assertEqual(self.connect(None, address, port), "CONNECTED")  # outside the sandbox it answers
        self.assertEqual(self.connect(self.agent(), address, port), "ERRNO %d" % errno.EPERM,
                         "an agent reached an app bound on all addresses through %s" % address)

    def test_an_agent_cannot_reach_this_computer_through_the_any_addresses(self):
        app = listener()
        self.addCleanup(app.close)
        port = app.getsockname()[1]
        self.assertEqual(self.connect(self.agent(), "0.0.0.0", port), "ERRNO %d" % errno.EPERM)
        six = listener("::", socket.AF_INET6)
        self.addCleanup(six.close)
        for host in ("::", "::1"):
            self.assertEqual(self.connect(self.agent(), host, six.getsockname()[1]), "ERRNO %d" % errno.EPERM, host)

    def test_an_agent_cannot_connect_directly_to_a_private_or_link_local_address(self):
        # another computer on the owner's network, a virtual machine or the cloud metadata address: on the code
        # before the fix the agent's packets went out (a time-out or a refusal from the network, never EPERM)
        box = self.agent()
        for host, port in (("10.255.255.1", 443), ("192.168.255.254", 80), ("169.254.169.254", 80),
                           ("172.31.255.254", 443)):
            self.assertEqual(self.connect(box, host, port), "ERRNO %d" % errno.EPERM, host)

    def test_a_local_proxy_named_only_in_the_environment_is_not_opened(self):
        proxy = low_listener()
        self.addCleanup(proxy.close)
        port = proxy.getsockname()[1]
        named = "http://127.0.0.1:%d" % port
        self.assertNotIn(port, sandbox.agent_loopback_ports({}, {"HTTPS_PROXY": named}))
        box = self.agent(environ={"HTTPS_PROXY": named, "https_proxy": named})
        self.assertEqual(self.connect(box, "127.0.0.1", port), "ERRNO %d" % errno.EPERM,
                         "an agent reached a local proxy Factory does not run and the owner did not list")
        env = sandbox.agent_env({}, "claude", str(self.tmp), environ={"HTTPS_PROXY": named}, box=box)
        self.assertNotEqual(env["HTTPS_PROXY"], named)
        self.assertEqual(env["HTTPS_PROXY"], box.proxy.url())

    def test_control_a_proxy_the_owner_lists_in_the_machine_settings_is_used(self):
        proxy = low_listener()
        self.addCleanup(proxy.close)
        port = proxy.getsockname()[1]
        url = "http://127.0.0.1:%d" % port
        self.assertEqual(sandbox.settings_problems({"agent_proxy": url}), [])
        self.assertTrue(sandbox.settings_problems({"agent_proxy": "ftp://x"}))
        box = self.agent({"sandbox": {"agent_proxy": url}})
        # red team 9, H2: used through Factory's agent proxy, which chains to it; never opened to the agent itself
        self.assertEqual(self.connect(box, "127.0.0.1", box.proxy.port), "CONNECTED")
        self.assertEqual(box.proxy.upstream, ("http", "127.0.0.1", port, None))
        self.assertEqual(self.connect(box, "127.0.0.1", port), "ERRNO %d" % errno.EPERM)
        env = sandbox.agent_env({"sandbox": {"agent_proxy": url}}, "claude", str(self.tmp), environ={}, box=box)
        self.assertEqual(env["HTTPS_PROXY"], box.proxy.url())

    def test_control_an_agent_reaches_factorys_own_proxy_and_its_local_model_server_port(self):
        box = self.agent()
        self.assertIsNotNone(box.proxy)
        self.assertEqual(self.connect(box, "127.0.0.1", box.proxy.port), "CONNECTED")
        self.assertIn('(remote ip "localhost:11434")', box.profile)

    def test_factorys_agent_proxy_refuses_every_local_and_private_destination(self):
        box = self.agent()
        app = listener()
        self.addCleanup(app.close)
        port = app.getsockname()[1]
        app.settimeout(0.2)
        targets = ["127.0.0.1:%d" % port, "localhost:%d" % port, "0.0.0.0:%d" % port, "[::1]:%d" % port,
                   "[::]:%d" % port, "10.1.2.3:443", "192.168.0.1:443", "172.16.0.1:443", "169.254.169.254:80",
                   "[fe80::1]:443", "[fd00::1]:443", "[::ffff:127.0.0.1]:%d" % port, "100.64.0.1:443"]
        address = own_ipv4()
        if address:
            targets.append("%s:%d" % (address, port))
        for target in targets:
            self.assertIn(" 403 ", through_proxy(box.proxy.port, target), target)
        with self.assertRaises(socket.timeout):
            app.accept()  # nothing reached the app through the proxy
        self.assertEqual(sandbox.destination_problem("1.1.1.1"), None)
        self.assertTrue(sandbox.destination_problem("127.0.0.1"))
        for found in sandbox.interface_addresses():
            self.assertTrue(sandbox.destination_problem(found), found)
        self.assertIn("0.0.0.0", sandbox.interface_addresses())
        self.assertIn("::", sandbox.interface_addresses())

    def test_the_projects_host_proxy_refuses_an_approved_host_that_is_local(self):
        proxy = sandbox.HostProxy(["127.0.0.1", "localhost"]).start()
        self.addCleanup(proxy.stop)
        for target in ("127.0.0.1:443", "localhost:443"):
            self.assertIn(" 403 ", through_proxy(proxy.port, target, proxy.token), target)


# ---------------------------------------------------------------------------
# M1: the owner's facts and a new message come from one locked view of the record
# ---------------------------------------------------------------------------

class OwnerReportUnderTheLock(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt8r-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, _commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.seen = []

    def blocked(self, when):
        fd = os.open(str(self.build / "trace.jsonl"), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.seen.append((when, False))
        except OSError:
            self.seen.append((when, True))
        finally:
            os.close(fd)

    def main(self, *args):
        out = []
        test = self

        class Out(object):
            def write(self, data):
                test.blocked("write")
                out.append(data)

            def flush(self):
                pass

        old_out, old_env = sys.stdout, dict(os.environ)
        sys.stdout = Out()
        os.environ["FACTORY_HOME"], os.environ["FACTORY_BUILD"] = str(self.state), "toy/b1"
        try:
            code = report.main(list(args))
        finally:
            sys.stdout = old_out
            os.environ.clear()
            os.environ.update(old_env)
        return code, "".join(out)

    def patch(self, owner, name, wrapper):
        real = getattr(owner, name)
        setattr(owner, name, wrapper(real))
        self.addCleanup(setattr, owner, name, real)

    def test_the_direct_report_reads_the_record_and_the_goals_under_one_shared_lock(self):
        def spy(when):
            def wrap(real):
                def inner(*args, **kwargs):
                    self.blocked(when)
                    return real(*args, **kwargs)
                return inner
            return wrap
        self.patch(report, "sealed_record", spy("record"))
        self.patch(lib, "goals_board", spy("goals"))
        code, _text = self.main("--for", "owner")
        self.assertEqual(code, 0)
        self.assertIn(("record", True), self.seen, self.seen)
        self.assertIn(("goals", True), self.seen, self.seen)
        self.assertNotIn(("goals", False), self.seen, "the goals were read with no lock on the record")

    def test_a_new_message_is_printed_only_through_verified_message_under_the_lock(self):
        calls = []

        def wrap(real):
            def inner(build_dir, name):
                self.blocked("verify")
                calls.append(name)
                return real(build_dir, name)
            return inner
        self.patch(report, "verified_message", wrap)
        code, text = self.main("--for", "owner", "--message")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(calls), 1, "the new message was printed without verified_message")
        self.assertIn(("verify", True), self.seen, self.seen)
        written = (self.build / "outbox" / "001.md").read_text()
        self.assertIn(written, text)
        self.assertNotIn(("write", False), self.seen, "the message was printed with no lock on the record")

    def test_a_line_added_between_writing_and_printing_keeps_the_stale_message_from_the_owner(self):
        def wrap(real):
            def inner(build_dir, fields, *args, **kwargs):
                out = real(build_dir, fields, *args, **kwargs)
                if fields.get("kind") == "owner_message":
                    # a legitimate append lands right after the message line: the facts it was written from change
                    real(build_dir, {"kind": "tests_run", "actor": "kit", "start": lib.now(), "exit_code": 1,
                                     "status": "done", "end": lib.now()})
                return out
            return inner
        self.patch(lib, "append", wrap)
        code, text = self.main("--for", "owner", "--message")
        self.assertNotEqual(code, 0, "the stale message was printed: %s" % text)
        written = (self.build / "outbox" / "001.md").read_text()
        self.assertNotIn(written.strip(), text)


if __name__ == "__main__":
    unittest.main()
