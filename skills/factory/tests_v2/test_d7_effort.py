"""D7.1 every role the engine starts has an effort, and roles check and preflight say so when one is missing.

A newcomer followed the example settings exactly: roles check said ok and preflight said every role
works, then the driver stopped at once because the test writer had no effort.
"""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
EXAMPLE = KIT_DIR / "factory.example.json"
PYTHON = "/usr/bin/python3"


def ready_blocks():
    """The JSON blocks under "Set up your models" in REFERENCE.md."""
    text = (KIT_DIR / "REFERENCE.md").read_text()
    section = text.split("## Set up your models", 1)[1].split("\n## ", 1)[0]
    return [json.loads(body) for body in re.findall(r"```json\n(.*?)\n```", section, re.S)]


class D7Case(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-d7-effort-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "toy"
        self.bin = self.tmp / "bin"
        for folder in (self.home, self.state, self.project, self.bin):
            folder.mkdir(parents=True)
        claude = self.bin / "claude"
        claude.write_text("#!/bin/sh\necho OK\n")
        claude.chmod(0o755)
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state),
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                         "PATH": "%s:/usr/bin:/bin" % self.bin,
                         "FACTORY_OLLAMA_URL": "http://127.0.0.1:9"})
        for name in ("FACTORY_BUILD", "FACTORY_CODEX_BIN", "FACTORY_OPENCODE_BIN", "FACTORY_CURSOR_BIN",
                     "FACTORY_OLLAMA_BIN"):
            self.env.pop(name, None)
        self.env["FACTORY_CLAUDE_BIN"] = str(claude)

    def tearDown(self):
        self._temporary.cleanup()

    def factory(self, *args):
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)

    def init(self):
        made = self.factory("init")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        return json.loads((self.project / "factory.json").read_text())

    def write(self, config):
        (self.project / "factory.json").write_text(json.dumps(config, indent=2) + "\n")


class EffortEverywhere(D7Case):
    def test_D7_1_example_and_ready_blocks_give_every_role_an_effort(self):
        """D7.1 factory.example.json and the ready-made REFERENCE blocks give every role an effort."""
        example = json.loads(EXAMPLE.read_text())
        self.assertEqual([r for r, e in example["roles"].items() if not str(e.get("effort") or "").strip()], [])
        blocks = ready_blocks()
        self.assertGreaterEqual(len(blocks), 2)
        for block in blocks:
            missing = [r for r, e in block["roles"].items() if not str(e.get("effort") or "").strip()]
            self.assertEqual(missing, [], block["roles"])

    def test_D7_1_roles_check_refuses_a_launched_role_without_effort(self):
        """D7.1 roles check refuses a role the engine starts that has no effort, in plain words."""
        config = self.init()
        ok = self.factory("roles", "check")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        config["roles"]["test-writer"].pop("effort")
        self.write(config)
        refused = self.factory("roles", "check")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('roles.test-writer.effort is missing (for example "medium")', refused.stderr)
        self.assertNotIn("roles check: ok", refused.stdout)
        config["roles"]["test-writer"]["effort"] = "   "
        self.write(config)
        blank = self.factory("roles", "check")
        self.assertEqual(blank.returncode, 2)
        self.assertIn('roles.test-writer.effort is missing (for example "medium")', blank.stderr)

    def test_D7_1_preflight_agrees_with_roles_check(self):
        """D7.1 preflight fails the role line of a role without effort, even when its model answers."""
        config = self.init()
        config["roles"]["maker"].pop("effort")
        self.write(config)
        result = self.factory("preflight", "--only", "role:maker", "--no-notify-test")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"FAIL\s+role:maker\s+.*roles\.maker\.effort is missing")
        self.assertRegex(result.stdout, r'(?m)^1\. role:maker: add "effort": "medium" to roles\.maker')
        config["roles"]["maker"]["effort"] = "high"
        self.write(config)
        fixed = self.factory("preflight", "--only", "role:maker", "--no-notify-test")
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        self.assertRegex(fixed.stdout, r"PASS\s+role:maker")


if __name__ == "__main__":
    unittest.main()
