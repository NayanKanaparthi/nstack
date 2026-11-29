"""D5: example settings that work out of the box, plain preflight errors, quiet summary calls, next steps."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
EXAMPLES = (KIT_DIR / "factory.example.json", KIT_DIR / "machine.example.json")
PYTHON = "/usr/bin/python3"
REAL_CLAUDE_IDS = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")


class SettingsCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-d5-settings-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "toy"
        for folder in (self.home, self.state, self.project):
            folder.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state),
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true"})
        self.env.pop("FACTORY_BUILD", None)

    def tearDown(self):
        self._temporary.cleanup()

    def factory(self, *args, env=None):
        merged = dict(self.env)
        merged.update(env or {})
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=merged,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def init(self):
        result = self.factory("init")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, json.loads((self.project / "factory.json").read_text())


def claude_models(config):
    names = []
    for role in (config.get("roles") or {}).values():
        for entry in [role] + list(role.get("fallback") or []):
            if entry.get("runner") == "claude":
                names.append(entry.get("model"))
    names += [m["name"] for m in config.get("models") or [] if m.get("runner") == "claude"]
    return names


class ExampleSettingsTests(SettingsCase):
    def test_D5_4_init_writes_claude_model_ids_the_claude_tool_accepts(self):
        """D5.4 every Claude model in the example settings and in what init writes is a real id."""
        for path in EXAMPLES:
            with self.subTest(path=path.name):
                names = claude_models(json.loads(path.read_text()))
                self.assertTrue(names)
                self.assertEqual([n for n in names if n not in REAL_CLAUDE_IDS], [])
        _result, written = self.init()
        names = claude_models(written)
        self.assertTrue(names)
        self.assertEqual([n for n in names if n not in REAL_CLAUDE_IDS], [])
        roles = self.factory("roles", "check")
        self.assertEqual(roles.returncode, 0, roles.stdout + roles.stderr)

    def test_D5_5_example_runners_let_builders_edit_files_but_text_only_stays_closed(self):
        """D5.5 claude cmd accepts edits, codex cmd writes in the workspace, text-only commands do not."""
        _result, config = self.init()
        claude = config["runners"]["claude"]
        codex = config["runners"]["codex"]
        self.assertIn("--permission-mode", claude["cmd"])
        self.assertEqual(claude["cmd"][claude["cmd"].index("--permission-mode") + 1], "acceptEdits")
        self.assertNotIn("--permission-mode", claude["text_only_cmd"])
        self.assertIn("-s", codex["cmd"])
        self.assertEqual(codex["cmd"][codex["cmd"].index("-s") + 1], "workspace-write")
        self.assertEqual(codex["cmd"][-1], "-")
        self.assertNotIn("workspace-write", codex["text_only_cmd"])

    def test_D5_4_preflight_shows_the_tools_own_first_error_line(self):
        """D5.4 an unexpected preflight answer shows the tool's own first line, redacted and short."""
        self.init()
        fake = self.tmp / "claude"
        long_tail = "x" * 400
        fake.write_text("#!/bin/sh\n"
                        "echo \"Claude Code does not know the model fable-5-2. key sk-ant-abcdefghijklmnopqrstuvwx "
                        "%s\" >&2\necho second line >&2\nexit 1\n" % long_tail)
        fake.chmod(0o755)
        result = self.factory("preflight", "--only", "model:claude:claude-fable-5-2", "--no-notify-test",
                              env={"FACTORY_CLAUDE_BIN": str(fake)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('unexpected answer (claude said: "Claude Code does not know the model fable-5-2.', result.stdout)
        self.assertNotIn("sk-ant-abcdefghijklmnopqrstuvwx", result.stdout)
        self.assertNotIn("second line", result.stdout)
        self.assertNotIn("x" * 250, result.stdout)


class SummaryCallTests(SettingsCase):
    def write_build(self):
        build = self.state / "runs" / "toy" / "d5"
        build.mkdir(parents=True)
        (build / "build.json").write_text(json.dumps({"project": "toy", "id": "d5", "title": "Summaries",
                                                      "repo": str(self.project)}))
        (build / "expected.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [
            {"call": "A.maker.1", "node": "A", "role": "maker", "try": 1},
            {"call": "A.checker.1", "node": "A", "role": "checker", "try": 1}]))
        lines = []
        for index, (call, actor, node) in enumerate([
                ("A.builder.1", "maker", "A"), ("A.checker.1", "checker", "A"),
                ("plain.s001.1", "summaries", None), ("plain.s001.1", "summaries", None),
                ("plain.s002.1", "summaries", None)], 1):
            row = {"span_id": "s%03d" % index, "ts": "2026-11-29T12:00:00Z", "kind": "agent_call",
                   "actor": actor, "call": call, "status": "done", "start": "2026-11-29T11:59:00Z",
                   "end": "2026-11-29T12:00:00Z", "duration_s": 60}
            if node:
                row.update({"node": node, "node_label": "Shout helper"})
            lines.append(row)
        (build / "trace.jsonl").write_text("".join(json.dumps(row) + "\n" for row in lines))
        return {"FACTORY_BUILD": "toy/d5"}

    def test_D5_7_summary_writer_calls_are_not_unplanned_in_conform_or_check(self):
        """D5.7 the kit's own plain.* summaries calls do not make conform or check report a gap."""
        self.init()
        env = self.write_build()
        conform = self.factory("conform", "--json", env=env)
        self.assertEqual(conform.returncode, 0, conform.stdout + conform.stderr)
        report = json.loads(conform.stdout)
        self.assertEqual(report["unplanned"], [])
        self.assertTrue(report["ok"])
        check = self.factory("check", env=env)
        self.assertNotIn("Logged but not planned", check.stdout)
        self.assertNotIn("Duplicate entry", check.stdout)
        self.assertIn("unplanned 0, duplicate 0", check.stdout)


class NextLineTests(SettingsCase):
    def test_D5_8_init_and_new_say_what_to_do_next(self):
        """D5.8 init and new each print one plain line that says what to do next."""
        result, _config = self.init()
        self.assertIn("Next: open factory.json and set tests.fast.cmd, then run factory preflight.",
                      result.stdout)
        made = self.factory("new", "shout", "--title", "Shout")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.assertEqual(made.stdout.strip(), str(self.state / "runs" / "toy" / "shout"))
        self.assertIn("Next: run factory drive, or ask Claude to run the build. Watch it with factory dashboard.",
                      made.stderr)


if __name__ == "__main__":
    unittest.main()
