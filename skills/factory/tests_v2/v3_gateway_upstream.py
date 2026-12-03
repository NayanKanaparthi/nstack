"""Shared pieces for the gateway tests (tests_v2/test_v3_gateway_*.py).

Nothing here stands in for the gateway. `Upstream` is a REAL local HTTP server (http.server on
127.0.0.1, optionally over TLS) playing the outside service: it answers in the shape of the two
common model providers, sends a request id header and usage numbers, streams one reply in pieces,
and writes down every request it receives so a test can see exactly what reached it. It is the
thing around the unit under test, named here with the reason: no real paid service may be called
from a test, and the gateway has to be shown forwarding to a server that really listens.
"""

import gzip
import http.client
import importlib.util
import json
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = KIT_DIR / "scripts"
GATEWAY_FILE = SCRIPTS / "gateway.py"
FACTORY = SCRIPTS / "factory.py"
KEY_ENV = "FX_A2_OWNER_KEY"


def load_gateway(test):
    """The real gateway module, or a plain test failure when it does not exist yet."""
    if not GATEWAY_FILE.is_file():
        test.fail("scripts/gateway.py does not exist yet")
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("gateway", str(GATEWAY_FILE))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _record(self, body):
        upstream = self.server.upstream
        with upstream.lock:
            upstream.requests.append({
                "method": self.command, "path": self.path,
                "headers": [(name.lower(), value) for name, value in self.headers.items()],
                "body": body})

    def _json(self, status, value, request_id_header=None):
        data = json.dumps(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if request_id_header:
            self.send_header(request_id_header, self.server.upstream.new_id())
        self.send_header("X-Upstream-Extra", "kept")
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, pieces, delay, every=False):
        """Send the pieces one by one; wait `delay` before the last one (or before each one after the
        first when `every`), so they really leave as separate pieces."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.send_header("x-request-id", self.server.upstream.new_id())
        self.end_headers()
        for index, piece in enumerate(pieces):
            if delay and index and (every or index == len(pieces) - 1):
                time.sleep(delay)
            self.wfile.write(piece)
            self.wfile.flush()
        self.close_connection = True

    def _route(self):
        body = self._body()
        self._record(body)
        path = self.path.split("?", 1)[0]
        auth = self.headers.get("Authorization") or self.headers.get("x-api-key") or ""
        if path.endswith("/v1/chat/completions"):
            return self._json(200, {
                "id": "chatcmpl-%d" % len(self.server.upstream.requests), "object": "chat.completion",
                "created": 1700000000, "model": "model-one",
                "choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": "The capital of France is Paris."},
                             "finish_reason": "stop", "logprobs": None}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
                "flagged": False, "score": 0.25}, "x-request-id")
        if path.endswith("/v1/messages"):
            return self._json(200, {
                "id": "msg_%d" % len(self.server.upstream.requests), "type": "message", "role": "assistant",
                "model": "model-two", "content": [{"type": "text", "text": "Hello there, friend."}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5}}, "request-id")
        if path.endswith("/v1/noid"):
            return self._json(200, {"value": 41, "label": "plain answer"})
        if path.endswith("/v1/echo-auth"):
            return self._json(401, {"error": {"message": "Incorrect key provided: %s" % auth}}, "x-request-id")
        if path.endswith("/v1/tool"):
            return self._json(200, {"id": "call_1", "type": "function",
                                    "function": {"name": "get_weather",
                                                 "arguments": json.dumps({"city": "Paris", "days": 3})}},
                              "x-request-id")
        if path.endswith("/v1/text"):
            data = b"Just some plain words."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("x-request-id", self.server.upstream.new_id())
            self.end_headers()
            self.wfile.write(data)
            return None
        if path.endswith("/v1/gzip"):
            # a reply packed with gzip although the gateway asked for none: it must reach the client as sent
            data = gzip.compress(json.dumps({"id": "gz-1", "text": "Packed words."}).encode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("x-request-id", self.server.upstream.new_id())
            self.end_headers()
            self.wfile.write(data)
            return None
        if path.endswith("/v1/echo"):
            # says back what it was sent, as a model reply quoting the prompt would
            return self._json(200, {"id": "echo-1", "object": "chat.completion",
                                    "choices": [{"index": 0, "message": {"role": "assistant",
                                                                         "content": "You said: " + body.decode(
                                                                             "utf-8", "replace")}}]},
                              "x-request-id")
        if path.endswith("/v1/slow"):
            time.sleep(2.5)
            return self._json(200, {"id": "slow-1", "text": "late"}, "x-request-id")
        if path.endswith("/v1/stall"):
            # one piece, then silence for longer than the gateway's stop grace (a stream kept open)
            try:
                self._stream([b"data: {\"text\": \"first\"}\n\n", b"data: [DONE]\n\n"], 8)
            except OSError:
                pass
            return None
        if path.endswith("/v1/stream"):
            return self._stream(self.server.upstream.stream_pieces(), 0.8)
        if path.endswith("/v1/stream-echo"):
            half = len(auth) // 2
            return self._stream([b"data: {\"text\": \"" + auth[:half].encode() + b"",
                                 auth[half:].encode() + b"\"}\n\n", b"data: [DONE]\n\n"], 0.3, every=True)
        return self._json(404, {"error": {"message": "no such route"}})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _route


class Upstream(object):
    """A real HTTP (or HTTPS) server on 127.0.0.1 standing in for the outside service."""

    def __init__(self, certfile=None, keyfile=None):
        self.requests = []
        self.lock = threading.Lock()
        self.ids = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.upstream = self
        self.scheme = "http"
        if certfile:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certfile, keyfile)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
            self.scheme = "https"
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "%s://127.0.0.1:%d" % (self.scheme, self.port)

    def new_id(self):
        value = "req_" + secrets.token_hex(8)
        self.ids.append(value)
        return value

    @staticmethod
    def stream_pieces():
        return [b"data: {\"choices\": [{\"delta\": {\"content\": \"Hel\"}}]}\n\n",
                b"data: {\"choices\": [{\"delta\": {\"content\": \"lo\"}}]}\n\n",
                b"data: {\"choices\": [], \"usage\": {\"prompt_tokens\": 4, \"completion_tokens\": 2, "
                b"\"total_tokens\": 6}}\n\ndata: [DONE]\n\n"]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def headers_of(self, index):
        return self.requests[index]["headers"]


def call(base_url, method, path, headers=None, body=None, timeout=10):
    """One real HTTP call: (status, [(name, value)], body bytes)."""
    rest = base_url.split("://", 1)[1]
    host_port, _sep, prefix = rest.partition("/")
    host, port = host_port.rsplit(":", 1)
    conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
    try:
        # the base URL's own path (the run's token) comes first, as a project's client would send it
        conn.putrequest(method, ("/" + prefix if prefix else "") + path, skip_accept_encoding=True)
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode("utf-8")
        for name, value in (headers or []):
            conn.putheader(name, value)
        if data is not None:
            conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        resp = conn.getresponse()
        return resp.status, resp.getheaders(), resp.read()
    finally:
        conn.close()


def header(headers, name):
    for key, value in headers:
        if key.lower() == name.lower():
            return value
    return None


def read_lines(path):
    path = Path(path)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class GatewayCase(unittest.TestCase):
    """A temporary build folder, a fresh fake owner key, a real upstream and the real gateway."""

    def setUp(self):
        self.gw = load_gateway(self)
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a2-")
        self.tmp = Path(self._tmp.name)
        self.build = self.tmp / "build"
        self.build.mkdir()
        # A made-up key shaped like a real one. It is only ever sent to the local upstream.
        self.key = "sk-" + secrets.token_hex(24)
        self.env = dict(os.environ)
        self.env[KEY_ENV] = self.key
        self.upstream = Upstream()
        self.addCleanup(self.upstream.stop)
        self.addCleanup(self._tmp.cleanup)

    def services(self, **extra):
        model = {"upstream": self.upstream.url, "base_url_env": "MODEL_BASE_URL",
                 "key": {"from_env": KEY_ENV}, "key_header": "authorization", "key_prefix": "Bearer ",
                 "request_id_header": "x-request-id", "usage": "openai", "limit": {"calls": 40}}
        model.update(extra)
        return {"services": {"model": model}}

    def start(self, mode="pass", run_id="run-1", settings=None, record=None, env=None, **kwargs):
        record = record or (self.build / "runs" / run_id / "gateway.jsonl")
        proc, urls = self.gw.start(settings or self.services(), mode, run_id, str(record),
                                   build_dir=str(self.build), env=env or self.env, **kwargs)
        self.addCleanup(self.gw.stop, proc)
        return proc, urls, record

    def assert_key_absent_from_files(self):
        found = []
        for path in self.tmp.rglob("*"):
            if path.is_file() and self.key.encode() in path.read_bytes():
                found.append(str(path))
        self.assertEqual(found, [], "the key was written to a file")


def make_self_signed(folder):
    """(cert path, key path) for 127.0.0.1 made with the openssl command, or None when it is missing."""
    openssl = shutil.which("openssl")
    if not openssl:
        return None
    cert, key = Path(folder) / "cert.pem", Path(folder) / "key.pem"
    run = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                          "-out", str(cert), "-days", "1", "-subj", "/CN=127.0.0.1",
                          "-addext", "subjectAltName=IP:127.0.0.1"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    if run.returncode != 0 or not cert.is_file():
        return None
    return cert, key
