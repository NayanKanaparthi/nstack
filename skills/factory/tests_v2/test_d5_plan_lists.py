"""D5: plan lists in both forms, one check for graph check and new --from-graph, and a plan path."""

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.common import write_contracts


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
SCHED = KIT_DIR / "scripts" / "sched.py"
TEMPLATES = KIT_DIR / "templates"
PYTHON = "/usr/bin/python3"

GOALS = """# GOALS: toy/shout

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | A greeting passed to the helper comes back in capital letters. | `test_shout.py`, calling `shout` from `shout.py` |
| G2.1 | Asking the program to shout prints the greeting in capital letters. | `test_greeter.py`, running `greeter.py` |
"""

DASH_GRAPH = """nodes:
  - id: A
    name: Shout helper
    plain_name: Shout helper
    purpose: Turns a greeting into capital letters.
    depends_on: []
    owns_files:
      - shout.py
    test_files:
      - test_shout.py   # written first
    check_cmd: "python3 -m unittest test_shout -v"
    criteria:
      - G1.1
    max_rounds: 2
    max_minutes: 8
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker

  - id: B
    name: Shout flag
    plain_name: Shout flag
    purpose: Lets a person ask the program to shout.
    depends_on:
      - A
    owns_files:
      - greeter.py
    test_files:
      - test_greeter.py
    check_cmd: "python3 -m unittest test_greeter -v"
    criteria:
      - G2.1
    max_rounds: 2
    max_minutes: 8
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker

stages:
  - name: Helper
    purpose: Build the function that makes capitals.
    members:
      - A
  - name: Flag
    purpose: Wire it to the command line.
    members:
      - B
"""

INLINE_GRAPH = """nodes:
  - id: A
    name: Shout helper
    plain_name: Shout helper
    purpose: Turns a greeting into capital letters.
    depends_on: []
    owns_files: [shout.py]
    test_files: [test_shout.py]
    check_cmd: "python3 -m unittest test_shout -v"
    criteria: [G1.1]
    max_rounds: 2
    max_minutes: 8
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker

  - id: B
    name: Shout flag
    plain_name: Shout flag
    purpose: Lets a person ask the program to shout.
    depends_on: [A]
    owns_files: [greeter.py]
    test_files: [test_greeter.py]
    check_cmd: "python3 -m unittest test_greeter -v"
    criteria: [G2.1]
    max_rounds: 2
    max_minutes: 8
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker

stages:
  - name: Helper
    purpose: Build the function that makes capitals.
    members: [A]
  - name: Flag
    purpose: Wire it to the command line.
    members: [B]
"""


def load_sched():
    spec = importlib.util.spec_from_file_location("factory_d5_sched", str(SCHED))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PlanCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-d5-plan-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "toy"
        for folder in (self.home, self.state, self.project / "build"):
            folder.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state),
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true"})
        self.env.pop("FACTORY_BUILD", None)
        init = self.factory("init")
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

    def tearDown(self):
        self._temporary.cleanup()

    def factory(self, *args):
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)

    def write_plan(self, graph, goals=GOALS, folder="build"):
        base = self.project / folder
        base.mkdir(parents=True, exist_ok=True)
        (base / "GRAPH.yaml").write_text(graph)
        (base / "GOALS.md").write_text(goals)
        # Factory v3: new --from-graph needs CONTRACTS.json; one whole contract per criterion of the plan
        found = sorted(set(re.findall(r"\bG\d+\.\d+\b", "\n".join(
            line for line in graph.splitlines() if "criteria" in line or line.strip().startswith("- G")))))
        write_contracts(base, found)
        return base


