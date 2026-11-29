"""Round-zero acceptance tests for E1, the plan graph and ready list."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
OWNED_FILE = KIT_DIR / "scripts" / "sched.py"
PYTHON = "/usr/bin/python3"

if not OWNED_FILE.is_file():
    raise unittest.SkipTest(
        "E1 tests skipped until the first owned engine file exists: "
        "skills/factory/scripts/sched.py")


def files_hash(root, paths):
    """Compute the files hash independently from production code (GOALS, Words)."""
    expanded = []
    for relative in paths:
        path = root / relative
        if path.is_dir():
            expanded.extend(item for item in path.rglob("*") if item.is_file())
        elif path.is_file():
            expanded.append(path)
    digest = hashlib.sha256()
    for path in sorted(expanded, key=lambda item: str(item.relative_to(root))):
        relative = str(path.relative_to(root))
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


class GraphCase(unittest.TestCase):
    def setUp(self):
        self.assertGreater(
            OWNED_FILE.stat().st_size, 0,
            "E1 owned engine file exists but is empty: skills/factory/scripts/sched.py")
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e1-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        self.home.mkdir()
        self.state.mkdir()
        self.project.mkdir()
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/e1",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.write_json(self.project / "factory.json", {
            "project": "toy",
            "plan_dir": ".",
            "roles": {},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []},
            "plain_words_ok": [],
        })
        self.build = self.state / "runs" / "toy" / "e1"
        (self.build / "messages").mkdir(parents=True)
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "e1", "title": "E1", "repo": str(self.project),
        })
        (self.build / "trace.jsonl").write_text("")

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def write_trace(self, values):
        (self.build / "trace.jsonl").write_text(
            "".join(json.dumps(value, sort_keys=True) + "\n" for value in values))

    def write_goals(self, criteria, bad_plain=None):
        rows = []
        for criterion in criteria:
            plain = "People can see whether this part is ready."
            if criterion == bad_plain:
                plain = "Run /usr/bin/python3 --json against API_v2()."
            rows.append("| %s | %s | Fixture proof. |" % (criterion, plain))
        (self.project / "GOALS.md").write_text(
            "# Fixture goals\n\n## Criteria\n\n| Id | In plain words | Proof |\n"
            "|---|---|---|\n" + "\n".join(rows) + "\n")

    @staticmethod
    def node(node_id, criteria, depends=None, owns=None, tests=None,
             check_cmd="/usr/bin/true", include_limits=True):
        lines = [
            "  - id: %s" % node_id,
            "    name: %s" % node_id,
            "    plain_name: Part %s" % node_id,
            "    purpose: Finish part %s." % node_id,
            "    depends_on: [%s]" % ", ".join(depends or []),
            "    owns_files: [%s]" % ", ".join(owns or ["src/%s.py" % node_id.lower()]),
        ]
        if tests is not None:
            lines.append("    test_files: [%s]" % ", ".join(tests))
        lines.extend([
            "    check_cmd: %s" % json.dumps(check_cmd),
            "    criteria: [%s]" % ", ".join(criteria),
        ])
        if include_limits:
            lines.extend([
                "    max_rounds: 3",
                "    max_minutes: 60",
                "    no_progress_rounds: 2",
            ])
        return "\n".join(lines)

    def write_graph(self, nodes):
        (self.project / "GRAPH.yaml").write_text("nodes:\n" + "\n".join(nodes) + "\n")

    def run_factory(self, *args, timeout=4):
        try:
            return subprocess.run(
                [PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory command exceeded %.1f seconds: %s" % (timeout, exc))

    def assert_refusal_names(self, result, *words):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        output = (result.stdout + result.stderr).lower()
        self.assertNotIn("traceback", output)
        for word in words:
            self.assertIn(word.lower(), output, output)

    @staticmethod
    def pieces_from(result):
        value = json.loads(result.stdout)
        if isinstance(value, list):
            return value
        for key in ("pieces", "nodes"):
            if isinstance(value.get(key), list):
                return value[key]
        raise AssertionError("next --json did not return a pieces list: %r" % value)


class GraphValidationTests(GraphCase):
    def test_G1_1_complete_graph_passes_and_reports_every_criterion(self):
        """G1.1 a complete plan with one home per written criterion passes."""
        criteria = ["G1.1", "G2.1"]
        self.write_goals(criteria)
        self.write_graph([
            self.node("A", ["G1.1"]),
            self.node("B", ["G2.1"], depends=["A"]),
        ])
        result = self.run_factory("graph", "check", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(set(output.get("criteria", criteria)), set(criteria))

    def test_G1_1_refuses_missing_unknown_unassigned_and_duplicate_criteria(self):
        """G1.1 missing, unknown, homeless, and multiply-owned criteria are named and refused."""
        cases = (
            ("piece with no criteria", ["G1.1"], [self.node("A", [])], ("A", "criteria")),
            ("unknown criterion", ["G1.1"], [self.node("A", ["G9.9"])], ("G9.9", "GOALS")),
            ("unassigned criterion", ["G1.1", "G2.1"], [self.node("A", ["G1.1"])], ("G2.1",)),
            ("duplicate criterion", ["G1.1"], [self.node("A", ["G1.1"]),
                                                self.node("B", ["G1.1"], depends=["A"])],
             ("G1.1", "A", "B")),
        )
        for label, goals, nodes, words in cases:
            with self.subTest(label=label):
                self.write_goals(goals)
                self.write_graph(nodes)
                self.assert_refusal_names(self.run_factory("graph", "check"), *words)

    def test_G1_1_refuses_each_missing_limit_or_check_command(self):
        """G1.1 every piece must name its check and all three stop settings."""
        self.write_goals(["G1.1"])
        full = self.node("A", ["G1.1"])
        for field in ("check_cmd", "max_rounds", "max_minutes", "no_progress_rounds"):
            with self.subTest(field=field):
                lines = [line for line in full.splitlines()
                         if not line.lstrip().startswith(field + ":")]
                self.write_graph(["\n".join(lines)])
                self.assert_refusal_names(self.run_factory("graph", "check"), "A", field)

    def test_G1_1_refuses_criterion_text_that_is_not_plain_words(self):
        """G1.1 each criterion's plain column must pass the plain words check."""
        self.write_goals(["G1.1"], bad_plain="G1.1")
        self.write_graph([self.node("A", ["G1.1"])])
        self.assert_refusal_names(self.run_factory("graph", "check"), "G1.1", "plain")


