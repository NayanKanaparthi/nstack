#!/usr/bin/env python3
"""The graph driver (E4): `factory start`, `factory drive`, `factory stop`.

Seam: ``run_driver(spec, hooks) -> {"exit_code", "message", "records", "piece_states"}``.
Hooks hold only machine effects (copies, a worker per piece, merge, tests, clock, processes);
scheduling, records, ownership, restart and exit reasons are decided here.
Python 3.9 standard library only.
"""

import fcntl
import importlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

EXIT_DONE, EXIT_REFUSED, EXIT_OWNER, EXIT_STOPPED = 0, 2, 3, 4
HAND_ROLES = ("maker", "builder", "checker", "test-writer")
ORDER_RULE = "a piece starts only after the pieces it depends on are approved"
DRIVER_RULE = "pieces are started by the driver"
TESTS_TAIL = 40


def _design():
    import design
    return design


def _loop():
    return importlib.import_module("loop")


def _covers(entries, path):
    """True when `path` is one of the owned entries or sits inside an owned folder."""
    path = str(path).replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    for entry in entries:
        entry = str(entry).replace("\\", "/")
        if entry.startswith("./"):
            entry = entry[2:]
        folder = entry.rstrip("/")
        if path == folder or path.startswith(folder + "/"):
            return True
    return False


def _folded(path):
    """The parts of a resolved path with case folded, so KIT/x and kit/x are the same place."""
    return tuple(part.casefold() for part in Path(str(path)).resolve().parts)


def _same_or_nested(a, b):
    """True when folded path a is b, inside b, or a folder holding b."""
    return a == b or a[:len(b)] == b or b[:len(a)] == a


def _tail(text, count=TESTS_TAIL):
    return "\n".join(str(text or "").splitlines()[-count:])


def launch_reason(detail):
    """The plain reason a launch failed, from the recorded launch note: the kit's own refusal line
    when there is one (for example a role with no effort), else the program's last words."""
    text = " ".join(str(detail or "").split())
    if not text:
        return ""
    found = text.rfind("factory: ")
    if found >= 0:
        text = text[found + len("factory: "):]
    else:
        head = re.match(r"^launch of (\S+) for \S+ ended with exit (\S+): (.*)$", text)
        if head:
            text = "the %s program ended with exit %s (%s)" % (head.group(1), head.group(2), head.group(3))
    return text.strip().rstrip(".")


_EFFORT_RE = re.compile(r"\brole ([A-Za-z0-9_-]+) has (?:no|a blank) effort\b")


def launch_question(name, reason, plain_check=None):
    """A plain owner question for a piece that could not start, short enough for the gate."""
    effort = _EFFORT_RE.search(reason or "")
    plain_reasons = []
    if effort:
        plain_reasons.append("the %s role has no effort setting" % effort.group(1).replace("-", " "))
    elif reason.startswith("the ") and " program ended with exit " in reason:
        plain_reasons.append(reason.split(" (", 1)[0])
    if reason:
        plain_reasons.append(reason[:160])
    plain_reasons.append("its settings stopped the launch")
    for why in plain_reasons:
        text = "%s could not start: %s. Fix the settings, then ask for another try." % (name, why)
        if len(text) <= 300 and (plain_check is None or not plain_check(text)):
            return text
    return "%s could not start. Fix the settings, then ask for another try." % name


LAUNCH_RECOMMEND = "Fix the settings, then reopen the piece and run the build again."
USAGE_MARK = "a usage question is open for the owner"  # spend.MARK: the launch stopped for usage and asked already