class ListFormTests(PlanCase):
    def test_D5_1_dash_per_line_lists_read_the_same_as_one_line_lists(self):
        """D5.1 every list field written one item per line reads the same as the [a, b] form."""
        sched = load_sched()
        dash = {p["id"]: p["lists"] for p in sched.parse_pieces(DASH_GRAPH)}
        inline = {p["id"]: p["lists"] for p in sched.parse_pieces(INLINE_GRAPH)}
        self.assertEqual(dash, inline)
        self.assertEqual(dash["A"]["owns_files"], ["shout.py"])
        self.assertEqual(dash["A"]["test_files"], ["test_shout.py"])
        self.assertEqual(dash["B"]["depends_on"], ["A"])
        self.assertEqual(dash["B"]["criteria"], ["G2.1"])

    def test_D5_1_graph_check_and_new_accept_a_dash_per_line_plan(self):
        """D5.1 graph check passes a dash-per-line plan and new --from-graph keeps its lists."""
        self.write_plan(DASH_GRAPH)
        checked = self.factory("graph", "check", "--json")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(json.loads(checked.stdout)["pieces"], ["A", "B"])
        made = self.factory("new", "shout", "--title", "Shout", "--from-graph", "build/GRAPH.yaml")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        plan = json.loads((self.state / "runs" / "toy" / "shout" / "plan.json").read_text())
        self.assertEqual([p["depends_on"] for p in plan["pieces"]], [[], ["A"]])
        self.assertEqual([s["members"] for s in plan["stages"]], [["A"], ["B"]])

    def test_D5_1_graph_check_refuses_a_piece_that_owns_no_files(self):
        """D5.1 a piece with an empty owns_files is refused with a plain message."""
        self.write_plan(INLINE_GRAPH.replace("owns_files: [shout.py]", "owns_files: []"))
        checked = self.factory("graph", "check")
        self.assertEqual(checked.returncode, 2, checked.stdout + checked.stderr)
        self.assertIn("piece A owns no files", checked.stderr)
        self.write_plan(INLINE_GRAPH.replace("owns_files: [shout.py]", "owns_files:"))
        checked = self.factory("graph", "check")
        self.assertEqual(checked.returncode, 2, checked.stdout + checked.stderr)
        self.assertIn("piece A owns no files", checked.stderr)

    def test_D5_1_engine_templates_pass_graph_check_and_new(self):
        """D5.1 the shipped engine templates pass graph check and new --from-graph as they are."""
        self.write_plan((TEMPLATES / "GRAPH.engine.yaml").read_text(),
                        (TEMPLATES / "GOALS.engine.md").read_text())
        checked = self.factory("graph", "check", "--json")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        sched = load_sched()
        lists = {p["id"]: p["lists"] for p in sched.parse_pieces((TEMPLATES / "GRAPH.engine.yaml").read_text())}
        self.assertEqual(lists["A"]["owns_files"], ["src/export.py"])
        self.assertEqual(lists["B"]["test_files"], ["tests/test_page.py"])
        made = self.factory("new", "tpl", "--title", "Template", "--from-graph", "build/GRAPH.yaml")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)


class SameCheckTests(PlanCase):
    def test_D5_2_graph_check_refuses_what_new_from_graph_refuses(self):
        """D5.2 a purpose naming a file fails graph check, not only new --from-graph."""
        self.write_plan(INLINE_GRAPH.replace("purpose: Lets a person ask the program to shout.",
                                             "purpose: Adds a shout flag to greeter.py for people."))
        made = self.factory("new", "bad", "--title", "Bad", "--from-graph", "build/GRAPH.yaml")
        self.assertEqual(made.returncode, 2, made.stdout + made.stderr)
        self.assertIn("piece B: purpose", made.stderr)
        checked = self.factory("graph", "check")
        self.assertEqual(checked.returncode, 2, checked.stdout + checked.stderr)
        self.assertIn("piece B: purpose", checked.stderr)

    def test_D5_2_graph_check_takes_a_plan_folder_or_graph_path(self):
        """D5.2 graph check accepts an optional plan folder or GRAPH.yaml path."""
        self.write_plan(DASH_GRAPH, folder="elsewhere")
        for where in ("elsewhere", "elsewhere/GRAPH.yaml", str(self.project / "elsewhere" / "GRAPH.yaml")):
            with self.subTest(where=where):
                checked = self.factory("graph", "check", where)
                self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
                self.assertIn("the plan is whole: 2 pieces, 2 criteria", checked.stdout)
        missing = self.factory("graph", "check", "nowhere")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("nowhere was not found", missing.stderr)
        unknown = self.factory("graph", "check", "--bogus")
        self.assertEqual(unknown.returncode, 2)
        self.assertIn("does not know --bogus", unknown.stderr)


if __name__ == "__main__":
    unittest.main()
