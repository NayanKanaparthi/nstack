"""Real record lines for the goals board (Factory v3, phase C).

make_goal_build() makes a real git repository holding the tiny item service (tests_v2/fixtures/v3_pyapp),
a real plan folder with GOALS.md, GRAPH.yaml and CONTRACTS.json, a real build folder, and then writes the
record the way Factory does: the owner's approval and waiver through the real `factory contracts`
command, real runs through runner.run_contract (a real copy, the real app, the real check, real
evidence and a sealed manifest), and real breaks of app.py run through the same runner.

Stand-ins, named on purpose (the board is the unit under test, not these):
- goal_result lines are appended with factorylib.append in the shape SPEC section 7 names, because the
  engine that writes them (Phase B) is being built in parallel.
- The gateway is not started. For the goal that uses an outside service, the runs are handed the
  gateway's call lines (the shape gateway.py records: a forwarded call in the normal runs, a reply it
  changed in the wrong reply run, a refused call with 503 in the service down run) to seal into their
  manifests, and in the wrong reply and service down runs the app's own reply is changed (a real edit
  of app.py in the run's copy, like a wrong answer arriving from the service), so the real check fails. The gateway itself
  is tested for real in test_v3_gateway_*.py.
- The "service down" verdict for one goal comes from runner's own infra_check hook, which is how the
  engine reports a gateway that saw the upstream down.
"""

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parent
for _path in (str(KIT), str(KIT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tests_v2 import v3_support as sup  # noqa: E402

import factorylib as lib  # noqa: E402
import runner  # noqa: E402

GOALS_MD = """# GOALS

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | Adding a fresh item shows a count of one, saved. | `checks/items_check.py` |
| G1.2 | The item reply uses the real model service. | `checks/items_check.py` |
| G2.1 | A summary of the list comes from the model. | `checks/items_check.py` |
| G2.2 | Paying for a list works. | `checks/items_check.py` |
| G3.1 | A second add shows a count of two. | `checks/wrong_check.py` |
| G3.2 | Removing an item shows the lower count. | `checks/items_check.py` |
"""

GRAPH_YAML = """nodes:
  - id: P1
    name: Items
    plain_name: Item list
    purpose: Keeps a list of items and counts them.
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
  - id: P2
    name: Extras
    plain_name: Summary and payment
    purpose: Writes a short summary of the list and takes a payment.
    depends_on: [P1]
    owns_files: [extras.py]
    test_files: [checks/extras_check.py]
    check_cmd: "python3 checks/run_checks.py items_check"
    criteria: [G2.1, G2.2]
    max_rounds: 3
    max_minutes: 20
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker
  - id: P3
    name: Counts
    plain_name: Counting again
    purpose: Counts repeated items and removals.
    depends_on: [P1]
    owns_files: [counts.py]
    test_files: [checks/counts_check.py]
    check_cmd: "python3 checks/run_checks.py items_check"
    criteria: [G3.1, G3.2]
    max_rounds: 3
    max_minutes: 20
    no_progress_rounds: 2
    tests_by: test-writer
    maker: maker
    checker: checker
stages:
  - name: The list
    purpose: The item list that everything else uses.
    members: [P1]
  - name: On top of the list
    purpose: Two pieces that use the list, side by side.
    members: [P2, P3]
"""

CLAIMS = {
    "G1.1": "Adding a fresh item to an empty list answers with that name and a count of one, saved.",
    "G1.2": "The reply for a new item is written by the real model service.",
    "G2.1": "A summary of the list is written by the real model service.",
    "G2.2": "Paying for a list takes the money once.",
    "G3.1": "Adding the same item twice answers with a count of two.",
    "G3.2": "Removing an item answers with the lower count.",
}

# The short names the planner gives each goal for the owner's checklist (simple dashboard). G3.2 has none on
# purpose: the board then falls back to the claim.
PLAIN_NAMES = {
    "G1.1": "Adding a new item shows its name and a count of one",
    "G1.2": "The AI writes the reply for a new item",
    "G2.1": "The AI writes a short summary of the list",
    "G2.2": "Paying for a list takes the money only once",
    "G3.1": "Adding the same item twice gives a count of two",
}


def contracts():
    items = []
    for goal, claim in CLAIMS.items():
        item = sup.contract(goal, claim=claim)
        if goal in PLAIN_NAMES:
            item["plain_name"] = PLAIN_NAMES[goal]
        if goal in ("G1.2", "G2.1"):
            item["subject"] = dict(item["subject"], kind="ai", services=["model"])
            item["faults"] = {"code_break": "fail", "wrong_reply": "fail", "unavailable": "fail",
                              "unrelated": "pass"}
        if goal == "G1.2":  # its breaks are G1.1's (the same file); this goal shows the service runs
            item["faults"] = dict(item["faults"], code_break="n/a",
                                  faults_note="The breaks of app.py are counted for G1.1.")
        if goal == "G2.2":
            item["kind_of_review"] = "security"
        if goal == "G3.1":
            item["action"] = dict(item["action"], check_cmd="python3 checks/run_checks.py wrong_check")
        items.append(item)
    return items


def _line_of(text, needle):
    for number, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return number, line
    raise AssertionError("the fixture app has no line with %r" % needle)


def _break(repo, needle, after, what):
    """A real break of app.py: one line replaced (after=None removes it)."""
    text = (Path(repo) / "app.py").read_text()
    number, before = _line_of(text, needle)
    lines = text.splitlines(True)
    if after is None:
        lines[number - 1] = ""
    else:
        lines[number - 1] = before.replace(needle, after) + ("\n" if not before.endswith("\n") else "")
        lines[number - 1] = lines[number - 1].rstrip("\n") + "\n"
    return {"description": "app.py line %d: %s" % (number, what), "file": "app.py", "line": number,
            "operator": "custom", "files": {"app.py": "".join(lines)}}


BREAKS = (
    ("items.append(name)", None, "remove the line that stores the item"),
    ("self.send(201,", "self.send(200,", "answer 200 instead of 201"),
    ('"count": items.count(name)', '"count": items.count(name) + 1', "count one more than stored"),
    ("json.dump(items, stream)", "json.dump([], stream)", "save an empty list"),
    ('self.send(404, {"error": "not found"})', 'self.send(405, {"error": "not found"})',
     "answer 405 for an unknown address"),
    ("def load():", "def load(:", "a typing slip that stops the code from building"),
)

CALL_LINE = {"kind": "gateway_call", "service": "model", "mode": "pass", "method": "POST", "path": "/v1/reply",
             "status": 200, "upstream_called": True, "request_id_from": "upstream", "request_id_repeated": False,
             "usage": {"calls": 1}, "duration_ms": 120, "excerpt": "", "streamed": False, "changed": False,
             "couldnt_tell": False, "note": None, "outcome": "ok", "limit_reached": False, "limit": None,
             "tls_refused": False}


# what the gateway records when it really changed a reply, and when it refused a call (gateway.py)
WRONG_FAULT = {"mode": "wrong", "changed": True, "outcome": "changed"}
DOWN_FAULT = {"mode": "unavailable", "status": 503, "upstream_called": False, "request_id": None,
              "request_id_from": None, "outcome": "unavailable"}


def write_plan(repo):
    folder = Path(repo) / "plan"
    folder.mkdir(exist_ok=True)
    (folder / "GOALS.md").write_text(GOALS_MD)
    (folder / "GRAPH.yaml").write_text(GRAPH_YAML)
    (folder / "CONTRACTS.json").write_text(json.dumps(sup.contracts_file(*contracts()), indent=2) + "\n")
    (Path(repo) / "factory.json").write_text(json.dumps({
        "project": "toy", "plan_dir": "plan", "vendors": {"required": [], "optional": []},
        "notify": {"channels": []}}, indent=2) + "\n")
    sup.git(repo, "add", "-A")
    sup.git(repo, "commit", "-q", "-m", "plan")
    return folder, sup.git(repo, "rev-parse", "HEAD").stdout.strip()


def make_goal_build(root, home=None, project="toy", build_id="b1", lines=None, title="v3 goals"):
    """Build a real record for six goals. Returns a dict with repo, commit, build, runs (by goal)."""
    root = Path(root)
    repo, _first = sup.make_repo(root)
    plan_folder, commit = write_plan(repo)
    home = Path(home) if home else root / "state"
    folder = home / "runs" / project / build_id
    folder.mkdir(parents=True)
    meta = {"project": project, "id": build_id, "build": build_id, "title": title, "repo": str(repo),
            "started": "2026-01-10T14:00:00Z"}
    (folder / "build.json").write_text(json.dumps(meta) + "\n")
    (folder / "trace.jsonl").write_text("")
    if lines:
        # red team 7, C1: the record is trusted only whole, so the build's earlier lines go in through Factory's
        # own locked append, sealed and anchored, keeping their fixed times (Tx.add would stamp the time now)
        with lib.transaction(folder) as tx:
            tx._lines.extend(dict(line) for line in lines)
    (folder / "messages").mkdir(exist_ok=True)
    plan, problems = lib.graph_plan(GRAPH_YAML)
    if plan is not None:
        lib.write_plan(folder, plan)
    env = sup.base_env(home, "%s/%s" % (project, build_id))
    done = sup.factory(repo, env, "contracts", "approve", "--by", "owner", "--note",
                       "Read all six contracts and agree.", "--plan", str(plan_folder),
                       "--call-limit", "40")
    if done.returncode != 0:
        raise AssertionError("approve failed: %s%s" % (done.stdout, done.stderr))
    done = sup.factory(repo, env, "contracts", "waive", "G2.2", "--reason",
                       "No test account for payments yet.", "--plan", str(plan_folder))
    if done.returncode != 0:
        raise AssertionError("waive failed: %s%s" % (done.stdout, done.stderr))
    work = root / "work"
    work.mkdir(exist_ok=True)
    by_goal = {goal: [] for goal in CLAIMS}
    items = {item["goal"]: item for item in contracts()}

    def run(goal, mode, mutation=None, infra=None, calls=None, fault=None):
        contract = items[goal]
        call_lines = None
        if calls:
            call_lines = lambda run_id: [dict(dict(CALL_LINE, run_id=run_id, request_id="req-%s-%d" % (run_id[-8:], n)),
                                              **(fault or {})) for n in range(calls)]
        result = runner.run_contract(contract, commit, mode, {}, mutation, repo=repo, build_dir=folder, settings={}, work_root=work,
                                     infra_check=(lambda _rid: infra) if infra else None,
                                     gateway_lines=call_lines)
        by_goal[goal].append(result)
        return result

    # G1.1: two normal runs, six breaks (four caught, one survived, one thrown out), one control
    run("G1.1", "normal")
    run("G1.1", "normal")
    for needle, after, what in BREAKS:
        run("G1.1", "code_break", _break(repo, needle, after, what))
    control_text = (repo / "app.py").read_text() + "# a harmless comment line added by Factory\n"
    run("G1.1", "unrelated", {"description": "app.py: add one comment line at the end", "file": "app.py",
                              "line": 0, "operator": "control", "files": {"app.py": control_text}})
    # G1.2: the real service, its wrong reply caught and the service down
    run("G1.2", "normal", calls=1)
    run("G1.2", "normal", calls=1)
    changed = _break(repo, '"count": items.count(name)', '"count": items.count(name) + 1',
                     "the reply the app passes on is wrong")
    run("G1.2", "wrong_reply", changed, calls=1, fault=WRONG_FAULT)
    run("G1.2", "unavailable", changed, calls=1, fault=DOWN_FAULT)
    run("G1.2", "unrelated", {"description": "app.py: add one comment line at the end", "file": "app.py",
                              "line": 0, "operator": "control", "files": {"app.py": control_text}})
    # G2.1: the model service was down
    run("G2.1", "normal", infra="the gateway reported the model service down (upstream answered 503)")
    # G3.1: the check does not see what the contract asks
    run("G3.1", "normal")

    def ids(goal):
        return [r["run_id"] for r in by_goal[goal]]

    lib.append(folder, {"kind": "goal_result", "goal": "G1.1", "piece": "P1", "result": "passed",
                        "badges": ["Tests catch breaks", "Not sandboxed", "Same user"], "run_ids": ids("G1.1"),
                        "counts": {"normal": {"pass": 2}, "breaks": {"caught": 4, "survived": 1, "discarded": 1}}})
    lib.append(folder, {"kind": "goal_result", "goal": "G1.2", "piece": "P1", "result": "passed",
                        "badges": ["Used the real service", "Tests catch breaks", "Not sandboxed", "Same user"],
                        "run_ids": ids("G1.2")})
    lib.append(folder, {"kind": "goal_result", "goal": "G2.1", "result": "couldnt_tell",
                        "badges": ["Not sandboxed", "Same user"], "run_ids": ids("G2.1"),
                        "reason": "upstream answered 503 for service model"})
    lib.append(folder, {"kind": "goal_result", "goal": "G3.1", "result": "failed",
                        "badges": ["Not sandboxed", "Same user"], "run_ids": ids("G3.1")})
    return {"repo": repo, "commit": commit, "build": folder, "home": home, "runs": by_goal,
            "plan": plan_folder, "env": env}


def board_strings(goals):
    """Every on-screen string of the goals part of the board, as (kind, text): plain or label."""
    out = []
    for word in goals["words"]:
        out.append(("label", word["word"]))
        out.append(("plain", word["meaning"]))
    out.append(("plain", goals["pass_means"]))
    summary = goals.get("summary")
    if summary:
        out.append(("plain", summary["headline"]))
        for part in summary["parts"]:
            out.append(("plain", part["text"]))
    for item in goals["items"]:
        out.append(("label", item["result_label"]))
        out.append(("plain", item["result_text"]))
        out.append(("plain", item["approval"]["text"]))
        for reason in item["reasons"]:
            out.append(("plain", reason[0].upper() + reason[1:] + "."))
        for line in item["count_lines"]:
            out.append(("plain", line))
        for note in item["notes"]:
            out.append(("plain", note))
        for badge in item["badges"]:
            out.append(("label", badge["label"]))
            out.append(("plain", badge["tip"]))
            if badge.get("behind"):
                out.append(("plain", badge["behind"]))
        for view in item["runs"]:
            out.append(("label", view["mode_label"]))
            out.append(("label", view["short"]))
            out.append(("plain", view["text"]))
            for evidence in view["evidence"]:
                out.append(("label", evidence["label"]))
    for text in goals["warnings"]:
        out.append(("plain", text))
    return out