class _Driver(object):
    def __init__(self, spec, hooks):
        self.spec = spec
        self.hooks = hooks
        self.pieces = [dict(p) for p in spec.get("pieces", [])]
        self.by_id = {p["id"]: p for p in self.pieces}
        self.order = {p["id"]: i for i, p in enumerate(self.pieces)}
        self.limit = int(spec.get("max_agents", 3) or 3)
        self.poll_s = float(spec.get("poll_s", 1))
        self.build_dir = Path(spec.get("build_dir") or ".")
        self.lines = [dict(x) for x in spec.get("existing_records") or [] if isinstance(x, dict)]
        self.new = []
        self.running = {}
        self.worktrees = {}
        self.call_counts = {}
        self.own_calls = bool(getattr(hooks, "records_own_calls", False))
        self.maker_numbers = self._seed_numbers()
        self.unblocks = self._unblock_counts()
        self.contract_waits = {}  # piece -> plain reason its contracts are not approved (checked live)
        self.leftover_waits = {}  # piece -> plain reason its copy is not merged yet: a builder left something running

    # -- records -----------------------------------------------------------

    def _now(self):
        return self.hooks.now()

    def _push(self, item, sink=True):
        self.lines.append(item)
        self.new.append(item)
        recorder = getattr(self.hooks, "record", None)
        if sink and callable(recorder):
            recorder(item)
        return item

    def add(self, kind, **fields):
        item = {"kind": kind}
        item.update(fields)
        item.setdefault("at", self._now())
        return self._push(item)

    def ingest(self, record, done=False):
        item = dict(record)
        item.setdefault("at", self._now())
        if item.get("kind") == "agent_call":
            if item.get("actor") == "builder":
                item["actor"] = "maker"  # the plan and the record call the builder role "maker"
            item.setdefault("started_by", "drive")
            item.setdefault("status", "done")
            if not (item.get("call") or item.get("span_id")):
                key = (item.get("node"), item.get("actor"), item.get("round"))
                count = self.call_counts.get(key, 0) + 1
                self.call_counts[key] = count
                name = "%s.%s.%s" % key
                item["call"] = name if count == 1 else "%s.%d" % (name, count)
        return self._push(item, sink=not done)

    def _seed_numbers(self):
        """The highest maker call number per piece already on the record, so none is used twice."""
        found = {}
        for line in self.lines:
            if line.get("kind") != "agent_call" or not isinstance(line.get("call"), str):
                continue
            parts = line["call"].split(".")
            if len(parts) >= 3 and parts[-1].isdigit() and parts[-2] in ("maker", "builder"):
                piece = ".".join(parts[:-2])
                found[piece] = max(found.get(piece, 0), int(parts[-1]))
        return found

    # -- plan facts --------------------------------------------------------

    def _unblock_counts(self):
        direct = {p["id"]: list(p.get("depends_on") or []) for p in self.pieces}
        counts = {p["id"]: 0 for p in self.pieces}
        for start in direct:
            seen, stack = set(), list(direct[start])
            while stack:
                item = stack.pop()
                if item in seen:
                    continue
                seen.add(item)
                stack.extend(direct.get(item, []))
            for dep in seen:
                if dep in counts and dep != start:
                    counts[dep] += 1
        return counts

    def dependents(self, piece):
        found, queue = [], [piece]
        while queue:
            current = queue.pop()
            for other in self.pieces:
                if current in (other.get("depends_on") or []) and other["id"] not in found:
                    found.append(other["id"])
                    queue.append(other["id"])
        return found

    def latest_verdict(self, piece):
        found = None
        for line in self.lines:
            if line.get("kind") == "verdict" and line.get("node") == piece:
                found = line
        return found

    def top_round(self, piece):
        rounds = [x.get("round") for x in self.lines
                  if x.get("kind") == "verdict" and x.get("node") == piece
                  and isinstance(x.get("round"), int)]
        return max(rounds) if rounds else 0

    def head_commit(self):
        commit = None
        for index, line in enumerate(self.lines):
            if line.get("kind") == "merge" and line.get("commit"):
                for later in self.lines[index + 1:]:
                    if (later.get("kind") == "tests_run" and later.get("node") == line.get("node")
                            and later.get("commit") == line["commit"] and later.get("exit_code") == 0):
                        commit = line["commit"]
                        break
        return commit or self.spec.get("build_commit")

    def is_approved(self, piece):
        verdict = self.latest_verdict(piece)
        if not (verdict and verdict.get("verdict") == "approved"):
            return False
        # a finished piece the owner opened again after its approval (factory reopen, or an explorer finding accepted
        # as a new test) runs again: its next round starts where the record left off
        later = self.lines[next((i for i, line in enumerate(self.lines) if line is verdict), len(self.lines)) + 1:]
        if any(line.get("kind") == "deviation" and line.get("node") == piece
               and line.get("failure_class") == "reopened" for line in later):
            return False
        # the owner sent the look back (factory design fix, design.py): the piece is built again as a new round
        return not _design().sent_back_after_approval(self.lines, piece)

    def merge_state(self, piece):
        """What an approved piece still lacks: "merge", "tests", or None when merged and tested."""
        approved_at = None
        for index, line in enumerate(self.lines):
            if line.get("kind") == "verdict" and line.get("node") == piece:
                approved_at = index if line.get("verdict") == "approved" else None
        if approved_at is None:
            return "merge"
        merge_at = None
        for index in range(approved_at + 1, len(self.lines)):
            line = self.lines[index]
            if line.get("kind") == "merge" and line.get("node") == piece:
                merge_at = index
        if merge_at is None:
            return "merge"
        for line in self.lines[merge_at + 1:]:
            if line.get("kind") == "tests_run" and line.get("node") == piece and line.get("exit_code") == 0:
                return None
        return "tests"

    def is_done(self, piece):
        """Done means approved, merged into the project, and the fast tests passed after the merge."""
        return self.is_approved(piece) and self.merge_state(piece) is None

    def is_held(self, piece):
        verdict = self.latest_verdict(piece)
        return bool(verdict and verdict.get("verdict") != "approved"
                    and "TESTS" in (verdict.get("rubric_fail") or []))

    def is_blocked(self, piece):
        return bool(_loop().blocked(piece, self.lines))

    def permitted_out_of_order(self, piece):
        return any(x.get("kind") == "piece_start" and x.get("node") == piece and x.get("out_of_order")
                   for x in self.lines)

    def startable(self, piece):
        if piece in self.running or self.is_approved(piece) or self.is_blocked(piece):
            return False
        # a failed-tests piece runs again as its next round only where the loop keeps the round limit
        # and opens the owner decision when the rounds run out
        if self.is_held(piece) and not self.own_calls:
            return False
        deps = self.by_id[piece].get("depends_on") or []
        return all(self.is_done(d) for d in deps) or self.permitted_out_of_order(piece)

    def state_of(self, piece):
        if piece in self.running:
            return "running"
        if self.is_done(piece):
            return "done"
        if self.is_held(piece):
            return "sent_back"
        if self.is_blocked(piece):
            return "stopped"
        return "ready" if self.startable(piece) else "waiting"

    # -- start of the run --------------------------------------------------

    def refuse_unsafe(self):
        kit = self.spec.get("kit_dir")
        if not kit:
            return None
        kit_path = _folded(kit)
        repo = Path(str(self.spec.get("repo") or ".")).resolve()
        for piece in self.pieces:
            for owned in list(piece.get("owns_files") or []) + list(piece.get("test_files") or []):
                target = _folded(repo / str(owned))
                if _same_or_nested(target, kit_path):
                    return ("the driver refuses to start: piece %s owns %s, which is inside the kit "
                            "folder this driver runs from" % (piece["id"], owned))
        return None

    def _closing_on_disk(self, span_id, wait_s=3.0):
        lib = importlib.import_module("factorylib")
        deadline = time.time() + wait_s
        while True:
            for item in lib.raw_lines(self.build_dir):
                if (item.get("kind") == "agent_call" and item.get("span_id") == span_id
                        and item.get("status") in ("done", "failed", "stopped")):
                    return item
            if time.time() >= deadline:
                return None
            time.sleep(0.05)

    def reconcile(self):
        """Close every call left open by an earlier driver whose process is gone (G1.16)."""
        latest, pids, span_call = {}, {}, {}
        for line in self.lines:
            if line.get("kind") == "agent_call" and line.get("call") and line.get("span_id"):
                span_call[line["span_id"]] = line["call"]
        for line in self.lines:
            if line.get("kind") != "agent_call":
                continue
            key = (line.get("call") or span_call.get(line.get("span_id")) or line.get("span_id")
                   or ("pid", line.get("pid")))
            if line.get("pid") is not None:
                pids[key] = line["pid"]
            merged = dict(latest.get(key) or {})
            merged.update({k: v for k, v in line.items() if v is not None})
            latest[key] = merged
        for key, line in list(latest.items()):
            if line.get("status") != "running":
                continue
            pid = pids.get(key, line.get("pid"))
            alive = isinstance(pid, int) and self.hooks.process_alive(pid)
            if alive:
                self.hooks.stop_process_group(pid)
                if getattr(self.hooks, "records_own_calls", False) and line.get("span_id"):
                    closed = self._closing_on_disk(line["span_id"])
                    if closed is not None:  # the program wrote its own closing line: one line per call
                        self.lines.append(closed)
                        continue
                reason = "stopped by the driver when it started again"
            else:
                reason = "its process was gone when the driver started again"
            closing = {"kind": "agent_call", "actor": line.get("actor", "maker"), "node": line.get("node"),
                       "round": line.get("round"), "pid": pid, "status": "stopped", "reason": reason}
            if line.get("call"):
                closing["call"] = line["call"]
            if line.get("span_id"):
                closing["span_id"] = line["span_id"]
            closing["started_by"] = line.get("started_by") or "drive"
            self.add(**closing)

    # -- one piece ---------------------------------------------------------

    def start_piece(self, piece):
        spec = self.by_id[piece]
        base = self.head_commit()
        worktree = self.worktrees.get(piece)
        if worktree is None:
            destination = str(importlib.import_module("copies").copy_folder(self.build_dir, piece))
            worktree = self.hooks.create_worktree(piece, base, destination)
            self.worktrees[piece] = worktree
        round_number = self.top_round(piece) + 1
        refresh = getattr(self.hooks, "bring_up_to_main", None)
        if callable(refresh) and round_number > 1:
            refresh(piece, worktree)
        real_base = getattr(self.hooks, "base_of", None)
        real_base = real_base(piece) if callable(real_base) else None
        base = real_base or base
        self.add("drive_start", node=piece, kit_folder=self.spec.get("kit_dir"),
                 commit=self.spec.get("kit_commit"), base=base, round=round_number)
        item = self.hooks.start_piece(piece, worktree, started_by="drive", round_number=round_number) or {}
        call = None
        if not self.own_calls:  # a hook that starts real calls writes its own line, one per launch
            number = self.maker_numbers.get(piece, 0) + 1
            self.maker_numbers[piece] = number
            call = "%s.maker.%d" % (piece, number)
            self.add("agent_call", actor="maker", node=piece, round=round_number, status="running",
                     started_by="drive", pid=item.get("pid"), session=item.get("session"), call=call)
        self.running[piece] = {"item": item, "worktree": worktree, "call": call, "round": round_number}
        return spec

    def close_own_call(self, piece, status="done", reason=None):
        entry = self.running.pop(piece, None)
        if entry is None or entry["call"] is None:
            return
        fields = {"actor": "maker", "node": piece, "round": entry["round"], "status": status,
                  "started_by": "drive", "pid": entry["item"].get("pid"), "call": entry["call"]}
        if reason:
            fields["reason"] = reason
        self.add("agent_call", **fields)

    def outside_paths(self, piece, paths):
        spec = self.by_id[piece]
        allowed = list(spec.get("owns_files") or []) + list(spec.get("test_files") or [])
        return [p for p in paths if not _covers(allowed, p)]

    def poll_running(self):
        for piece in list(self.running):
            outcome = self.hooks.poll_piece(piece)
            if outcome is not None:
                self.finish_piece(piece, outcome)

    def finish_piece(self, piece, outcome):
        entry = self.running[piece]
        self.close_own_call(piece)
        records = [r for r in (outcome.get("records") or []) if isinstance(r, dict)]
        done = bool(outcome.get("already_recorded"))
        failed_launch = outcome.get("launch_failed")
        approved = outcome.get("verdict") == "approved" and not failed_launch
        paths = []
        outside = []
        if approved:
            paths = list(self.hooks.changed_paths(piece, entry["worktree"]))
            outside = self.outside_paths(piece, paths)
        if outside:
            records = [r for r in records
                       if not (r.get("kind") == "verdict" and r.get("verdict") == "approved")]
        for record in records:
            self.ingest(record, done=done)
        self.summaries()
        verdict_here = [r for r in records if r.get("kind") == "verdict"]
        number = self.top_round(piece)
        if failed_launch:  # a launch that never ran is not a round: no verdict, the stop is on record
            if not any(r.get("kind") == "loop_stop" for r in records):
                reason = "stopped_by_owner" if outcome.get("owner_stop") else "launch_failed"
                self.add("loop_stop", node=piece, reason=reason, detail=str(failed_launch)[:400],
                         round=number, group=[piece] + self.dependents(piece))
                if reason == "launch_failed":
                    self.ask_launch_question(piece, failed_launch)
            return
        stopped_here = any(r.get("kind") == "loop_stop" for r in records)
        if outcome.get("contract_block") and not verdict_here:
            return  # no agent ran: the piece waits for the owner's approval, asked in start_ready
        if not verdict_here and not outside and not (stopped_here and self.is_held(piece)):
            number = outcome.get("round") if isinstance(outcome.get("round"), int) else number + 1
            self.add("verdict", node=piece, round=number, verdict=outcome.get("verdict") or "rejected",
                     rubric_pass=list(outcome.get("rubric_pass") or []),
                     rubric_fail=list(outcome.get("rubric_fail") or []),
                     judged_by=outcome.get("judged_by") or "kit", sent_back=outcome.get("sent_back"),
                     content_hash=outcome.get("content_hash"))
        elif approved and verdict_here and not outside:
            last = self.latest_verdict(piece)
            if last is not None and last.get("content_hash") is None and outcome.get("content_hash"):
                last["content_hash"] = outcome["content_hash"]
        if outside:
            return self.reject_own(piece, outcome, outside)
        if approved:
            return self.merge_and_test(piece, entry["worktree"], paths)
        if outcome.get("loop_stop") and not any(r.get("kind") == "loop_stop" for r in records):
            group = [piece] + self.dependents(piece)
            self.add("loop_stop", node=piece, reason=outcome["loop_stop"], group=group)
        elif not any(r.get("kind") == "loop_stop" for r in records):
            self.retry_or_stop(piece)

    def plain_name(self, piece):
        specs = self.spec.get("loop_specs") if isinstance(self.spec.get("loop_specs"), dict) else {}
        return (specs.get(piece) or {}).get("plain_name") or self.by_id[piece].get("plain_name") or piece

    def ask_launch_question(self, piece, detail):
        """A failed launch waits for the owner like any other stop: one question through the gate."""
        opener = getattr(self.hooks, "open_question", None)
        if not callable(opener):
            return
        if USAGE_MARK in str(detail or ""):
            return  # issue 13: the usage limit already opened its one question for the owner (spend.py)
        check = None
        try:
            check = importlib.import_module("factorylib").plain_check
        except Exception:
            pass
        question = launch_question(self.plain_name(piece), launch_reason(detail), check)
        try:
            opener(piece, question, LAUNCH_RECOMMEND)
        except Exception:  # the stop is already on record; a lost question must not end the driver
            pass

    def reject_own(self, piece, outcome, outside):
        number = self.top_round(piece) or outcome.get("round") or 1
        passed = [c for c in (outcome.get("rubric_pass") or [])]
        getter = getattr(self.hooks, "passing_criteria", None)
        ok = list(getter(piece)) if callable(getter) else []
        passed = passed + [c for c in ok if c not in passed]
        failed = [c for c in (outcome.get("rubric_fail") or []) if c != "OWN" and c not in ok] + ["OWN"]
        self.add("verdict", node=piece, round=number, verdict="rejected", judged_by="kit",
                 rubric_pass=passed, rubric_fail=failed,
                 sent_back="OWN: this piece changed files it does not own: %s. Nothing was merged."
                           % ", ".join(sorted(outside)))
        self.retry_or_stop(piece)

    def retry_or_stop(self, piece):
        allowed = int(self.by_id[piece].get("max_rounds") or self.spec.get("max_rounds") or 3)
        rejected = len([x for x in self.lines if x.get("kind") == "verdict" and x.get("node") == piece
                        and x.get("verdict") == "rejected"
                        and x.get("judged_by") == "kit" and "OWN" in (x.get("rubric_fail") or [])])
        if rejected >= allowed:
            self.add("loop_stop", node=piece, reason="round_limit", round=self.top_round(piece),
                     group=[piece] + self.dependents(piece))

    def red_pieces(self, besides):
        """Pieces `besides` depends on, directly or not, whose work failed the fast tests and is still sent back."""
        needed, queue = set(), [besides]
        while queue:
            for dep in self.by_id.get(queue.pop(), {}).get("depends_on") or []:
                if dep not in needed:
                    needed.add(dep)
                    queue.append(dep)
        return [p["id"] for p in self.pieces if p["id"] in needed and self.is_held(p["id"])]

    def proof_problem(self, piece):
        """The merge guard (Factory v3): a plain reason when a goal of the piece has not passed its
        contract (or been waived by the owner) for exactly the approved files, else None."""
        guard = getattr(self.hooks, "proof_problem", None)
        if not callable(guard):
            return None
        return guard(piece, (self.latest_verdict(piece) or {}).get("content_hash"))

    def leftover_problem(self, piece):
        """Red team 12, M1: a plain reason when a builder call of the piece left something running that Factory
        could not find or stop (looked for again now), else None. The copy is not merged until it is clean."""
        check = getattr(self.hooks, "leftover_problem", None)
        found = check(piece) if callable(check) else None
        if found:
            self.leftover_waits[piece] = str(found)
        else:
            self.leftover_waits.pop(piece, None)
        return found

    def merge_and_test(self, piece, worktree, paths, merged=None):
        if merged is None and self.red_pieces(piece):
            return  # never stack new work on a project whose tests are failing; it waits, approved
        if merged is None and self.leftover_problem(piece):
            return  # never merge a copy a builder's leftover may still change; it waits, approved, and is asked again
        if merged is None:
            problem = self.proof_problem(piece)
            if problem:
                self.add("verdict", node=piece, round=self.top_round(piece), verdict="rejected", judged_by="kit",
                         rubric_pass=[], rubric_fail=["PROOF"], sent_back=[problem])
                return
        if merged is None:
            try:
                commit = self.hooks.merge_files(piece, worktree, paths)
            except Exception as exc:
                if not getattr(exc, "merge_refused", False):
                    raise
                # the files about to be merged are not exactly the tested ones: nothing was merged
                self.add("verdict", node=piece, round=self.top_round(piece), verdict="rejected", judged_by="kit",
                         rubric_pass=[], rubric_fail=["PROOF"], sent_back=[str(exc)])
                return
            self.add("merge", node=piece, commit=commit, paths=list(paths),
                     content_hash=(self.latest_verdict(piece) or {}).get("content_hash"))
        else:
            commit = merged
        began = self._now()
        result = self.hooks.run_fast_tests(1) or {}
        seconds = round(max(0.0, self._now() - began), 3)
        code = result.get("exit_code", 1)
        self.add("tests_run", node=piece, commit=commit, exit_code=code,
                 groups=dict(result.get("groups") or {}), seconds=seconds)
        done_hook = getattr(self.hooks, "piece_done", None)
        if code == 0 and callable(done_hook):
            try:  # the explorer (explore.py) starts in the background when the settings ask for it
                done_hook(piece, commit)
            except Exception:
                pass
        if code != 0:
            number = self.top_round(piece)
            self.add("verdict", node=piece, round=number, verdict="rejected", judged_by="kit",
                     rubric_pass=list((self.latest_verdict(piece) or {}).get("rubric_pass") or []),
                     rubric_fail=["TESTS"],
                     sent_back=_tail(result.get("output") or "the fast tests failed after the merge").splitlines())

    # -- the loop ----------------------------------------------------------

    def stop_asked(self):
        for name in ("driver_stop_requested", "stop_requested"):
            check = getattr(self.hooks, name, None)
            if callable(check) and check():
                return True
        return False

    def recover_unmerged(self):
        """After a restart: merge and test every approved piece that was never merged and tested."""
        for piece in self.pieces:
            pid = piece["id"]
            if pid in self.running or not self.is_approved(pid) or self.is_done(pid):
                continue
            state = self.merge_state(pid)
            worktree = self.worktrees.get(pid)
            if worktree is None:
                base = None
                for line in self.lines:
                    if line.get("kind") == "drive_start" and line.get("node") == pid and line.get("base"):
                        base = line["base"]
                worktree = self.hooks.create_worktree(pid, base or self.head_commit(), str(
                    importlib.import_module("copies").copy_folder(self.build_dir, pid)))
                self.worktrees[pid] = worktree
            paths = list(self.hooks.changed_paths(pid, worktree))
            outside = self.outside_paths(pid, paths)
            if outside:
                self.reject_own(pid, {}, outside)
            else:
                self.merge_and_test(pid, worktree, paths)

    def stop_all(self):
        for piece in list(self.running):
            pid = self.running[piece]["item"].get("pid")
            if isinstance(pid, int):
                self.hooks.stop_process_group(pid)
            else:
                stopper = getattr(self.hooks, "stop_piece", None)
                if callable(stopper):
                    stopper(piece)
            self.close_own_call(piece, "stopped", "the driver was asked to stop")
        shutdown = getattr(self.hooks, "shutdown", None)
        if callable(shutdown):
            shutdown()  # no loop thread may start another launch, and no child is left alive
            self.running.clear()

    def contract_block(self, piece):
        """None, or why the piece's contracts are not approved as they are now (read live each time)."""
        check = getattr(self.hooks, "contract_block", None)
        found = check(piece) if callable(check) else None
        if not found:
            self.contract_waits.pop(piece, None)
            return None
        self.contract_waits[piece] = found.get("reason") if isinstance(found, dict) else str(found)
        asker = getattr(self.hooks, "open_contract_question", None)
        if callable(asker) and isinstance(found, dict) and found.get("question"):
            try:
                asker(piece, found["question"])
            except Exception:  # the wait is on the board either way; a lost question must not end the driver
                pass
        return found

    def start_ready(self):
        ready = [p["id"] for p in self.pieces if self.startable(p["id"])]
        if self.spec.get("mode") == "build":
            ready.sort(key=lambda pid: self.order[pid])  # Factory 5: one feature at a time, in plan order
        else:
            ready.sort(key=lambda pid: (-self.unblocks[pid], self.order[pid]))
        started = []
        for piece in ready:
            if len(self.running) >= self.limit:
                break
            if self.contract_block(piece):
                continue  # no agent starts before the owner approved this piece's contracts as they are
            self.start_piece(piece)
            started.append(piece)
        return started

    def owner_message(self):
        parts = []
        for piece in self.pieces:
            pid = piece["id"]
            state = self.state_of(pid)
            if state == "done":
                continue
            if state == "sent_back":
                parts.append("%s was sent back after the tests failed" % pid)
            elif state == "stopped":
                why = [x for x in self.lines if x.get("kind") == "loop_stop" and pid in (x.get("group") or [pid])]
                reason = (why[-1].get("reason") if why else None) or ""
                ran = any(x.get("node") == pid and x.get("kind") in ("drive_start", "agent_call") for x in self.lines)
                source = [x for x in why if x.get("node") not in (None, pid)] if why else []
                if not ran and source:
                    parts.append("%s did not run because %s stopped" % (pid, source[-1]["node"]))
                elif reason == "stopped_by_owner":
                    parts.append("%s was stopped by you" % pid)
                elif reason == "launch_failed":
                    why_text = launch_reason(why[-1].get("detail")) if why else ""
                    parts.append("%s stopped because its launch failed%s" % (
                        pid, " (%s)" % why_text if why_text else ""))
                else:
                    detail = (why[-1].get("why") if why else None) or ""
                    parts.append("%s stopped on a loop rule%s%s" % (
                        pid, " (%s)" % reason if reason else "",
                        ". What went wrong in the last try: %s" % str(detail).rstrip(".") if detail else ""))
            elif pid in self.contract_waits and not self.is_approved(pid):
                parts.append("%s waits for you to approve its contracts (%s)" % (pid, self.contract_waits[pid]))
            elif self.is_approved(pid):
                blockers = self.red_pieces(pid)
                parts.append("%s is approved but not merged%s" % (
                    pid, " because the tests fail after %s" % ", ".join(blockers) if blockers
                    else " because %s" % self.leftover_waits[pid] if pid in self.leftover_waits else ""))
            else:
                waits = [d for d in (piece.get("depends_on") or []) if not self.is_done(d)]
                parts.append("%s waits on %s" % (pid, ", ".join(waits) or "an owner decision"))
        return "waiting for the owner: " + "; ".join(parts)

    def summaries(self, final=False):
        """Plain summaries for the tries so far (the hook runs them in the background)."""
        writer = getattr(self.hooks, "write_summaries", None)
        if callable(writer):
            try:
                writer(final=final)
            except Exception:  # summaries are for reading; they never stop a build
                pass

    def result(self, code, message):
        self.summaries(final=True)
        return {"exit_code": code, "message": message.replace("\n", " ").strip(), "records": self.lines,
                "piece_states": {p["id"]: self.state_of(p["id"]) for p in self.pieces}}

    def pause(self):
        sleeper = getattr(self.hooks, "sleep", None)
        (sleeper or time.sleep)(self.poll_s)

    def run(self):
        refusal = self.refuse_unsafe()
        if refusal:
            return self.result(EXIT_REFUSED, refusal)
        clean = getattr(self.hooks, "clean_leftover_candidate", None)
        if clean:
            clean()
        self.reconcile()
        while True:
            self.poll_running()
            self.recover_unmerged()
            if all(self.is_done(p["id"]) for p in self.pieces):
                return self.result(EXIT_DONE, "all pieces are done")
            if self.stop_asked():
                count = len(self.running)
                self.stop_all()
                return self.result(EXIT_STOPPED, "the driver stopped on request (%d piece%s %s running)"
                                   % (count, "" if count == 1 else "s", "was" if count == 1 else "were"))
            started = self.start_ready()
            if not self.running and not started:
                return self.result(EXIT_OWNER, self.owner_message())
            self.pause()


