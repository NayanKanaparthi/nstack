#!/usr/bin/env python3
"""A piece's own working copy, for any language (Factory step 2).

Three things the driver needs in every piece copy, kept here so workspace.py stays small:

- results: the piece's check gets FACTORY_RESULTS (a path outside the copy). When the check writes a
  JUnit XML report there, runner.read_junit reads it and loop.goals_from_junit decides each goal.
  No report there: the older result lines decide (Python unittest's "... ok").
- packages: the project's `install_cmd` (the same setting the contract runner uses) runs in each
  new copy before the tests-first step, with a time limit, and again when the package files change.
  What it adds that git does not ignore (node_modules/, .venv/) is never taken as the piece's work.
- the latest finished work: before the tests-first step and before every round, a copy that does not
  hold the project's latest integrated commit is brought up to it (a fast-forward, or a merge when the
  copy has saved commits of its own). Files changed on both sides stop the piece with a question.

Python 3.9 standard library only. Nothing here deletes a file.
"""

import hashlib
import importlib
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

INSTALL_TAIL = 12
SHOW_FILES = 3


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=120)


# ---------------------------------------------------------------------------
# results in any language
# ---------------------------------------------------------------------------

def results_path(build_dir, piece, round_number):
    """A fresh report path for one check run, in the build folder (outside every copy)."""
    folder = Path(build_dir) / "results" / str(piece) / ("round-%s-%s" % (round_number, secrets.token_hex(4)))
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "junit.xml"


def read_results(path, criteria):
    """None when the check wrote no report (the result lines decide), else loop.goals_from_junit()."""
    if not os.path.lexists(str(path)):
        return None
    runner = importlib.import_module("runner")
    loop = importlib.import_module("loop")
    return loop.goals_from_junit(runner.read_junit(path), list(criteria))


# ---------------------------------------------------------------------------
# the latest finished work
# ---------------------------------------------------------------------------

def integration_head(repo):
    """The project's latest integrated commit: Factory merges only tested work into it."""
    done = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def newest_start(repo, base_commit):
    """The commit a new copy starts from: the latest integrated commit when it already holds
    `base_commit` (the usual case), else `base_commit` itself."""
    head = integration_head(repo)
    if not base_commit:
        return head or "HEAD"
    if head and _git(repo, "merge-base", "--is-ancestor", str(base_commit), head).returncode == 0:
        return head
    return base_commit


def _names(paths):
    shown = ", ".join(sorted(paths)[:SHOW_FILES])
    more = len(paths) - SHOW_FILES
    return shown + (" and %d more" % more if more > 0 else "")


def conflict_problem(plain_name, paths, detail=None):
    files = _names(paths) if paths else None
    why = ("Other pieces finished work on files this piece also changed (%s), so its copy cannot take "
           "that work without overwriting something" % files if files else
           "Its copy could not take the work other pieces finished (%s)" % (detail or "git refused"))
    # file names stay in the technical sentence: the owner's question is plain words only
    question = ("%s stopped because other pieces finished work on files it also changed. "
                "Combine the changes by hand in its copy, then give it more tries, or stop it." % plain_name)
    return {"reason": "copy_out_of_date", "why": why, "question": question}


def bring_up_to_date(repo, worktree, base, mine, plain_name):
    """(new base or None, problem or None). `mine`: the files the piece changed in its copy.

    Nothing changes when the copy already holds the latest integrated commit. Otherwise the files the
    other pieces changed since `base` are compared with `mine`; any file on both sides stops the piece
    (the copy is left as it was). With no overlap the copy fast-forwards (or merges, when it has saved
    commits of its own); git refusing is also a stop, and the copy is put back as it was."""
    main = integration_head(repo)
    if not main or not (Path(worktree) / ".git").exists():
        return None, None
    if _git(worktree, "merge-base", "--is-ancestor", main, "HEAD").returncode == 0:
        return None, None
    if not base:
        found = _git(worktree, "merge-base", "HEAD", main)
        base = found.stdout.strip() if found.returncode == 0 else None
    theirs = set()
    if base:
        diff = _git(repo, "diff", "--name-only", str(base), main)
        theirs = set(x for x in diff.stdout.splitlines() if x)
    both = sorted(theirs & set(mine))
    if both:
        return None, conflict_problem(plain_name, both)
    own = _git(worktree, "rev-list", "--count", "%s..HEAD" % main).stdout.strip()
    if own in ("", "0"):
        done = _git(worktree, "merge", "--ff-only", "-q", main)
    else:
        done = _git(worktree, "-c", "user.name=factory", "-c", "user.email=factory" + chr(64) + "localhost.invalid",
                    "merge", "--no-edit", "-q", main)
    if done.returncode != 0:
        _git(worktree, "merge", "--abort")
        said = (done.stderr or done.stdout or "").strip().splitlines()
        return None, conflict_problem(plain_name, [], said[0][:160] if said else None)
    return main, None


