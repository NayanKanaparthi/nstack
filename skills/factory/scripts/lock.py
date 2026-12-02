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


# ---------------------------------------------------------------------------
# The hand-run path (issue 16): `factory lock add`, `factory lock change`, and the check that
# `factory step tests.*`, the checker launch, `factory gate open`, `factory check` and
# `factory conform` all run before they go on.
#
# Hand locks are `hand_lock` lines. That kind is not one `factory log event` can write, so only
# this file writes them, and only sealed lines count. A lock line holds the piece, the file
# (relative to the project folder it was locked in), that folder and the file's sha256. A copy of
# the locked text is kept in the build folder under locks/, so a change can be summed up by code.
# ---------------------------------------------------------------------------

HAND_KIND = "hand_lock"
HAND_RULE = "a locked test changes only through factory lock change"
CHANGE_HOW = ("A locked test changes only through factory lock change, after a planner call that rules the "
              "test wrong and a test writer call that edits it.")


def _lib():
    import sys
    from pathlib import Path
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import factorylib
    return factorylib


def hand_lock_lines(build_dir):
    """(sealed hand_lock lines in order, count of hand_lock lines that are not trusted). Read through the one
    anchor-aware reader (red team 7, C1): on any record or anchor finding no lock line is trusted."""
    sealed, _findings = _hand_lock_record(build_dir)
    raw = [line for line in _lib().raw_lines(build_dir) if line.get("kind") == HAND_KIND]
    return sealed, max(0, len(raw) - len(sealed))


def _hand_lock_record(build_dir):
    """(trusted hand_lock lines, record findings) from lib.trusted_record, read only."""
    lib = _lib()
    trusted, findings = lib.trusted_record(build_dir, readonly=True)
    return [line for line in trusted if line.get("kind") == HAND_KIND], findings


def hand_locks(build_dir):
    """{(piece, path): the latest sealed lock line} for the build."""
    current = {}
    for line in hand_lock_lines(build_dir)[0]:
        node, path = line.get("node"), line.get("path")
        if isinstance(node, str) and isinstance(path, str) and isinstance(line.get("sha256"), str):
            current[(node, path)] = line
    return current


def hand_problems(build_dir):
    """Every locked test of the hand path that is missing or changed, plus lock lines that were
    changed after they were written. Each item: {"node", "path", "why", "sha_now"}."""
    import os
    from pathlib import Path
    lines, untrusted = hand_lock_lines(build_dir)
    problems = []
    findings = _hand_lock_record(build_dir)[1]
    if findings:
        # red team 7, C1: lines cut from the end of the record could have taken lock lines with them, so a
        # record in doubt fails closed even when no lock line is left to count
        problems.append({"node": None, "path": None, "sha_now": None,
                         "why": "the record does not match its seals or its anchor (%s), so the test locks "
                                "cannot be trusted" % findings[0].split(": ", 1)[-1]})
    if untrusted:
        problems.append({"node": None, "path": None, "sha_now": None,
                         "why": "%d test lock line%s in the record %s not sealed or %s changed, so the locks "
                                "cannot be trusted" % (untrusted, "" if untrusted == 1 else "s",
                                                       "is" if untrusted == 1 else "are",
                                                       "was" if untrusted == 1 else "were")})
    for (node, path), line in sorted(hand_locks(build_dir).items()):
        root = line.get("root")
        full = Path(str(root)) / path if isinstance(root, str) else None
        now = None
        if full is not None and full.is_file() and not os.path.islink(str(full)):
            try:
                now = file_sha256(str(full))
            except OSError:
                now = None
        if now is None:
            problems.append({"node": node, "path": path, "sha_now": None, "why": "is missing"})
        elif now != line["sha256"]:
            problems.append({"node": node, "path": path, "sha_now": now,
                             "why": "changed since it was locked"})
    return problems


def problem_text(item):
    if item.get("path") is None:
        return item["why"].capitalize() + "."
    return "The locked test file %s (piece %s) %s." % (item["path"], item["node"], item["why"])


def refusal(build_dir, before):
    """The plain refusal for a command that must not go on, or None when every lock holds.

    Each locked file that changed is also written to the record once as a departure nobody
    approved, so `factory conform` and `factory check` count it."""
    problems = hand_problems(build_dir)
    if not problems:
        return None
    _record_breaks(build_dir, problems)
    lines = [problem_text(item) for item in problems]
    return "%s Nothing was %s. %s Put the file back as it was locked, or run factory lock change." % (
        " ".join(lines), before, CHANGE_HOW)


