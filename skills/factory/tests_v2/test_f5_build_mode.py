"""Factory 5: build first, prove what matters.

Build mode (settings "mode": "build", the new default of `factory init` and the example) and strict mode (exactly
what Factory did before). What is tested here, for real: the mode default, the three check kinds and their labels on
the board and in status, `factory checked` and `factory approve plan` being owner-only (run through the real
command, refused from an agent's environment, accepted from the owner's own terminal), a build-mode plan with an
owner goal and no check folder being accepted, the plan-round limit, one piece at a time, the time and cost meter,
and that strict mode is unchanged.

Real git projects in /tmp, real builds, the real owner commands, the real contract gate and the real clean runner
on the tiny item service (tests_v2/fixtures/v3_pyapp). No agent runs here.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3

import contracts  # noqa: E402
import drive  # noqa: E402
import factorylib as lib  # noqa: E402
import proof  # noqa: E402
import steps  # noqa: E402
import workspace  # noqa: E402

KIT = Path(__file__).resolve().parents[1]
FACTORY = KIT / "scripts" / "factory.py"
OWNER_TERMINAL = KIT / "tests_v2" / "owner_terminal.py"

GOALS_MD = """# GOALS

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | Adding a new item shows its name and a count of one. | `checks/items_check.py` |
| G1.2 | The list looks right on your own phone. | You try it |
| G1.3 | A person can add items one after another. | The AI tries it |
"""

GRAPH_YAML = """nodes:
  - id: P1
    name: Items
    plain_name: Item list
    purpose: Keeps a list of items and counts them.
    depends_on: []
    owns_files: [app.py]
    test_files: []
    check_cmd: "python3 checks/run_checks.py items_check"
    criteria: [G1.1, G1.2, G1.3]
    max_rounds: 3
    max_minutes: 20
    no_progress_rounds: 2
    maker: maker
    checker: checker
stages:
  - name: The list
    purpose: The item list, tried by Factory, the AI and you.
    members: [P1]
