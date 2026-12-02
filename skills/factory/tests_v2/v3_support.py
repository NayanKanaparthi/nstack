"""Shared set-up for the v3 contract and runner tests (Factory v3, phase A1).

Everything here builds real things: real git repositories in temporary folders, real copies of the
small fixture projects in tests_v2/fixtures, real build folders with a real record. Nothing here
stands in for the code under test.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
SCRIPTS = KIT_DIR / "scripts"
FACTORY = SCRIPTS / "factory.py"
FIXTURES = TESTS_DIR / "fixtures"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

GOALS_MD = """# GOALS

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | Adding a fresh item to an empty list shows a count of one, saved. | `checks/items_check.py` |
| G1.2 | Adding the same item twice shows a count of two. | `checks/items_check.py` |
"""

GRAPH_YAML = """nodes:
  - id: P1
    name: Items
    plain_name: Items
    purpose: Keeps a list of items.
    depends_on: []
    owns_files: [app.py]
    test_files: [checks/items_check.py]
    check_cmd: "python3 checks/run_checks.py items_check"
    criteria: [G1.1, G1.2]
    max_rounds: 3
    max_minutes: 20
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker
"""


def contract(goal="G1.1", **changes):
    """A whole, valid contract for the tiny item service. `changes` replace top-level fields."""
    value = {
        "goal": goal,
        "version": 1,
        "claim": "Adding a fresh item to an empty list answers with that name and a count of one, saved.",
        "not_claimed": "Removing items, limits on names.",
        "subject": {
            "kind": "api",
            "build_cmd": "python3 -m py_compile app.py",
            "start_cmd": "python3 app.py",
            "ready": {"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 15},
            "services": [],
        },
        "start_state": {"setup_cmd": "python3 seed.py", "note": "An empty item list."},
        "action": {"check_cmd": "python3 checks/run_checks.py items_check", "check_dir": "checks", "fresh_input": True,
                   "fresh_input_note": "The item name is FACTORY_FRESH.", "timeout_s": 60},
        "expect": {"must": ["The reply names the fresh item with a count of one"],
                   "must_not": ["A second stored copy of the item"]},
        "judge": {"how": "Exact name and count in the reply, and exactly one stored row on disk.", "repeats": 2},
        "faults": {"code_break": "fail", "wrong_reply": "n/a", "unavailable": "n/a", "unrelated": "pass",
                   "faults_note": "The service has no outside dependency."},
        "evidence": {"confirm_cmd": "python3 confirm.py", "confirm_expect": "1"},
        "kind_of_review": None,
    }
    for key, item in changes.items():
        value[key] = item
    return value


def contracts_file(*items):
    return {"version": 1, "contracts": list(items)}


def git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True,
                          check=check, timeout=60)


def make_repo(root, fixture="v3_pyapp", plan=None):
    """A real git repository holding a copy of a fixture project, committed. Returns (repo, commit)."""
    repo = Path(root) / "repo"
    shutil.copytree(str(FIXTURES / fixture), str(repo))
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "v3 fixture")
    git(repo, "config", "user.email", "v3" + chr(64) + "example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    if plan is not None:
        folder = repo / "plan"
        folder.mkdir()
        (folder / "GOALS.md").write_text(GOALS_MD)
        (folder / "GRAPH.yaml").write_text(GRAPH_YAML)
        (folder / "CONTRACTS.json").write_text(json.dumps(plan, indent=2) + "\n")
        (repo / "factory.json").write_text(json.dumps({
            "project": "toy", "plan_dir": "plan", "vendors": {"required": [], "optional": []},
            "notify": {"channels": []}}, indent=2) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    return repo, git(repo, "rev-parse", "HEAD").stdout.strip()


def commit_file(repo, relative, text, message="change"):
    path = Path(repo) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def make_build(state, repo, project="toy", build_id="b1"):
    """A real, empty build folder under a Factory home, as `factory new` leaves it."""
    folder = Path(state) / "runs" / project / build_id
    folder.mkdir(parents=True)
    (folder / "build.json").write_text(json.dumps({"project": project, "id": build_id, "title": "v3 test",
                                                   "repo": str(repo)}) + "\n")
    (folder / "trace.jsonl").write_text("")
    return folder


OWNER_TERMINAL = TESTS_DIR / "owner_terminal.py"


def owner_argv(argv):
    """The owner's approvals and waivers, spending rules, usage answers and decision confirmations (issues 13 and
    35) run as from the owner's own terminal (owner_terminal.py): never as a child of the agent that may be running
    these tests, which Factory refuses."""
    args = list(argv)
    if args[2:4] in (["contracts", "approve"], ["contracts", "waive"], ["spend", "set"], ["spend", "answer"],
                     ["decide", "confirm"]):
        return [sys.executable, str(OWNER_TERMINAL)] + args
    return args


def factory(cwd, env, *args, timeout=120):
    return subprocess.run(owner_argv([sys.executable, str(FACTORY)] + list(args)), cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=timeout)


def base_env(state, build="toy/b1"):
    env = dict(os.environ)
    env.update({"FACTORY_HOME": str(state), "FACTORY_BUILD": build, "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                "PYTHONDONTWRITEBYTECODE": "1"})
    env.pop("FACTORY_STARTED_BY", None)
    return env


def record_lines(build_dir):
    out = []
    for raw in (Path(build_dir) / "trace.jsonl").read_text().splitlines():
        if raw.strip():
            out.append(json.loads(raw))
    return out


def temp_root(prefix):
    """A temporary folder under /tmp (kept out of the home folder on purpose)."""
    return tempfile.TemporaryDirectory(prefix=prefix, dir="/tmp")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie child of some other parent still answers kill 0; ask ps for its state
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


ENGINE_WAIVER = ("these engine tests check scheduling, rounds and merges with checks that write no test report, "
                 "so the owner waives the contract runs")


def waive_plan_goals(repo, env, reason=ENGINE_WAIVER, plan="GRAPH.yaml"):
    """The owner waives every goal of the fixture plan with the real `factory contracts waive` command.

    Used by the driver tests whose subject is scheduling, rounds and merges (Factory v3 runs no piece
    whose goals are neither approved nor waived). Their goals then show as not checked for real."""
    import contracts
    text = (Path(repo) / plan).read_text()
    goals = []
    for piece in contracts._sched().parse_pieces(text):
        for goal in piece["lists"].get("criteria") or []:
            if goal not in goals:
                goals.append(goal)
    if not goals:
        return None
    clean = dict(env)
    clean.pop("FACTORY_STARTED_BY", None)
    done = subprocess.run(owner_argv([sys.executable, str(FACTORY), "contracts", "waive"] + goals + ["--reason", reason]),
                          cwd=str(repo), env=clean, capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise AssertionError("the owner's waiver failed: %s" % (done.stderr or done.stdout))
    return goals


def let_stand_ins_write(state, folder):
    """Factory's sandbox stays on (sandbox.py). The stand-in programs a test runs keep their notes in the test's
    own folder, so the owner's machine settings (<state>/config.json) let sandboxed commands write there too.
    The Factory home and its build folders stay closed to them: tests_v2/test_v3_sandbox.py checks that."""
    path = Path(state) / "config.json"
    Path(state).mkdir(parents=True, exist_ok=True)
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        value = {}
    value["sandbox"] = {"mode": "on", "write": [str(folder)]}
    path.write_text(json.dumps(value, indent=2) + "\n")
