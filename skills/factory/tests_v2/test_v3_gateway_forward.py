"""The gateway in pass and unavailable modes: real calls through the real gateway process to a real
local upstream (tests_v2/v3_gateway_upstream.py says why the upstream is local).

Attacks covered: key leaks (to the project, to files, to the process list, echoed back by the
provider), the client's own auth header, request ids that are not independent (a missing id is
null, a client-made id is never used), unavailable mode never calling out, the gateway listening
beyond this computer.
"""

import json
import os
import shutil
import socket
import subprocess
import time
import unittest
from urllib.parse import urlsplit

from tests_v2.v3_gateway_upstream import KEY_ENV, GatewayCase, call, header, read_lines


class PassMode(GatewayCase):
    def test_forwards_method_path_query_headers_and_body(self):
        """Method, path, query, an ordinary header and the body reach the upstream unchanged; the
        upstream's status, headers and body come back unchanged."""
        _proc, urls, _record = self.start()
        body = {"model": "model-one", "messages": [{"role": "user", "content": "Capital of France?"}]}
        status, headers, data = call(urls["model"], "POST", "/v1/chat/completions?trace=on&x=1",
                                     [("Content-Type", "application/json"), ("X-Client-Note", "hello")], body)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.upstream.requests), 1)
        seen = self.upstream.requests[0]
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["path"], "/v1/chat/completions?trace=on&x=1")
        self.assertIn(("x-client-note", "hello"), seen["headers"])
        self.assertEqual(json.loads(seen["body"].decode()), body)
        self.assertEqual(json.loads(data.decode())["choices"][0]["message"]["content"],
                         "The capital of France is Paris.")
        self.assertEqual(header(headers, "content-type"), "application/json")
        self.assertEqual(header(headers, "x-upstream-extra"), "kept")
        self.assertEqual(header(headers, "x-request-id"), self.upstream.ids[0])
        self.assertEqual(int(header(headers, "content-length")), len(data))

    def test_upstream_base_path_is_kept(self):
        """An upstream with a path (https://host/base) gets the client's path after it."""
        settings = self.services(upstream=self.upstream.url + "/base")
        _proc, urls, _record = self.start(settings=settings)
        status, _headers, _data = call(urls["model"], "GET", "/v1/noid?q=2")
        self.assertEqual(status, 200)
        self.assertEqual(self.upstream.requests[0]["path"], "/base/v1/noid?q=2")

    def test_client_auth_headers_are_replaced_by_the_real_key(self):
        """Whatever auth the client sends is dropped; the upstream sees only the owner's key."""
        _proc, urls, _record = self.start()
        call(urls["model"], "POST", "/v1/chat/completions",
             [("Authorization", "Bearer client-made-key"), ("X-Api-Key", "client-other-key"),
              ("Proxy-Authorization", "Basic abc"), ("Api-Key", "third")], {"messages": []})
        seen = self.upstream.headers_of(0)
        auth = [value for name, value in seen if name == "authorization"]
        self.assertEqual(auth, ["Bearer " + self.key])
        names = [name for name, _value in seen]
        for name in ("x-api-key", "proxy-authorization", "api-key"):
            self.assertNotIn(name, names)
        self.assertNotIn("client-made-key", json.dumps(seen))

    def test_key_header_without_prefix(self):
        """A provider that takes the key in x-api-key gets it there, and no Authorization header."""
        settings = self.services(key_header="x-api-key", key_prefix="", request_id_header="request-id",
                                 usage="anthropic")
        _proc, urls, record = self.start(settings=settings)
        status, _headers, _data = call(urls["model"], "POST", "/v1/messages",
                                       [("Authorization", "Bearer client-made-key")], {"messages": []})
        self.assertEqual(status, 200)
        seen = self.upstream.headers_of(0)
        self.assertEqual([v for n, v in seen if n == "x-api-key"], [self.key])
        self.assertEqual([v for n, v in seen if n == "authorization"], [])
        line = read_lines(record)[-1]
        self.assertEqual(line["request_id"], self.upstream.ids[0])
        self.assertEqual(line["usage"]["input_tokens"], 10)
        self.assertEqual(line["usage"]["output_tokens"], 5)

    def test_hop_by_hop_headers_are_not_forwarded(self):
        """Connection, the headers it names, Keep-Alive, TE, Upgrade and the client's Host stay behind."""
        _proc, urls, _record = self.start()
        call(urls["model"], "GET", "/v1/noid", [("Connection", "close, X-Hop-Only"), ("X-Hop-Only", "1"),
                                                ("Keep-Alive", "timeout=5"), ("TE", "trailers"),
                                                ("Upgrade", "websocket")])
        names = [name for name, _value in self.upstream.headers_of(0)]
        for name in ("x-hop-only", "keep-alive", "te", "upgrade"):
            self.assertNotIn(name, names)
        host = [v for n, v in self.upstream.headers_of(0) if n == "host"]
        self.assertEqual(host, ["127.0.0.1:%d" % self.upstream.port])

    def test_record_line_has_request_id_usage_and_duration(self):
        """One JSON line per call: run id, service, method, path, status, upstream request id marked as
        coming from the upstream, usage numbers and duration; never the reply's words (the excerpt stays empty)."""
        _proc, urls, record = self.start(run_id="run-77")
        call(urls["model"], "POST", "/v1/chat/completions?secret=abc", [], {"messages": []})
        lines = read_lines(record)
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["run_id"], "run-77")
        self.assertEqual(line["service"], "model")
        self.assertEqual(line["mode"], "pass")
        self.assertEqual(line["method"], "POST")
        self.assertEqual(line["path"], "/v1/chat/completions")
        self.assertEqual(line["status"], 200)
        self.assertTrue(line["upstream_called"])
        self.assertEqual(line["request_id"], self.upstream.ids[0])
        self.assertEqual(line["request_id_from"], "upstream")
        self.assertEqual(line["usage"]["input_tokens"], 12)
        self.assertEqual(line["usage"]["output_tokens"], 7)
        self.assertEqual(line["usage"]["total_tokens"], 19)
        self.assertIsInstance(line["duration_ms"], int)
        self.assertEqual(line["excerpt"], "")
        self.assertNotIn("Paris", json.dumps(line))
        self.assertNotIn("secret=abc", json.dumps(line))

    def test_missing_request_id_is_null_and_a_client_made_id_is_never_used(self):
        """No id from the upstream means null in the record and no id in the reply: the gateway invents
        none, and a client-made id is neither recorded nor sent on (an upstream could echo it)."""
        _proc, urls, record = self.start()
        status, headers, _data = call(urls["model"], "GET", "/v1/noid", [("X-Request-Id", "client-made-id")])
        self.assertEqual(status, 200)
        self.assertNotIn("x-request-id", [n for n, _v in self.upstream.headers_of(0)])
        self.assertIsNone(header(headers, "x-request-id"))
        line = read_lines(record)[-1]
        self.assertIsNone(line["request_id"])
        self.assertIsNone(line["request_id_from"])
        self.assertNotIn("client-made-id", json.dumps(line))
        self.assertTrue(line["upstream_called"])

    def test_streamed_reply_is_forwarded_as_it_arrives(self):
        """A streamed reply reaches the client in pieces before the upstream has finished, unchanged,
        and its usage numbers are read from the stream."""
        _proc, urls, record = self.start()
        parts = urlsplit(urls["model"])
        sock = socket.create_connection((parts.hostname, parts.port), timeout=10)
        started = time.time()
        request = (b"POST " + parts.path.encode() + b"/v1/stream HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                   b"Content-Length: 15\r\n\r\n{\"stream\":true}")
        sock.sendall(request)
        first = sock.recv(65536)
        first_at = time.time() - started
        chunks = [first]
        while True:
            piece = sock.recv(65536)
            if not piece:
                break
            chunks.append(piece)
        total_at = time.time() - started
        sock.close()
        raw = b"".join(chunks)
        head, _sep, body = raw.partition(b"\r\n\r\n")
        self.assertIn(b" 200 ", head.split(b"\r\n", 1)[0])
        self.assertIn(b"text/event-stream", head.lower())
        self.assertEqual(body, b"".join(self.upstream.stream_pieces()))
        self.assertLess(first_at, 0.6, "the first piece waited for the whole reply")
        self.assertGreaterEqual(total_at, 0.75)
        line = read_lines(record)[-1]
        self.assertTrue(line["streamed"])
        self.assertEqual(line["usage"]["input_tokens"], 4)
        self.assertEqual(line["usage"]["output_tokens"], 2)
        self.assertEqual(line["request_id"], self.upstream.ids[0])

    def test_key_never_reaches_the_client_the_files_or_the_process_list(self):
        """The provider echoing the key (whole, or split across two stream pieces) never shows it to the
        client; it is not on the gateway's command line, not in the project's environment and not in
        any file the gateway wrote."""
        proc, urls, record = self.start()
        status, headers, data = call(urls["model"], "GET", "/v1/echo-auth")
        self.assertEqual(status, 401)
        self.assertIn(b"Incorrect key provided", data)
        self.assertNotIn(self.key.encode(), data)
        self.assertNotIn(self.key, json.dumps(headers))
        status, _headers, data = call(urls["model"], "POST", "/v1/stream-echo", [], {"stream": True})
        self.assertEqual(status, 200)
        self.assertNotIn(self.key.encode(), data)
        self.assertNotIn(self.key[:20].encode(), data)
        call(urls["model"], "POST", "/v1/chat/completions", [], {"messages": [{"content": self.key}]})
        self.assertEqual(self.upstream.headers_of(0).count(("authorization", "Bearer " + self.key)), 1)
        if shutil.which("ps"):
            listing = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(proc.pid)],
                                     stdout=subprocess.PIPE, universal_newlines=True).stdout
            self.assertIn("gateway", listing)
            self.assertNotIn(self.key, listing)
        project = self.gw.project_env({"services": self.services()["services"]}, urls, base_env=self.env)
        self.assertNotIn(KEY_ENV, project)
        self.assertNotIn(self.key, json.dumps(project))
        self.assertEqual(project["MODEL_BASE_URL"], urls["model"])
        self.assertGreaterEqual(len(read_lines(record)), 3)
        self.assert_key_absent_from_files()

    def test_listens_on_this_computer_only_and_stops_by_its_own_process_id(self):
        """The address is 127.0.0.1; the listening socket is bound to it alone; stop ends that process."""
        proc, urls, _record = self.start()
        self.assertTrue(urls["model"].startswith("http://127.0.0.1:"))
        port = urlsplit(urls["model"]).port
        lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else None)
        if lsof:
            listing = subprocess.run([lsof, "-nP", "-a", "-p", str(proc.pid), "-iTCP", "-sTCP:LISTEN"],
                                     stdout=subprocess.PIPE, universal_newlines=True).stdout
            self.assertIn("127.0.0.1:%d" % port, listing)
            self.assertNotIn("*:%d" % port, listing)
        self.assertTrue(self.gw.stop(proc))
        self.assertIsNotNone(proc.poll())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=2).close()

    def test_two_services_get_two_ports(self):
        settings = self.services()
        settings["services"]["other"] = dict(settings["services"]["model"], base_url_env="OTHER_BASE_URL")
        _proc, urls, record = self.start(settings=settings)
        self.assertEqual(sorted(urls), ["model", "other"])
        self.assertNotEqual(urls["model"], urls["other"])
        call(urls["other"], "GET", "/v1/noid")
        self.assertEqual(read_lines(record)[-1]["service"], "other")

    def test_missing_key_refuses_to_start(self):
        """Pass mode with the key's variable unset: a plain error naming the variable, no process left."""
        env = dict(self.env)
        env.pop(KEY_ENV)
        with self.assertRaises(self.gw.GatewayError) as caught:
            self.start(env=env)
        self.assertIn(KEY_ENV, str(caught.exception))

    def test_key_from_a_file_outside_the_project(self):
        key_file = self.tmp / "owner" / "model.key"
        key_file.parent.mkdir()
        key_file.write_text(self.key + "\n")
        env = dict(self.env)
        env.pop(KEY_ENV)
        _proc, urls, _record = self.start(settings=self.services(key={"from_file": str(key_file)}), env=env)
        call(urls["model"], "GET", "/v1/noid")
        self.assertEqual([v for n, v in self.upstream.headers_of(0) if n == "authorization"],
                         ["Bearer " + self.key])

    def test_no_call_limit_refuses_to_start(self):
        """Cost stays under the owner's control: a forwarding service needs a call limit."""
        settings = self.services()
        settings["services"]["model"].pop("limit")
        with self.assertRaises(self.gw.GatewayError) as caught:
            self.start(settings=settings)
        self.assertIn("limit", str(caught.exception))
        _proc, urls, _record = self.start(settings=settings, limits={"model": 2})
        self.assertEqual(call(urls["model"], "GET", "/v1/noid")[0], 200)


