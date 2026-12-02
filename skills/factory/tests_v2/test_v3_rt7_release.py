"""Red team 7, C4: release commands run outside Factory's sandbox with the owner's keys, so only the owner's machine
settings file defines them, and the owner must ask for each run with --owner-unsandboxed.

A real project folder in /tmp with a project factory.json that names a release command (the attack: anyone who can
change the project file, an agent included, names a command), and the real `factory preflight --release` and
`factory step` commands. On the code before the fix, the project's command ran with the owner's authority.
"""

import json
import os
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3


class ReleaseCase(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt7rel-")
        self.root = Path(os.path.realpath(self._tmp.name))
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "proj"
        self.project.mkdir()
        self.marker = self.root / "release-ran"
        self.env = v3.base_env(self.state)
        self.write_project({"release": {"preflight": [self.entry("login")], "smoke": [self.entry("ping")]}})

    def tearDown(self):
        self._tmp.cleanup()

    def entry(self, name):
        return {"name": name, "cmd": "printf ran > %s" % self.marker, "timeout_s": 20}

    def write_project(self, extra):
        value = {"project": "toy", "vendors": {"required": [], "optional": []}, "notify": {"channels": []}}
        value.update(extra)
        (self.project / "factory.json").write_text(json.dumps(value))

    def write_machine(self, release):
        (self.state / "config.json").write_text(json.dumps({"release": release}))

    def factory(self, *args):
        return v3.factory(self.project, self.env, *args)

    def preflight(self, *extra):
        return self.factory("preflight", "--release", "--only", "release", "--no-notify-test", *extra)


class ProjectReleaseCommandsNeverRun(ReleaseCase):
    def test_preflight_release_never_runs_a_command_from_the_project_file(self):
        done = self.preflight()
        self.assertFalse(self.marker.exists(), "a release login check from the project's factory.json ran")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("--owner-unsandboxed", done.stderr)
        asked = self.preflight("--owner-unsandboxed")
        self.assertFalse(self.marker.exists(), "a release login check from the project's factory.json ran")
        self.assertIn('"release" was ignored', asked.stderr)
        self.assertIn("machine settings file", asked.stderr)
        self.assertIn("no release checks configured", asked.stdout)

    def test_a_release_step_from_the_project_file_never_runs(self):
        v3.make_build(self.state, self.project)
        done = self.factory("step", "release.smoke.ping", "--owner-unsandboxed")
        self.assertFalse(self.marker.exists(), "a release step from the project's factory.json ran")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('"release" was ignored', done.stderr)

    def test_a_project_release_block_does_not_stop_the_project_settings_loading(self):
        self.write_project({"release": {"steps": [{"name": "x", "cmd": "true", "timeout_s": 0}]}})
        done = self.factory("preflight", "--only", "config", "--no-notify-test")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('"release" was ignored', done.stdout)


class MachineReleaseCommands(ReleaseCase):
    def test_control_the_owners_machine_release_check_runs_only_with_the_owners_flag(self):
        self.write_project({})
        self.write_machine({str(self.project): {"preflight": [self.entry("login")]}})
        refused = self.preflight()
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertFalse(self.marker.exists())
        done = self.preflight("--owner-unsandboxed")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"PASS\s+release:login")
        self.assertTrue(self.marker.exists())

    def test_control_the_owners_machine_release_step_runs_with_the_owners_flag(self):
        self.write_machine({str(self.project): {"smoke": [self.entry("ping")]}})
        build = v3.make_build(self.state, self.project)
        refused = self.factory("step", "release.smoke.ping")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertFalse(self.marker.exists())
        done = self.factory("step", "release.smoke.ping", "--owner-unsandboxed")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(self.marker.exists())
        start = [line for line in v3.record_lines(build) if line.get("step") == "release.smoke.ping"
                 and line.get("status") == "running"][-1]
        self.assertEqual(start.get("unsafe"), "owner-run")

    def test_release_commands_for_another_folder_do_not_apply_here(self):
        self.write_project({})
        other = self.root / "other"
        other.mkdir()
        self.write_machine({str(other): {"preflight": [self.entry("login")]}})
        done = self.preflight("--owner-unsandboxed")
        self.assertFalse(self.marker.exists())
        self.assertIn("no release checks configured", done.stdout)

    def test_a_machine_release_command_without_a_time_limit_is_refused(self):
        self.write_project({})
        self.write_machine({str(self.project): {"steps": [{"name": "x", "cmd": "true", "timeout_s": 0}]}})
        done = self.factory("preflight", "--only", "config", "--no-notify-test")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("config.json", done.stderr)
        self.assertIn("timeout_s", done.stderr)
        self.write_machine({"relative/folder": {"steps": []}})
        done = self.factory("preflight", "--only", "config", "--no-notify-test")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("full path", done.stderr)


if __name__ == "__main__":
    unittest.main()