def run_driver(spec, hooks):
    return _Driver(spec, hooks).run()


def strengthen_lines(records):
    """One plain line for every time Factory sent weak tests back to the test writer (loop.STRENGTHEN_KIND
    lines on the record), in order, so the owner sees each strengthening round."""
    kind = getattr(_loop(), "STRENGTHEN_KIND", "tests_strengthened")
    out = []
    for item in records or []:
        if isinstance(item, dict) and item.get("kind") == kind and isinstance(item.get("plain"), str):
            out.append(" ".join(item["plain"].split())[:300])
    return out


def run_tests(spec, hooks, times=1):
    """`factory tests --times N`: run the fast tests N times and record each run (G2.9)."""
    records, worst = [], 0
    for _ in range(max(1, int(times))):
        began = hooks.now()
        result = hooks.run_fast_tests(1) or {}
        code = result.get("exit_code", 1)
        worst = worst or code
        item = {"kind": "tests_run", "commit": spec.get("build_commit"), "exit_code": code,
                "groups": dict(result.get("groups") or {}),
                "seconds": round(max(0.0, hooks.now() - began), 3), "at": hooks.now()}
        if result.get("output"):
            item["output_tail"] = _tail(result["output"])
        records.append(item)
        recorder = getattr(hooks, "record", None)
        if callable(recorder):
            recorder(item)
    return {"exit_code": worst, "records": records}


