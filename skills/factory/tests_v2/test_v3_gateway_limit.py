"""The build-wide call limit, counted in a file in the build folder and shared by every gateway
process of that build. Real gateway processes, real local upstream (see v3_gateway_upstream.py).

Attack covered: cost limits (two gateways for one build, parallel calls, calls that never reach the
upstream, a token limit).
"""

import threading
import unittest

from tests_v2.v3_gateway_upstream import GatewayCase, call, header, read_lines


class CallLimit(GatewayCase):
    def test_the_limit_holds_across_two_gateway_processes_of_one_build(self):
        """Limit 3: two calls through gateway A, one through gateway B, then both answer 429."""
        settings = self.services(limit={"calls": 3})
        proc_a, urls_a, record_a = self.start(settings=settings, run_id="run-a")
        proc_b, urls_b, record_b = self.start(settings=settings, run_id="run-b")
        self.assertNotEqual(proc_a.pid, proc_b.pid)
        self.assertEqual(call(urls_a["model"], "GET", "/v1/noid")[0], 200)
        self.assertEqual(call(urls_a["model"], "GET", "/v1/noid")[0], 200)
        self.assertEqual(call(urls_b["model"], "GET", "/v1/noid")[0], 200)
        status, headers, data = call(urls_b["model"], "GET", "/v1/noid")
        self.assertEqual(status, 429)
        self.assertTrue(header(headers, "content-type").startswith("text/plain"))
        self.assertIn(b"limit", data.lower())
        self.assertEqual(call(urls_a["model"], "GET", "/v1/noid")[0], 429)
        self.assertEqual(len(self.upstream.requests), 3)
        limit_lines = [line for line in read_lines(record_b) if line.get("outcome") == "limit_reached"]
        self.assertEqual(len(limit_lines), 1)
        self.assertTrue(limit_lines[0]["limit_reached"])
        self.assertFalse(limit_lines[0]["upstream_called"])
        self.assertEqual(limit_lines[0]["status"], 429)
        self.assertEqual(limit_lines[0]["limit"], {"calls": 3, "used": 3})
        self.assertEqual(read_lines(record_a)[-1]["outcome"], "limit_reached")

    def test_a_new_gateway_for_the_same_build_starts_at_the_used_count(self):
        settings = self.services(limit={"calls": 2})
        proc, urls, _record = self.start(settings=settings, run_id="run-1")
        call(urls["model"], "GET", "/v1/noid")
        call(urls["model"], "GET", "/v1/noid")
        self.gw.stop(proc)
        _proc2, urls2, _record2 = self.start(settings=settings, run_id="run-2")
        self.assertEqual(call(urls2["model"], "GET", "/v1/noid")[0], 429)
        self.assertEqual(len(self.upstream.requests), 2)

    def test_parallel_calls_through_two_gateways_never_go_over(self):
        """Twelve calls at once through two gateways with limit 5: exactly 5 reach the upstream."""
        settings = self.services(limit={"calls": 5})
        _pa, urls_a, _ra = self.start(settings=settings, run_id="run-a")
        _pb, urls_b, _rb = self.start(settings=settings, run_id="run-b")
        statuses = []
        lock = threading.Lock()

        def one(url):
            status = call(url, "GET", "/v1/noid")[0]
            with lock:
                statuses.append(status)

        threads = [threading.Thread(target=one, args=(urls_a["model"] if i % 2 else urls_b["model"],))
                   for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(statuses), [200] * 5 + [429] * 7)
        self.assertEqual(len(self.upstream.requests), 5)

    def test_calls_that_never_reach_the_upstream_do_not_count(self):
        settings = self.services(limit={"calls": 1})
        _p1, urls, _r1 = self.start(mode="unavailable", settings=settings, run_id="run-off")
        for _ in range(3):
            self.assertEqual(call(urls["model"], "GET", "/v1/noid")[0], 503)
        _p2, urls2, _r2 = self.start(settings=settings, run_id="run-on")
        self.assertEqual(call(urls2["model"], "GET", "/v1/noid")[0], 200)
        self.assertEqual(call(urls2["model"], "GET", "/v1/noid")[0], 429)

    def test_the_limit_given_at_start_overrides_the_settings(self):
        """The limit the owner set at plan approval (passed to start) wins over the settings file."""
        _proc, urls, _record = self.start(settings=self.services(limit={"calls": 40}), limits={"model": 1})
        self.assertEqual(call(urls["model"], "GET", "/v1/noid")[0], 200)
        self.assertEqual(call(urls["model"], "GET", "/v1/noid")[0], 429)

    def test_a_token_limit_counts_the_usage_the_provider_reports(self):
        """Each chat call reports 19 tokens; with a 30 token limit the third call is refused."""
        _proc, urls, record = self.start(settings=self.services(limit={"calls": 40, "tokens": 30}))
        self.assertEqual(call(urls["model"], "POST", "/v1/chat/completions", [], {})[0], 200)
        self.assertEqual(call(urls["model"], "POST", "/v1/chat/completions", [], {})[0], 200)
        self.assertEqual(call(urls["model"], "POST", "/v1/chat/completions", [], {})[0], 429)
        self.assertEqual(len(self.upstream.requests), 2)
        self.assertEqual(read_lines(record)[-1]["limit"]["tokens_used"], 38)
        self.assert_key_absent_from_files()


if __name__ == "__main__":
    unittest.main()
