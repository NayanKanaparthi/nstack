"""D7.3 the example needs only Claude, and a missing optional tool is a note, never a numbered problem."""

import json
import re
import unittest

from tests_v2.test_d7_effort import D7Case, EXAMPLE, KIT_DIR


class OptionalVendors(D7Case):
    def preflight(self):
        return self.factory("preflight", "--no-notify-test", "--skip", "sleep", "--skip", "tools")

    def test_D7_3_example_requires_only_claude(self):
        """D7.3 vendors.required is just claude; codex, opencode, ollama and cursor are optional."""
        vendors = json.loads(EXAMPLE.read_text())["vendors"]
        self.assertEqual(vendors["required"], ["claude"])
        self.assertEqual(sorted(vendors["optional"]), ["codex", "cursor", "ollama", "opencode"])

    def test_D7_3_only_claude_names_each_role_and_the_tool_it_needs(self):
        """D7.3 with only claude installed, preflight says which role needs which tool; optional tools are notes."""
        self.init()
        result = self.preflight()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        out = result.stdout
        numbered = re.findall(r"(?m)^\d+\. (\S+):", out)
        self.assertTrue(numbered, out)
        self.assertEqual([n for n in numbered if not n.startswith("role:")], [], out)
        self.assertIn("role:test-writer", numbered)
        self.assertRegex(out, r"FAIL\s+role:test-writer\s+.*this role needs codex or opencode or ollama")
        self.assertIn("Not ready: %d problem" % len(numbered), out)
        notes = out.split("Notes (not problems; nothing here stops a build):", 1)
        self.assertEqual(len(notes), 2, out)
        self.assertIn("- vendor:cursor:", notes[1])
        self.assertNotRegex(out, r"FAIL\s+vendor:")
        self.assertNotRegex(out, r"FAIL\s+model:(codex|opencode|ollama):")

    def test_D7_3_missing_optional_tools_alone_leave_preflight_ready(self):
        """D7.3 roles that all use claude: the missing optional tools are notes and preflight is Ready."""
        config = self.init()
        config["roles"] = {role: entry for role, entry in config["roles"].items()
                           if role in ("planner", "maker", "checker", "summaries")}
        config["roles"]["summaries"] = {"runner": "claude", "model": "claude-haiku-5-5", "effort": "low"}
        self.write(config)
        result = self.preflight()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ready.", result.stdout)
        self.assertNotRegex(result.stdout, r"(?m)^\d+\. ")
        self.assertRegex(result.stdout, r"WARN\s+vendor:opencode\s+optional, not available")
        self.assertIn("- vendor:cursor:", result.stdout)

    def test_D7_3_reference_has_the_no_opencode_recipe(self):
        """D7.3 REFERENCE "Set up your models" says what to do without OpenCode."""
        text = (KIT_DIR / "REFERENCE.md").read_text()
        section = text.split("## Set up your models", 1)[1].split("\n## ", 1)[0]
        self.assertIn("If you do not have OpenCode: remove it from vendors, and replace the opencode entries "
                      "in roles and fallbacks with a model you have.", section)


if __name__ == "__main__":
    unittest.main()