class OwnershipTests(GraphCase):
    def test_G2_1_refuses_parallel_exact_and_folder_file_overlaps(self):
        """G2.1 side-by-side pieces naming the same path or a containing folder are refused."""
        self.write_goals(["G2.1", "G2.2"])
        cases = (
            ("same file", ["shared/code.py"], ["shared/code.py"], "shared/code.py"),
            ("folder owns file", ["shared/"], ["shared/code.py"], "shared/code.py"),
            ("test and owned", ["src/a.py"], ["tests/shared.py"], "tests/shared.py"),
        )
        for label, a_owns, b_owns, path in cases:
            with self.subTest(label=label):
                a_tests = ["tests/shared.py"] if label == "test and owned" else []
                self.write_graph([
                    self.node("A", ["G2.1"], owns=a_owns, tests=a_tests),
                    self.node("B", ["G2.2"], owns=b_owns),
                ])
                self.assert_refusal_names(self.run_factory("graph", "check"), "A", "B", path)

    def test_G2_1_allows_shared_paths_only_along_a_dependency_path(self):
        """G2.1 dependent pieces may deliberately share a file while parallel pieces may not."""
        self.write_goals(["G2.1", "G2.2"])
        self.write_graph([
            self.node("A", ["G2.1"], owns=["shared/code.py"]),
            self.node("B", ["G2.2"], depends=["A"], owns=["shared/code.py"]),
        ])
        result = self.run_factory("graph", "check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ReadyListTests(GraphCase):
    def test_G2_2_next_reports_all_states_and_changed_approval_blocks_dependents(self):
        """G2.2 next reports five states and changed approved content holds back its dependents."""
        ids = ["DONE", "RUN", "READY", "CHANGED", "WAIT"]
        criteria = ["G2.%d" % (index + 1) for index in range(len(ids))]
        self.write_goals(criteria)
        self.write_graph([
            self.node("DONE", [criteria[0]], owns=["work/done.txt"]),
            self.node("RUN", [criteria[1]], depends=["DONE"], owns=["work/run.txt"]),
            self.node("READY", [criteria[2]], depends=["DONE"], owns=["work/ready.txt"]),
            self.node("CHANGED", [criteria[3]], owns=["work/changed.txt"]),
            self.node("WAIT", [criteria[4]], depends=["CHANGED"], owns=["work/wait.txt"]),
        ])
        for name in ("done", "run", "ready", "changed", "wait"):
            path = self.project / "work" / (name + ".txt")
            path.parent.mkdir(exist_ok=True)
            path.write_text(name + "\n")
        done_hash = files_hash(self.project, ["work/done.txt"])
        changed_hash = files_hash(self.project, ["work/changed.txt"])
        (self.project / "work" / "changed.txt").write_text("one byte changed!\n")
        self.write_trace([
            {"kind": "verdict", "node": "DONE", "round": 1, "verdict": "approved",
             "rubric_pass": [criteria[0]], "rubric_fail": [], "content_hash": done_hash},
            {"kind": "verdict", "node": "CHANGED", "round": 1, "verdict": "approved",
             "rubric_pass": [criteria[3]], "rubric_fail": [], "content_hash": changed_hash},
            {"kind": "agent_call", "call": "RUN.maker.1", "node": "RUN", "round": 1,
             "actor": "maker", "status": "running", "pid": os.getpid()},
        ])
        result = self.run_factory("next", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        pieces = {item.get("id", item.get("piece")): item for item in self.pieces_from(result)}
        self.assertEqual({name: pieces[name]["state"] for name in ids}, {
            "DONE": "done", "RUN": "running", "READY": "ready",
            "CHANGED": "changed_after_approval", "WAIT": "waiting",
        })
        waits = pieces["WAIT"].get("waits_for", pieces["WAIT"].get("waiting_for", []))
        self.assertIn("CHANGED", waits)
        self.assertNotEqual(pieces["CHANGED"]["state"], "done")

    def test_G2_4_ready_order_uses_all_downstream_waiters_then_plan_order(self):
        """G2.4 ready pieces are ordered by direct and indirect unblock count, ties in plan order."""
        # Y and Z each have two direct waiters.  X is deliberately the last
        # ready piece in plan order and has only one direct waiter, but that
        # waiter has two descendants.  Counting only direct edges, or merely
        # preserving plan order, therefore gives the wrong answer.
        ids = ["Z", "Y", "X", "Y1", "Y2", "Z1", "Z2", "X1", "X2", "X3"]
        criteria = ["G8.%d" % index for index in range(1, len(ids) + 1)]
        self.write_goals(criteria)
        deps = {
            "Y1": ["Y"], "Y2": ["Y"],
            "Z1": ["Z"], "Z2": ["Z"],
            "X1": ["X"], "X2": ["X1"], "X3": ["X2"],
        }
        self.write_graph([
            self.node(node_id, [criterion], depends=deps.get(node_id, []))
            for node_id, criterion in zip(ids, criteria)
        ])
        result = self.run_factory("next", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        ready = [item.get("id", item.get("piece")) for item in self.pieces_from(result)
                 if item.get("state") == "ready"]
        self.assertEqual(ready, ["X", "Z", "Y"])


if __name__ == "__main__":
    unittest.main()
