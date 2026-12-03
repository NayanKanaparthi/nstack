#!/usr/bin/env python3
"""Drives the REAL engine objects for one piece, step by step, in its own process (red team 3 tests).

The driver's own loop gives no moment between an approval and its merge, so these tests take the steps
one at a time with the real objects the driver uses: the real driver spec and RealHooks
(workspace.build_driver_spec), a real work copy, the real contract gate, the real driver's merge guard
and merge (drive._Driver.merge_and_test), on a real git project made by v3b_support. Nothing here stands
in for the unit under test; this only decides WHEN each real step happens.

    v3_engine_probe.py <instructions json file>

Instructions: {"build": "project/id", "piece": "P1",
  "files": {path: text} written into the work copy before the gate,
  "gate": true|false (run the real contract gate),
  "tamper": {path: text} written after the gate (before the merge),
  "approve_hash": "computed" | null | "<hex>" (the content hash on the approved verdict),
  "action": "merge" | "guard" | "none",
  "prepare": true (red team 4: the real prepare_copy, so the project's install_cmd runs in the copy, after
             "files" are written and before the gate),
  "piece_check": true (red team 4: the piece's own check, the way the loop runs it, after "prepare"),
  "drop_paths": [path, ...] (red team 4: left out of the files handed to the merge),
  "links": {path: target} (red team 4: symbolic links made in the work copy with "files"; an existing file there is
             replaced by the link, issue 27),
  "delete": [path, ...] (issue 27: files removed from the work copy before the gate)}
Prints one JSON object: gate (ok, goals), content_hash, guard (the merge guard's answer), merged
(the merge lines the driver wrote), verdicts (the verdict lines the driver wrote).
"""

import importlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))


def main(path):
    steps = json.loads(Path(path).read_text())
    workspace = importlib.import_module("workspace")
    drive = importlib.import_module("drive")
    loop = importlib.import_module("loop")
    spec, hooks, build = workspace.build_driver_spec(steps["build"], os.getcwd())
    piece = steps.get("piece", "P1")
    plan = spec["loop_specs"][piece]
    head = workspace._git(spec["repo"], "rev-parse", "HEAD").stdout.strip()
    worktree = hooks.create_worktree(piece, head, str(importlib.import_module("copies").copy_folder(
        spec["build_dir"], piece)))
    for relative, text in (steps.get("files") or {}).items():
        target = Path(worktree) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for relative in steps.get("delete") or []:
        os.remove(str(Path(worktree) / relative))  # only inside the piece's own work copy, made just above
    for relative, where in (steps.get("links") or {}).items():
        target = Path(worktree) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(str(target)):
            os.remove(str(target))  # a file of the work copy replaced by a link (issue 27)
        os.symlink(where, str(target))
    names = sorted(set(plan.get("owns_files") or []) | set(plan.get("test_files") or []))
    try:
        content_hash = loop.files_hash(worktree, names)
    except OSError:
        content_hash = None  # the piece's files are not written (a merge guard question only)
    out = {"content_hash": content_hash}
    if steps.get("prepare"):
        out["prepare"] = hooks.prepare_copy(piece, "start")
        out["install_output"] = getattr(hooks, "install_output", lambda _piece: None)(piece)
    if steps.get("piece_check"):
        out["piece_check"] = workspace._LoopHooks(hooks, piece, plan).run_check(piece, 1)
    if steps.get("gate"):
        gate = hooks.contract_gate(piece, 1, content_hash)
        out["gate"] = {"ok": gate.get("ok"), "goals": {g: v.get("result") for g, v in gate["goals"].items()},
                       "sent_back": gate.get("sent_back")}
    for relative, text in (steps.get("tamper") or {}).items():
        (Path(worktree) / relative).write_text(text)
    approved = steps.get("approve_hash", "computed")
    approved = content_hash if approved == "computed" else approved
    driver = drive._Driver(spec, hooks)
    driver.worktrees[piece] = worktree
    driver.add("verdict", node=piece, round=1, verdict="approved", judged_by="checker",
               rubric_pass=list(plan.get("criteria") or []), rubric_fail=[], content_hash=approved)
    if steps.get("action") == "guard":
        out["guard"] = driver.proof_problem(piece)
    elif steps.get("action") != "none":
        paths = [p for p in hooks.changed_paths(piece, worktree) if p not in (steps.get("drop_paths") or [])]
        out["paths"] = paths
        driver.merge_and_test(piece, worktree, paths)
    out["merged"] = [x for x in driver.new if x.get("kind") == "merge"]
    out["verdicts"] = [x for x in driver.new if x.get("kind") == "verdict"]
    out["tests"] = [x for x in driver.new if x.get("kind") == "tests_run"]
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