def _record_breaks(build_dir, problems):
    lib = _lib()
    seen = set()
    for line in lib.raw_lines(build_dir):
        if line.get("kind") == "deviation" and line.get("rule") == HAND_RULE:
            seen.add((line.get("node"), line.get("path"), line.get("sha_now")))
    new = [item for item in problems if item.get("path") is not None
           and (item["node"], item["path"], item["sha_now"]) not in seen]
    if not new:
        return
    with lib.transaction(build_dir) as tx:
        for item in new:
            stamp = lib.now()
            tx.add({"kind": "deviation", "actor": "kit", "status": "done", "start": stamp, "end": stamp,
                    "node": item["node"], "path": item["path"], "sha_now": item["sha_now"],
                    "failure_class": "test-wrong", "state": "stopped", "rule": HAND_RULE,
                    "expected": "the locked file unchanged", "actual": "the file %s" % item["why"],
                    "decided_by": "kit", "reason": "a locked test file %s without factory lock change"
                                                  % item["why"],
                    "owner_told": "no", "approved_by": "none"})


def _relative(root, name):
    """The file as a path relative to the project folder, or a plain refusal text."""
    import os
    from pathlib import Path
    given = Path(name)
    full = given if given.is_absolute() else root / given
    if os.path.islink(str(full)):
        return None, "%s is a link; lock the file itself" % name
    if not full.is_file():
        return None, "%s is not a file in this folder" % name
    try:
        rel = full.resolve().relative_to(root.resolve())
    except ValueError:
        return None, "%s is outside this project folder" % name
    return rel.as_posix(), None


def _keep_copy(build_dir, sha, data):
    folder = build_dir / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("%s.txt" % sha)
    if not target.exists():
        with open(str(target), "xb") as stream:
            stream.write(data)


def _sealed_record(build_dir):
    """(sealed lines in record order, plain findings). Red team 4, item 2: a lock change may rest only on
    lines whose seal holds, and on a record where no line was changed, removed or typed by hand. Without a
    record key nothing can be checked, so that is a finding too."""
    lib = _lib()
    walked = lib._walk_record(build_dir)
    if walked is None:
        return [], ["the record cannot be checked (it or its key is missing)"]
    lines = [line for _number, line, ok, _why in walked if ok]
    findings = [why for _number, _line, _ok, why in walked if why]
    return lines, findings


def _record_index(build_dir, lines=None):
    """{span_id: (first line index, closing line index or None, merged span)} in record order, built from
    sealed lines only (red team 4, item 2): a hand-typed line can never authorize a lock change."""
    if lines is None:
        lines = _sealed_record(build_dir)[0]
    found = {}
    for index, line in enumerate(lines):
        span_id = line.get("span_id")
        if not isinstance(span_id, str):
            continue
        first, closed, merged = found.get(span_id, (index, None, {}))
        merged = dict(merged)
        merged.update({k: v for k, v in line.items() if v is not None})
        if str(line.get("status") or "").split(" ")[0] in ("done", "failed", "stopped"):
            closed = index
        found[span_id] = (first, closed, merged)
    return found


def _call_span(index, call, actor_ok):
    """The newest agent call span with this call id: (first, closed, span) or None."""
    best = None
    for first, closed, span in index.values():
        if span.get("kind") == "agent_call" and span.get("call") == call and actor_ok(span.get("actor")):
            if best is None or first > best[0]:
                best = (first, closed, span)
    return best


def diff_summary(old_text, new_text):
    """Lines added and removed, made by code, with a few of each."""
    import difflib
    added, removed = [], []
    for line in difflib.ndiff(old_text.splitlines(), new_text.splitlines()):
        if line.startswith("+ "):
            added.append(line[2:])
        elif line.startswith("- "):
            removed.append(line[2:])
    return {"added": len(added), "removed": len(removed),
            "added_lines": [text[:160] for text in added[:5]],
            "removed_lines": [text[:160] for text in removed[:5]]}


def _usage(message):
    lib = _lib()
    raise lib.FactoryError(lib.EXIT.USAGE, "factory: lock: " + message, "invalid lock arguments")


def _refuse(message, reason):
    lib = _lib()
    raise lib.FactoryError(lib.EXIT.NO, "factory: lock: " + message + " Nothing was written.", reason)


