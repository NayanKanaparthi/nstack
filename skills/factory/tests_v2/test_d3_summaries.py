"""Every try gets a plain summary while the build runs.

The owner saw "No plain summary has been written for this step yet" on every try of a finished
build: the summary writer existed (`factory plain`) but the engine never started it. These tests
pin that the driver asks for summaries after each finished try and once more at the end, and that
the real hook starts `factory plain` in the background only when a summaries role is set.
"""

import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR.parent))

from tests_v2.test_e4_drive import E4Case, FakeDriveHooks  # noqa: E402


class SummaryHooks(FakeDriveHooks):
    def __init__(self, *args, **kwargs):
        FakeDriveHooks.__init__(self, *args, **kwargs)
        self.summary_calls = []

    def write_summaries(self, final=False):
        self.summary_calls.append(final)
        if len(self.summary_calls) == 1:
            raise RuntimeError("a broken summary writer must not stop the build")


class DriverAsksForSummaries(E4Case):
    def test_driver_asks_after_each_try_and_at_the_end(self):
        hooks = SummaryHooks(self.tmp)
        result = self.execute(hooks)
        self.assertEqual(result["exit_code"], 0, result["message"])
        tries = [c for c in hooks.summary_calls if c is False]
        self.assertGreaterEqual(len(tries), 2)  # one per finished try of A and B
        self.assertEqual(hooks.summary_calls[-1], True)  # the final sweep


def _real_hooks():
    spec = importlib.util.spec_from_file_location("factory_d3_workspace", str(KIT_DIR / "scripts" / "workspace.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(KIT_DIR / "scripts"))
    spec.loader.exec_module(mod)
    return mod


class RealHookStartsPlain(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-d3-")
        self.tmp = Path(self._tmp.name)
        self.mod = _real_hooks()
        self.old = os.environ.get("FACTORY_HOME")
        os.environ["FACTORY_HOME"] = str(self.tmp / "home")

    def tearDown(self):
        if self.old is None:
            os.environ.pop("FACTORY_HOME", None)
        else:
            os.environ["FACTORY_HOME"] = self.old
        self._tmp.cleanup()

    def hooks(self, cfg):
        build = type("B", (), {"project": "toy", "id": "b"})()
        spec = {"repo": str(self.tmp), "build_dir": str(self.tmp / "build")}
        return self.mod.RealHooks(spec, build, cfg)

    def test_no_summaries_role_means_nothing_starts(self):
        self.assertIsNone(self.hooks({"roles": {"maker": {"runner": "claude"}}}).write_summaries())
        self.assertFalse((self.tmp / "build" / "messages" / "plain-summaries.log").exists())

    def test_role_set_starts_factory_plain_once_at_a_time(self):
        hooks = self.hooks({"roles": {"summaries": {"runner": "ollama", "model": "m"}}})
        first = hooks.write_summaries()
        second = hooks.write_summaries()
        self.assertIsNotNone(first)
        self.assertIs(first, second)  # still running: no second copy
        first.wait(timeout=60)
        self.assertIn("plain", " ".join(first.args))
        self.assertIn("toy/b", first.args)
        self.assertTrue((self.tmp / "build" / "messages" / "plain-summaries.log").exists())


if __name__ == "__main__":
    unittest.main()


class SummaryRunnerCommand(unittest.TestCase):
    """The summary writer uses the same runner command the engine uses (a wrapper script here)."""

    def test_wrapper_runner_is_used_text_only(self):
        sys.path.insert(0, str(KIT_DIR / "scripts"))
        spec = importlib.util.spec_from_file_location("factory_d3_agents", str(KIT_DIR / "scripts" / "agents.py"))
        agents = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agents)
        with tempfile.TemporaryDirectory(prefix="factory-d3-runner-") as tmp:
            wrapper = Path(tmp) / "claude-agent.sh"
            wrapper.write_text("#!/bin/sh\nexit 0\n")
            wrapper.chmod(0o755)
            cfg = {"runners": {"claude-agent": {"cmd": [str(wrapper), "{model}", "{effort}"]}}}
            argv, as_arg = agents._summary_argv(cfg, {"runner": "claude-agent", "model": "small", "effort": "low"})
        self.assertEqual(argv, [str(wrapper), "small", "low", "--tools", ""])
        self.assertFalse(as_arg)  # the prompt goes on standard input