def stop_call(call, build, hooks):
    """`factory stop <call>`: stop that call's process group only; refuse another build's call."""
    if call.get("build") != build:
        return 2
    if "status" in call and call.get("status") != "running":
        return 2  # a call that already ended may have a pid another process now owns
    pid = call.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return 2
    hooks.stop_process_group(pid)
    return 0


# ---------------------------------------------------------------------------
# launch gates (G2.6): a hand launch and an out-of-order start need a recorded reason
# ---------------------------------------------------------------------------

def _lib():
    return importlib.import_module("factorylib")


def _flag(argv, name):
    for index, item in enumerate(argv):
        if item == name and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith(name + "="):
            return item.split("=", 1)[1]
    return None


def _who():
    return os.environ.get("FACTORY_ACTOR") or "orchestrator"


def _plan_pieces(build_dir, cwd):
    sched = importlib.import_module("sched")
    plan = None
    try:
        cfg = json.loads((Path(cwd) / "factory.json").read_text(encoding="utf-8"))
        folder = cfg.get("plan_dir")
        if isinstance(folder, str) and folder:
            plan = Path(cwd) / folder
    except (OSError, ValueError, AttributeError):
        pass
    for base in (plan, Path(cwd), Path(build_dir)):
        if base is not None and (base / "GRAPH.yaml").is_file():
            return sched.parse_pieces((base / "GRAPH.yaml").read_text(encoding="utf-8"))
    return []


