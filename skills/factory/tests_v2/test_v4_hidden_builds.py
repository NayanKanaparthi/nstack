"""Hiding old test builds from the dashboard: `factory hide` and `factory unhide` (display only).

The owner said yes to hiding his old test builds. Nothing is deleted: the commands write one list,
"hidden_builds", in the machine settings file (<Factory home>/config.json) and never touch a build folder or
its record. The build list leaves hidden builds out behind one line, a hidden build still opens by its link,
and `factory status` and the board data say a build is hidden.

Every test runs the real command in a real Factory home under /tmp.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3
from tests_v2.test_v4_older_builds import NOW, make_old_abandoned, make_old_finished

import factorylib as lib  # noqa: E402


def _tree(folder):
    """Every file under a folder with its bytes' fingerprint (to prove nothing changed)."""
    out = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file():
            out[str(path.relative_to(folder))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class HiddenBuildsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-hide-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"
        (self.home / "runs").mkdir(parents=True)
        self.finished = make_old_finished(self.home)
        self.abandoned = make_old_abandoned(self.home)
        self.config = self.home / "config.json"
        self.config.write_text(json.dumps({"roles": {"maker": {"runner": "claude", "model": "opus-5-5"}},
                                           "notify": {"channels": ["desktop"]}}, indent=2) + "\n")
        self.env = dict(os.environ)
        self.env.update({"FACTORY_HOME": str(self.home), "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_NOW": NOW})
        self.env.pop("FACTORY_BUILD", None)

    def tearDown(self):
        self._tmp.cleanup()

    def factory(self, *argv):
        return subprocess.run([sys.executable, str(v3.FACTORY)] + list(argv), cwd=str(self._tmp.name),
                              env=self.env, capture_output=True, text=True, timeout=60)

    def settings(self):
        return json.loads(self.config.read_text())

    def test_hide_writes_the_list_and_touches_no_build(self):
        before = _tree(self.home / "runs")
        result = self.factory("hide", "factory/old-finished")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "factory/old-finished is hidden from the build list. Nothing was "
                                        "deleted. To show it again: factory unhide factory/old-finished\n")
        settings = self.settings()
        self.assertEqual(settings["hidden_builds"], ["factory/old-finished"])
        # the owner's other settings are kept as they were
        self.assertEqual(settings["roles"], {"maker": {"runner": "claude", "model": "opus-5-5"}})
        self.assertEqual(settings["notify"], {"channels": ["desktop"]})
        self.assertEqual(_tree(self.home / "runs"), before, "a build folder or record changed")
        self.assertFalse((self.home / "anchors").exists())
        # a second hide changes nothing
        again = self.factory("hide", "factory/old-finished")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(again.stdout, "factory/old-finished was already hidden.\n")
        self.assertEqual(self.settings()["hidden_builds"], ["factory/old-finished"])

    def test_unhide_takes_it_off_the_list(self):
        self.assertEqual(self.factory("hide", "factory/old-finished").returncode, 0)
        self.assertEqual(self.factory("hide", "demo/old-abandoned").returncode, 0)
        before = _tree(self.home / "runs")
        result = self.factory("unhide", "factory/old-finished")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "factory/old-finished shows in the build list again.\n")
        self.assertEqual(self.settings()["hidden_builds"], ["demo/old-abandoned"])
        self.assertEqual(_tree(self.home / "runs"), before)
        again = self.factory("unhide", "factory/old-finished")
        self.assertEqual(again.returncode, 0)
        self.assertEqual(again.stdout, "factory/old-finished was not hidden.\n")

    def test_a_build_that_does_not_exist_is_refused_and_nothing_is_written(self):
        before = self.config.read_bytes()
        for argv in (("hide", "factory/no-such-build"), ("hide", "not-a-build-name"), ("hide", "../x/y"),
                     ("hide",)):
            with self.subTest(argv=argv):
                result = self.factory(*argv)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.config.read_bytes(), before)

    def test_a_settings_file_that_is_not_valid_json_is_never_overwritten(self):
        self.config.write_text("{ not json")
        result = self.factory("hide", "factory/old-finished")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("config.json", result.stderr)
        self.assertEqual(self.config.read_text(), "{ not json")

    def test_hide_without_a_settings_file_makes_one(self):
        self.config.unlink()
        result = self.factory("hide", "demo/old-abandoned")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.settings(), {"hidden_builds": ["demo/old-abandoned"]})

    def test_the_build_list_board_and_status_mark_a_hidden_build(self):
        self.assertEqual(self.factory("hide", "factory/old-finished").returncode, 0)
        builds = {"%s/%s" % (b["project"], b["id"]): b for b in lib.list_builds(self.home, NOW)}
        self.assertTrue(builds["factory/old-finished"]["hidden"])
        self.assertFalse(builds["demo/old-abandoned"]["hidden"])
        self.assertTrue(lib.board(self.finished, NOW)["build"]["hidden"])
        self.assertFalse(lib.board(self.abandoned, NOW)["build"]["hidden"])
        listing = self.factory("status", "--all")
        self.assertEqual(listing.returncode, 0, listing.stdout + listing.stderr)
        line = [row for row in listing.stdout.splitlines() if row.startswith("factory/old-finished")][0]
        self.assertTrue(line.endswith("   hidden from the build list"), line)
        other = [row for row in listing.stdout.splitlines() if row.startswith("demo/old-abandoned")][0]
        self.assertNotIn("hidden", other)
        single = self.factory("status", "--build", "factory/old-finished", "--json")
        self.assertEqual(single.returncode, 0, single.stdout + single.stderr)
        self.assertTrue(json.loads(single.stdout)["build"]["hidden"])
        text = self.factory("status", "--build", "factory/old-finished")
        self.assertIn("Hidden from the build list", text.stdout.splitlines()[0])

    def test_the_dashboard_still_opens_a_hidden_build_and_never_picks_it_first(self):
        sys.path.insert(0, str(v3.KIT_DIR / "dashboard"))
        writes = sys.dont_write_bytecode
        sys.dont_write_bytecode = True  # no cache file next to the dashboard (T-DB-30 scans that folder)
        try:
            import server  # noqa: E402
        finally:
            sys.dont_write_bytecode = writes
            sys.path.remove(str(v3.KIT_DIR / "dashboard"))
        self.assertEqual(self.factory("hide", "factory/old-finished").returncode, 0)
        status, payload = server._payload(lib, self.home, None)
        self.assertEqual(status, 200)
        self.assertEqual(payload["selected"], "demo/old-abandoned")
        status, payload = server._payload(lib, self.home, "factory/old-finished")
        self.assertEqual(status, 200)
        self.assertEqual(payload["selected"], "factory/old-finished")
        self.assertTrue(payload["board"]["build"]["hidden"])

    def test_the_settings_file_accepts_the_list(self):
        self.config.write_text(json.dumps({"hidden_builds": ["factory/old-finished"]}))
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(self.home)}):
            _cfg, _from, warnings = lib.load_config_full(self._tmp.name)
            self.assertEqual(warnings, [])
            self.assertEqual(lib.hidden_builds(self.home), {"factory/old-finished"})
            self.config.write_text(json.dumps({"hidden_builds": "factory/old-finished"}))
            with self.assertRaises(lib.ConfigError):
                lib.load_config_full(self._tmp.name)


if __name__ == "__main__":
    unittest.main()