class UnavailableMode(GatewayCase):
    def test_unavailable_answers_503_and_never_calls_the_upstream(self):
        """No upstream call, no key needed, a plain 503, and a record line saying so."""
        env = dict(self.env)
        env.pop(KEY_ENV)
        _proc, urls, record = self.start(mode="unavailable", env=env)
        for path in ("/v1/chat/completions", "/v1/noid", "/v1/stream"):
            status, headers, data = call(urls["model"], "POST", path, [], {"stream": True})
            self.assertEqual(status, 503)
            self.assertTrue(header(headers, "content-type").startswith("text/plain"))
            self.assertTrue(data)
        self.assertEqual(self.upstream.requests, [])
        lines = read_lines(record)
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertEqual(line["outcome"], "unavailable")
            self.assertFalse(line["upstream_called"])
            self.assertIsNone(line["request_id"])

    def test_mode_per_service(self):
        settings = self.services()
        settings["services"]["other"] = dict(settings["services"]["model"], base_url_env="OTHER_BASE_URL")
        _proc, urls, _record = self.start(mode={"model": "unavailable", "other": "pass"}, settings=settings)
        self.assertEqual(call(urls["model"], "GET", "/v1/noid")[0], 503)
        self.assertEqual(call(urls["other"], "GET", "/v1/noid")[0], 200)
        self.assertEqual(len(self.upstream.requests), 1)


if __name__ == "__main__":
    unittest.main()