def _approved(build_dir):
    lib = _lib()
    latest = {}
    for line in lib.raw_lines(build_dir):
        if line.get("kind") == "verdict" and line.get("node"):
            latest[line["node"]] = line.get("verdict") == "approved"
    return {node for node, ok in latest.items() if ok}


def _refuse(text):
    sys.stderr.write("factory: %s\n" % text)
    return 1


def hand_gate(argv):
    """Returns (exit code or None, argv). None means the launch may go on."""
    argv = list(argv)
    split = argv.index("--") if "--" in argv else len(argv)
    flags = argv[:split]
    role = _flag(flags, "--role")  # the older --actor form is left as it was (the S0 tests use it)
    node = _flag(flags, "--node")
    if role not in HAND_ROLES or not node or os.environ.get("FACTORY_STARTED_BY") == "drive":
        return None, argv
    lib = _lib()
    try:
        build = lib.select_build(_flag(flags, "--build"))
    except lib.FactoryError:
        return None, argv
    if node not in {p["id"] for p in _plan_pieces(build.dir, os.getcwd())}:
        return None, argv
    by_hand = "--by-hand" in flags
    reason = (_flag(flags, "--reason") or "").strip()
    if not by_hand:
        return _refuse("a %s launch for piece %s must come from the driver (factory drive). "
                       "To launch it yourself pass --by-hand --reason \"why\"." % (role, node)), argv
    if not reason:
        return _refuse("--by-hand needs --reason \"why\", so the departure is on the record."), argv
    lib.append(build.dir, {"kind": "deviation", "rule": DRIVER_RULE, "node": node, "piece": node,
                           "expected": "started by the driver", "actual": "started by hand (%s)" % role,
                           "who": _who(), "decided_by": _who(), "reason": reason, "owner_told": "no",
                           "failure_class": "hand_launch"})
    os.environ["FACTORY_STARTED_BY"] = "hand"
    rest = [a for i, a in enumerate(argv) if a != "--by-hand"]
    if "--override-model" not in flags and "--role" not in flags:
        pruned, skip = [], False
        for item in rest:
            if skip:
                skip = False
            elif item == "--reason":
                skip = True
            elif not item.startswith("--reason="):
                pruned.append(item)
        rest = pruned
    if _flag(flags, "--input") is None and "--" not in argv:
        lib.append(build.dir, {"kind": "agent_call", "actor": role, "node": node, "started_by": "hand",
                               "status": "recorded", "call": _flag(flags, "--call") or "%s.%s.hand" % (node, role),
                               "start": lib.now(),
                               "note": "recorded as a hand launch; no prompt was given, so nothing was started"})
        print("factory: hand launch of %s for %s recorded; nothing was started because no --input was given."
              % (role, node))
        return 0, rest
    return None, rest