def cmd_add(args):
    """factory lock add <file>... --node <piece> [--reason "..."]: lock test files on the hand path."""
    import os
    from pathlib import Path
    lib = _lib()
    if not args.node or not lib.NAME_RE.match(args.node):
        _usage("say which piece the tests belong to with --node <piece>")
    if not args.files:
        _usage("name the test files to lock, for example: factory lock add tests/test_x.py --node N1")
    root = Path(os.getcwd())
    build = lib.select_build(args.build)
    build_dir = Path(str(build.dir))
    current = hand_locks(build_dir)
    already = [path for (node, path) in current if node == args.node]
    plan = []
    for name in args.files:
        rel, why = _relative(root, name)
        if why:
            _refuse(why + ".", "lock file refused")
        data = (root / rel).read_bytes()
        sha = __import__("hashlib").sha256(data).hexdigest()
        line = current.get((args.node, rel))
        if line is not None and line.get("sha256") != sha:
            _refuse("%s is already locked for piece %s with other content. %s" % (rel, args.node, CHANGE_HOW),
                    "lock add on a changed locked file")
        if line is not None:
            continue
        plan.append((rel, sha, data))
    if already and plan and not (args.reason or "").strip():
        _refuse("piece %s already has locked tests, so adding %s to its lock needs --reason \"why\"."
                % (args.node, ", ".join(rel for rel, _sha, _data in plan)), "partial lock without a reason")
    if not plan:
        print("Nothing new to lock: every file named is already locked for piece %s." % args.node)
        return lib.EXIT.OK
    with lib.transaction(build_dir) as tx:
        for rel, sha, data in plan:
            stamp = lib.now()
            fields = {"kind": HAND_KIND, "actor": "kit", "status": "done", "start": stamp, "end": stamp,
                      "action": "add", "node": args.node, "path": rel, "root": str(root.resolve()),
                      "sha256": sha}
            if (args.reason or "").strip():
                fields["reason"] = args.reason.strip()
            tx.add(fields)
    for rel, sha, data in plan:
        _keep_copy(build_dir, sha, data)
    print("Locked %d test file%s for piece %s: %s" % (
        len(plan), "" if len(plan) == 1 else "s", args.node, ", ".join(rel for rel, _s, _d in plan)))
    return lib.EXIT.OK


def cmd_change(args):
    """factory lock change <file> --node <piece> --reason "..." --ruling <planner call> --writer-call <call>."""
    import hashlib
    import os
    from pathlib import Path
    lib = _lib()
    if not args.node or not lib.NAME_RE.match(args.node):
        _usage("say which piece the test belongs to with --node <piece>")
    if len(args.files) != 1:
        _usage("name exactly one locked test file to change")
    if not (args.reason or "").strip():
        _refuse("a lock change needs --reason \"why the test was wrong\".", "lock change without a reason")
    if not args.ruling:
        _refuse("a lock change needs --ruling <call id>: the planner call that ruled the test wrong.",
                "lock change without a planner ruling")
    if not args.writer_call:
        _refuse("a lock change needs --writer-call <call id>: the test writer call that edited the test.",
                "lock change without a test writer call")
    root = Path(os.getcwd())
    build = lib.select_build(args.build)
    build_dir = Path(str(build.dir))
    rel, why = _relative(root, args.files[0])
    if why:
        _refuse(why + ".", "lock file refused")
    # a record in doubt is named first: its lock lines are not trusted either (red team 7, C1)
    sealed, findings = _sealed_record(build_dir)
    if findings:
        _refuse("the record has lines that were changed, removed or typed by hand (%s), so it cannot show who "
                "ruled the test wrong. %s" % ("; ".join(findings[:3]) + (" and %d more" % (len(findings) - 3)
                                                                         if len(findings) > 3 else ""), CHANGE_HOW),
                "lock change on a tampered record")
    line = hand_locks(build_dir).get((args.node, rel))
    if line is None:
        _refuse("%s is not locked for piece %s, so there is nothing to change. Lock it with factory lock add."
                % (rel, args.node), "lock change on a file that is not locked")
    data = (root / rel).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha == line["sha256"]:
        _refuse("%s is the same as when it was locked, so there is nothing to change." % rel,
                "lock change with no change")
    index = _record_index(build_dir, sealed)
    lock_at = None
    for position, raw in enumerate(sealed):
        if raw.get("kind") == HAND_KIND and raw.get("span_id") == line.get("span_id"):
            lock_at = position
    ruling = _call_span(index, args.ruling, lambda actor: actor == "planner")
    if ruling is None:
        _refuse("no planner call %s is on the record. The planner role must rule the test wrong first, as a "
                "logged agent call." % args.ruling, "lock change without a planner call")
    if ruling[1] is None or ruling[2].get("status") != "done":
        _refuse("the planner call %s has not finished." % args.ruling, "lock change with an open planner call")
    if lock_at is not None and ruling[0] < lock_at:
        _refuse("the planner call %s started before the test was locked, so it cannot rule on this lock."
                % args.ruling, "planner call older than the lock")
    writer = _call_span(index, args.writer_call, lambda actor: actor == "test-writer")
    if writer is None:
        _refuse("no test writer call %s is on the record. The test writer role must make the edit, as a "
                "logged agent call." % args.writer_call, "lock change without a test writer call")
    if writer[1] is None or writer[2].get("status") != "done":
        _refuse("the test writer call %s has not finished." % args.writer_call,
                "lock change with an open test writer call")
    if writer[2].get("node") not in (None, args.node):
        _refuse("the test writer call %s was for piece %s, not %s." % (args.writer_call, writer[2].get("node"),
                                                                     args.node), "test writer call for another piece")
    if writer[0] < ruling[1]:
        _refuse("the test writer call %s started before the planner call %s finished. The ruling comes first."
                % (args.writer_call, args.ruling), "test writer call before the ruling")
    old = build_dir / "locks" / ("%s.txt" % line["sha256"])
    try:
        old_text = old.read_bytes().decode("utf-8", "replace")
        summary = diff_summary(old_text, data.decode("utf-8", "replace"))
    except OSError:
        summary = {"added": None, "removed": None, "added_lines": [], "removed_lines": [],
                   "note": "the locked copy was not found, so the change could not be summed up"}
    with lib.transaction(build_dir) as tx:
        stamp = lib.now()
        tx.add({"kind": HAND_KIND, "actor": "kit", "status": "done", "start": stamp, "end": stamp,
                "action": "change", "node": args.node, "path": rel, "root": str(root.resolve()),
                "sha256": sha, "previous_sha256": line["sha256"], "reason": args.reason.strip(),
                "ruling_call": args.ruling, "writer_call": args.writer_call, "diff": summary})
    _keep_copy(build_dir, sha, data)
    if summary.get("added") is None:
        counted = summary["note"]
    else:
        counted = "%d line%s added, %d removed" % (summary["added"], "" if summary["added"] == 1 else "s",
                                                   summary["removed"])
    print("Lock changed for %s (piece %s): %s." % (rel, args.node, counted))
    for text in summary.get("removed_lines") or []:
        print("  - " + text)
    for text in summary.get("added_lines") or []:
        print("  + " + text)
    print("Have a checker who did not make this edit judge whether the test still proves its goal.")
    return lib.EXIT.OK


