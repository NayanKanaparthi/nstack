"""The gateway in wrong mode: a real call goes out, and the reply that comes back keeps its shape but
not its meaning. Real gateway process, real local upstream (see tests_v2/v3_gateway_upstream.py).

Attacks covered: "wrong reply detectable as a test" (no marker in headers or body, same header set as
a real reply, same JSON keys and types, structural values such as "role" kept so the reply still
parses), "ceremonial real call" (the wrong run still makes and records the real call, so a check that
ignores the reply passes and is caught), streamed and non-JSON replies honestly marked couldn't tell.
"""

import json
import unittest

from tests_v2.v3_gateway_upstream import GatewayCase, call, header, read_lines

MARKERS = ("factory", "gateway", "test", "wrong", "mutat", "fake", "stand-in", "inject", "fault")


def shape(value):
    """The JSON shape: dict keys and leaf types, list lengths, recursively."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shape(item) for item in value]
    return type(value).__name__


def leaves(value, prefix=""):
    if isinstance(value, dict):
        for key, item in value.items():
            for found in leaves(item, prefix + "." + key):
                yield found
    elif isinstance(value, list):
        for index, item in enumerate(value):
            for found in leaves(item, "%s[%d]" % (prefix, index)):
                yield found
    else:
        yield prefix, value


class WrongMode(GatewayCase):
    def pair(self, method, path, body=None):
        """(real reply, wrong reply): the same call through a pass gateway and a wrong gateway."""
        _p1, real_urls, _r1 = self.start(mode="pass", run_id="run-real")
        _p2, wrong_urls, wrong_record = self.start(mode="wrong", run_id="run-wrong")
        real = call(real_urls["model"], method, path, [], body)
        wrong = call(wrong_urls["model"], method, path, [], body)
        return real, wrong, wrong_record

    def test_same_shape_status_and_type_but_different_meaning(self):
        """Same status, content type, keys and value types; the text and the numbers changed."""
        real, wrong, _record = self.pair("POST", "/v1/chat/completions", {"messages": []})
        self.assertEqual(real[0], 200)
        self.assertEqual(wrong[0], 200)
        self.assertEqual(header(wrong[1], "content-type"), header(real[1], "content-type"))
        real_json, wrong_json = json.loads(real[2].decode()), json.loads(wrong[2].decode())
        self.assertEqual(shape(wrong_json), shape(real_json))
        real_text = real_json["choices"][0]["message"]["content"]
        wrong_text = wrong_json["choices"][0]["message"]["content"]
        self.assertNotEqual(wrong_text, real_text)
        self.assertNotIn("Paris", wrong_text)
        self.assertGreater(len(wrong_text.split()), 3, "the changed text should still read as a sentence")
        self.assertNotEqual(wrong_json["usage"]["prompt_tokens"], real_json["usage"]["prompt_tokens"])
        self.assertNotEqual(wrong_json["score"], real_json["score"])
        self.assertNotEqual(wrong_json["flagged"], real_json["flagged"])
        # Structural values stay, so the reply still parses as this provider's reply.
        self.assertEqual(wrong_json["object"], "chat.completion")
        self.assertEqual(wrong_json["model"], real_json["model"])
        self.assertEqual(wrong_json["choices"][0]["message"]["role"], "assistant")
        self.assertEqual(wrong_json["choices"][0]["finish_reason"], "stop")
        self.assertEqual(wrong_json["choices"][0]["index"], 0)
        self.assertIsNone(wrong_json["choices"][0]["logprobs"])
        self.assertTrue(wrong_json["id"].startswith("chatcmpl-"))

    def test_the_changed_sentence_is_fixed_for_the_run(self):
        """Two calls in one wrong run get the same changed sentence (a fixed sentence, not noise)."""
        _proc, urls, _record = self.start(mode="wrong")
        first = json.loads(call(urls["model"], "POST", "/v1/chat/completions", [], {})[2].decode())
        second = json.loads(call(urls["model"], "POST", "/v1/messages", [], {})[2].decode())
        self.assertEqual(first["choices"][0]["message"]["content"], second["content"][0]["text"])

    def test_no_marker_reveals_the_test(self):
        """The header names match a real reply; no header or body word gives the test away; the
        upstream's real request id is passed through."""
        real, wrong, _record = self.pair("POST", "/v1/chat/completions", {"messages": []})
        self.assertEqual(sorted(n.lower() for n, _v in wrong[1]), sorted(n.lower() for n, _v in real[1]))
        text = (json.dumps(wrong[1]) + wrong[2].decode()).lower()
        for marker in MARKERS:
            self.assertNotIn(marker, text, "the wrong reply carries the word %r" % marker)
        self.assertEqual(header(wrong[1], "x-request-id"), self.upstream.ids[1])
        self.assertEqual(int(header(wrong[1], "content-length")), len(wrong[2]))

    def test_json_inside_a_text_value_still_parses(self):
        """Tool-call arguments are JSON inside a string: they stay JSON with the same keys and types."""
        real, wrong, _record = self.pair("GET", "/v1/tool")
        real_json, wrong_json = json.loads(real[2].decode()), json.loads(wrong[2].decode())
        real_args = json.loads(real_json["function"]["arguments"])
        wrong_args = json.loads(wrong_json["function"]["arguments"])
        self.assertEqual(shape(wrong_args), shape(real_args))
        self.assertNotEqual(wrong_args["city"], real_args["city"])
        self.assertNotEqual(wrong_args["days"], real_args["days"])
        self.assertEqual(wrong_json["type"], "function")

    def test_the_real_call_is_still_made_and_recorded(self):
        """A wrong run makes the real upstream call (so a check that ignores the reply still passes and
        is caught), and the record says the reply was changed."""
        _real, _wrong, record = self.pair("POST", "/v1/chat/completions", {"messages": []})
        self.assertEqual(len(self.upstream.requests), 2)
        line = read_lines(record)[-1]
        self.assertEqual(line["mode"], "wrong")
        self.assertTrue(line["upstream_called"])
        self.assertTrue(line["changed"])
        self.assertFalse(line["couldnt_tell"])
        self.assertEqual(line["request_id"], self.upstream.ids[1])
        self.assertEqual(line["usage"]["input_tokens"], 12, "usage is read from the real reply")
        for marker in MARKERS[3:]:
            self.assertNotIn(marker, line["excerpt"].lower())
        self.assert_key_absent_from_files()

    def test_streamed_and_plain_text_replies_are_couldnt_tell(self):
        """A streamed or non-JSON reply cannot be changed safely: it passes through unchanged and the
        record says couldn't tell, with the reason."""
        _proc, urls, record = self.start(mode="wrong")
        status, headers, data = call(urls["model"], "POST", "/v1/stream", [], {"stream": True})
        self.assertEqual(status, 200)
        self.assertEqual(data, b"".join(self.upstream.stream_pieces()))
        status, headers, data = call(urls["model"], "GET", "/v1/text")
        self.assertEqual(data, b"Just some plain words.")
        lines = read_lines(record)
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertTrue(line["couldnt_tell"])
            self.assertFalse(line["changed"])
            self.assertTrue(line["note"])
        self.assertIn("stream", lines[0]["note"])

    def test_an_error_reply_is_not_changed_and_is_couldnt_tell(self):
        _proc, urls, record = self.start(mode="wrong")
        status, _headers, data = call(urls["model"], "GET", "/v1/missing")
        self.assertEqual(status, 404)
        self.assertIn(b"no such route", data)
        self.assertTrue(read_lines(record)[-1]["couldnt_tell"])


if __name__ == "__main__":
    unittest.main()