# ---------------------------------------------------------------------------
# installed packages
# ---------------------------------------------------------------------------

def install_setting(cfg):
    """(command, time limit in seconds) from the project's `install_cmd`, or (None, None)."""
    runner = importlib.import_module("runner")
    value = cfg.get("install_cmd") if isinstance(cfg, dict) else None
    cmd, timeout = runner._cmd_and_timeout(value, runner.DEFAULT_TIMEOUTS["install"])
    if not cmd or not isinstance(cmd, (str, list)):
        return None, None
    return cmd, timeout


def install_inputs(worktree, cmd):
    """A fingerprint of what the install depends on: the command and the package files in the copy."""
    runner = importlib.import_module("runner")
    digest = hashlib.sha256(repr(cmd).encode("utf-8"))
    for name in runner.LOCKFILES:
        path = Path(worktree) / name
        try:
            data = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        except OSError:
            data = None
        digest.update(("\0%s\0" % name).encode("utf-8"))
        digest.update(hashlib.sha256(data).hexdigest().encode("ascii") if data is not None else b"-")
    return digest.hexdigest()


def _status(worktree):
    """{path: sha256 or None} for what git shows as changed or not tracked (folders collapsed)."""
    done = _git(worktree, "status", "--porcelain", "--untracked-files=normal")
    out = {}
    for line in done.stdout.splitlines():
        if len(line) > 3:
            name = line[3:].split(" -> ")[-1].strip('"')
            out[name] = _sha(Path(worktree) / name)
    return out


def _sha(path):
    try:
        if path.is_file() and not path.is_symlink():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        pass
    return None


def _stop_group(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            proc.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            continue


def run_install(worktree, cmd, timeout):
    """Run the install command in the copy. Returns {"exit_code", "timed_out", "output", "seconds",
    "made"}; "made" lists what the install added or changed that git does not ignore."""
    before = _status(worktree)
    began = time.time()
    timed_out = False
    try:
        proc = subprocess.Popen(cmd, shell=isinstance(cmd, str), cwd=str(worktree), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
    except OSError as exc:
        return {"exit_code": 127, "timed_out": False, "output": str(exc), "seconds": 0.0, "made": {}}
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _stop_group(proc)
        try:
            output, _ = proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError):
            output = ""
    else:
        _stop_group(proc)  # anything the install left running in its group
    after = _status(worktree)
    made = {name: sha for name, sha in after.items() if before.get(name, "absent") != sha}
    return {"exit_code": proc.returncode, "timed_out": timed_out, "output": output or "",
            "seconds": round(time.time() - began, 3), "made": made}


def install_problem(plain_name, cmd, result):
    text = cmd if isinstance(cmd, str) else " ".join(str(x) for x in cmd)
    lines = [ln.strip() for ln in (result.get("output") or "").splitlines() if ln.strip()]
    last = lines[-1][:160] if lines else "no output"
    if result.get("timed_out"):
        why = "The install step (%s) ran past its time limit in the piece's copy and was stopped" % text
        what = "ran past its time limit"
    else:
        why = "The install step (%s) failed in the piece's copy with exit %s: %s" % (
            text, result.get("exit_code"), last)
        what = "failed"
    question = ("%s stopped before any work because the project's install step %s in its copy. "
                "Fix the install command in the settings or the package files, then give it more tries."
                % (plain_name, what))
    return {"reason": "install_failed", "why": why, "question": question}


def install_for_tests(cfg, folder):
    """Install the project's packages in the merge candidate before the fast tests. None when there is
    no install_cmd or it worked; else a plain line saying why the fast tests could not run."""
    cmd, timeout = install_setting(cfg)
    if not cmd:
        return None
    result = run_install(folder, cmd, timeout)
    if result["exit_code"] == 0 and not result["timed_out"]:
        return None
    tail = "\n".join((result["output"] or "").strip().splitlines()[-INSTALL_TAIL:])
    what = ("ran past its time limit of %s seconds" % timeout if result["timed_out"]
            else "failed with exit %s" % result["exit_code"])
    return "%s\nThe install step %s in the merge copy, so the fast tests did not run." % (tail, what)


def made_by_install(made, worktree, name):
    """True when `name` is something the install added (inside a folder it made, or a file it changed
    that nobody has changed since)."""
    for entry, sha in (made or {}).items():
        if entry.endswith("/"):
            if name.startswith(entry):
                return True
        elif name == entry:
            return sha is not None and _sha(Path(worktree) / name) == sha
    return False