HELP = """usage: factory lock [--build project/id]
       factory lock add <file>... --node <piece> [--reason "why"] [--build project/id]
       factory lock change <file> --node <piece> --reason "why" --ruling <planner call id>
                           --writer-call <test writer call id> [--build project/id]

With no subcommand: list the locks recorded for a build (piece, file, short hash). It changes
nothing. The engine locks its own tests while a build runs.

add     For a build run by hand: record the fingerprint of each test file, run from the project
        folder. Adding a file to a piece that already has locked tests needs --reason.
change  The only way to change a locked test: the planner call that ruled the test wrong and
        the test writer call that edited it must both be finished on the record, in that order,
        after the lock. Factory writes a summary of the change (lines added and removed).

Once a file is locked, factory step tests.*, a checker launch, factory gate open, factory check
and factory conform refuse to go on, and name the file, when it was changed or removed any
other way.
"""


def main(argv=None):
    import argparse
    import json
    import sys
    from pathlib import Path
    argv = list(argv if argv is not None else sys.argv[1:])
    if "-h" in argv or "--help" in argv:
        sys.stdout.write(HELP)
        return 0
    lib = _lib()
    if argv and argv[0] in ("add", "change"):
        parser = argparse.ArgumentParser(prog="factory lock " + argv[0], add_help=False, allow_abbrev=False)
        parser.add_argument("files", nargs="*")
        parser.add_argument("--node")
        parser.add_argument("--reason")
        parser.add_argument("--build")
        if argv[0] == "change":
            parser.add_argument("--ruling")
            parser.add_argument("--writer-call", dest="writer_call")
        try:
            args, extra = parser.parse_known_args(argv[1:])
        except SystemExit:
            sys.stderr.write("factory: lock: those flags are not understood (try: factory lock --help)\n")
            return lib.EXIT.USAGE
        if extra:
            sys.stderr.write("factory: lock: unknown flags %s (try: factory lock --help)\n" % " ".join(extra))
            return lib.EXIT.USAGE
        try:
            return (cmd_add if argv[0] == "add" else cmd_change)(args)
        except lib.FactoryError as exc:
            sys.stderr.write(exc.line() + "\n")
            return exc.code
    if argv and not argv[0].startswith("-"):
        sys.stderr.write("factory: lock: unknown subcommand '%s' (add, change, or nothing to list)\n" % argv[0])
        return lib.EXIT.USAGE
    build = None
    if "--build" in argv and argv.index("--build") + 1 < len(argv):
        build = argv[argv.index("--build") + 1]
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
    hand = hand_locks(Path(str(chosen.dir)))
    if not rows and not hand:
        sys.stdout.write("no locks recorded for this build\n")
    for item in rows:
        sys.stdout.write("%s  %s  %s\n" % (item.get("node"), item.get("path"),
                                           str(item.get("sha256"))[:12]))
    for (node, rel), item in sorted(hand.items()):
        sys.stdout.write("%s  %s  %s  (locked by hand)\n" % (node, rel, str(item.get("sha256"))[:12]))
    for item in hand_problems(Path(str(chosen.dir))):
        sys.stdout.write("CHANGED  %s\n" % problem_text(item))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
