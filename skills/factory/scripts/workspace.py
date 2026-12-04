#!/usr/bin/env python3
"""Machine effects for the driver (E4): a git work copy per piece, merge, fast tests, processes.

`factory tests [--times N]` runs the project's fast tests and writes one `tests_run` line each.
Python 3.9 standard library only. Nothing here deletes a file.
"""

import importlib
import json
import os
import re
import shutil
import tempfile
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

GROUP_RE = re.compile(r"^group\s+(\w+):\s*(ok|FAIL)\b", re.M)
FAST_TESTS_DEFAULT = "bin/test"


def _git(repo, *args, check=False):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True,
                          check=check, timeout=120)


def _fast_cmd(cfg):
    tests = cfg.get("tests") if isinstance(cfg, dict) else None
    fast = tests.get("fast") if isinstance(tests, dict) else None
    cmd = fast.get("cmd") if isinstance(fast, dict) else None
    return cmd if isinstance(cmd, (str, list)) and cmd else FAST_TESTS_DEFAULT


class MergeRefused(RuntimeError):
    """The merge would not be exactly the tested files: nothing is merged, the piece is sent back."""

    merge_refused = True


class _Stopped(Exception):
    """The driver was asked to stop: no new launch may start."""


class _LaunchFailed(Exception):
    """A launch exited non-zero. That is a failed launch on the record, not a round."""


class _InstallFailed(Exception):
    """The project's install step failed in the merge candidate, so the fast tests could not run."""


class _OwnerStopped(_LaunchFailed):
    """The owner stopped this call with `factory stop <call>`: not a failed launch."""


ROLE_ARG = {"builder": "maker"}  # the loop says builder; the kit's settings call that role maker
JUNK_RE = re.compile(r"(^|/)(__pycache__/|\.DS_Store$)|\.pyc$")


class _LoopHooks(object):
    """What loop.run_piece needs for one piece, backed by `factory run --role` launches."""

    def __init__(self, owner, piece, spec):
        self.owner, self.piece, self.spec = owner, piece, spec
        self.questions = []
        self.own_outside = []
        self.round = 0
        self.retry_notes = []

    def record(self, item):
        if item.get("kind") == "agent_call":
            return  # factory run writes the one line for each launch (call, round, pid, started_by)
        if item.get("kind") == "verdict" and self.own_outside:
            outside, self.own_outside = self.own_outside, []
            ok = list(self.owner.own_passing.get(self.piece, []))
            fails = [c for c in (item.get("rubric_fail") or []) if c not in ok]
            if "OWN" not in fails:
                fails.append("OWN")
            item["rubric_fail"] = fails
            item["rubric_pass"] = list(item.get("rubric_pass") or []) + [
                c for c in ok if c not in (item.get("rubric_pass") or [])]
            sent = item.get("sent_back") or []
            sent = [sent] if isinstance(sent, str) else list(sent)
            item["sent_back"] = [self.own_text(outside)] + [
                x for x in sent if x != self.own_text(outside)
                and not (isinstance(x, str) and any(c in x for c in ok) and x.rstrip().endswith("ok"))]
        item = dict(item)
        item.setdefault("started_by", "drive")
        self.owner.collect(self.piece, item)

    @staticmethod
    def own_text(outside):
        return "OWN: this piece changed files it does not own: %s. Nothing was merged." % ", ".join(sorted(outside))

    def _round(self, role):
        """The round this launch belongs to: the builder opens the next one, the others join it."""
        if role in ("builder", "maker"):
            self.round = self.owner.top_round(self.piece) + 1
        return self.round if role in ("builder", "maker", "checker", "stuck-diagnosis") else None

    def now(self):
        return time.time()

    def launch(self, role, prompt, time_left_s=None, rejected_rounds=0, session=None, **fields):
        owner = self.owner
        count = owner.next_call_number(self.piece, role)
        call = "%s.%s.%d" % (self.piece, role, count)
        number = self._round(role)
        if role in ("builder", "maker") and self.retry_notes:
            notes, self.retry_notes = self.retry_notes, []
            try:
                with open(str(prompt), "a", encoding="utf-8") as stream:
                    stream.write("\n\nThe fast tests failed after your last approved work was merged. "
                                 "Sent back:\n" + "\n".join(notes) + "\n")
            except OSError:
                pass
        argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "run", "--role", ROLE_ARG.get(role, role),
                "--node", self.piece, "--call", call, "--input", str(prompt),
                "--cwd", owner.worktrees.get(self.piece, owner.repo), "--build", owner.build_name]
        if number:
            argv += ["--iteration", str(number)]
        if time_left_s:
            argv += ["--timeout", str(max(1, int(time_left_s)))]
        env = dict(os.environ, FACTORY_STARTED_BY="drive", FACTORY_BUILD=owner.build_name)
        if number:
            env["FACTORY_ROUND"] = str(number)
        with owner.lock:  # the stop flag and the child are set together, so a stop never misses a launch
            if owner.stopping:
                raise _Stopped()
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                                    cwd=owner.repo, start_new_session=True)
            owner.children[self.piece] = proc
        out, err = proc.communicate()
        owner.children.pop(self.piece, None)
        if owner.stopping:
            raise _Stopped()
        if proc.returncode != 0 and owner.owner_stopped(call):
            raise _OwnerStopped("%s was stopped by the owner with factory stop" % call)
        if proc.returncode != 0:
            message = ("launch of %s for %s ended with exit %s: %s"
                       % (role, self.piece, proc.returncode, (err or out or "no output").strip()[-300:]))
            owner.note_failed_call(self.piece, call, role, number, proc.pid, message)
            raise _LaunchFailed(message)
        return {"text": out, "pid": proc.pid, "session": owner.session_of(call), "exit_code": proc.returncode,
                "stderr": err, "company": role_company(owner.cfg, role)}

    def run_check(self, _node, round_number):
        """The piece's own check, in its copy. Red team 4, item 4: the contract runner's short environment
        (never the owner's), FACTORY_RESULTS in a fresh temporary folder outside the build folder, and no
        run at all when a project file links into the build folder or the command names it."""
        copies = importlib.import_module("copies")
        cmd = self.spec.get("check_cmd") or ""
        names = list(self.spec.get("criteria") or [])
        folder = self.owner.worktrees.get(self.piece, self.owner.repo)
        problem = copies.build_folder_problem(folder, self.owner.build_dir, [cmd])
        folders = None
        if not problem:
            try:
                folders = copies.command_folder(self.owner.build_dir, prefix="factory-check-")
            except copies.OutsideProblem as exc:
                problem = str(exc)
        if problem:
            return {"output": "Factory refused to run the piece's check: %s.\n" % problem, "exit_code": 126,
                    "passed": [], "failed": names, "unnamed": False}
        report = folders["results"]
        box = None
        try:
            try:
                args, shell, env, box = copies.boxed(cmd, folder, folders, self.owner.build_dir, self.owner.cfg,
                                                     {"FACTORY_RESULTS": str(report)}, "the piece's check")
            except importlib.import_module("sandbox").SandboxError as exc:
                return {"output": "Factory refused to run the piece's check: %s\n" % exc, "exit_code": 126,
                        "passed": [], "failed": names, "unnamed": False}
            done = subprocess.run(args, shell=shell, cwd=folder, capture_output=True, text=True, timeout=1800,
                                  env=env)
            output = (done.stdout or "") + (done.stderr or "")
            result = {"output": output, "exit_code": done.returncode}
            junit = self.owner.read_results(report, names)
        finally:
            if box is not None:
                box.close()
            copies.drop_folder(folders)
        if junit is not None:  # the check wrote a JUnit report: it decides, in any language
            result.update({"passed": junit["passed"], "failed": junit["failed"], "unnamed": junit["unnamed"],
                           "output": output.rstrip("\n") + "\n" + "\n".join(junit["lines"]) + "\n"})
            output = result["output"]
        if round_number == 0:
            return result  # the tests-first baseline, before any build
        outside = self.owner.outside_paths(self.piece)
        if outside:
            # the own-files check happens inside the round, before any approval can be written
            self.own_outside = outside
            if junit is not None:
                ok = list(junit["passed"])
            else:
                ok = [c for c in names if any(c in ln and ln.rstrip().endswith("ok") for ln in output.splitlines())]
            self.owner.own_passing[self.piece] = ok
            result.update({"passed": [], "failed": names,
                           "output": output.rstrip("\n") + "\n" + self.own_text(outside) + "\n"})
        return result

    def prepare_copy(self, _node, moment):
        """Before the tests-first step and every round: the latest finished work, then the packages."""
        return self.owner.prepare_copy(self.piece, moment)

    def stop_process(self, pid):
        self.owner.stop_process_group(pid)

    def process_alive(self, pid):
        return self.owner.process_alive(pid)

    def files_hash(self, paths):
        loop = importlib.import_module("loop")
        return loop.files_hash(self.owner.worktrees.get(self.piece, self.owner.repo), paths)

    def lock_test(self, path, sha256):
        self.owner.collect(self.piece, {"kind": "test_lock", "node": self.piece, "path": path, "sha256": sha256})

    def open_decision(self, question):
        open_gate(self.owner.build_name, self.piece, question, "Give it more tries, or stop it.")
        return None

    def contract_block(self, node):
        return self.owner.contract_block(self.piece)

    def contract_gate(self, node, round_number, content_hash):
        """Factory runs every goal this piece owns against its approved contract (proof.run_gate)."""
        return self.owner.contract_gate(self.piece, round_number, content_hash)

    def design_brief(self, node):
        """The design step (design.py): a web piece's brief from the designer, before its first builder round."""
        return self.owner.design_brief(self.piece)

    def design_review(self, node, round_number):
        """The design step (design.py): after the goals passed, screenshots and the design reviewer's findings."""
        return self.owner.design_review(self.piece, round_number)


