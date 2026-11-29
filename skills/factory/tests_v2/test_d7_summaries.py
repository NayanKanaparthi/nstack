"""D7.4 the summary writer never blocks finish, is closed when it passes its limit, and its terminal codes go.

The newcomer's local summary model got stuck: `finish` refused with "plain.s010.1 (Summaries): still
running", and `status` printed raw terminal codes such as "the[?25l[?25h role".
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
PYTHON = "/usr/bin/python3"

if str(KIT_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(KIT_DIR / "scripts"))


def stamp(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class SummaryCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-d7-summaries-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "toy"
        self.build = self.state / "runs" / "toy" / "d7"
        for folder in (self.home, self.project, self.build / "messages"):
            folder.mkdir(parents=True)
        (self.build / "build.json").write_text(json.dumps(
            {"project": "toy", "id": "d7", "title": "Summaries", "repo": str(self.project)}) + "\n")
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state), "FACTORY_BUILD": "toy/d7",
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true"})
        self.config({})

    def tearDown(self):
        self._temporary.cleanup()

    def config(self, extra):
        config = {"project": "toy", "vendors": {"required": [], "optional": []},
                  "notify": {"channels": []}, "plain_words_ok": [],
                  "timers": {"kill_grace_s": 0.1}}
        config.update(extra)
        (self.project / "factory.json").write_text(json.dumps(config, indent=2) + "\n")

    def write_trace(self, rows):
        (self.build / "trace.jsonl").write_text("".join(json.dumps(dict({"v": 1}, **row)) + "\n" for row in rows))

    def trace(self):
        return [json.loads(x) for x in (self.build / "trace.jsonl").read_text().splitlines() if x.strip()]

    def factory(self, *args):
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def summary_call(self, span, started, **extra):
        row = {"span_id": span, "ts": stamp(started), "kind": "agent_call", "actor": "summaries",
               "status": "running", "start": stamp(started), "call": "plain.s001.%s" % span[-1],
               "runner": "ollama", "model": "local", "pid": 999999}
        row.update(extra)
        return row


class FinishIgnoresSummaries(SummaryCase):
    def test_D7_4a_a_running_summary_call_does_not_block_finish(self):
        """D7.4a finish closes the build while a summary call is still running."""
        now = time.time()
        self.write_trace([self.summary_call("s001", now - 5, limit_s=600)])
        result = self.factory("finish")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("still running", result.stdout + result.stderr)


class OverdueSummaries(SummaryCase):
    def test_D7_4b_a_summary_call_past_its_limit_is_closed_as_timed_out(self):
        """D7.4b a summary call open far past its time limit is closed as timed out; a fresh one is left."""
        now = time.time()
        self.write_trace([self.summary_call("s001", now - 3600, limit_s=60),
                          self.summary_call("s002", now - 5, limit_s=600)])
        result = self.factory("finish")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        closing = [x for x in self.trace() if x.get("span_id") == "s001" and x.get("status") != "running"]
        self.assertEqual(len(closing), 1, self.trace())
        self.assertEqual(closing[0]["status"], "failed")
        self.assertEqual(closing[0].get("exit_code"), 124)
        self.assertIn("timed out", closing[0].get("notes", ""))
        self.assertFalse([x for x in self.trace() if x.get("span_id") == "s002" and x.get("status") != "running"])

    def test_D7_4b_factory_plain_records_its_time_limit_and_sweeps_old_calls(self):
        """D7.4b each summary call carries its limit, and factory plain closes calls left open by a dead writer."""
        fake = self.tmp / "fake_summary.py"
        fake.write_text("import sys\nsys.stdin.read()\nprint('The builder finished the work.')\n")
        self.config({"roles": {"summaries": {"runner": "fakesum", "model": "local", "effort": "low"}},
                     "runners": {"fakesum": {"cmd": [PYTHON, str(fake)], "retains_data": False}}})
        now = time.time()
        self.write_trace([
            self.summary_call("s001", now - 3600),
            {"span_id": "s002", "ts": stamp(now - 60), "kind": "agent_call", "actor": "maker", "node": "A",
             "status": "running", "start": stamp(now - 60), "call": "A.maker.1"},
            {"span_id": "s002", "ts": stamp(now - 50), "kind": "agent_call", "status": "done",
             "end": stamp(now - 50), "notes": "made the files"}])
        result = self.factory("plain", "--timeout", "20")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = self.trace()
        self.assertTrue([x for x in rows if x.get("span_id") == "s001" and x.get("status") == "failed"], rows)
        started = [x for x in rows if x.get("actor") == "summaries" and x.get("status") == "running"
                   and x.get("span_id") != "s001"]
        self.assertTrue(started, rows)
        self.assertEqual(started[0].get("limit_s"), 20)


class TerminalCodes(SummaryCase):
    def test_D7_4c_terminal_codes_are_stripped_before_storing_and_showing(self):
        """D7.4c cursor codes and spinner frames in a model's output are not stored and not in the summary."""
        fake = self.tmp / "noisy_summary.py"
        fake.write_text(
            "import sys\nsys.stdin.read()\n"
            "sys.stdout.write('\\x1b[?25l\\u280b\\x1b[?25hThe[?25l[?25h builder \\x1b[1;32mfinished\\x1b[0m "
            "the work.\\r\\n')\n")
        self.config({"roles": {"summaries": {"runner": "fakesum", "model": "local", "effort": "low"}},
                     "runners": {"fakesum": {"cmd": [PYTHON, str(fake)], "retains_data": False}}})
        now = time.time()
        self.write_trace([
            {"span_id": "s001", "ts": stamp(now - 60), "kind": "agent_call", "actor": "maker", "node": "A",
             "status": "running", "start": stamp(now - 60), "call": "A.maker.1"},
            {"span_id": "s001", "ts": stamp(now - 50), "kind": "agent_call", "status": "done",
             "end": stamp(now - 50), "notes": "made the files"}])
        result = self.factory("plain", "--timeout", "20")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = self.trace()
        plain = [x for x in rows if x.get("span_id") == "s001" and x.get("plain")]
        self.assertEqual(plain[-1]["plain"], "The builder finished the work.", rows)
        self.assertEqual(plain[-1].get("plain_source"), "rewritten")
        outputs = list((self.build / "messages").glob("*.out*.md"))
        self.assertTrue(outputs)
        for path in outputs:
            text = path.read_text()
            self.assertNotIn("\x1b", text)
            self.assertNotIn("[?25", text)
            self.assertNotIn("⠋", text)
        status = self.factory("status")
        self.assertNotIn("[?25", status.stdout)
        self.assertNotIn("\x1b[?25", status.stdout)

    def test_D7_4c_strip_helper_keeps_words_and_line_ends(self):
        """D7.4c the strip helper removes escape sequences and spinner frames but keeps words and line ends."""
        import agents
        raw = "the\x1b[?25l\x1b[?25h role[?25l[?25h's ⠋⠙ done \x1b[1;32mok\x1b[0m\r\nnext\tline \x1b]0;t\x07."
        self.assertEqual(agents.strip_terminal_codes(raw), "the role's  done ok\r\nnext\tline .")


if __name__ == "__main__":
    unittest.main()