def _start_cmd(args):
    lib = _lib()
    build = lib.select_build(_flag(args, "--build"))
    names = [a for a in args if not a.startswith("--") and a not in (_flag(args, "--reason"), _flag(args, "--build"))]
    if not names:
        return _start_driver(args, build)
    piece = names[0]
    pieces = _plan_pieces(build.dir, os.getcwd())
    by_id = {p["id"]: p for p in pieces}
    if piece not in by_id:
        return _refuse("start: there is no piece named %s in the plan." % piece)
    missing = [d for d in by_id[piece]["lists"]["depends_on"] if d not in _approved(build.dir)]
    out_of_order = "--out-of-order" in args
    reason = (_flag(args, "--reason") or "").strip()
    if missing and not out_of_order:
        return _refuse("start: %s cannot start yet; it waits for %s, not approved. To start it anyway pass "
                       "--out-of-order --reason \"why\"." % (piece, ", ".join(missing)))
    if missing and not reason:
        return _refuse("start: --out-of-order needs --reason \"why\", so the departure is on the record.")
    if missing:
        lib.append(build.dir, {"kind": "deviation", "rule": ORDER_RULE, "node": piece, "piece": piece,
                               "expected": "%s approved before %s starts" % (", ".join(missing), piece),
                               "actual": "%s started without %s approved" % (piece, ", ".join(missing)),
                               "who": _who(), "decided_by": _who(), "reason": reason, "owner_told": "no",
                               "failure_class": "out_of_order"})
    lib.append(build.dir, {"kind": "piece_start", "node": piece, "started_by": "hand" if missing else "request",
                           "out_of_order": bool(missing), "start": lib.now()})
    print("factory: %s is released to start%s. The driver picks it up (factory drive)."
          % (piece, " out of order, reason recorded" if missing else ""))
    return 0