def open_gate(build_name, piece, question, recommend, name=None):
    """Open one owner question on a stopped piece through `factory gate open` (the one gate path)."""
    lib = importlib.import_module("factorylib")
    try:
        return subprocess.run([sys.executable, str(SCRIPT_DIR / "factory.py"), "gate", "open", "--name",
                               name or "%s stopped" % piece, "--question", str(question), "--recommend",
                               str(recommend), "--node", piece, "--build", build_name],
                              capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, FACTORY_BUILD=build_name, FACTORY_ONE_WAIT_LINE="1"))
    except (OSError, subprocess.SubprocessError, lib.FactoryError):
        return None


class RealHooks(object):
    """The machine boundary the driver uses for real runs."""

    records_own_calls = True  # `factory run` writes the one call line for each launch

    def __init__(self, spec, build, cfg):
        self.spec, self.build, self.cfg = spec, build, cfg or {}
        self.repo = str(spec.get("repo") or os.getcwd())
        self.build_dir = Path(spec.get("build_dir") or ".")
        self.build_name = "%s/%s" % (getattr(build, "project", "?"), getattr(build, "id", "?"))
        self.worktrees, self.bases, self.children = {}, {}, {}
        self.threads, self.results, self.buffers = {}, {}, {}
        self.counts = {}
        self.own_passing = {}
        self.installed, self.install_made = {}, {}  # per piece: install inputs, what the install added
        self.design_files = {}  # per piece: the design brief file Factory wrote in its copy (design.py)
        self.stopping = False
        self.lock = threading.RLock()
        self.started_at = time.time()

    def piece_done(self, piece, commit):
        """A piece is merged and its tests passed: start the explorer on it in the background when the settings
        ask for it (explore.after_goals), or (Factory 5, build mode) when one of its goals is checked by the
        explorer. Its findings are never a goal result."""
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        wanted = "explorer" in (plan.get("criteria_check") or {}).values()
        return importlib.import_module("explore").launch_after_done(self.build_dir, self.build_name, self.repo,
                                                                    self.cfg, piece, commit, force=wanted)

    def open_question(self, piece, question, recommend):
        """The driver's question for a piece that could not start (same gate path as other stops)."""
        return open_gate(self.build_name, piece, question, recommend)

    # -- contracts (Factory v3): approved before a piece starts, run by Factory before approval -----

    def plan_folder(self):
        sched = importlib.import_module("sched")
        return sched._plan_dir(Path(self.repo), self.cfg)

    def _goals(self, piece):
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        return list(plan.get("criteria") or [])

    def contract_block(self, piece):
        """None, or {"reason", "question"} when the piece's contracts are not approved as they are now."""
        proof = importlib.import_module("proof")
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        return proof.block_reason(self.build_dir, self.plan_folder(), self._goals(piece), self.cfg,
                                  plan.get("plain_name"))

    def open_contract_question(self, piece, question):
        """Ask the owner once: no second question while one about this piece's contracts is open."""
        lib = importlib.import_module("factorylib")
        name = "%s contracts" % piece
        for span in lib.read_build(self.build_dir)["spans"]:
            if span.get("kind") == "wait" and span.get("gate") == name and span.get("status") == "running":
                return None
        return open_gate(self.build_name, piece, question,
                         "Read them with factory contracts show, then approve them if they are right.", name=name)

    def contract_gate(self, piece, round_number, content_hash):
        proof = importlib.import_module("proof")
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        ctx = {"build_dir": str(self.build_dir), "repo": self.repo, "worktree": self.worktrees.get(piece, self.repo),
               "folder": str(self.plan_folder()), "settings": self.cfg, "node": piece,
               "plain_name": plan.get("plain_name"), "goals": self._goals(piece),
               "owned": list(plan.get("owns_files") or []), "tests": list(plan.get("test_files") or []),
               "round": round_number, "content_hash": content_hash,
               "install_output": self.install_output(piece)}
        return proof.run_gate(ctx)

    def install_output(self, piece):
        """What the install step added in the piece's copy that still counts as install output: never
        tested as the piece's files and never merged (red team 4, item 1). The design brief Factory put in the
        copy (design.py) is left out the same way: it is Factory's file, not the piece's work."""
        worktree = self.worktrees.get(piece)
        if not worktree:
            return []
        made = importlib.import_module("copies").install_output(self.install_made.get(piece), worktree)
        return list(made) + [n for n in self.design_names(piece) if n not in made]

    # -- the design step (design.py): web pieces only ----------------------------------------------

    def design_names(self, piece):
        """The design brief file Factory wrote in the piece's copy (DESIGN.md, or DESIGN.factory.md), if any."""
        names = getattr(self, "design_files", None)
        if names is None:
            names = self.design_files = {}
        if piece not in names:
            lib = importlib.import_module("factorylib")
            found = [l.get("copy_file") for l in lib.raw_lines(self.build_dir)
                     if l.get("kind") == "design_brief" and l.get("node") == piece and l.get("copy_file")]
            names[piece] = sorted(set(found))
        return list(names[piece])

    def design_ctx(self, piece):
        """What design.make_brief and design.run_review need for one piece; contracts: its web goals only."""
        design = importlib.import_module("design")
        contracts = importlib.import_module("contracts")
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        try:
            items = contracts.contract_list(contracts.load_contracts(self.plan_folder()))
        except Exception:
            items = []
        goals = self._goals(piece)
        return {"build_dir": str(self.build_dir), "build_name": self.build_name, "settings_dir": self.repo,
                "cfg": self.cfg, "piece": piece, "plain_name": plan.get("plain_name") or piece,
                "purpose": plan.get("purpose"), "criteria": plan.get("criteria") or {},
                "copy": self.worktrees.get(piece), "contracts": design.design_contracts(goals, items),
                "goal_contracts": [c for c in items if c.get("goal") in goals],
                "plan_words": design.plan_words(self.plan_folder()), "started_by": "drive"}

    def design_brief(self, piece):
        """The designer's brief for a web piece (None for any other piece, or when the design step is off)."""
        design = importlib.import_module("design")
        if not design.settings(self.cfg).get("on"):
            return None
        ctx = self.design_ctx(piece)
        if not ctx["contracts"] or not ctx["copy"]:
            return None
        if self.stopping:
            raise _Stopped()
        result = design.make_brief(ctx)
        if result.get("copy_file"):
            self.design_files[piece] = sorted(set(self.design_names(piece)) | {result["copy_file"]})
        return "\n".join(design.builder_lines(result.get("brief"))) or None

    def design_review(self, piece, round_number):
        """Screenshots of the piece's real app and the design reviewer's findings (a record, never a verdict)."""
        design = importlib.import_module("design")
        if self.stopping or not design.settings(self.cfg).get("on"):
            return None
        ctx = self.design_ctx(piece)
        if not ctx["contracts"] or not ctx["copy"]:
            return None
        ctx["round"] = round_number
        try:
            return design.run_review(ctx)
        except Exception as exc:  # noqa: BLE001  the review never changes the piece's result
            self.record({"kind": "design_review", "node": piece, "round": round_number, "result": "failed",
                         "verdict": None, "note": "the design review could not run (%s: %s)"
                         % (type(exc).__name__, str(exc)[:200])})
            return None

    def proof_problem(self, piece, content_hash):
        """The merge guard: None when every goal of the piece has a current result (passed for the contract
        approved as it is now, or waived by the owner's current decision) for exactly these files, and for
        exactly the tree the copy holds now (red team 3, item 5: no result without a tested tree counts)."""
        proof = importlib.import_module("proof")
        tree = None
        worktree = self.worktrees.get(piece)
        if worktree:
            try:
                tree = proof.candidate_commit(worktree, self.install_output(piece))[1]
            except proof.GateProblem:
                tree = None
        return proof.proof_problem(self.build_dir, piece, self._goals(piece), content_hash, self.plan_folder(),
                                   tree)

    def leftover_problem(self, piece):
        """Red team 12, M1: the merge waits while a builder call of the piece left something running that Factory
        could not find or stop (agents.builder_leftover_problem looks again, by process id); None when clean."""
        return importlib.import_module("agents").builder_leftover_problem(self.build_dir, piece)

    # -- plain summaries -----------------------------------------------------

    def write_summaries(self, final=False):
        """Start `factory plain` for this build in the background, so every try gets a plain summary
        on the board while the build runs. One at a time; never blocks or fails the build.
        Does nothing without a summaries role in factory.json."""
        roles = self.cfg.get("roles") if isinstance(self.cfg.get("roles"), dict) else {}
        role = roles.get("summaries")
        if not isinstance(role, dict) or not role.get("runner"):
            return None
        with self.lock:
            proc = getattr(self, "_plain_proc", None)
            if proc is not None and proc.poll() is None:
                self._plain_again = True
                return proc
            self._plain_again = False
            argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "plain", "--build", self.build_name,
                    "--limit", "200" if final else "40"]
            try:
                folder = self.build_dir / "messages"
                folder.mkdir(parents=True, exist_ok=True)
                with open(str(folder / "plain-summaries.log"), "a") as log:
                    self._plain_proc = subprocess.Popen(argv, cwd=self.repo, stdin=subprocess.DEVNULL,
                                                        stdout=log, stderr=subprocess.STDOUT)
            except (OSError, ValueError):
                self._plain_proc = None
            return self._plain_proc

    # -- records -----------------------------------------------------------

    def record(self, item):
        lib = importlib.import_module("factorylib")
        item = dict(item)
        item.pop("at", None)
        item.setdefault("start", lib.now())
        lib.append(self.build_dir, item)

    def collect(self, piece, item):
        lib = importlib.import_module("factorylib")
        item = dict(item)
        item.setdefault("start", lib.now())
        with self.lock:
            lib.append(self.build_dir, item)
            self.buffers.setdefault(piece, []).append(item)

    def next_call_number(self, piece, role):
        """The next call number for piece and role, counted on past the highest one on the record."""
        lib = importlib.import_module("factorylib")
        with self.lock:
            key = (piece, role)
            top = self.counts.get(key, 0)
            pattern = re.compile(r"^%s\.%s\.(\d+)$" % (re.escape(piece), re.escape(role)))
            for line in lib.raw_lines(self.build_dir):
                match = pattern.match(str(line.get("call") or ""))
                if match:
                    top = max(top, int(match.group(1)))
            self.counts[key] = top + 1
            return top + 1

    def top_round(self, piece):
        """The highest round with a verdict (or an owner-granted next round) for the piece on the record."""
        lib = importlib.import_module("factorylib")
        top = 0
        for line in lib.raw_lines(self.build_dir):
            if line.get("node") != piece:
                continue
            if line.get("kind") == "verdict" and isinstance(line.get("round"), int):
                top = max(top, line["round"])
            elif (line.get("kind") == "deviation" and isinstance(line.get("next_round"), int)
                  and line.get("failure_class") in ("reopened", "more_rounds", "rule_changed")):
                top = max(top, line["next_round"] - 1)
        return top

    def owner_stopped(self, call):
        """True when `factory stop <call>` asked for this call to end (it leaves a mark before it stops anything)."""
        try:
            marks = (self.build_dir / "owner_stops.txt").read_text(encoding="utf-8").split()
        except OSError:
            return False
        return call in marks

    def note_failed_call(self, piece, call, role, number, pid, message):
        """A launch that failed leaves its error on the record; if the call has no line yet, this is it."""
        lib = importlib.import_module("factorylib")
        with self.lock:
            if any(line.get("call") == call for line in lib.raw_lines(self.build_dir)):
                return
            lib.append(self.build_dir, {"kind": "agent_call", "actor": role, "node": piece, "call": call,
                                        "round": number, "pid": pid, "status": "failed",
                                        "started_by": "drive", "failure_class": "env-tooling",
                                        "notes": message[:400], "start": lib.now(), "end": lib.now()})

    def outside_paths(self, piece):
        """Changed files in the piece's copy that the piece does not own (case folded)."""
        drive = importlib.import_module("drive")
        plan = self.spec["loop_specs"].get(piece, {}) if isinstance(self.spec.get("loop_specs"), dict) else {}
        allowed = [str(x).casefold() for x in list(plan.get("owns_files") or []) + list(plan.get("test_files") or [])]
        worktree = self.worktrees.get(piece)
        if not worktree:
            return []
        return [p for p in self.changed_paths(piece, worktree) if not drive._covers(allowed, p.casefold())]

    def session_of(self, call):
        lib = importlib.import_module("factorylib")
        session = None
        for line in lib.raw_lines(self.build_dir):
            if line.get("call") == call and line.get("session"):
                session = line["session"]
        return session

    # -- copies and merges -------------------------------------------------

    def create_worktree(self, piece, base_commit, destination):
        dest = Path(destination)
        runner = importlib.import_module("runner")
        if runner.inside_folder(dest, self.build_dir):
            # the build folder holds the record and its key; no agent or project command works in it
            raise RuntimeError("could not make the work copy for %s: %s is inside the build folder; piece copies "
                               "live in %s" % (piece, dest, importlib.import_module("copies").copies_root(
                                   self.build_dir)))
        if (dest / ".git").exists():
            self.worktrees[piece] = str(dest)
            # the copy is still on the commit it was made from: that is its real starting point
            found = _git(self.repo, "merge-base", "HEAD", _git(str(dest), "rev-parse", "HEAD").stdout.strip())
            real = found.stdout.strip() if found.returncode == 0 and found.stdout.strip() else None
            self.bases[piece] = real or self.bases.get(piece) or base_commit
            return str(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        branch = "factory-%s-%s" % (self.build_name.replace("/", "-"), piece)
        # a new copy starts from the latest integrated commit at the moment the piece starts
        base_commit = importlib.import_module("copies").newest_start(self.repo, base_commit)
        done = _git(self.repo, "worktree", "add", "-B", branch, str(dest), str(base_commit or "HEAD"))
        if done.returncode:
            raise RuntimeError("could not make the work copy for %s: %s" % (piece, done.stderr.strip()))
        self.worktrees[piece] = str(dest)
        self.bases[piece] = base_commit
        return str(dest)

    def bring_up_to_main(self, piece, worktree):
        """Reused copy, main moved: merge main into the copy and make the new main its starting point."""
        main = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        if not main or not (Path(worktree) / ".git").exists():
            return
        if _git(worktree, "merge-base", "--is-ancestor", main, "HEAD").returncode == 0:
            return  # main is already inside the copy
        done = _git(worktree, "merge", "--no-edit", main)
        if done.returncode:
            _git(worktree, "merge", "--abort")
            return
        self.bases[piece] = main

    # -- step 2: results in any language, installed packages, the latest finished work ------------

    def results_path(self, piece, round_number):
        return importlib.import_module("copies").results_path(self.build_dir, piece, round_number)

    def read_results(self, path, criteria):
        return importlib.import_module("copies").read_results(path, criteria)

    def _plain_name(self, piece):
        return ((self.spec.get("loop_specs") or {}).get(piece) or {}).get("plain_name") or piece

    def prepare_copy(self, piece, moment):
        """None when the copy holds the latest finished work and the installed packages; else the
        stop for the loop: {"reason", "question", "why"}."""
        copies = importlib.import_module("copies")
        worktree = self.worktrees.get(piece)
        if not worktree:
            return None
        mine = self.changed_paths(piece, worktree)
        new_base, problem = copies.bring_up_to_date(self.repo, worktree, self.bases.get(piece), mine,
                                                    self._plain_name(piece))
        if problem:
            return problem
        if new_base:
            self.bases[piece] = new_base
        cmd, timeout = copies.install_setting(self.cfg)
        if not cmd:
            return None
        inputs = copies.install_inputs(worktree, cmd)
        if self.installed.get(piece) == inputs:
            return None
        lib = importlib.import_module("factorylib")
        start = lib.now()
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        protected = (list(plan.get("owns_files") or []) + list(plan.get("test_files") or [])
                     + list(plan.get("check_files") or []))
        result = copies.run_install(worktree, cmd, timeout, protected=protected, build_dir=self.build_dir,
                                    cfg=self.cfg)
        refused = result.get("refused") or []
        good = result["exit_code"] == 0 and not result["timed_out"] and not refused and not result.get("outside")
        text = cmd if isinstance(cmd, str) else " ".join(str(x) for x in cmd)
        tail = "\n".join((result["output"] or "").strip().splitlines()[-copies.INSTALL_TAIL:])
        if refused:
            plain = ("The project's install step changed the project's own files in this piece's copy, not only "
                     "the installed packages, so the piece stopped.")
        elif result.get("outside"):
            plain = "Factory refused the install because something points into its build folder, so the piece stopped."
        else:
            plain = ("The project's packages were installed in this piece's copy." if good else
                     "The project's install step failed in this piece's copy, so the piece stopped.")
        fields = {"kind": "command", "actor": "orchestrator", "node": piece, "step": "install", "cmd": text,
                  "status": "done" if good else "failed", "exit_code": result["exit_code"],
                  "timed_out": result["timed_out"], "time_limit_s": timeout, "duration_s": result["seconds"],
                  "start": start, "end": lib.now(), "notes": tail[-600:], "started_by": "drive", "plain": plain}
        if refused:
            fields["changed_files"] = ["%s (%s)" % (name, why) for name, why in refused][:20]
        if not good:
            fields.update({"stop_reason": "error", "failure_class": "env-tooling"})
        self.record(fields)
        self.install_made.setdefault(piece, {}).update(result["made"])
        if result.get("outside"):
            return copies.install_outside_problem(self._plain_name(piece), result)
        if refused:
            return copies.install_changed_problem(self._plain_name(piece), cmd, result)
        if not good:
            return copies.install_problem(self._plain_name(piece), cmd, result)
        self.installed[piece] = inputs
        return None

    def passing_criteria(self, piece):
        """Criteria whose own test passed in the round that was rejected for OWN."""
        return list(self.own_passing.pop(piece, []))

    def base_of(self, piece):
        return self.bases.get(piece)

    def changed_paths(self, piece, worktree):
        names = set()
        base = self.bases.get(piece)
        if not base:
            found = _git(worktree, "merge-base", "HEAD", _git(self.repo, "rev-parse", "HEAD").stdout.strip())
            base = found.stdout.strip() if found.returncode == 0 else None
        if base:
            diff = _git(worktree, "diff", "--name-only", str(base), "HEAD")
            names.update(x for x in diff.stdout.splitlines() if x)
        status = _git(worktree, "status", "--porcelain", "-uall")
        for line in status.stdout.splitlines():
            if len(line) > 3:
                names.add(line[3:].split(" -> ")[-1].strip('"'))
        made = self.install_made.get(piece)
        if made:  # what the install step added (node_modules/, .venv/) is never the piece's work
            copies = importlib.import_module("copies")
            names = set(n for n in names if not copies.made_by_install(made, worktree, n))
        brief = set(self.design_names(piece))  # the design brief Factory wrote there (design.py)
        return sorted(n for n in names if not JUNK_RE.search(n) and n not in brief)

    def _candidate_mark(self):
        return Path(self.build_dir) / "candidate.json"

    def _remove_candidate_dir(self, folder, root=None):
        if folder:
            _git(self.repo, "worktree", "remove", "--force", str(folder))
        _git(self.repo, "worktree", "prune")
        if root:
            try:
                os.rmdir(root)  # only the empty temporary folder that held the work copy
            except OSError:
                pass

    def clean_leftover_candidate(self):
        """Remove a candidate left by a driver that was killed (its folder is noted in the build folder)."""
        mark = self._candidate_mark()
        folder = root = None
        try:
            noted = json.loads(mark.read_text(encoding="utf-8"))
            folder, root = noted.get("dir"), noted.get("root")
        except (OSError, ValueError, AttributeError):
            pass
        self._remove_candidate_dir(folder, root)
        if folder:
            mark.write_text("{}", encoding="utf-8")

    def _drop_candidate(self):
        held = getattr(self, "candidate", None)
        self.candidate = None
        if held:
            self._remove_candidate_dir(held["dir"], held.get("root"))
            self._candidate_mark().write_text("{}", encoding="utf-8")

    def _approved_hash(self, piece):
        """The content hash on the piece's newest verdict, when that verdict is an approval (sealed lines)."""
        lib = importlib.import_module("factorylib")
        found = None
        for line in lib._trusted_lines(self.build_dir):
            if line.get("kind") == "verdict" and line.get("node") == piece:
                found = line
        if found is None or found.get("verdict") != "approved":
            return None
        return found.get("content_hash")

    def _snapshot_hash(self, piece, commit):
        """The content hash of exactly the files in `commit`, checked out on their own (never the live copy)."""
        loop = importlib.import_module("loop")
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        root = tempfile.mkdtemp(prefix="factory-merge-check-")
        folder = os.path.join(root, "c")
        try:
            made = _git(self.repo, "worktree", "add", "--detach", folder, commit)
            if made.returncode:
                raise MergeRefused("Factory could not check out the files it was about to merge (%s)"
                                   % made.stderr.strip()[:200])
            return loop.content_hash(folder, list(plan.get("owns_files") or []), list(plan.get("test_files") or []))
        finally:
            self._remove_candidate_dir(folder, root)

    @staticmethod
    def _entries(repo, treeish, paths=None):
        """{path: (mode, object)} of a commit or tree (only `paths` when given). Raises MergeRefused."""
        done = _git(repo, "ls-tree", "-r", "-z", "--full-tree", treeish)
        if done.returncode:
            raise MergeRefused("Factory could not read the files of %s (%s)" % (treeish[:12], done.stderr.strip()[:200]))
        out = {}
        for item in done.stdout.split("\0"):
            if not item:
                continue
            meta, name = item.split("\t", 1)
            mode, _kind, obj = meta.split()
            if paths is None or name in paths:
                out[name] = (mode, obj)
        return out

    def _changed_between(self, base, tree):
        """Every path that differs between the piece's starting commit and the tested tree. Raises MergeRefused."""
        done = subprocess.run(["git", "-C", str(self.repo), "diff", "--name-only", "-z", "--no-renames",
                               "--no-ext-diff", base, tree], capture_output=True, timeout=120)
        if done.returncode:
            raise MergeRefused("Factory could not compare the tested files with where the piece started (%s)"
                               % done.stderr.decode("utf-8", "replace").strip()[:200])
        return [x.decode("utf-8", "replace") for x in done.stdout.split(b"\0") if x]

    def before_build_commit(self):
        """The project's commit when this build started: the starting commit of the build's first piece copy on the
        record (its first drive_start line), else the commit the driver found when it started (build_commit)."""
        for line in self.spec.get("existing_records") or []:
            if isinstance(line, dict) and line.get("kind") == "drive_start" and line.get("base"):
                return str(line["base"])
        return self.spec.get("build_commit") or None

    def before_build_problem(self, piece, tree, names):
        """Issue 27: the plain reason a merge must not happen because it deletes or replaces a file that existed
        before this build and that the piece does not own (its owned files and its test files), else None. Files
        the build made itself (not in the starting commit) may go. Fails closed when the starting commit cannot be
        read."""
        if not names:
            return None
        before = self.before_build_commit()
        if not before:
            return ("KEEP: nothing was merged, because Factory could not tell which files were there before this "
                    "build, so it cannot show that the merge deletes or replaces none of them.")
        plan = (self.spec.get("loop_specs") or {}).get(piece) or {}
        # a test the owner accepted from an explorer finding is a NEW file (explore.accept): it never takes the
        # place of a file that was there, so only the plan's own test files are allowed to replace one
        accepted = {t.get("path") for t in plan.get("explorer_tests") or [] if isinstance(t, dict)}
        allowed = list(plan.get("owns_files") or []) + [p for p in plan.get("test_files") or [] if p not in accepted]
        covers = importlib.import_module("drive")._covers
        wanted = set(names)
        old = self._entries(self.repo, before, wanted)
        new = self._entries(self.repo, tree, wanted)
        hit = []
        for name in sorted(wanted):
            if name not in old or covers(allowed, name):
                continue
            if name not in new:
                hit.append("%s (deleted)" % name)
            elif new[name] != old[name]:
                hit.append("%s (replaced)" % name)
        if not hit:
            return None
        shown = ", ".join(hit[:3]) + (" and %d more" % (len(hit) - 3) if len(hit) > 3 else "")
        return ("KEEP: nothing was merged, because the piece would delete or replace files that were in the project "
                "before this build and that it does not own: %s. Factory never deletes or overwrites anything that "
                "existed before the build; only scratch the build made itself, or files the plan gives this piece, "
                "may change." % shown)

    def merge_files(self, piece, worktree, paths):
        """Build a candidate (main plus exactly the tested files of the piece) in a temporary work copy.

        Red team 3, items 3 and 4. Immediately before merging: take the piece's files as a commit, hash
        exactly those files again and require the approved verdict's hash and every goal result's hash (and
        the tree the contract runs tested); then apply the git diff of that commit (deletions, file modes and
        links as they are, never followed), check every git step, and compare the candidate's files with the
        tested ones before anything is recorded. Main does not move here. Raises MergeRefused."""
        proof = importlib.import_module("proof")
        try:
            snapshot, tree = proof.candidate_commit(worktree, self.install_output(piece))
        except proof.GateProblem as exc:
            raise MergeRefused("Factory could not take the piece's files to merge them (%s)" % exc)
        approved = self._approved_hash(piece)
        now = self._snapshot_hash(piece, snapshot)
        if not approved or not now or now != approved:
            raise MergeRefused("PROOF: nothing was merged, because the piece's files changed after they were "
                               "approved and checked (or their fingerprint is missing), so they are not the files "
                               "that passed.")
        problem = proof.proof_problem(self.build_dir, piece, self._goals(piece), now, self.plan_folder(), tree)
        if problem:
            raise MergeRefused(problem)
        base = self.bases.get(piece)
        if not base:
            found = _git(worktree, "merge-base", "HEAD", _git(self.repo, "rev-parse", "HEAD").stdout.strip())
            base = found.stdout.strip() if found.returncode == 0 else None
        if not base:
            raise MergeRefused("Factory could not find where the piece's copy started, so nothing was merged")
        # red team 4, item 1: every change the contract runs tested must be merged. A tested change that is not
        # among the files to merge (install output that changed a project file, a file left out) stops the merge.
        tested = self._changed_between(base, tree)
        dropped = sorted(set(tested) - set(paths))
        if dropped:
            shown = ", ".join(dropped[:3]) + (" and %d more" % (len(dropped) - 3) if len(dropped) > 3 else "")
            raise MergeRefused("PROOF: nothing was merged, because the contract runs tested changes that would "
                               "not be merged (%s), so the merge would not be the tested work." % shown)
        # issue 27: never delete or overwrite anything that existed before this build. A merge that deletes or replaces
        # a file that was in the project when the build started, and that this piece does not own, is refused.
        kept = self.before_build_problem(piece, tree, sorted(set(paths) | set(tested)))
        if kept:
            raise MergeRefused(kept)
        literal = [":(literal)%s" % p for p in paths]
        diff = subprocess.run(["git", "-C", str(self.repo), "diff", "--binary", "--full-index", "--no-renames",
                               "--no-ext-diff", "--no-textconv", base, snapshot, "--"] + literal,
                              capture_output=True, timeout=120) if paths else None
        if diff is not None and diff.returncode:
            raise MergeRefused("Factory could not read the piece's changes (%s)" % diff.stderr.decode("utf-8", "replace")[:200])
        self._drop_candidate()
        self.clean_leftover_candidate()
        head = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        folder = tempfile.mkdtemp(prefix="factory-candidate-")
        cand = folder + "/c"
        self._candidate_mark().write_text(json.dumps({"dir": cand, "root": folder}), encoding="utf-8")
        made = _git(self.repo, "worktree", "add", "--detach", cand, head)
        if made.returncode:
            self._remove_candidate_dir(cand, folder)
            raise RuntimeError("could not make the candidate for %s: %s" % (piece, made.stderr.strip()))

        def refuse(text):
            self._remove_candidate_dir(cand, folder)
            self._candidate_mark().write_text("{}", encoding="utf-8")
            raise MergeRefused(text)

        if diff is not None and diff.stdout:
            applied = subprocess.run(["git", "-C", cand, "apply", "--index", "--binary", "--whitespace=nowarn", "-"],
                                     input=diff.stdout, capture_output=True, timeout=120)
            if applied.returncode:
                refuse("Factory could not apply the piece's tested changes to the project (%s)"
                       % applied.stderr.decode("utf-8", "replace").strip()[:200])
        done = _git(cand, "-c", "user.name=factory", "-c", "user.email=factory" + chr(64) + "localhost.invalid",
                    "commit", "-q", "--allow-empty", "--no-verify", "-m", "factory: %s approved" % piece)
        if done.returncode:
            refuse("Factory could not record the merge (%s)" % done.stderr.strip()[:200])
        found = _git(cand, "rev-parse", "--verify", "HEAD")
        if found.returncode or not found.stdout.strip():
            refuse("Factory could not read the merge it made")
        commit = found.stdout.strip()
        expected = self._entries(self.repo, head)
        every = sorted(set(paths) | set(tested))
        tested_entries = self._entries(self.repo, tree, every)
        for name in every:
            if name in tested_entries:
                expected[name] = tested_entries[name]
            else:
                expected.pop(name, None)
        if self._entries(self.repo, commit) != expected:
            refuse("PROOF: nothing was merged, because the merged files would not be exactly the tested files")
        self.candidate = {"piece": piece, "dir": cand, "root": folder, "commit": commit}
        return commit

    # -- tests -------------------------------------------------------------

    def run_fast_tests(self, times=1):
        """Run the fast tests on the candidate if one is waiting; only a pass moves main forward."""
        copies = importlib.import_module("copies")
        held = getattr(self, "candidate", None)
        cmd = _fast_cmd(self.cfg)
        where = held["dir"] if held else self.repo
        folders = None
        try:
            outside = copies.build_folder_problem(where, self.build_dir, [cmd])
            if outside:
                raise _InstallFailed("Factory refused to run the fast tests: %s." % outside)
            prepared = copies.install_for_tests(self.cfg, held["dir"], self.build_dir) if held else None
            if prepared:  # the candidate copy needs the project's packages too; without them, no test ran
                raise _InstallFailed(prepared)
            try:
                folders = copies.command_folder(self.build_dir, prefix="factory-fast-")
            except copies.OutsideProblem as exc:
                raise _InstallFailed("Factory refused to run the fast tests: %s." % exc)
            # the contract runner's short environment, never the owner's (red team 4, item 4), inside
            # Factory's sandbox when it is on
            try:
                args, shell, env, box = copies.boxed(cmd, where, folders, self.build_dir, self.cfg,
                                                     what="the fast tests")
            except importlib.import_module("sandbox").SandboxError as exc:
                raise _InstallFailed(str(exc))
            try:
                done = subprocess.run(args, shell=shell, cwd=where, capture_output=True, text=True,
                                      timeout=900, env=env)
            finally:
                if box is not None:
                    box.close()
            code, output = done.returncode, (done.stdout or "") + (done.stderr or "")
        except _InstallFailed as exc:
            code, output = 1, str(exc)
        except (FileNotFoundError, PermissionError) as exc:
            code, output = 127, str(exc)
        finally:
            copies.drop_folder(folders)
        if code == 127:
            output = output.rstrip() + "\nfast tests command was not found"
        if held:
            if code == 0:
                moved = _git(self.repo, "merge", "--ff-only", held["commit"])
                if moved.returncode:
                    code, output = 1, output + "\nmain could not take the merge: " + moved.stderr.strip()
            self._drop_candidate()
        return {"exit_code": code, "groups": {m.group(1): m.group(2) for m in GROUP_RE.finditer(output)},
                "output": output}

    # -- processes ---------------------------------------------------------

    def process_alive(self, pid):
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True

    def stop_process_group(self, pid):
        """Stop one saved process group. Never the driver's own group, never a process we did not save."""
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return
        try:
            if pid == os.getpgrp() or os.getpgid(pid) != pid:
                return
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(30):
            if not self.process_alive(pid):
                return
            time.sleep(0.1)
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def stop_piece(self, piece):
        proc = self.children.get(piece)
        if proc is not None:
            self.stop_process_group(proc.pid)

    def shutdown(self, wait_s=15.0):
        """Stop the loop threads: no new launch starts, every child is stopped, the threads are joined."""
        with self.lock:
            self.stopping = True
            procs = list(self.children.values())
        for proc in procs:
            self.stop_process_group(proc.pid)
        deadline = time.time() + wait_s
        for thread in list(self.threads.values()):
            thread.join(max(0.0, deadline - time.time()))
        with self.lock:
            procs = list(self.children.values())
        for proc in procs:  # a launch that slipped in during the join
            self.stop_process_group(proc.pid)

    def now(self):
        return time.time()

    def driver_stop_requested(self):
        mark = self.build_dir / "driver.stop"
        try:
            return mark.stat().st_mtime > self.started_at
        except OSError:
            return False

    stop_requested = driver_stop_requested

    # -- one piece's loop in a thread --------------------------------------

    def start_piece(self, piece, worktree, started_by="drive", round_number=1):
        loop = importlib.import_module("loop")
        lib = importlib.import_module("factorylib")
        plan = self.spec["loop_specs"][piece]
        every = lib.raw_lines(self.build_dir)
        span_node = {x.get("span_id"): x.get("node") for x in every
                     if x.get("kind") == "agent_call" and x.get("span_id") and x.get("node")}
        existing = [x for x in every if x.get("node") == piece]
        for line in every:  # time spent by earlier launches of this piece still counts after a restart
            if (line.get("kind") == "agent_call" and not line.get("node")
                    and span_node.get(line.get("span_id")) == piece
                    and isinstance(line.get("duration_s"), (int, float))):
                existing.append({"kind": "agent_call", "node": piece, "seconds": line["duration_s"]})
        notes = []
        last = None
        for index, line in enumerate(existing):
            if line.get("kind") == "verdict":
                last = (index, line)
        if (last and last[1].get("verdict") != "approved" and "TESTS" in (last[1].get("rubric_fail") or [])):
            # the approved round was undone by the failed tests: it counts once, as the rejected round
            existing = [x for x in existing if not (x.get("kind") == "verdict" and x.get("verdict") == "approved"
                                                    and x.get("round") == last[1].get("round"))]
            sent = last[1].get("sent_back") or []
            notes = [sent] if isinstance(sent, str) else [str(x) for x in sent]
        spec = dict(plan, node=piece, repo=worktree, build_dir=str(self.build_dir), started_by=started_by,
                    existing_records=existing)
        hooks = _LoopHooks(self, piece, plan)
        hooks.retry_notes = notes

        def work():
            try:
                self.results[piece] = loop.run_piece(spec, hooks)
            except _Stopped:
                self.results[piece] = {"stopped": True}
            except _OwnerStopped as exc:
                self.results[piece] = {"launch_failed": str(exc), "owner_stop": True}
            except _LaunchFailed as exc:
                self.results[piece] = {"launch_failed": str(exc)}
            except Exception as exc:  # the driver must see a stop, not a silent thread
                self.results[piece] = {"error": "%s: %s" % (type(exc).__name__, exc)}

        thread = threading.Thread(target=work, daemon=True)
        self.threads[piece] = thread
        thread.start()
        return {"piece": piece, "pid": None, "session": None, "started_by": started_by, "round": round_number}

    def poll_piece(self, piece):
        thread = self.threads.get(piece)
        if thread is not None and thread.is_alive():
            return None
        self.threads.pop(piece, None)
        result = self.results.pop(piece, {}) or {}
        with self.lock:
            records = self.buffers.pop(piece, [])
        verdicts = [x for x in records if x.get("kind") == "verdict"]
        final = verdicts[-1] if verdicts else {}
        outcome = {"verdict": final.get("verdict") or "rejected", "round": final.get("round"),
                   "rubric_pass": final.get("rubric_pass") or [], "rubric_fail": final.get("rubric_fail") or [],
                   "content_hash": final.get("content_hash"), "records": records, "already_recorded": True}
        if result.get("loop_stop"):
            outcome["loop_stop"] = result["loop_stop"]
        if result.get("contract_block"):
            outcome["contract_block"] = result["contract_block"]
        if result.get("launch_failed"):
            outcome["verdict"] = "rejected"
            outcome["launch_failed"] = result["launch_failed"]
            if result.get("owner_stop"):
                outcome["owner_stop"] = True
        if result.get("error"):
            outcome["verdict"] = "rejected"
            outcome["loop_stop"] = outcome.get("loop_stop") or "round_limit"
            outcome["error"] = result["error"]
        return outcome


# ---------------------------------------------------------------------------
# building the driver's spec from the project (factory drive)
# ---------------------------------------------------------------------------

def _kit_commit(kit):
    done = _git(kit, "rev-parse", "HEAD")
    return done.stdout.strip() if done.returncode == 0 else "unknown"


def _read_proofs(repo):
    """{criterion id: Proof column text} from the GOALS.md next to GRAPH.yaml."""
    sched = importlib.import_module("sched")
    lib = importlib.import_module("factorylib")
    try:
        base = sched._plan_dir(Path(repo), lib.load_config_full(Path(repo))[0])
        text = (base / "GOALS.md").read_text(encoding="utf-8")
    except Exception:
        return {}
    found, col = {}, None
    for line in text.splitlines():
        row = line.strip()
        if not row.startswith("|"):
            col = None
            continue
        cells = [c.strip() for c in row.strip("|").split("|")]
        if cells and cells[0].lower() == "id":
            col = next((i for i, c in enumerate(cells) if c.lower().startswith("proof")), None)
            continue
        if col is not None and len(cells) > col and sched.ID_ROW.match(row) and cells[col]:
            found.setdefault(cells[0], cells[col])
    return found


def _read_contract_words(repo, cfg):
    """{goal: one line from its contract} for the test writer: claim, what must be seen, how it is judged."""
    sched = importlib.import_module("sched")
    try:
        data = json.loads((sched._plan_dir(Path(repo), cfg) / "CONTRACTS.json").read_text(encoding="utf-8"))
        items = [c for c in data.get("contracts") or [] if isinstance(c, dict)]
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for item in items:
        goal = item.get("goal")
        if not isinstance(goal, str):
            continue
        expect = item.get("expect") if isinstance(item.get("expect"), dict) else {}
        judge = item.get("judge") if isinstance(item.get("judge"), dict) else {}
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        parts = [str(item.get("claim") or "").strip()]
        must = [str(x) for x in expect.get("must") or [] if x]
        if must:
            parts.append("Must see: %s." % "; ".join(must))
        must_not = [str(x) for x in expect.get("must_not") or [] if x]
        if must_not:
            parts.append("Must not see: %s." % "; ".join(must_not))
        if judge.get("how"):
            parts.append("Judged by: %s" % judge["how"])
        if action.get("check_cmd"):
            parts.append("Factory runs: %s (the tests must write a JUnit XML report to $FACTORY_RESULTS when it is set)."
                         % (action["check_cmd"] if isinstance(action["check_cmd"], str) else " ".join(action["check_cmd"])))
        out[goal] = " ".join(p for p in parts if p)[:800]
    return out


def _read_contract_kinds(repo, cfg):
    """{goal: the contract's subject.kind} (web, api, ...): the test writer is told to drive a web page in a browser."""
    sched = importlib.import_module("sched")
    try:
        data = json.loads((sched._plan_dir(Path(repo), cfg) / "CONTRACTS.json").read_text(encoding="utf-8"))
        items = [c for c in data.get("contracts") or [] if isinstance(c, dict)]
    except (OSError, ValueError, AttributeError):
        return {}
    return {item["goal"]: item["subject"].get("kind") for item in items
            if isinstance(item.get("goal"), str) and isinstance(item.get("subject"), dict)}


def _read_check_kinds(repo, cfg):
    """{goal: check kind} (factory, explorer or owner; Factory 5) from the plan's CONTRACTS.json."""
    sched = importlib.import_module("sched")
    lib = importlib.import_module("factorylib")
    try:
        data = json.loads((sched._plan_dir(Path(repo), cfg) / "CONTRACTS.json").read_text(encoding="utf-8"))
        items = [c for c in data.get("contracts") or [] if isinstance(c, dict)]
    except (OSError, ValueError, AttributeError):
        return {}
    return {item["goal"]: lib.check_kind_of(item) for item in items if isinstance(item.get("goal"), str)}


def _read_check_files(repo, cfg):
    """{goal: [project files its check and confirmation run]}: locked with the tests (red team 3, item 6)."""
    sched = importlib.import_module("sched")
    contracts = importlib.import_module("contracts")
    try:
        items = contracts.contract_list(contracts.load_contracts(sched._plan_dir(Path(repo), cfg)))
    except Exception:
        return {}
    return {item["goal"]: contracts.contract_files(item, repo) for item in items if isinstance(item.get("goal"), str)}


def role_company(cfg, role):
    """The company of the model a role uses, read from the models list of the settings (None if unknown)."""
    roles = cfg.get("roles") if isinstance(cfg, dict) and isinstance(cfg.get("roles"), dict) else {}
    entry = roles.get(ROLE_ARG.get(role, role))
    name = entry.get("model") if isinstance(entry, dict) else None
    models = cfg.get("models") if isinstance(cfg, dict) and isinstance(cfg.get("models"), list) else []
    for item in models:
        if isinstance(item, dict) and item.get("name") == name and item.get("company"):
            return str(item["company"])
    return None


def role_runner(cfg, role):
    """The runner name a role uses first, read from the roles block of the settings (None if unknown)."""
    roles = cfg.get("roles") if isinstance(cfg, dict) and isinstance(cfg.get("roles"), dict) else {}
    entry = roles.get(ROLE_ARG.get(role, role))
    runner = entry.get("runner") if isinstance(entry, dict) else None
    return runner if isinstance(runner, str) and runner else None


def build_driver_spec(build_arg, cwd):
    lib = importlib.import_module("factorylib")
    sched = importlib.import_module("sched")
    build = lib.select_build(build_arg)
    cfg = lib.load_config_full(Path(cwd))[0]
    try:
        info = json.loads((Path(build.dir) / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    repo = info.get("repo") if isinstance(info.get("repo"), str) and Path(info["repo"]).is_dir() else str(cwd)
    pieces, goals, allowed = sched.load_plan(Path(repo))
    problems = sched.check_plan(pieces, goals, allowed)
    if problems:
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: the plan has problems: " + " | ".join(problems),
                               "plan has problems")
    limits = cfg.get("limits") if isinstance(cfg.get("limits"), dict) else {}
    kit = lib.kit_dir()
    spec_pieces, loop_specs = [], {}
    proofs = _read_proofs(repo)
    contract_words = _read_contract_words(repo, cfg)
    contract_kinds = _read_contract_kinds(repo, cfg)
    check_kinds = _read_check_kinds(repo, cfg)
    check_files = _read_check_files(repo, cfg)
    explore = importlib.import_module("explore")
    for piece in pieces:
        lists, fields = piece["lists"], piece["fields"]
        # a new test the owner accepted from an explorer finding (explore.accept --as test): one more test file
        explorer_tests = explore.accepted_tests(build.dir, piece["id"])
        lists = dict(lists, test_files=list(lists["test_files"]) + [
            t["path"] for t in explorer_tests if t["path"] not in lists["test_files"]])
        spec_pieces.append({"id": piece["id"], "depends_on": lists["depends_on"], "owns_files": lists["owns_files"],
                            "test_files": lists["test_files"], "criteria": lists["criteria"],
                            "max_rounds": fields.get("max_rounds")})
        loop_specs[piece["id"]] = {
            # Factory 5: how each goal is checked (factory, explorer or owner) and whether outside help runs
            "criteria_check": {c: check_kinds.get(c, "factory") for c in lists["criteria"]},
            "outside_help": lib.outside_reviews_on(cfg), "mode": lib.factory_mode(cfg),
            "breaks_on": lib.mode_limit(cfg, "breaks") > 0,
            "plain_name": fields.get("plain_name") or piece["id"],
            "criteria": {c: goals.get(c, c) for c in lists["criteria"]},
            "criteria_proof": {c: proofs[c] for c in lists["criteria"] if c in proofs},
            "criteria_contract": {c: contract_words[c] for c in lists["criteria"] if c in contract_words},
            "criteria_kind": {c: contract_kinds[c] for c in lists["criteria"] if c in contract_kinds},
            # weak tests go back to the test writer at most this many times per piece (limits.strengthen_rounds)
            "strengthen_rounds": limits.get("strengthen_rounds", 2),
            "max_rounds": fields.get("max_rounds", 5), "max_minutes": fields.get("max_minutes", 60),
            "no_progress_rounds": fields.get("no_progress_rounds", 2), "check_cmd": fields.get("check_cmd"),
            "owns_files": lists["owns_files"], "test_files": lists["test_files"],
            # the piece's own test files are locked when they are written (often in the check folder, which every
            # check names since red team 7, H1), so they are not locked here before the test writer runs
            "check_files": sorted({f for c in lists["criteria"] for f in check_files.get(c, [])}
                                  - set(lists["test_files"])),
            "tests_by": fields.get("tests_by"), "purpose": fields.get("purpose"),
            "explorer_tests": explorer_tests,
            "builder_company": role_company(cfg, "maker"),
            "builder_runner": role_runner(cfg, "maker"),
            "checker_company": role_company(cfg, "stuck-diagnosis"),
            "dependents": [p["id"] for p in pieces if piece["id"] in p["lists"]["depends_on"]]}
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    spec = {"project": build.project, "build": build.id, "repo": repo, "build_dir": str(build.dir),
            "kit_dir": str(kit), "kit_commit": _kit_commit(kit), "build_commit": head,
            # Factory 5: limits.parallel (build mode 1, strict 3; strict keeps limits.max_agents)
            "max_agents": lib.mode_limit(cfg, "parallel"), "mode": lib.factory_mode(cfg),
            "poll_s": lib.timers_of(cfg).get("poll_s", 1), "pieces": spec_pieces, "loop_specs": loop_specs,
            "existing_records": lib.raw_lines(build.dir)}
    return spec, RealHooks(spec, build, cfg), build


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["tests"] and sys.argv[1:] == argv:
        argv = argv[1:]
    lib = importlib.import_module("factorylib")
    drive = importlib.import_module("drive")
    times = 1
    build_arg = None
    for index, item in enumerate(argv):
        if item == "--times" and index + 1 < len(argv):
            try:
                times = int(argv[index + 1])
            except ValueError:
                times = 0
        elif item == "--build" and index + 1 < len(argv):
            build_arg = argv[index + 1]
    if times < 1:
        sys.stderr.write("factory: tests: --times needs a whole number of 1 or more\n")
        return lib.EXIT.USAGE
    try:
        build = lib.select_build(build_arg)
        cfg = lib.load_config_full(Path(os.getcwd()))[0]
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        return exc.code
    try:
        info = json.loads((Path(build.dir) / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    repo = info.get("repo") if isinstance(info.get("repo"), str) and Path(info["repo"]).is_dir() else os.getcwd()
    hooks = RealHooks({"repo": repo, "build_dir": str(build.dir)}, build, cfg)
    result = drive.run_tests({"build_commit": _git(repo, "rev-parse", "HEAD").stdout.strip()}, hooks, times)
    for item in result["records"]:
        print("factory: tests exit %s, groups %s, %.1f s" % (item["exit_code"], item["groups"], item["seconds"]))
    return 0 if result["exit_code"] == 0 else lib.EXIT.NO


if __name__ == "__main__":
    sys.exit(main())
