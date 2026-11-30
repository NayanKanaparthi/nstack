"""The gateway verifies the upstream's certificate. A real local TLS server with a self-signed
certificate made by the openssl command (see v3_gateway_upstream.py); the gateway must refuse it,
and must accept it only when the owner names that certificate as trusted.
"""

import tempfile
import unittest

from tests_v2.v3_gateway_upstream import GatewayCase, Upstream, call, make_self_signed, read_lines


class Tls(GatewayCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(prefix="fx-a2-tls-")
        self.addCleanup(folder.cleanup)
        made = make_self_signed(folder.name)
        if not made:
            self.skipTest("the openssl command is not available to make a self-signed certificate")
        self.cert, cert_key = made
        self.tls = Upstream(certfile=str(self.cert), keyfile=str(cert_key))
        self.addCleanup(self.tls.stop)

    def test_a_self_signed_upstream_is_refused(self):
        """The certificate cannot be verified: 502 to the client, nothing reaches the server, the
        record says the secure connection was refused, and the key went nowhere."""
        settings = self.services(upstream=self.tls.url)
        _proc, urls, record = self.start(settings=settings)
        status, _headers, data = call(urls["model"], "POST", "/v1/chat/completions", [], {})
        self.assertEqual(status, 502)
        self.assertTrue(data)
        self.assertEqual(self.tls.requests, [])
        line = read_lines(record)[-1]
        self.assertEqual(line["outcome"], "upstream_error")
        self.assertTrue(line["tls_refused"])
        self.assertTrue(line["couldnt_tell"])
        self.assertIn("certificate", line["note"].lower())
        self.assert_key_absent_from_files()

    def test_the_same_upstream_works_when_the_owner_trusts_its_certificate(self):
        """With ca_file naming that certificate the call goes through: the refusal above was the
        certificate check, not broken plumbing."""
        settings = self.services(upstream=self.tls.url, ca_file=str(self.cert))
        _proc, urls, record = self.start(settings=settings)
        status, _headers, _data = call(urls["model"], "POST", "/v1/chat/completions", [], {})
        self.assertEqual(status, 200)
        self.assertEqual(len(self.tls.requests), 1)
        self.assertEqual([v for n, v in self.tls.headers_of(0) if n == "authorization"], ["Bearer " + self.key])
        self.assertEqual(read_lines(record)[-1]["request_id"], self.tls.ids[0])


if __name__ == "__main__":
    unittest.main()