"""

READY = {"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 15}


def build_contracts():
    """Three goals, one of each check kind, with only the essentials (no check_dir, no faults, no judge)."""
    return {"version": 1, "contracts": [
        {"goal": "G1.1", "check_kind": "factory",
         "claim": "Adding a fresh item to an empty list answers with that name and a count of one.",
         "expect": {"must": ["The reply names the fresh item"]},
         "subject": {"kind": "api", "start_cmd": "python3 app.py", "ready": READY},
         "start_state": {"setup_cmd": "python3 seed.py", "note": "An empty item list."},
         "action": {"check_cmd": "python3 checks/run_checks.py items_check"}},
        {"goal": "G1.2", "check_kind": "owner",
         "claim": "The list looks right on your own phone.",
         "expect": {"must": ["Every item shows on one line with its count"]},
         "action": {"how": "Open the list on your phone and add two items"}},
        {"goal": "G1.3", "check_kind": "explorer",
         "claim": "A person can add items one after another.",
         "expect": {"must": ["Each new item shows with its count"]},
         "subject": {"kind": "api", "start_cmd": "python3 app.py", "ready": READY}},
    ]}


def settings(mode="build", **extra):
    value = {"project": "toy", "plan_dir": "plan", "vendors": {"required": [], "optional": []},
             "notify": {"channels": []}}
    if mode is not None:
        value["mode"] = mode
    value.update(extra)
    return value


def make_project(root, mode="build", plan=None, cfg_extra=None):
    repo, _commit = v3.make_repo(root)
    folder = repo / "plan"
    folder.mkdir()
    (folder / "GOALS.md").write_text(GOALS_MD)
    (folder / "GRAPH.yaml").write_text(GRAPH_YAML)
    (folder / "CONTRACTS.json").write_text(json.dumps(plan or build_contracts(), indent=2) + "\n")
    (repo / "factory.json").write_text(json.dumps(settings(mode, **(cfg_extra or {})), indent=2) + "\n")
    v3.git(repo, "add", "-A")
    v3.git(repo, "commit", "-q", "-m", "plan")
    return repo, folder


def run(cwd, env, *args, owner=False, timeout=180):
    argv = [sys.executable, str(FACTORY)] + list(args)
    if owner:
        argv = [sys.executable, str(OWNER_TERMINAL)] + argv
    return subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)


def agent_env(env):
    """The environment of an agent Factory started: approvals and checks must refuse it."""
    out = dict(env)
    out["FACTORY_STARTED_BY"] = "drive"
    return out


class ModeDefault(unittest.TestCase):
    def test_f5_no_mode_is_strict_and_init_and_example_are_build(self):
        self.assertEqual(lib.factory_mode({}), "strict")
        self.assertEqual(lib.factory_mode({"mode": "strict"}), "strict")
        self.assertEqual(lib.factory_mode({"mode": "anything"}), "strict")
        example = json.loads((KIT / "factory.example.json").read_text())
        self.assertEqual(example["mode"], "build")
        self.assertEqual(example["limits"], {"breaks": 0, "parallel": 1, "plan_rounds": 2})
        self.assertIs(example["outside_reviews"], False)
        with v3.temp_root("f5-init-") as root:
            folder = Path(root) / "proj"
            folder.mkdir()
            env = v3.base_env(Path(root) / "state")
            done = run(folder, env, "init")
            self.assertEqual(done.returncode, 0, done.stderr)
            written = json.loads((folder / "factory.json").read_text())
            self.assertEqual(written["mode"], "build")
            self.assertEqual(lib.factory_mode(lib.load_config(folder)[0]), "build")

    def test_f5_mode_limits(self):
        build = {"mode": "build"}
        self.assertEqual([lib.mode_limit(build, k) for k in ("breaks", "parallel", "plan_rounds")], [0, 1, 2])
        self.assertEqual([lib.mode_limit({}, k) for k in ("breaks", "parallel", "plan_rounds")], [8, 3, None])
        self.assertEqual(lib.mode_limit({"limits": {"max_agents": 2}}, "parallel"), 2)  # strict keeps max_agents
        self.assertEqual(lib.mode_limit({"mode": "build", "limits": {"breaks": 6, "parallel": 2}}, "breaks"), 6)
        self.assertTrue(lib.outside_reviews_on({}))
        self.assertFalse(lib.outside_reviews_on(build))
        self.assertTrue(lib.outside_reviews_on({"mode": "build", "outside_reviews": True}))

    def test_f5_a_wrong_mode_is_refused_by_the_settings_check(self):
        with self.assertRaises(lib.ConfigError):
            lib.validate_project_settings({"project": "toy", "mode": "fast"}, ".", "factory.json")
        with self.assertRaises(lib.ConfigError):
            lib.validate_project_settings({"project": "toy", "limits": {"parallel": 0}}, ".", "factory.json")


class BuildPlan(unittest.TestCase):
    def test_f5_build_plan_with_an_owner_goal_and_no_check_dir_is_accepted(self):
        with v3.temp_root("f5-plan-") as root:
            repo, folder = make_project(Path(root))
            env = v3.base_env(Path(root) / "state")
            done = run(repo, env, "contracts", "check", str(folder))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("3 contracts", done.stdout)

    def test_f5_build_plan_still_needs_the_essentials(self):
        items = build_contracts()
        del items["contracts"][1]["action"]["how"]
        del items["contracts"][0]["check_kind"]
        problems = contracts.check_contracts(items, ["G1.1", "G1.2", "G1.3"], mode="build")
        self.assertTrue(any("G1.2" in p and "action.how" in p for p in problems), problems)
        self.assertTrue(any("G1.1" in p and "check_kind" in p for p in problems), problems)

    def test_f5_strict_refuses_the_same_plan(self):
        problems = contracts.check_contracts(build_contracts(), ["G1.1", "G1.2", "G1.3"], mode="strict")
        self.assertTrue(any('"version" is missing' in p for p in problems), problems)
        whole = v3.contract("G1.1", check_kind="owner")
        self.assertTrue(any("build mode only" in p for p in contracts.check_one(whole)))
        self.assertEqual(contracts.check_one(v3.contract("G1.1")), [])  # a strict contract is whole as before
        self.assertTrue(contracts.lock_needed(build_contracts()["contracts"][0], "strict"))
        self.assertFalse(contracts.lock_needed(build_contracts()["contracts"][0], "build"))


class OwnerCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="f5-owner-", dir="/tmp")
        self.root = Path(self.tmp.name)
        self.repo, self.folder = make_project(self.root)
        self.state = self.root / "state"
        self.build_dir = v3.make_build(self.state, self.repo)
        self.env = v3.base_env(self.state)

    def tearDown(self):
        self.tmp.cleanup()

    def approvals(self):
        return [l for l in v3.record_lines(self.build_dir) if l.get("kind") == "contract_approval"]

    def test_f5_approve_plan_is_owner_only(self):
        done = run(self.repo, agent_env(self.env), "approve", "plan", "--note", "ok")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("only the owner", done.stderr)
        self.assertEqual(self.approvals(), [])
        done = run(self.repo, self.env, "approve", "plan", "--note", "ok", "--by", "agent", owner=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.approvals(), [])
        done = run(self.repo, self.env, "approve", "plan", owner=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("--note", done.stderr)
        done = run(self.repo, self.env, "approve", "plan", "--note", "Read the three goals; they are mine.", owner=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("you approved the whole plan: 3 goals", done.stdout)
        line = self.approvals()[-1]
        self.assertEqual(sorted(line["contracts"]), ["G1.1", "G1.2", "G1.3"])
        self.assertEqual((line["scope"], line["mode"], line["by"]), ("plan", "build", "owner"))
        states = contracts.approval_state(self.build_dir, build_contracts()["contracts"])
        self.assertEqual({g: s["state"] for g, s in states.items()},
                         {"G1.1": "approved", "G1.2": "approved", "G1.3": "approved"})

    def test_f5_approve_plan_is_refused_in_strict_mode(self):
        (self.repo / "factory.json").write_text(json.dumps(settings("strict")) + "\n")
        done = run(self.repo, self.env, "approve", "plan", "--note", "ok", owner=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("strict mode", done.stderr)
        self.assertEqual(self.approvals(), [])

    def built(self, goal, kind):
        """The goal_result the contract gate writes for a built owner or explorer goal (see GateBuildMode)."""
        digest = contracts.contract_hash(contracts.find_contract(build_contracts()["contracts"], goal))
        lib.append(self.build_dir, {"kind": "goal_result", "goal": goal, "piece": "P1", "node": "P1",
                                    "result": "waiting", "label": "Waiting for you", "badges": [], "mode": "build",
                                    "check_kind": kind, "contract_sha256": digest, "commit": "c1", "start": lib.now()})

    def test_f5_checked_is_owner_only_and_never_for_a_factory_goal(self):
        self.assertEqual(run(self.repo, self.env, "approve", "plan", "--note", "mine", owner=True).returncode, 0)
        before = len(v3.record_lines(self.build_dir))
        # not built yet
        done = run(self.repo, self.env, "checked", "G1.2", "--note", "Looks right", owner=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not built yet", done.stderr)
        self.built("G1.2", "owner")
        before = len(v3.record_lines(self.build_dir))
        done = run(self.repo, agent_env(self.env), "checked", "G1.2", "--note", "Looks right")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("only the owner", done.stderr)
        done = run(self.repo, self.env, "checked", "G1.2", owner=True)
        self.assertNotEqual(done.returncode, 0)
        done = run(self.repo, self.env, "checked", "G1.1", "--note", "It works", owner=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("checked by Factory itself", done.stderr)
        self.assertEqual(len(v3.record_lines(self.build_dir)), before)
        done = run(self.repo, self.env, "checked", "G1.2", "--note", "Two items, each on one line with its count.",
                   owner=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("You checked it", done.stdout)
        line = v3.record_lines(self.build_dir)[-1]
        self.assertEqual((line["kind"], line["goal"], line["check_kind"], line["by"]),
                         ("owner_check", "G1.2", "owner", "owner"))
        self.assertIn("seal", line)

    def test_f5_three_check_kinds_and_their_labels(self):
        self.assertEqual(run(self.repo, self.env, "approve", "plan", "--note", "mine", owner=True).returncode, 0)
        self.built("G1.2", "owner")
        self.built("G1.3", "explorer")
        board = lib.board(self.build_dir)
        items = {i["id"]: i for i in board["goals"]["items"]}
        self.assertEqual(items["G1.2"]["result"], "waiting")
        self.assertIsNone(items["G1.2"]["check_label"])
        self.assertEqual(items["G1.1"]["check_kind"], "factory")
        simple = {i["id"]: i for i in board["simple"]["list"]["items"]}
        self.assertEqual(simple["G1.2"]["word"], "Waiting for you to try it")
        actions = board["simple"]["next"]["actions"]
        self.assertTrue(actions[0]["title"].startswith("Try it: "), actions)
        self.assertEqual(actions[0]["commands"][0]["text"], 'factory checked G1.2 --note "What I saw"')
        self.assertEqual(actions[0]["how"], "Open the list on your phone and add two items")
        # the explorer goal: accepting needs the AI's recorded run first
        done = run(self.repo, self.env, "checked", "G1.3", "--note", "Read it", owner=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("has not tried", done.stderr)
        lib.append(self.build_dir, {"kind": "explorer_run", "piece": "P1", "session": "s1", "result": "no_findings",
                                    "goal_ids": ["G1.1", "G1.2", "G1.3"], "start": lib.now()})
        for goal, note in (("G1.2", "Two items, each on one line."), ("G1.3", "Read its run; no problems found.")):
            done = run(self.repo, self.env, "checked", goal, "--note", note, owner=True)
            self.assertEqual(done.returncode, 0, done.stderr)
        board = lib.board(self.build_dir)
        items = {i["id"]: i for i in board["goals"]["items"]}
        self.assertEqual((items["G1.2"]["result"], items["G1.2"]["check_label"]), ("checked", "You checked it"))
        self.assertEqual((items["G1.3"]["result"], items["G1.3"]["check_label"]),
                         ("checked", "AI tried it like a person"))
        self.assertEqual(items["G1.2"]["owner_check"]["note"], "Two items, each on one line.")
        simple = {i["id"]: i for i in board["simple"]["list"]["items"]}
        self.assertEqual((simple["G1.2"]["word"], simple["G1.3"]["word"]),
                         ("You checked it", "AI tried it like a person"))
        summary = board["goals"]["summary"]
        self.assertEqual(summary["headline"], "0 of 3 goals passed their checks.")
        self.assertEqual((summary["you_checked"], summary["ai_tried"]), (1, 1))
        self.assertIn("1 of 3 you checked yourself.", summary["text"])
        # never "Factory ran it" for a goal Factory did not run
        for goal in ("G1.2", "G1.3"):
            self.assertNotEqual(items[goal]["check_label"], "Factory ran it")
            self.assertFalse(any("Factory tested" in f for f in simple[goal]["facts"]))
        text = subprocess.run([sys.executable, str(FACTORY), "status"], cwd=str(self.repo), env=self.env,
                              capture_output=True, text=True, timeout=60).stdout
        self.assertIn("G1.2  You checked it", text)
        self.assertIn("G1.3  AI tried it like a person", text)
        self.assertIn("What you saw: Two items, each on one line.", text)

    def test_f5_a_check_for_an_older_contract_does_not_count(self):
        self.assertEqual(run(self.repo, self.env, "approve", "plan", "--note", "mine", owner=True).returncode, 0)
        self.built("G1.2", "owner")
        self.assertEqual(run(self.repo, self.env, "checked", "G1.2", "--note", "Fine.", owner=True).returncode, 0)
        changed = build_contracts()
        changed["contracts"][1]["claim"] = "The list looks right on a tablet."
        (self.folder / "CONTRACTS.json").write_text(json.dumps(changed) + "\n")
        items = {i["id"]: i for i in lib.board(self.build_dir)["goals"]["items"]}
        self.assertNotEqual(items["G1.2"]["result"], "checked")


class PlanRounds(unittest.TestCase):
    def test_f5_plan_review_stops_after_the_round_limit(self):
        with v3.temp_root("f5-rounds-") as root:
            repo, folder = make_project(Path(root))
            state = Path(root) / "state"
            build_dir = v3.make_build(state, repo)
            env = v3.base_env(state)
            # no review yet: it is allowed (and fails later only because this project has no plan reviewer role)
            done = run(repo, env, "contracts", "review", str(folder))
            self.assertNotIn("planning has used its rounds", done.stderr)
            self.assertIn("plan-reviewer", done.stderr)
            (build_dir / contracts.REVIEW_DIR).mkdir(exist_ok=True)
            (build_dir / contracts.REVIEW_DIR / "review-1.md").write_text("# Contract review 1\n")
            done = run(repo, env, "contracts", "review", str(folder))
            self.assertEqual(done.returncode, lib.EXIT.NO)
            self.assertIn("planning has used its rounds", done.stderr)
            self.assertIn("factory approve plan", done.stderr)
            self.assertEqual(len(list((build_dir / contracts.REVIEW_DIR).glob("prompt-*.md"))), 0)
            # the owner may allow more rounds
            (repo / "factory.json").write_text(json.dumps(settings("build", limits={"plan_rounds": 3})) + "\n")
            done = run(repo, env, "contracts", "review", str(folder))
            self.assertNotIn("planning has used its rounds", done.stderr)

    def test_f5_the_build_review_prompt_names_only_three_blocking_reasons(self):
        text = contracts.REVIEW_ASK_BUILD
        for words in ("cannot be checked at all", "not what the owner asked for", "unsafe",
                      "A dishonest build could fake this\" is not a blocking reason"):
            self.assertIn(words, text)
        self.assertNotIn("Attack these contracts", text)


class OneAtATime(unittest.TestCase):
    def spec_for(self, cfg_extra, mode):
        with v3.temp_root("f5-par-") as root:
            repo, _folder = make_project(Path(root), mode=mode, cfg_extra=cfg_extra)
            state = Path(root) / "state"
            v3.make_build(state, repo)
            old = os.environ.get("FACTORY_HOME")
            os.environ["FACTORY_HOME"] = str(state)
            try:
                spec, _hooks, _build = workspace.build_driver_spec("toy/b1", str(repo))
            finally:
                if old is None:
                    os.environ.pop("FACTORY_HOME", None)
                else:
                    os.environ["FACTORY_HOME"] = old
            return spec

    def test_f5_parallel_is_one_in_build_mode_and_three_in_strict(self):
        self.assertEqual(self.spec_for(None, "build")["max_agents"], 1)
        self.assertEqual(self.spec_for(None, None)["max_agents"], 3)
        self.assertEqual(self.spec_for({"limits": {"max_agents": 2}}, None)["max_agents"], 2)
        self.assertEqual(self.spec_for({"limits": {"parallel": 2}}, "build")["max_agents"], 2)
        spec = self.spec_for(None, "build")
        self.assertEqual(spec["loop_specs"]["P1"]["criteria_check"],
                         {"G1.1": "factory", "G1.2": "owner", "G1.3": "explorer"})
        self.assertIs(spec["loop_specs"]["P1"]["outside_help"], False)

    def test_f5_the_driver_starts_one_ready_piece_in_plan_order(self):
        pieces = [{"id": "A", "depends_on": []}, {"id": "B", "depends_on": []}, {"id": "C", "depends_on": []},
                  {"id": "D", "depends_on": ["C"]}]

        class Hooks(object):
            def now(self):
                return 0.0

        for mode, limit, expected in (("build", 1, ["A"]), ("strict", 3, ["C", "A", "B"])):
            started = []
            driver = drive._Driver({"pieces": pieces, "max_agents": limit, "mode": mode}, Hooks())
            driver.start_piece = lambda piece, started=started, driver=driver: (
                started.append(piece), driver.running.__setitem__(piece, {}))
            driver.start_ready()
            self.assertEqual(started, expected, mode)


class LoopKinds(unittest.TestCase):
    def loop(self, kinds):
        import loop
        item = loop._Loop.__new__(loop._Loop)
        item.spec = {"criteria_check": kinds}
        item.criteria = {c: c for c in kinds}
        return item

    def test_f5_owner_and_explorer_goals_fail_the_piece_check_only_when_a_test_names_them(self):
        import loop
        item = self.loop({"G1.1": "factory", "G1.2": "owner", "G1.3": "explorer"})
        raw = {"passed": ["G1.1"], "failed": [], "output": ""}
        passed, failed, output = loop.read_check(raw, ["G1.1", "G1.2", "G1.3"])
        self.assertEqual(item._settle_other_kinds(raw, passed, failed, output), (["G1.1", "G1.2", "G1.3"], []))
        # what the real hooks give: a JUnit report lists the goals no test names as failed too, with its result lines
        # in the output; only a test that names the goal can fail it
        report = {"readable": True, "tests": 2, "passed": 1, "failures": 1, "cases": [
            {"name": "test_G1_1_new_note_shows_first", "classname": "Notes", "outcome": "passed"},
            {"name": "test_G1_3_add_two_in_a_row", "classname": "Notes", "outcome": "failed", "message": "no"}]}
        junit = loop.goals_from_junit(report, ["G1.1", "G1.2", "G1.3"])
        self.assertEqual(junit["failed"], ["G1.2", "G1.3"])
        raw = {"passed": junit["passed"], "failed": junit["failed"], "unnamed": junit["unnamed"],
               "output": "ran 2 checks\n" + "\n".join(junit["lines"]) + "\n"}
        passed, failed, output = loop.read_check(raw, ["G1.1", "G1.2", "G1.3"])
        self.assertEqual(item._settle_other_kinds(raw, passed, failed, output), (["G1.1", "G1.2"], ["G1.3"]))
        only = self.loop({"G2.1": "explorer"})
        report = {"readable": True, "tests": 1, "passed": 1, "cases": [
            {"name": "test_G1_1_new_note_shows_first", "classname": "Notes", "outcome": "passed"}]}
        junit = loop.goals_from_junit(report, ["G2.1"])
        self.assertTrue(junit["unnamed"])
        raw = {"passed": junit["passed"], "failed": junit["failed"], "unnamed": True,
               "output": "\n".join(junit["lines"]) + "\n"}
        passed, failed, output = loop.read_check(raw, ["G2.1"])
        self.assertEqual(only._settle_other_kinds(raw, passed, failed, output), (["G2.1"], []))
        raw = {"passed": [], "failed": ["G1.1", "G1.2"], "output": ""}
        passed, failed, output = loop.read_check(raw, ["G1.1", "G1.2", "G1.3"])
        self.assertEqual(item._settle_other_kinds(raw, passed, failed, output), (["G1.3"], ["G1.1", "G1.2"]))
        strict = self.loop({"G1.1": "factory"})
        raw = {"passed": [], "failed": [], "output": ""}
        self.assertEqual(strict._settle_other_kinds(raw, [], ["G1.1"], ""), ([], ["G1.1"]))

    def test_f5_build_mode_lets_the_one_plan_review_come_from_any_company(self):
        cfg = {"project": "toy", "roles": {"maker": {"runner": "claude", "model": "claude-opus-5-5"},
                                           "plan-reviewer": {"runner": "claude", "model": "claude-haiku-5-5"}}}
        with self.assertRaises(lib.ConfigError):
            lib._check_outside_roles(cfg)
        lib._check_outside_roles(dict(cfg, mode="build"))
        cfg["roles"]["test-writer"] = {"runner": "claude", "model": "claude-haiku-5-5"}
        with self.assertRaises(lib.ConfigError):  # the test writer stays with another company in both modes
            lib._check_outside_roles(dict(cfg, mode="build"))


class Meter(unittest.TestCase):
    def test_f5_tokens_are_read_from_claude_and_codex_events(self):
        reader = steps.StepReader("claude")
        reader.push(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}}) + "\n")
        reader.push(json.dumps({"type": "result", "result": "done", "usage": {
            "input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000,
            "output_tokens": 7}}) + "\n")
        self.assertEqual((reader.usage["in"], reader.usage["out"]), (1110, 7))
        codex = steps.StepReader("codex")
        for turn in ((50, 5), (60, 6)):
            codex.push(json.dumps({"type": "turn.completed", "usage": {"input_tokens": turn[0],
                                                                       "cached_input_tokens": 20,
                                                                       "output_tokens": turn[1]}}) + "\n")
        self.assertEqual((codex.usage["in"], codex.usage["out"], codex.usage["cache_read"]), (110, 11, 40))
        plain = steps.StepReader(None)
        plain.push("just text, no events\n")
        self.assertIsNone(plain.usage)

    def test_f5_the_meter_counts_calls_tokens_and_service_calls_and_says_not_readable(self):
        with v3.temp_root("f5-meter-") as root:
            repo, _folder = make_project(Path(root))
            build_dir = v3.make_build(Path(root) / "state", repo)
            lib.append(build_dir, {"kind": "agent_call", "actor": "maker", "status": "done", "start": lib.now(),
                                   "end": lib.now(), "tokens": {"in": 1200, "out": 300}})
            lib.append(build_dir, {"kind": "agent_call", "actor": "maker", "status": "done", "start": lib.now(),
                                   "end": lib.now(), "tokens": {"in": 800, "out": 100}})
            lib.append(build_dir, {"kind": "agent_call", "actor": "checker", "status": "done", "start": lib.now(),
                                   "end": lib.now(), "tokens": {"readable": False}})
            (build_dir / "gateway").mkdir()
            (build_dir / "gateway" / "g1.jsonl").write_text("\n".join(json.dumps(x) for x in (
                {"kind": "gateway_call", "service": "model", "upstream_called": True},
                {"kind": "gateway_call", "service": "model", "upstream_called": False},
                {"kind": "gateway_call", "service": "model", "upstream_called": True})) + "\n")
            meter = lib.board(build_dir)["meter"]
            self.assertEqual(meter["agent_calls"], 3)
            roles = {r["role"]: r for r in meter["roles"]}
            self.assertEqual((roles["maker"]["tokens_in"], roles["maker"]["tokens_out"]), (2000, 400))
            self.assertEqual(roles["maker"]["tokens_text"], "2,000 in, 400 out")
            self.assertEqual(roles["checker"]["tokens_text"], "not readable")
            self.assertEqual(meter["service_calls"], {"model": 2})
            self.assertIn("Calls to outside services: model 2.", meter["lines"])
            self.assertTrue(any(l.startswith("Time so far:") for l in meter["lines"]))
            simple = lib.board(build_dir)["simple"]["meter"]
            self.assertEqual(simple["title"], "Time and cost")
            for text in simple["lines"] + simple["roles"]:
                self.assertEqual(lib.plain_check(text), [], text)
            status = subprocess.run([sys.executable, str(FACTORY), "status"], cwd=str(repo),
                                    env=v3.base_env(Path(root) / "state"), capture_output=True, text=True,
                                    timeout=60).stdout
            self.assertIn("METER  Time so far:", status)
            self.assertIn("Checker: 1 call, tokens not readable", status)


class GateBuildMode(unittest.TestCase):
    """The real contract gate on the real item service: build mode runs the factory goal once, with no breaks and no
    harmless change, and writes "waiting" for the owner and explorer goals; strict plans breaks and a control."""

    def test_f5_build_mode_gate_runs_only_what_matters(self):
        with v3.temp_root("f5-gate-") as root:
            repo, folder = make_project(Path(root))
            state = Path(root) / "state"
            build_dir = v3.make_build(state, repo)
            env = v3.base_env(state)
            self.assertEqual(run(repo, env, "approve", "plan", "--note", "mine", owner=True).returncode, 0)
            cfg = lib.load_config(repo)[0]
            out = proof.run_gate({"build_dir": str(build_dir), "repo": str(repo), "worktree": str(repo),
                                  "folder": str(folder), "settings": cfg, "node": "P1", "plain_name": "Item list",
                                  "goals": ["G1.1", "G1.2", "G1.3"], "owned": ["app.py"], "tests": [], "round": 1,
                                  "content_hash": "h1"})
            self.assertTrue(out["ok"], out["sent_back"])
            self.assertEqual(out["goals"]["G1.1"]["result"], "passed")
            self.assertEqual(out["goals"]["G1.2"]["result"], "waiting")
            self.assertEqual(out["goals"]["G1.3"]["result"], "waiting")
            runs = [l for l in v3.record_lines(build_dir) if l.get("kind") == "contract_run"]
            self.assertEqual([r["what"] for r in runs], ["normal"])  # no break, no harmless change
            results = {l["goal"]: l for l in v3.record_lines(build_dir) if l.get("kind") == "goal_result"}
            self.assertEqual((results["G1.1"]["mode"], results["G1.1"]["check_kind"]), ("build", "factory"))
            self.assertNotIn("Caught Factory's code changes", results["G1.1"]["badges"])
            # the merge guard lets the waiting goals through for exactly the tested tree
            problem = proof.proof_problem(build_dir, "P1", ["G1.1", "G1.2", "G1.3"], "h1", folder,
                                          results["G1.1"]["tested_tree"])
            self.assertIsNone(problem)
            self.assertEqual(proof.record_counts(v3.record_lines(build_dir))["merged_without_proof"], [])
            items = {i["id"]: i for i in lib.board(build_dir)["goals"]["items"]}
            self.assertEqual((items["G1.1"]["result"], items["G1.1"]["check_label"]), ("passed", "Factory ran it"))
            self.assertEqual(items["G1.2"]["result"], "waiting")

    def test_f5_strict_gate_plans_breaks_and_a_control_as_before(self):
        gate = proof._Gate({"build_dir": "/tmp", "repo": "/tmp", "folder": "/tmp", "settings": {}, "node": "P1",
                            "goals": ["G1.1"], "gate_id": "g"})
        self.assertEqual((gate.mode, gate.break_limit), ("strict", 8))
        mutants = [{"id": "m1"}, {"id": "m2"}]
        runs = gate.plan_runs("G1.1", v3.contract("G1.1"), [], mutants, {"id": "c"})
        self.assertEqual(sorted(r["what"] for r in runs), ["break", "break", "control", "normal", "normal"])
        built = proof._Gate({"build_dir": "/tmp", "repo": "/tmp", "folder": "/tmp", "settings": {"mode": "build"},
                             "node": "P1", "goals": ["G1.1"], "gate_id": "g"})
        self.assertEqual(built.break_limit, 0)
        runs = built.plan_runs("G1.1", build_contracts()["contracts"][0], [], [], None)
        self.assertEqual([r["what"] for r in runs], ["normal"])

    def test_f5_strict_merge_guard_and_counts_refuse_a_waiting_result(self):
        with v3.temp_root("f5-strict-") as root:
            repo, folder = make_project(Path(root), mode=None, plan={"version": 1, "contracts": [v3.contract("G1.1")]})
            build_dir = v3.make_build(Path(root) / "state", repo)
            lib.append(build_dir, {"kind": "goal_result", "goal": "G1.1", "piece": "P1", "result": "waiting",
                                   "content_hash": "h", "tested_tree": "t", "check_kind": "owner"})
            lib.append(build_dir, {"kind": "merge", "node": "P1", "content_hash": "h"})
            self.assertIn("not passed", proof.proof_problem(build_dir, "P1", ["G1.1"], "h", folder, "t"))
            counts = proof.record_counts(v3.record_lines(build_dir))
            self.assertEqual(counts["merged_without_proof"], ["P1 was merged while the check of G1.1 had not passed"])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# the browser check's home (tests/browser/dashboard-ui.js, T-DB-130): a build-mode build with one goal of each kind
# ---------------------------------------------------------------------------

def make_browser_home(home):
    """A Factory home holding shop/build-mode: the real gate ran the factory goal (passed, Factory ran it), the owner goal
    waits for the owner to try it, and the explorer goal was tried by the AI and accepted by the owner with the real
    `factory checked`. Two agent calls carry tokens for the meter (one readable, one not)."""
    home = Path(home)
    work = home.parent / (home.name + "-work")
    work.mkdir(parents=True, exist_ok=True)
    repo, folder = make_project(work)
    build_dir = home / "runs" / "shop" / "build-mode"
    build_dir.mkdir(parents=True)
    (build_dir / "build.json").write_text(json.dumps({"project": "shop", "id": "build-mode", "build": "build-mode",
                                                      "title": "Item list, build mode", "repo": str(repo)}) + "\n")
    (build_dir / "trace.jsonl").write_text("")
    plan, problems = lib.graph_plan(GRAPH_YAML)
    if plan is None:
        raise AssertionError("the plan could not be read: %s" % problems)
    lib.write_plan(build_dir, plan)
    env = v3.base_env(home, "shop/build-mode")
    done = run(repo, env, "approve", "plan", "--note", "These three are what I asked for.", owner=True)
    if done.returncode != 0:
        raise AssertionError(done.stdout + done.stderr)
    lib.append(build_dir, {"kind": "agent_call", "actor": "maker", "node": "P1", "status": "done", "start": lib.now(),
                           "end": lib.now(), "duration_s": 40, "tokens": {"in": 12400, "out": 1800},
                           "plain": "The builder wrote the item list."})
    lib.append(build_dir, {"kind": "agent_call", "actor": "checker", "node": "P1", "status": "done",
                           "start": lib.now(), "end": lib.now(), "duration_s": 12, "tokens": {"readable": False},
                           "plain": "The checker read the item list and approved it."})
    old = os.environ.get("FACTORY_HOME")
    os.environ["FACTORY_HOME"] = str(home)
    try:
        out = proof.run_gate({"build_dir": str(build_dir), "repo": str(repo), "worktree": str(repo),
                              "folder": str(folder), "settings": lib.load_config(repo)[0], "node": "P1",
                              "plain_name": "Item list", "goals": ["G1.1", "G1.2", "G1.3"], "owned": ["app.py"],
                              "tests": [], "round": 1, "content_hash": "h1"})
    finally:
        if old is None:
            os.environ.pop("FACTORY_HOME", None)
        else:
            os.environ["FACTORY_HOME"] = old
    if not out["ok"]:
        raise AssertionError(out["sent_back"])
    lib.append(build_dir, {"kind": "explorer_run", "piece": "P1", "session": "s1", "result": "no_findings",
                           "goal_ids": ["G1.1", "G1.2", "G1.3"], "start": lib.now()})
    done = run(repo, env, "checked", "G1.3", "--note", "I read its run: it added three items, each showed its count.",
               owner=True)
    if done.returncode != 0:
        raise AssertionError(done.stdout + done.stderr)
    return build_dir
