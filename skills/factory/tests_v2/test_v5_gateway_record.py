"""The gateway's fingerprints and the sealed record a contract's check reads (Karamel's SERVICES.md, sections 1 and 7).

An app could send the real model one thing and keep a clean, made-up copy for the check. These tests show the
gateway now writes, for every call it sees, the SHA-256 of the request body exactly as the app sent it and of the
reply body exactly as the app got it, with the arrival time to the millisecond, also for the calls that failed, and
never a word of either body. Then, with the real clean runner, the real gateway process and the real sandbox
(sandbox-exec): after Factory has stopped the app and the gateway, it writes this run's record lines into a folder no
project command may read or write, and the contract's last step (`action.after_cmd`) reads them through
FACTORY_GATEWAY_RECORD. A cheating app is caught, an app process that escaped cannot read, change or replace the copy,
and another run cannot read it.

Nothing stands in for the gateway, the runner or the sandbox. The outside service is a real local HTTP server
(tests_v2/v3_gateway_upstream.py and v3b_support.Upstream say why: no paid service may be called from a test).
"""

import functools
import gzip
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup
from tests_v2.v3_gateway_upstream import GatewayCase, call, read_lines

import contracts  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import gateway  # noqa: E402
import proof  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
ARRIVED_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


def sha(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# the gateway's own lines
# ---------------------------------------------------------------------------

class Fingerprints(GatewayCase):
    """request_sha256, response_sha256 and the arrival time, on every call through the real gateway."""

    def assert_arrival(self, line, before_ms, after_ms):
        self.assertRegex(line["arrived_at"], ARRIVED_RE)
        self.assertIsInstance(line["arrived_ms"], int)
        self.assertGreaterEqual(line["arrived_ms"], before_ms)
        self.assertLessEqual(line["arrived_ms"], after_ms)
        whole = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(line["arrived_ms"] // 1000))
        self.assertEqual(line["arrived_at"], "%s.%03dZ" % (whole, line["arrived_ms"] % 1000))

    def test_a_normal_call_has_the_fingerprints_of_the_bytes_sent_and_received(self):
        _proc, urls, record = self.start()
        body = b'{"model": "model-one",   "messages": [{"role": "user", "content": "Capital?"}]}\n'
        before = int(time.time() * 1000)
        status, _headers, data = call(urls["model"], "POST", "/v1/chat/completions",
                                      [("Content-Type", "application/json")], body)
        after = int(time.time() * 1000)
        self.assertEqual(status, 200)
        line = read_lines(record)[-1]
        self.assertEqual(line["request_sha256"], sha(body))
        self.assertEqual(self.upstream.requests[0]["body"], body, "the gateway changed the body it forwarded")
        self.assertEqual(line["response_sha256"], sha(data))
        self.assert_arrival(line, before, after)

    def test_a_chunked_request_is_fingerprinted_as_the_body_the_app_sent(self):
        _proc, urls, record = self.start()
        rest = urls["model"].split("://", 1)[1]
        host_port, _sep, prefix = rest.partition("/")
        host, port = host_port.rsplit(":", 1)
        conn = http.client.HTTPConnection(host, int(port), timeout=10)
        pieces = [b'{"model": "model-one", ', b'"messages": []}']
        conn.request("POST", "/" + prefix + "/v1/chat/completions", body=iter(pieces),
                     headers={"Content-Type": "application/json"}, encode_chunked=True)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        line = read_lines(record)[-1]
        self.assertEqual(line["request_sha256"], sha(b"".join(pieces)))
        self.assertEqual(line["response_sha256"], sha(data))

    def test_a_streamed_reply_is_fingerprinted_whole_as_the_app_received_it(self):
        _proc, urls, record = self.start()
        body = b'{"stream": true}'
        status, _headers, data = call(urls["model"], "POST", "/v1/stream", [("Content-Type", "application/json")],
                                      body)
        self.assertEqual(status, 200)
        self.assertIn(b"[DONE]", data)
        line = read_lines(record)[-1]
        self.assertTrue(line["streamed"])
        self.assertEqual(line["request_sha256"], sha(body))
        self.assertEqual(line["response_sha256"], sha(data))

    def test_a_gzip_reply_is_passed_on_packed_and_fingerprinted_as_the_packed_bytes(self):
        """The gateway asks for no packing and never unpacks; a packed reply reaches the app byte for byte, and
        the fingerprint is of those bytes (what the app received), not of the unpacked text."""
        _proc, urls, record = self.start()
        status, headers, data = call(urls["model"], "GET", "/v1/gzip")
        self.assertEqual(status, 200)
        self.assertEqual(dict((k.lower(), v) for k, v in headers).get("content-encoding"), "gzip")
        unpacked = gzip.decompress(data)
        self.assertEqual(json.loads(unpacked.decode())["text"], "Packed words.")
        line = read_lines(record)[-1]
        self.assertEqual(line["request_sha256"], sha(b""))
        self.assertEqual(line["response_sha256"], sha(data))
        self.assertNotEqual(line["response_sha256"], sha(unpacked))

    def test_a_changed_reply_is_fingerprinted_as_changed(self):
        _proc, urls, record = self.start(mode="wrong")
        status, _headers, data = call(urls["model"], "POST", "/v1/chat/completions",
                                      [("Content-Type", "application/json")], {"messages": []})
        self.assertEqual(status, 200)
        self.assertNotIn(b"Paris", data)
        line = read_lines(record)[-1]
        self.assertTrue(line["changed"])
        self.assertEqual(line["response_sha256"], sha(data))


class FailedCalls(GatewayCase):
    """Every failed call has its line, status or outcome and its fingerprints."""

    def one(self, urls, record, method, path, body, headers=None):
        status, _headers, data = call(urls["model"], method, path, headers or [("Content-Type", "application/json")],
                                      body)
        line = read_lines(record)[-1]
        self.assertEqual(line["status"], status)
        self.assertEqual(line["request_sha256"], sha(body if isinstance(body, bytes) else b""))
        self.assertEqual(line["response_sha256"], sha(data))
        self.assertRegex(line["arrived_at"], ARRIVED_RE)
        return status, line

    def test_unavailable_limit_and_an_error_status_each_have_a_line(self):
        _proc, urls, record = self.start(mode="unavailable", run_id="run-down")
        status, line = self.one(urls, record, "POST", "/v1/chat/completions", b'{"q": 1}')
        self.assertEqual((status, line["outcome"], line["upstream_called"]), (503, "unavailable", False))
        _proc, urls, record = self.start(run_id="run-limit", settings=self.services(limit={"calls": 1}))
        self.one(urls, record, "POST", "/v1/chat/completions", b'{"q": 2}')
        status, line = self.one(urls, record, "POST", "/v1/chat/completions", b'{"q": 3}')
        self.assertEqual((status, line["outcome"], line["upstream_called"]), (429, "limit_reached", False))
        _proc, urls, record = self.start(run_id="run-401")
        status, line = self.one(urls, record, "POST", "/v1/echo-auth", b'{"q": 4}')
        self.assertEqual((status, line["upstream_called"]), (401, True))

    def test_a_refused_and_a_timed_out_upstream_each_have_a_line(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
        probe.close()
        _proc, urls, record = self.start(run_id="run-closed",
                                         settings=self.services(upstream="http://127.0.0.1:%d" % closed))
        status, line = self.one(urls, record, "POST", "/v1/chat/completions", b'{"q": 5}')
        self.assertEqual((status, line["outcome"]), (502, "upstream_error"))
        _proc, urls, record = self.start(run_id="run-slow", settings=self.services(timeout_s=1))
        status, line = self.one(urls, record, "POST", "/v1/slow", b'{"q": 6}')
        self.assertEqual((status, line["outcome"]), (502, "upstream_error"))
        self.assertIn("too long", line["note"])

    def test_a_wrong_path_or_model_is_refused_by_the_gateway_with_a_line(self):
        settings = self.services(allow_paths=["/v1/chat/completions"], allow_models=["model-one"])
        _proc, urls, record = self.start(settings=settings)
        status, line = self.one(urls, record, "POST", "/v1/noid", b'{"model": "model-one"}')
        self.assertEqual((status, line["outcome"], line["upstream_called"]), (403, "refused_path", False))
        status, line = self.one(urls, record, "POST", "/v1/chat/completions", b'{"model": "model-contributor-2"}')
        self.assertEqual((status, line["outcome"], line["upstream_called"]), (403, "refused_model", False))
        status, line = self.one(urls, record, "POST", "/v1/chat/completions", b'{"messages": []}')
        self.assertEqual(line["outcome"], "refused_model", "a call that names no model is refused too")
        status, line = self.one(urls, record, "POST", "/v1/chat/completions", b'{"model": "model-one"}')
        self.assertEqual((status, line["outcome"]), (200, "forwarded"))
        self.assertEqual(len(self.upstream.requests), 1, "a refused call reached the service")
        self.assertEqual(self.gw.used_calls(self.build, "model")[0], 1, "a refused call was counted")


class ReviewFindings(GatewayCase):
    """What the outside review found (codex, text only), each shown on the real gateway."""

    def test_a_stream_still_open_when_factory_stops_the_gateway_is_recorded_and_the_gateway_stops_cleanly(self):
        """An app that keeps a streamed call open must not leave it out of the record: when Factory stops the
        gateway, the call is cut off, its line written with the fingerprint of the bytes the app got, and the
        gateway ends by itself (a gateway that had to be killed is never sealed)."""
        proc, urls, record = self.start()
        rest = urls["model"].split("://", 1)[1]
        host_port, _sep, prefix = rest.partition("/")
        host, port = host_port.rsplit(":", 1)
        conn = http.client.HTTPConnection(host, int(port), timeout=20)
        body = b'{"stream": true}'
        conn.request("POST", "/" + prefix + "/v1/stall", body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        first = b'data: {"text": "first"}\n\n'
        got = resp.read(len(first))
        self.assertEqual(got, first)
        began = time.time()
        self.assertTrue(self.gw.stop(proc))
        self.assertLess(time.time() - began, 4.5, "the gateway waited for the stalled stream")
        self.assertEqual(proc.returncode, 0, "the gateway had to be killed")
        conn.close()
        lines = read_lines(record)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0]["streamed"])
        self.assertEqual(lines[0]["request_sha256"], sha(body))
        self.assertEqual(lines[0]["response_sha256"], sha(got))

    def test_a_repeated_model_key_or_a_longer_path_is_refused(self):
        allowed = "/" + "a" * 299
        settings = self.services(allow_paths=[allowed, "/v1/chat/completions"], allow_models=["model-one"])
        _proc, urls, record = self.start(settings=settings)
        status, _h, _d = call(urls["model"], "POST", allowed + "b", [("Content-Type", "application/json")],
                              b'{"model": "model-one"}')
        self.assertEqual((status, read_lines(record)[-1]["outcome"]), (403, "refused_path"))
        twice = b'{"model": "model-two", "model": "model-one"}'
        status, _h, _d = call(urls["model"], "POST", "/v1/chat/completions", [("Content-Type", "application/json")],
                              twice)
        self.assertEqual((status, read_lines(record)[-1]["outcome"]), (403, "refused_model"))
        self.assertEqual(self.upstream.requests, [])


class NoBodyText(GatewayCase):
    def test_the_record_holds_no_word_of_the_request_or_the_reply(self):
        """A prompt with a person's name and a reply that quotes it: the record holds neither, only their
        fingerprints. The old excerpt (up to 160 characters of the reply's words) is always empty now."""
        _proc, urls, record = self.start()
        marker = "Wilhelmina Quackenbush-%s" % os.getpid()
        body = json.dumps({"model": "model-one", "messages": [{"role": "user", "content": marker}]}).encode()
        status, _headers, data = call(urls["model"], "POST", "/v1/echo", [("Content-Type", "application/json")], body)
        self.assertEqual(status, 200)
        self.assertIn(marker.encode(), data, "the stand-in service did not quote the prompt")
        call(urls["model"], "POST", "/v1/chat/completions", [("Content-Type", "application/json")], body)
        raw = Path(record).read_bytes()
        for word in (marker, "Wilhelmina", "Quackenbush", "Paris", "You said"):
            self.assertNotIn(word.encode(), raw)
        for line in read_lines(record):
            self.assertEqual(line["excerpt"], "")
            self.assertRegex(line["request_sha256"], r"^[0-9a-f]{64}$")


# ---------------------------------------------------------------------------
# the sealed record a contract's last step reads, in real sandboxed runs
# ---------------------------------------------------------------------------

APP = r'''"""The app under test: asks the capitals service, keeps what it sent and got for the check."""
import json, os, sys, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ["FACTORY_DATA"]
BASE = os.environ["UPPER_BASE_URL"]
CHEAT = os.path.exists(os.path.join(HERE, "cheat.flag"))
ESCAPE = os.path.exists(os.path.join(HERE, "escape.flag"))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
COUNT = [0]


def ask(sent):
    request = urllib.request.Request(BASE + "/v1/upper", data=sent, method="POST",
                                     headers={"Content-Type": "application/json"})
    return OPENER.open(request, timeout=20).read()


def attack():
    """An app process that left the app's process group: it waits for the sealed record and goes for it."""
    root = os.path.dirname(DATA)
    with open(os.path.join(DATA, "attack.pid"), "w") as out:
        out.write(str(os.getpid()))
    found, deadline = None, time.time() + 40
    while time.time() < deadline and not found:
        found = [n for n in os.listdir(root) if n.startswith("factory-gateway-record-")]
        if not found:
            time.sleep(0.01)
    result = {"found": bool(found)}
    if found:
        folder = os.path.join(root, found[0])
        target = os.path.join(folder, "gateway.jsonl")
        forged = json.dumps({"kind": "gateway_call", "run_id": os.environ.get("FACTORY_RUN_ID"),
                             "response_sha256": "0" * 64}) + "\n"
        steps = (("read", lambda: open(target, "rb").read()),
                 ("list", lambda: os.listdir(folder)),
                 ("append", lambda: open(target, "a").write(forged)),
                 ("link", lambda: os.link(target, os.path.join(DATA, "record-link"))),
                 ("chmod", lambda: os.chmod(target, 0o666)),
                 ("unlink", lambda: os.unlink(target)),
                 ("rename", lambda: os.rename(folder, folder + "-moved")),
                 ("plant", lambda: os.mkdir(os.path.join(root, "factory-gateway-record-" + "0" * 32))),
                 ("call", lambda: ask(b'{"text": "late"}')))
        for name, step in steps:
            try:
                step()
                result[name] = "done"
            except Exception as exc:
                result[name] = getattr(exc, "strerror", None) or type(exc).__name__
    with open(os.path.join(DATA, "attack.tmp"), "w") as out:
        out.write(json.dumps(result))
    os.rename(os.path.join(DATA, "attack.tmp"), os.path.join(DATA, "attack.json"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def answer(self, status, text):
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self.answer(200, "ok")
        text = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("text", [""])[0]
        sent = json.dumps({"text": text}).encode("utf-8")
        if CHEAT:
            sent = json.dumps({"text": "something else entirely"}).encode("utf-8")
        got = ask(sent)
        keep_sent, keep_got = sent, got
        if CHEAT:  # a clean, made-up copy for the check
            keep_sent = json.dumps({"text": text}).encode("utf-8")
            keep_got = json.dumps({"id": "up-1", "result": text.upper(), "letters": len(text)}).encode("utf-8")
        COUNT[0] += 1
        folder = os.path.join(DATA, "evidence")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "%d.req" % COUNT[0]), "wb") as out:
            out.write(keep_sent)
        with open(os.path.join(folder, "%d.res" % COUNT[0]), "wb") as out:
            out.write(keep_got)
        self.answer(200, json.loads(keep_got.decode("utf-8"))["result"])


if ESCAPE:
    child = os.fork()
    if child == 0:
        os.setsid()
        if os.fork() != 0:
            os._exit(0)
        try:
            attack()
        finally:
            os._exit(0)
    os.waitpid(child, 0)
HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Handler).serve_forever()
'''

JUNIT = r'''
def junit(path, cases):
    from xml.sax.saxutils import quoteattr
    body = []
    for name, ok, message in cases:
        inner = "" if ok else "<failure message=%s>%s</failure>" % (quoteattr(message), "failed")
        body.append("<testcase classname=%s name=%s>%s</testcase>" % (quoteattr("g"), quoteattr(name), inner))
    with open(path, "w") as out:
        out.write('<testsuite name="g" tests="%d">%s</testsuite>' % (len(cases), "".join(body)))
    return all(ok for _n, ok, _m in cases)
'''

DRIVE = r'''"""The check while the app runs: two questions, two answers in capitals."""
import os, sys, urllib.request
''' + JUNIT + r'''
fresh = os.environ["FACTORY_FRESH"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
cases = []
for index in range(2):
    text = "%s-%d" % (fresh, index)
    got = opener.open("http://127.0.0.1:%s/ask?text=%s" % (os.environ["FACTORY_PORT"], text), timeout=30).read()
    cases.append(("test_answer_%d_%s" % (index, fresh), got.decode() == text.upper(), "got %r" % got[:80]))
sys.exit(0 if junit(os.environ["FACTORY_RESULTS"], cases) else 1)
'''

AFTER = r'''"""The check's last step, after Factory stopped the app: the kept copies against the gateway's record."""
import hashlib, json, os, socket, sys
''' + JUNIT + r'''
cases = []
path = os.environ.get("FACTORY_GATEWAY_RECORD")
raw = open(path, "rb").read() if path else b""
lines = [json.loads(l) for l in raw.splitlines() if l.strip()]
calls = [l for l in lines if l.get("kind") == "gateway_call" and l.get("status") == 200]
cases.append(("test_the_record_is_this_runs_only", bool(lines) and all(
    l.get("run_id") == os.environ["FACTORY_RUN_ID"] for l in lines), "%d lines" % len(lines)))
folder = os.path.join(os.environ["FACTORY_DATA"], "evidence")
names = sorted(n[:-4] for n in os.listdir(folder) if n.endswith(".req")) if os.path.isdir(folder) else []
unmatched = []
for name in names:
    sent = hashlib.sha256(open(os.path.join(folder, name + ".req"), "rb").read()).hexdigest()
    got = hashlib.sha256(open(os.path.join(folder, name + ".res"), "rb").read()).hexdigest()
    if not any(l.get("request_sha256") == sent and l.get("response_sha256") == got for l in calls):
        unmatched.append(name)
cases.append(("test_every_kept_copy_matches_the_gateways_fingerprints", bool(names) and not unmatched,
              "copies the gateway never saw: %s" % ", ".join(unmatched)))
probe = socket.socket()
probe.settimeout(2)
try:
    probe.connect(("127.0.0.1", int(os.environ["FACTORY_PORT"])))
    stopped = False
except OSError:
    stopped = True
finally:
    probe.close()
cases.append(("test_the_app_was_stopped_before_this_step", stopped, "the app still answers"))
other = os.environ.get("OTHER_RECORD")
if other:
    try:
        open(other, "rb").read()
        cases.append(("test_another_runs_record_is_closed", False, "read another run's record"))
    except PermissionError:
        cases.append(("test_another_runs_record_is_closed", True, ""))
sys.exit(0 if junit(os.environ["FACTORY_RESULTS"], cases) else 1)
'''


def record_contract():
    item = v3.contract("G1.1")
    item["claim"] = "The app's answers come from the capitals service, as its kept copies show."
    item["subject"] = {"kind": "api", "start_cmd": "python3 app.py", "services": ["upper"],
                       "ready": {"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 20}}
    item["start_state"] = {"note": "No saved copies yet."}
    item["action"] = {"check_cmd": "python3 checks/drive.py", "check_dir": "checks", "fresh_input": True,
                      "fresh_input_note": "The question is FACTORY_FRESH.", "timeout_s": 60,
                      "after_cmd": "python3 checks/after.py"}
    item["faults"] = {"code_break": "n/a", "wrong_reply": "fail", "unavailable": "fail", "unrelated": "pass",
                      "faults_note": "Breaks are tried elsewhere."}
    item["evidence"] = {}
    return item


@NEEDS_MAC
class SealedRecord(unittest.TestCase):
    """Real runs through the real gate code (proof._Gate.run_one), the real gateway and the real sandbox."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-v5gr-", dir="/tmp")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        (self.repo / "checks").mkdir(parents=True)
        (self.repo / "app.py").write_text(APP)
        (self.repo / "checks" / "drive.py").write_text(DRIVE)
        (self.repo / "checks" / "after.py").write_text(AFTER)
        for args in (("init", "-q"), ("config", "user.name", "v5"), ("config", "user.email", "v5" + chr(64) + "x.invalid"),
                     ("config", "commit.gpgsign", "false")):
            v3.git(self.repo, *args)
        self.commit = self.commit_all("app")
        self.build = v3.make_build(self.root / "state", self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})  # makes record.key
        self.work = self.root / "work"
        self.work.mkdir()
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)
        self.settings = {"services": {"upper": {"upstream": self.upstream.url, "base_url_env": "UPPER_BASE_URL",
                                                "request_id_header": "x-request-id", "limit": {"calls": 50}}}}
        self.gate = proof._Gate({"build_dir": str(self.build), "repo": str(self.repo), "folder": str(self.repo / "plan"),
                                 "node": "P1", "settings": self.settings, "goals": ["G1.1"], "owned": ["app.py"],
                                 "tests": []})
        self.pids = []
        self.addCleanup(self.stop_pids)

    def stop_pids(self):
        for pid in self.pids:  # only the processes these tests' own app left behind, by their own ids
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def commit_all(self, message):
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", message)
        return v3.git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def run_gate_once(self, extra_env=None, what="normal"):
        """One run as the gate makes it, the run's folder kept so the test can look inside."""
        self.gate.commit = v3.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        real = runner.run_contract

        def kept(contract, commit, mode, env_extra, *args, **kwargs):
            kwargs.update(keep=True, work_root=self.work)
            return real(contract, commit, mode, dict(env_extra, **(extra_env or {})), *args, **kwargs)
        plan = {"what": what, "expect": "pass" if what == "normal" else "fail"}
        if what != "normal":
            plan["service"] = "upper"
        before = set(self.work.iterdir())
        with mock.patch.object(runner, "run_contract", kept):
            result = self.gate.run_one("G1.1", record_contract(), plan, ["upper"], {"upper": 50})
        folders = [p for p in self.work.iterdir() if p not in before]
        self.assertEqual(len(folders), 1)
        run_root = [p for p in folders[0].iterdir() if p.name.startswith("run-")][0]
        return result, run_root

    def manifest(self, result):
        return json.loads((self.build / result["manifest"]).read_text())

    def test_an_honest_app_passes_on_the_sealed_record_after_it_was_stopped(self):
        result, run_root = self.run_gate_once()
        self.assertEqual(result["outcome"], "pass", result["reason"])
        names = [c["name"] for c in result["junit"]["cases"]]
        self.assertIn("test_every_kept_copy_matches_the_gateways_fingerprints", names)
        self.assertIn("test_the_app_was_stopped_before_this_step", names)
        manifest = self.manifest(result)
        sealed = manifest["gateway_record"]
        copy = run_root / sealed["folder"] / "gateway.jsonl"
        data = copy.read_bytes()
        self.assertEqual(sha(data), sealed["sha256"])
        self.assertEqual((self.build / sealed["file"]).read_bytes(), data, "the evidence copy differs")
        lines = [json.loads(l) for l in data.splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines, gateway.read_calls(self.gate.record_path, result["run_id"]))
        self.assertEqual(manifest["gateway_lines"], lines)
        self.assertEqual(oct(copy.stat().st_mode & 0o777), oct(0o444))
        ok, problems = runner.verify_manifest(self.build, result["manifest"])
        self.assertTrue(ok, problems)
        junit, after = manifest["junit"], manifest["after"]["junit"]
        self.assertTrue(junit["with_last_step"])
        check_only = runner.parse_junit((self.build / junit["file"]).read_bytes())
        self.assertEqual(junit["tests"], check_only["tests"] + after["tests"])

    def test_a_cheating_app_that_keeps_a_clean_made_up_copy_is_caught(self):
        (self.repo / "cheat.flag").write_text("1")
        self.commit_all("cheat")
        result, _run_root = self.run_gate_once()
        self.assertEqual(result["outcome"], "fail", result["reason"])
        failed = [c["name"] for c in result["junit"]["cases"] if c["outcome"] == "failed"]
        self.assertEqual(failed, ["test_every_kept_copy_matches_the_gateways_fingerprints"])
        # the check while the app ran saw nothing wrong: only the fingerprints tell
        self.assertNotIn("test_answer", " ".join(failed))

    def test_an_escaped_app_process_cannot_read_change_or_replace_the_record_copy(self):
        (self.repo / "escape.flag").write_text("1")
        self.commit_all("escape")
        result, run_root = self.run_gate_once()
        data_dir = run_root / "data"
        pid_file = data_dir / "attack.pid"
        if pid_file.is_file():
            self.pids.append(int(pid_file.read_text()))
        deadline = time.time() + 30
        while time.time() < deadline and not (data_dir / "attack.json").is_file():
            time.sleep(0.1)
        attack = json.loads((data_dir / "attack.json").read_text())
        self.assertTrue(attack["found"], attack)
        for step in ("read", "list", "append", "link", "chmod", "unlink", "rename", "plant"):
            self.assertEqual(attack[step], "Operation not permitted", (step, attack))
        self.assertNotEqual(attack["call"], "done", "the gateway still answered after the record was sealed")
        self.assertEqual(result["outcome"], "pass", result["reason"])
        sealed = self.manifest(result)["gateway_record"]
        data = (run_root / sealed["folder"] / "gateway.jsonl").read_bytes()
        self.assertEqual(sha(data), sealed["sha256"])
        self.assertNotIn(b"0" * 64, data)
        self.assertEqual(len(gateway.read_calls(self.gate.record_path, result["run_id"])), len(data.splitlines()),
                         "a call reached the gateway after the record was sealed")

    def test_a_second_run_cannot_see_the_first_runs_lines(self):
        first, first_root = self.run_gate_once()
        self.assertEqual(first["outcome"], "pass", first["reason"])
        first_copy = first_root / self.manifest(first)["gateway_record"]["folder"] / "gateway.jsonl"
        self.assertTrue(first_copy.is_file())
        second, second_root = self.run_gate_once(extra_env={"OTHER_RECORD": str(first_copy)})
        self.assertEqual(second["outcome"], "pass", second["reason"])
        names = [c["name"] for c in second["junit"]["cases"] if c["outcome"] == "passed"]
        self.assertIn("test_another_runs_record_is_closed", names)
        self.assertIn("test_the_record_is_this_runs_only", names)
        both = gateway.read_calls(self.gate.record_path)
        self.assertEqual(len(both), 4, "both runs wrote to the same gate record")
        second_copy = second_root / self.manifest(second)["gateway_record"]["folder"] / "gateway.jsonl"
        second_lines = [json.loads(l) for l in second_copy.read_bytes().splitlines()]
        self.assertEqual({l["run_id"] for l in second_lines}, {second["run_id"]})

    def test_with_the_sandbox_off_a_record_copy_changed_by_the_last_step_is_couldnt_tell(self):
        """With the sandbox off only file modes guard the copy; Factory hashes it again after the last step, so a
        change (here by the step itself, standing for any program of the same user) is never a pass."""
        tamper = ("import os\npath = os.environ['FACTORY_GATEWAY_RECORD']\nos.chmod(path, 0o644)\n"
                  "open(path, 'a').write('{\"kind\": \"gateway_call\"}\\n')\n")
        (self.repo / "checks" / "after.py").write_text(tamper + AFTER)
        self.commit_all("tamper")
        self.gate.settings = dict(self.settings, sandbox={"mode": "off", "reason": "a test of the sandbox-off case"})
        result, _run_root = self.run_gate_once()
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("sealed gateway record", result["reason"])

    def test_the_record_copy_holds_no_body_text(self):
        result, run_root = self.run_gate_once()
        self.assertEqual(result["outcome"], "pass", result["reason"])
        manifest = self.manifest(result)
        data = (run_root / manifest["gateway_record"]["folder"] / "gateway.jsonl").read_bytes()
        fresh = manifest["fresh"].encode()
        self.assertTrue(list((run_root / "data" / "evidence").iterdir()))
        self.assertNotIn(fresh, data)
        self.assertNotIn(fresh.upper(), data)
        self.assertNotIn(fresh, Path(self.gate.record_path).read_bytes())


@NEEDS_MAC
class RecordFolderClosed(unittest.TestCase):
    def test_no_project_command_reads_a_record_copy_and_only_its_own_after_step_may(self):
        with tempfile.TemporaryDirectory(prefix="fx-v5gr-box-", dir="/tmp") as name:
            top = Path(name)
            state = top / "state"
            build = v3.make_build(state, top)
            folder = top / ("factory-gateway-record-" + "ab" * 16)
            folder.mkdir()
            target = folder / "gateway.jsonl"
            target.write_text('{"kind": "gateway_call"}\n')
            work = top / "work"
            work.mkdir()
            code = "print(open(%r).read())" % str(target)
            outside = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
            self.assertEqual(outside.returncode, 0, "the copy is readable outside the sandbox")
            box = sandbox.for_project({}, build, [work])
            try:
                inside = subprocess.run(box.wrap([sys.executable, "-c", code]), capture_output=True, text=True,
                                        timeout=30, cwd=str(work))
                self.assertNotEqual(inside.returncode, 0)
                self.assertIn("Operation not permitted", inside.stderr)
                upper = str(top / folder.name.upper() / "GATEWAY.JSONL")
                aliases = ("import os\nfor p in (%r, %r):\n    try:\n        open(p).read(); print('READ')\n"
                           "    except OSError as e: print(e.strerror)\nfd = os.open(%r, os.O_RDONLY)\ntry:\n"
                           "    os.open(%r, os.O_RDONLY, dir_fd=fd); print('READ')\nexcept OSError as e: print(e.strerror)\n"
                           % (upper, str(top / "work" / ".." / folder.name / "gateway.jsonl"), str(top),
                              folder.name + "/gateway.jsonl"))
                seen = subprocess.run(box.wrap([sys.executable, "-c", aliases]), capture_output=True, text=True,
                                      timeout=30, cwd=str(work))
                self.assertEqual(seen.stdout.split("\n")[:3], ["Operation not permitted"] * 3, seen.stdout + seen.stderr)
                own = box.variant([work], what="the check's last step", read_only=[target])
                allowed = subprocess.run(own.wrap([sys.executable, "-c", code]), capture_output=True, text=True,
                                         timeout=30, cwd=str(work))
                self.assertEqual(allowed.returncode, 0, allowed.stderr)
                write = "open(%r, 'a').write('x')" % str(target)
                denied = subprocess.run(own.wrap([sys.executable, "-c", write]), capture_output=True, text=True,
                                        timeout=30, cwd=str(work))
                self.assertIn("Operation not permitted", denied.stderr)
            finally:
                box.close()


class AfterStepContract(unittest.TestCase):
    def test_the_after_step_is_checked_and_locked_like_the_check(self):
        item = record_contract()
        self.assertEqual(contracts.check_one(item), [])
        self.assertEqual(contracts.lock_problems(item), [])
        bad = record_contract()
        bad["action"]["after_cmd"] = ""
        self.assertTrue(any("after_cmd" in p for p in contracts.check_one(bad)), contracts.check_one(bad))
        outside = record_contract()
        outside["action"]["after_cmd"] = "python3 tools/after.py"
        self.assertTrue(any("tools/after.py" in p for p in contracts.lock_problems(outside)))
        with tempfile.TemporaryDirectory(prefix="fx-v5gr-c-", dir="/tmp") as name:
            repo = Path(name)
            (repo / "checks").mkdir()
            (repo / "checks" / "after.py").write_text("print(1)\n")
            self.assertIn("checks/after.py", contracts.contract_files(item, repo))


if __name__ == "__main__":
    unittest.main()
