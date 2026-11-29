"""G1.4 locked tests for checker reasons and builder context."""

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
LOOP_FILE = TESTS_DIR.parent / "scripts" / "loop.py"


class ReasonHooks:
    def __init__(self, root, replies):
        self.root = Path(root)
        self.replies = list(replies)
        self.launches = []
        self.decisions = []

    def launch(self, role, prompt, **fields):
        text = Path(prompt).read_text()
        self.launches.append({"role": role, "prompt": text, "fields": dict(fields)})
        reply = self.replies.pop(0) if role == "checker" else "fixture build complete"
        number = len(self.launches)
        return {"text": reply, "session": "%s-session-%d" % (role, number),
                "pid": 6200 + number}

    def run_check(self, _node, _round):
        return {"exit_code": 0, "passed": ["G1.4", "G1.5"], "failed": [],
                "output": "test_G1_4 ... ok\ntest_G1_5 ... ok"}

    def now(self):
        return 0.0

    def stop_process(self, _pid):
        return None

    def process_alive(self, _pid):
        return False

    def files_hash(self, paths):
        manifest = []
        for relative in sorted(paths):
            data = (self.root / "repo" / relative).read_bytes()
            manifest.append(relative + "\0" + hashlib.sha256(data).hexdigest())
        return hashlib.sha256("\n".join(manifest).encode()).hexdigest()

    def lock_test(self, _path, _sha256):
        return None

    def open_decision(self, question):
        self.decisions.append(question)
        return None


class E2ReasonsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="factory-e2r-")
        self.tmp = Path(self.temporary.name)
        self.repo = self.tmp / "repo"
        self.build = self.tmp / "build"
        self.repo.mkdir()
        (self.build / "messages").mkdir(parents=True)
        (self.repo / "piece.txt").write_text("fixture\n")
        module_spec = importlib.util.spec_from_file_location("factory_e2r_loop", str(LOOP_FILE))
        self.loop = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(self.loop)

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def reply(verdict, passed, failed, reasons=None):
        value = {"verdict": verdict, "rubric_pass": passed, "rubric_fail": failed}
        if reasons is not None:
            value["reasons"] = reasons
        return json.dumps(value)

    def execute(self, hooks, **changes):
        spec = {
            "node": "P", "plain_name": "Reason fixture", "repo": str(self.repo),
            "build_dir": str(self.build), "criteria": {
                "G1.4": "Record a complete verdict.",
                "G1.5": "Keep checker feedback.",
            },
            "purpose": "Preserve the checker evidence needed to repair this piece.",
            "max_rounds": 2, "max_minutes": 1, "no_progress_rounds": 3,
            "owns_files": ["piece.txt"], "test_files": [],
            "builder_company": "fixture-builder", "checker_company": "fixture-checker",
        }
        spec.update(changes)
        return self.loop.run_piece(spec, hooks)

    def test_G1_4_checker_prompt_requires_one_reason_for_each_failed_criterion(self):
        """G1.4 checker prompt requires a reasons field keyed by every failed criterion."""
        hooks = ReasonHooks(self.tmp, [self.reply(
            "approved", ["G1.4", "G1.5"], [], reasons={})])

        self.execute(hooks)

        prompt = next(call["prompt"] for call in hooks.launches if call["role"] == "checker")
        self.assertIn('"reasons"', prompt)
        self.assertIn("each failed criterion", prompt.lower())

    def test_G1_5_rejection_reason_reaches_verdict_and_next_builder_with_a_cap(self):
        """G1.5 checker reason is retained in sent_back and the next bounded builder prompt."""
        marker = "E2R_CHECKER_REASON_MARKER"
        long_reason = marker + " " + ("detail " * 1000)
        hooks = ReasonHooks(self.tmp, [
            self.reply("rejected", ["G1.4"], ["G1.5"], {"G1.5": long_reason}),
            self.reply("approved", ["G1.4", "G1.5"], [], {}),
        ])

        result = self.execute(hooks)

        rejected = next(item for item in result["records"]
                        if item.get("kind") == "verdict" and item.get("verdict") == "rejected")
        feedback = "\n".join(rejected.get("sent_back") or [])
        builders = [call for call in hooks.launches if call["role"] == "builder"]
        self.assertIn(marker, feedback)
        self.assertIn(marker, builders[1]["prompt"])
        self.assertLessEqual(len(feedback), 1200)
        self.assertLessEqual(len(builders[1]["prompt"]), 2000)

    def test_G1_5_plain_string_reason_reaches_sent_back_and_next_builder(self):
        """G1.5 a plain string reason reaches sent_back and the next builder prompt."""
        reason = "E2R_PLAIN_STRING_REASON must remain visible to the next builder."
        hooks = ReasonHooks(self.tmp, [
            self.reply("rejected", ["G1.4"], ["G1.5"], reason),
            self.reply("approved", ["G1.4", "G1.5"], [], {}),
        ])

        result = self.execute(hooks)

        rejected = next(item for item in result["records"]
                        if item.get("kind") == "verdict" and
                        item.get("verdict") == "rejected")
        builders = [call for call in hooks.launches if call["role"] == "builder"]
        self.assertIn(reason, "\n".join(rejected.get("sent_back") or []))
        self.assertIn(reason, builders[1]["prompt"])

    def test_G1_5_builder_prompt_carries_the_piece_purpose(self):
        """G1.5 builder prompt carries the piece purpose before work begins."""
        purpose = "Preserve the checker evidence needed to repair this piece."
        hooks = ReasonHooks(self.tmp, [self.reply(
            "approved", ["G1.4", "G1.5"], [], {})])

        self.execute(hooks, purpose=purpose)

        prompt = next(call["prompt"] for call in hooks.launches if call["role"] == "builder")
        self.assertIn(purpose, prompt)


if __name__ == "__main__":
    unittest.main()