def _start_driver(args, build):
    log = open(str(Path(build.dir) / "driver.log"), "a")
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "drive"] + list(args),
                            stdout=log, stderr=log, start_new_session=True, cwd=os.getcwd())
    print("factory: driver started (process %d); log: %s" % (proc.pid, Path(build.dir) / "driver.log"))
    return 0


def _stop_cmd(args):
    lib = _lib()
    build = lib.select_build(_flag(args, "--build"))
    if "--driver" in args:
        stamp = str(time.time())
        (Path(build.dir) / "driver.stop").write_text(stamp + "\n", encoding="utf-8")
        print("factory: asked the driver of %s/%s to stop." % (build.project, build.id))
        return 0
    names = [a for a in args if not a.startswith("--") and a != _flag(args, "--build")]
    if not names:
        return _refuse("stop: name a call, or use --driver.")
    here = "%s/%s" % (build.project, build.id)
    lines = lib.raw_lines(build.dir)
    spans = {line.get("span_id") for line in lines
             if line.get("kind") == "agent_call" and line.get("span_id") and line.get("call") == names[0]}
    spans.add(names[0])
    found = None
    for line in lines:
        if line.get("kind") == "agent_call" and (line.get("call") == names[0] or line.get("span_id") in spans):
            found = dict(found or {}, **{k: v for k, v in line.items() if v is not None})
    if found is None:
        return _refuse("stop: %s is not a call of this build (%s); nothing was stopped." % (names[0], here))
    workspace = importlib.import_module("workspace")
    hooks = workspace.RealHooks({"build_dir": str(build.dir), "repo": os.getcwd()}, build, {})
    if found.get("status") == "running":  # the driver reads this mark to tell an owner stop from a failed launch
        try:
            with open(str(Path(build.dir) / "owner_stops.txt"), "a", encoding="utf-8") as mark:
                mark.write(names[0] + "\n")
        except OSError:
            pass
    code = stop_call({"call": names[0], "pid": found.get("pid"), "status": found.get("status"),
                      "build": found.get("build") or _build_of_dir(build)}, here, hooks)
    if code:
        if found.get("status") != "running":
            return _refuse("stop: %s has already ended (it is %s); nothing was stopped."
                           % (names[0], found.get("status") or "not started"))
        return _refuse("stop: %s has no process to stop." % names[0])
    span = found.get("span_id")
    deadline = time.time() + 3.0
    while time.time() < deadline:  # the stopped program closes its own line: one closing line per call
        if any(x.get("span_id") == span and x.get("status") in ("done", "failed", "stopped")
               for x in lib.raw_lines(build.dir) if x.get("kind") == "agent_call"):
            break
        time.sleep(0.05)
    else:
        closing = {"kind": "agent_call", "actor": found.get("actor"), "node": found.get("node"),
                   "call": names[0], "status": "stopped", "pid": found.get("pid"),
                   "started_by": found.get("started_by"), "round": found.get("round"),
                   "reason": "stopped with factory stop", "start": lib.now()}
        if span:
            closing["span_id"] = span
        lib.append(build.dir, closing)
    print("factory: stopped %s." % names[0])
    return 0


