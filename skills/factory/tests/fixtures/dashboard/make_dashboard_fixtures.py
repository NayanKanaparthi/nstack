#!/usr/bin/env python3
"""Create disposable standalone-dashboard browser fixtures."""

import importlib.util
import json
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
PAGE_FIXTURE = HERE.parent / "page" / "make_page_fixtures.py"
GOALS_SUPPORT = HERE.parents[2] / "tests_v2" / "v3_board_support.py"


def load_page_fixtures():
    spec = importlib.util.spec_from_file_location("dashboard_page_fixtures", str(PAGE_FIXTURE))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def append_jsonl(path, value):
    with Path(path).open("a") as stream:
        stream.write(json.dumps(value, sort_keys=True) + "\n")


def retitle(folder, title):
    path = folder / "build.json"
    value = json.loads(path.read_text())
    value["title"] = title
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def make(home):
    page = load_page_fixtures()
    helpers = page.load_plan_helpers()
    page.write_build(home, "pg1", helpers.pg1_lines(), helpers, title="Add two options")
    stopped = helpers.pg1_lines() + [page.close(
        helpers, "b2c1", "2026-01-10T14:50:00Z",
        "The checker stopped because its daily usage limit ran out. A new checker starts after the limit resets.",
        status="stopped", stop_reason="usage_limit",
        next_step="A new checker starts after the limit resets.")]
    page.write_build(home, "pg-stop", stopped, helpers, title="Stopped checker example")
    page.write_build(home, "pg-needs", page.completed_lines(helpers), helpers,
                     title="Release the greeting tool")
    done = page.completed_lines(helpers, close_gate=True)
    done.append({
        "v": 1, "span_id": "feature", "ts": "2026-01-10T15:40:00Z",
        "end": "2026-01-10T15:40:00Z", "status": "done", "leftovers": [],
        "plain": "The build was marked finished.",
    })
    page.write_build(home, "pg-done", done, helpers, title="Finish the greeting tool")

    hostile = "<img src=x onerror=window.__x=1>"
    xss_plan = helpers.plan_value()
    xss_plan["pieces"][0]["name"] = hostile
    xss_plan["pieces"][0]["plain_name"] = hostile
    xss_plan["pieces"][0]["purpose"] = hostile
    xss_plan["stages"][0]["name"] = hostile
    xss = page.write_build(home, "xss", page.completed_lines(helpers), helpers, title=hostile)
    page.write_json(xss / "plan.json", xss_plan)
    append_jsonl(xss / "trace.jsonl", {
        "v": 1, "span_id": "hostile", "ts": "2026-01-10T15:30:00Z",
        "kind": "checkpoint", "actor": hostile, "model": hostile, "call": hostile,
        "status": "done", "plain": "</script><script>window.__x=99</script>",
        "node_label": hostile, "next_step": hostile, "question": hostile,
        "recommend": hostile, "deadline": hostile,
    })


def load_goal_support():
    spec = importlib.util.spec_from_file_location("dashboard_goal_support", str(GOALS_SUPPORT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _call(span, start, end, actor, piece, model, plain, verdict=None):
    begin = {"v": 1, "span_id": span, "ts": start, "start": start, "kind": "agent_call", "actor": actor,
             "call": "%s.%s.1" % (piece, actor), "node": piece, "model": model, "status": "running", "iteration": 1}
    close = {"v": 1, "span_id": span, "ts": end, "end": end, "status": "done", "plain": plain,
             "plain_source": "agent"}
    if verdict:
        close["verdict"] = verdict
    return [begin, close]


def goal_lines():
    """A finished build of three pieces (item list, summary and payment, counting again)."""
    lines = [{"v": 1, "span_id": "f1", "ts": "2026-01-10T14:00:00Z", "start": "2026-01-10T14:00:00Z",
              "kind": "feature", "actor": "orchestrator", "status": "running"}]
    for piece, (start, mid, end), name in (("P1", ("14:00", "14:10", "14:15"), "the item list"),
                                          ("P2", ("14:15", "14:30", "14:40"), "the summary and payment"),
                                          ("P3", ("14:15", "14:25", "14:35"), "the counting")):
        day = "2026-01-10T%s:00Z"
        lines += _call(piece.lower() + "m1", day % start, day % mid, "maker", piece, "sonnet-5-5",
                       "Built %s. A checker reads it next." % name)
        lines += _call(piece.lower() + "c1", day % mid, day % end, "checker", piece, "fable-5-2",
                       "The checker approved %s. This piece is finished." % name, verdict="approved")
    lines.append({"v": 1, "span_id": "f1", "ts": "2026-01-10T15:00:00Z", "end": "2026-01-10T15:00:00Z",
                  "status": "done", "plain": "The build was marked finished."})
    return lines


def make_goals(home):
    """A separate home with one build whose goals were checked by Factory for real (real runs)."""
    support = load_goal_support()
    work = home.parent / (home.name + "-work")
    work.mkdir(exist_ok=True)
    support.make_goal_build(work, home=home, project="toy", build_id="pg-goals", lines=goal_lines(),
                            title="Item list with checked goals")


def main(argv):
    if len(argv) != 2:
        print("usage: make_dashboard_fixtures.py HOME", file=sys.stderr)
        return 2
    home = Path(argv[1]).resolve()
    if home.exists() and any(home.iterdir()):
        print("fixture home must be absent or empty", file=sys.stderr)
        return 2
    home.mkdir(parents=True, exist_ok=True)
    make(home)
    empty = home.parent / (home.name + "-empty")
    empty.mkdir(exist_ok=True)
    goals = home.parent / (home.name + "-goals")
    goals.mkdir(exist_ok=True)
    make_goals(goals)
    print(str(home))
    print(str(empty))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
