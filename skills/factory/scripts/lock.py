#!/usr/bin/env python3
"""Locked tests stay locked (G4.1, G4.2). Python 3.9 standard library only.

Pure rules, no effects. The loop calls:

    locks, violation = restore(records, node)
        Rebuild {path: sha256} from the piece's ``test_lock`` records. A second lock on a path
        with a different hash is only honoured when, after the earlier lock, the planner
        approved a ``test-wrong`` ruling for that path and then the test writer finished an
        edit of that path. Anything else is a violation: ``{"path", "reason"}``.
    changed = mismatches(locks, current_sha)
        Paths whose file is missing or differs from its lock. ``current_sha(path)`` returns
        a hex digest or None/raises OSError when the file is missing.
    record = violation_record(node, path, reason)
        The ``deviation`` record that stops the piece (``loop_stop`` = STOP_REASON) before
        any agent runs.
"""

import hashlib

STOP_REASON = "locked_test_changed"


def file_sha256(full_path):
    with open(full_path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _ruling(item, node, path):
    return (item.get("kind") == "deviation" and item.get("node") == node
            and item.get("failure_class") == "test-wrong"
            and item.get("state") == "approved"
            and item.get("decided_by") == "planner"
            and item.get("path") == path)


def _writer_edit(item, node, path):
    return (item.get("kind") in ("agent_call", "test_edit") and item.get("node") == node
            and item.get("actor") == "test-writer"
            and item.get("status") == "done"
            and path in (item.get("paths") or []))


def restore(records, node):
    """Return ({path: sha256}, violation or None) from the piece's records, in order."""
    locks = {}
    ruled = {}    # path -> True once a planner ruling followed the current lock
    edited = {}   # path -> True once a test-writer edit followed that ruling
    for item in records or []:
        if not isinstance(item, dict):
            continue
        for path in list(locks):
            if _ruling(item, node, path):
                ruled[path] = True
            elif ruled.get(path) and _writer_edit(item, node, path):
                edited[path] = True
        if item.get("kind") != "test_lock" or item.get("node") != node or not item.get("path"):
            continue
        path, sha = item["path"], item.get("sha256")
        if path in locks and locks[path] != sha:
            if not (ruled.get(path) and edited.get(path)):
                if not ruled.get(path):
                    why = "the lock changed with no planner ruling that the test is wrong"
                else:
                    why = "the lock changed with no test-writer edit after the planner ruling"
                return locks, {"path": path, "reason": why}
        locks[path] = sha
        ruled.pop(path, None)
        edited.pop(path, None)
    return locks, None


def mismatches(locks, current_sha):
    changed = []
    for path, sha in locks.items():
        try:
            now = current_sha(path)
        except OSError:
            now = None
        if now != sha:
            changed.append(path)
    return changed


def authorized(records, node, path, old_sha):
    """True when, after the current lock of `path` (hash `old_sha`), the planner approved a
    test-wrong ruling for it and then the test writer finished an edit of exactly that path."""
    ruled = edited = False
    seen = False
    for item in records or []:
        if not isinstance(item, dict):
            continue
        if (item.get("kind") == "test_lock" and item.get("node") == node
                and item.get("path") == path and item.get("sha256") == old_sha):
            seen, ruled, edited = True, False, False
            continue
        if not seen:
            continue
        if item.get("kind") == "test_lock" and item.get("node") == node and item.get("path") == path:
            seen, ruled, edited = False, False, False
        elif _ruling(item, node, path):
            ruled = True
        elif ruled and _writer_edit(item, node, path):
            edited = True
    return seen and ruled and edited


def replacements(records, node, locks, current_sha):
    """[(path, new_sha)] for locked files that changed on disk with a full authorization."""
    found = []
    for path, sha in locks.items():
        try:
            now = current_sha(path)
        except OSError:
            now = None
        if now and now != sha and authorized(records, node, path, sha):
            found.append((path, now))
    return found


def preflight(records, node, current_sha):
    """One call for the loop, before any agent runs.

    Returns (locks, violation_record or None). The record is built from either an unauthorised
    replacement lock in the history or a locked file that is missing or differs on disk."""
    locks, bad = restore(records, node)
    if bad:
        return locks, violation_record(node, bad["path"], bad["reason"])
    changed = mismatches(locks, current_sha)
    if changed:
        return locks, violation_record(
            node, changed[0], "the locked test file is missing or differs from its lock")
    return locks, None


def violation_record(node, path, reason):
    return {"kind": "deviation", "node": node, "failure_class": "test-wrong",
            "state": "stopped", "rule": "a locked test changes only by a planner ruling "
            "and a test-writer edit", "path": path, "decided_by": "kit",
            "reason": reason, "owner_told": "no", "approved_by": "none"}


HELP = """usage: factory lock [--build project/id]

Locking is done by the engine while a build runs. This command only lists the
locks recorded for a build (piece, file, short hash). It changes nothing.
"""


def main(argv=None):
    import json
    import sys
    from pathlib import Path
    argv = list(argv if argv is not None else sys.argv[1:])
    if "-h" in argv or "--help" in argv:
        sys.stdout.write(HELP)
        return 0
    build = None
    if "--build" in argv and argv.index("--build") + 1 < len(argv):
        build = argv[argv.index("--build") + 1]
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import factorylib as lib
    try:
        chosen = lib.select_build(build)
    except lib.FactoryError as exc:
        sys.stderr.write(exc.message + "\n")
        return exc.code
    rows = []
    path = Path(str(chosen.dir)) / "trace.jsonl"
    if path.exists():
        with open(str(path), encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(item, dict) and item.get("kind") == "test_lock":
                    rows.append(item)
    if not rows:
        sys.stdout.write("no locks recorded for this build\n")
    for item in rows:
        sys.stdout.write("%s  %s  %s\n" % (item.get("node"), item.get("path"),
                                           str(item.get("sha256"))[:12]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