def _build_of_dir(build):
    """The project/id the build folder itself says it is (build.json), not the one asked for."""
    try:
        info = json.loads((Path(build.dir) / "build.json").read_text(encoding="utf-8"))
        project = info.get("project") or Path(build.dir).parent.name
        return "%s/%s" % (project, info.get("id") or Path(build.dir).name)
    except (OSError, ValueError, AttributeError):
        return "%s/%s" % (Path(build.dir).parent.name, Path(build.dir).name)


def _drive_cmd(args):
    workspace = importlib.import_module("workspace")
    spec, hooks, build = workspace.build_driver_spec(_flag(args, "--build"), os.getcwd())
    # held while the driver runs: the owner's approvals and waivers are refused meanwhile (contracts.py)
    lock = os.open(str(Path(build.dir) / "driver.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pass  # another driver of this build holds it: approvals are refused either way
        result = run_driver(spec, hooks)
    finally:
        os.close(lock)
    print("factory: " + result["message"])
    for line in strengthen_lines(result.get("records")):
        print("factory: tests made stronger: " + line)
    return result["exit_code"]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = sys.argv[1] if sys.argv[1:2] and sys.argv[1] in ("start", "drive", "stop") else None
    if command and argv == sys.argv[1:]:
        argv = argv[1:]
    lib = _lib()
    try:
        if command == "start":
            return _start_cmd(argv)
        if command == "stop":
            return _stop_cmd(argv)
        return _drive_cmd(argv)
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
