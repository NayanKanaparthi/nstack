"""The `services` settings and `factory services check`, run as the real command on real settings
files. The connection test reaches a real local upstream (see v3_gateway_upstream.py).

Attacks covered: key leaks through the settings (a key typed into factory.json, a key file inside the
project, a key sent in clear text to another computer), gateway bypass made visible (services that
cannot be routed are listed as "not routed").
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests_v2.v3_gateway_upstream import FACTORY, KEY_ENV, SCRIPTS, Upstream

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import factorylib as lib  # noqa: E402


class ServicesSettings(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-a2-settings-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "project"
        self.project.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.key = "sk-" + "f" * 8 + os.urandom(12).hex()
        self.env = dict(os.environ, FACTORY_HOME=str(self.home), FACTORY_OSASCRIPT_BIN="/usr/bin/true")
        self.env[KEY_ENV] = self.key
        self.env.pop("FACTORY_BUILD", None)

    def model(self, **extra):
        entry = {"upstream": "https://api.example.com/v1", "base_url_env": "MODEL_BASE_URL",
                 "key": {"from_env": KEY_ENV}, "key_header": "authorization", "key_prefix": "Bearer ",
                 "request_id_header": "x-request-id", "usage": "openai", "limit": {"calls": 40}}
        entry.update(extra)
        return entry

    def write(self, services):
        (self.project / "factory.json").write_text(json.dumps({"project": "demo", "services": services}))

    def load(self):
        old = os.environ.get("FACTORY_HOME")
        os.environ["FACTORY_HOME"] = str(self.home)
        try:
            return lib.load_config_full(self.project)
        finally:
            if old is None:
                os.environ.pop("FACTORY_HOME", None)
            else:
                os.environ["FACTORY_HOME"] = old

    def refused(self, services, words):
        self.write(services)
        with self.assertRaises(lib.ConfigError) as caught:
            self.load()
        text = str(caught.exception)
        for word in words:
            self.assertIn(word, text)
        return text

    def factory(self, *args):
        return subprocess.run([sys.executable, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def test_valid_services_load_without_warnings(self):
        self.write({"model": self.model(), "search": {"upstream": "https://search.example.com",
                                                     "base_url_env": "SEARCH_URL", "limit": {"calls": 5}}})
        cfg, _sources, warnings = self.load()
        self.assertEqual(cfg["services"]["model"]["limit"], {"calls": 40})
        self.assertEqual([w for w in warnings if "services" in w], [])

    def test_a_key_typed_into_the_settings_is_refused_and_not_repeated(self):
        text = self.refused({"model": self.model(key=self.key)}, ['"services.model.key"'])
        self.assertNotIn(self.key, text)
        text = self.refused({"model": self.model(key={"value": self.key})}, ['"services.model.key"'])
        self.assertNotIn(self.key, text)
        text = self.refused({"model": self.model(api_key=self.key)}, ['"services.model.api_key"'])
        self.assertNotIn(self.key, text)

    def test_a_key_file_inside_the_project_is_refused(self):
        inside = self.project / "secrets" / "model.key"
        self.refused({"model": self.model(key={"from_file": str(inside)})}, ["outside the project"])
        self.refused({"model": self.model(key={"from_file": "secrets/model.key"})}, ["outside the project"])
        outside = self.tmp / "owner" / "model.key"
        self.write({"model": self.model(key={"from_file": str(outside)})})
        self.load()

    def test_clear_text_to_another_computer_is_refused(self):
        self.refused({"model": self.model(upstream="http://api.example.com")}, ["https"])
        self.write({"model": self.model(upstream="http://127.0.0.1:9")})
        self.load()

    def test_bad_fields_are_refused(self):
        self.refused({"model": self.model(base_url_env="model url")}, ['"services.model.base_url_env"'])
        self.refused({"model": self.model(usage="mystery")}, ['"services.model.usage"'])
        self.refused({"model": self.model(limit={"calls": 0})}, ['"services.model.limit.calls"'])
        self.refused({"model": self.model(limit={"calls": 2, "money": 3})}, ['"services.model.limit.money"'])
        self.refused({"model": self.model(key={"from_env": "A", "from_file": "/x"})}, ['"services.model.key"'])
        self.refused({"model": self.model(upstream="api.example.com")}, ['"services.model.upstream"'])
        self.refused({"bad name": self.model()}, ["services"])
        self.refused({"a": self.model(), "b": self.model()}, ["MODEL_BASE_URL"])
        self.refused({"model": self.model(base_url_env=KEY_ENV)}, ['"services.model.base_url_env"'])

    def test_services_check_lists_what_cannot_be_routed(self):
        """Non-web schemes and a pinned certificate are "not routed"; the key's value is never printed."""
        self.write({"model": self.model(),
                    "warehouse": {"upstream": "postgres://db.example.com:5432/main", "limit": {"calls": 1}},
                    "files": {"upstream": "ftp://files.example.com", "limit": {"calls": 1}},
                    "bank": {"upstream": "https://bank.example.com", "base_url_env": "BANK_URL",
                             "pinned_certificate": True, "limit": {"calls": 1}}})
        result = self.factory("services", "check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        out = result.stdout
        self.assertNotIn(self.key, out + result.stderr)
        lines = {line.split(":", 1)[0]: line for line in out.splitlines() if ":" in line}
        self.assertIn("routed through the gateway", lines["model"])
        self.assertNotIn("not routed", lines["model"])
        for name in ("warehouse", "files", "bank"):
            self.assertIn("not routed", lines[name])
        self.assertIn("pinned", lines["bank"])
        self.assertIn(KEY_ENV, out)
        data = json.loads(self.factory("services", "check", "--json").stdout)
        rows = {row["service"]: row for row in data["services"]}
        self.assertTrue(rows["model"]["routed"])
        self.assertTrue(rows["model"]["key_found"])
        self.assertFalse(rows["warehouse"]["routed"])
        self.assertFalse(rows["bank"]["routed"])
        self.assertNotIn(self.key, json.dumps(data))

    def test_services_check_reports_a_missing_key(self):
        self.write({"model": self.model()})
        env = dict(self.env)
        env.pop(KEY_ENV)
        self.env = env
        result = self.factory("services", "check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not set", result.stdout)

    def test_services_check_connect_makes_a_real_connection_without_the_key(self):
        """--connect reaches the upstream for real; a closed port is reported; the key is not sent."""
        upstream = Upstream()
        self.addCleanup(upstream.stop)
        self.write({"model": self.model(upstream=upstream.url + "/v1"),
                    "gone": {"upstream": "http://127.0.0.1:9", "base_url_env": "GONE_URL", "limit": {"calls": 1}}})
        result = self.factory("services", "check", "--connect")
        lines = {line.split(":", 1)[0]: line for line in result.stdout.splitlines() if ":" in line}
        self.assertIn("reached", lines["model"], result.stdout)
        self.assertIn("could not reach", lines["gone"], result.stdout)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(upstream.requests), 1)
        self.assertEqual(upstream.requests[0]["path"], "/v1")
        self.assertNotIn(self.key, json.dumps(upstream.requests[0]["headers"]))
        self.write({"model": self.model(upstream=upstream.url)})
        result = self.factory("services", "check", "--connect")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_no_services(self):
        self.write({})
        result = self.factory("services", "check")
        self.assertEqual(result.returncode, 0)
        self.assertIn("No outside services", result.stdout)

    def test_help_lists_and_explains_the_command(self):
        listed = self.factory("--help")
        self.assertIn("  services ", listed.stdout)
        for flag in ("--help", "-h"):
            result = self.factory("services", flag)
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.stdout.startswith("usage: factory services"), result.stdout)


if __name__ == "__main__":
    unittest.main()
