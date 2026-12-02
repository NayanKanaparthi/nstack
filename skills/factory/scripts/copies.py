#!/usr/bin/env python3
"""A piece's own working copy, for any language (Factory step 2).

Three things the driver needs in every piece copy, kept here so workspace.py stays small:

- results: the piece's check gets FACTORY_RESULTS, a path in a fresh temporary folder outside the copy
  and outside the build folder. When the check writes a JUnit XML report there, runner.read_junit
  reads it and loop.goals_from_junit decides each goal. No report there: the older result lines
  decide (Python unittest's "... ok").
- packages: the project's `install_cmd` (the same setting the contract runner uses) runs in each
  new copy before the tests-first step, with a time limit, and again when the package files change.
  An install may only add files git does not track (node_modules/, .venv/), and those are never taken
  as the piece's work, tested or merged. An install that changes a tracked file, or any file the piece
  owns, its tests, or a file its checks run, stops the piece (red team 4, item 1).
- every project command here (piece checks, installs, the fast tests) gets the contract runner's short
  environment (runner.project_env) with a fresh HOME and TMPDIR, never the owner's full environment,
  and is refused when a project file links into the build folder or the command names it (item 4). It
  starts inside Factory's macOS sandbox when that is on (boxed, sandbox.py).
- piece copies live in <factory home>-copies/<project>/<build>/<piece> (copy_folder), outside the build
  folder and the Factory home, which the sandbox closes to agents and project commands.
- the latest finished work: before the tests-first step and before every round, a copy that does not
  hold the project's latest integrated commit is brought up to it (a fast-forward, or a merge when the
  copy has saved commits of its own). Files changed on both sides stop the piece with a question.

Python 3.9 standard library only. Nothing here deletes a project file; only the temporary folders made
here for one command are removed.
"""

import hashlib
import importlib
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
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

class OutsideProblem(OSError):
    """A project command would reach into the build folder (which holds the record and its key)."""


def command_folder(build_dir, prefix="factory-cmd-"):
    """A fresh temporary folder for one project command: {"root", "home", "tmp", "results"}. It is
    outside the build folder (OutsideProblem otherwise). The caller removes it with drop_folder."""
    runner = importlib.import_module("runner")
    root = Path(tempfile.mkdtemp(prefix=prefix))
    if build_dir is not None and runner.inside_folder(root, build_dir):
        os.rmdir(str(root))
        raise OutsideProblem("the temporary folder %s is inside the build folder" % root)
    folders = {"root": root}
    for name in ("home", "tmp"):
        folders[name] = root / name
        folders[name].mkdir()
    results = root / ("results-" + secrets.token_hex(6))
    results.mkdir()
    folders["results"] = results / "junit.xml"
    return folders


def drop_folder(folders):
    """Remove a folder made by command_folder (only such a folder)."""
    root = (folders or {}).get("root")
    if root is not None and Path(root).name.startswith("factory-"):
        shutil.rmtree(str(root), ignore_errors=True)


def results_path(build_dir, piece, round_number):
    """A fresh report path for one check run: in a new temporary folder, outside every copy and outside
    the build folder (red team 4, item 4)."""
    return command_folder(build_dir, prefix="factory-results-")["results"]


def project_env(folders, extra=None):
    """The contract runner's environment for a project command (runner.project_env)."""
    runner = importlib.import_module("runner")
    return runner.project_env(folders["home"], folders["tmp"], extra)


def boxed(cmd, cwd, folders, build_dir, cfg, extra=None, what="the project's command"):
    """How to start one project command: (args, shell, env, box). Inside Factory's sandbox when it is on
    (sandbox.for_project: it may write only `cwd` and its own temporary folders, never read the Factory home,
    the build folder, key files or private folders, and reach only this computer and approved hosts), with
    the short environment. Raises sandbox.SandboxError, in plain words, when the sandbox is on and cannot be
    used. The caller closes the box (box.close()) when the command has ended."""
    sandbox = importlib.import_module("sandbox")
    box = sandbox.for_project(cfg, build_dir, [cwd, folders["root"]], (), what,
                              reach=sandbox.loopback_ports((extra or {}).values()))
    env = project_env(folders, dict(extra or {}, **(box.env() if box else {})))
    if box is None:
        return cmd, isinstance(cmd, str), env, None
    return box.wrap_command(cmd), False, env, box


def copies_root(build_dir):
    """Where a build's piece copies live: outside the build folder and outside the Factory home, which the
    sandbox closes to agents and project commands. <factory home>-copies/<project>/<build> for a build in
    a Factory home, else <build folder>.copies next to it."""
    path = Path(os.path.abspath(str(build_dir)))
    if path.parent.parent.name == "runs":
        home = path.parent.parent.parent
        return Path(str(home) + "-copies") / path.parent.name / path.name
    return Path(str(path) + ".copies")


def copy_folder(build_dir, piece):
    """The working copy of one piece (never inside the build folder)."""
    return copies_root(build_dir) / str(piece)


def build_folder_problem(folder, build_dir, cmds=()):
    """A plain reason when a project command must not run because of the build folder, else None: a file
    in the copy is a link that leads into the build folder (outside the copy itself), or a command names a
    path inside it. Same rule as the contract runner (runner._Run.refuse_links_into_build)."""
    if build_dir is None:
        return None
    runner = importlib.import_module("runner")
    build = os.path.realpath(str(build_dir))
    copy = os.path.realpath(str(folder))
    for text in cmds:
        words = text if isinstance(text, list) else [text]
        for word in words:
            if isinstance(word, str) and (build in word or str(build_dir) in word):
                return ("a command names a path inside the build folder, which holds the record and its key, "
                        "so Factory will not run it")
    for top, dirs, files in os.walk(copy):
        dirs[:] = [d for d in dirs if not (d == ".git" and top == copy)]
        for name in list(dirs) + files:
            path = os.path.join(top, name)
            if not os.path.islink(path):
                continue
            target = os.path.realpath(path)
            if runner.inside_folder(target, build) and not runner.inside_folder(target, copy):
                return ("the project file %s points into the build folder, which holds the record and its key, "
                        "so Factory will not run the command" % os.path.relpath(path, copy))
    return None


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
    return {name: sha for name, (_code, sha) in _status_codes(worktree).items()}


def _status_codes(worktree):
    """{path: (git's two-letter status, sha256 or None)} for what git shows as changed or not tracked."""
    done = _git(worktree, "status", "--porcelain", "--untracked-files=normal")
    out = {}
    for line in done.stdout.splitlines():
        if len(line) > 3:
            name = line[3:].split(" -> ")[-1].strip('"')
            out[name] = (line[:2], _sha(Path(worktree) / name))
    return out


def _tracked(worktree):
    """Every path git tracks in the copy: its index and its last commit."""
    names = set()
    for args in (("ls-files", "-z", "--cached"), ("ls-tree", "-r", "-z", "--name-only", "HEAD")):
        done = subprocess.run(["git", "-C", str(worktree)] + list(args), capture_output=True, timeout=120)
        if done.returncode == 0:
            names.update(x.decode("utf-8", "replace") for x in done.stdout.split(b"\0") if x)
    return names


def _sha(path):
    try:
        if path.is_file() and not path.is_symlink():
            return hashlib.sha256(path.read_bytes()).hexdigest()
        if path.is_symlink():
            return "link:" + os.readlink(str(path))
    except OSError:
        pass
    return None


def _protected_state(worktree, protected):
    """{path: sha256 or None} for every protected file (owned, test and check files), read from the disk
    whether git tracks, ignores or does not know it. A folder entry covers every file inside it."""
    root = Path(worktree)
    out = {}
    for entry in protected or []:
        entry = str(entry).replace("\\", "/")
        if entry.startswith("./"):
            entry = entry[2:]
        entry = entry.rstrip("/")
        if not entry or entry.startswith("/") or ".." in entry.split("/"):
            continue
        target = root / entry
        if target.is_dir() and not target.is_symlink():
            for top, dirs, files in os.walk(str(target)):
                for name in files:
                    path = Path(top) / name
                    out[path.relative_to(root).as_posix()] = _sha(path)
        else:
            out[entry] = _sha(target)
    return out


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


def run_install(worktree, cmd, timeout, protected=None, build_dir=None, cfg=None):
    """Run the install command in the copy, with the contract runner's short environment and a fresh HOME
    and TMPDIR outside the build folder (red team 4, item 4). Returns {"exit_code", "timed_out", "output",
    "seconds", "made", "refused"}: "made" lists what the install added that git does not track; "refused"
    lists (path, why) for every tracked file and every protected file (`protected`: the piece's owned,
    test and check files) the install added, changed or removed (red team 4, item 1). An install may only
    make untracked or ignored dependency output."""
    problem = build_folder_problem(worktree, build_dir, [cmd])
    if problem:
        return {"exit_code": 126, "timed_out": False, "output": "Factory refused the install: " + problem,
                "seconds": 0.0, "made": {}, "refused": [], "outside": problem}
    snapshot = install_snapshot(worktree, protected)
    try:
        folders = command_folder(build_dir, prefix="factory-install-")
    except OutsideProblem as exc:
        return {"exit_code": 126, "timed_out": False, "output": "Factory refused the install: %s" % exc,
                "seconds": 0.0, "made": {}, "refused": [], "outside": str(exc)}
    began = time.time()
    timed_out = False
    box = None
    try:
        try:
            args, shell, env, box = boxed(cmd, worktree, folders, build_dir, cfg, what="the install step")
            proc = subprocess.Popen(args, shell=shell, cwd=str(worktree), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    start_new_session=True, env=env)
        except importlib.import_module("sandbox").SandboxError as exc:
            return {"exit_code": 126, "timed_out": False, "output": str(exc), "seconds": 0.0, "made": {},
                    "refused": []}
        except OSError as exc:
            return {"exit_code": 127, "timed_out": False, "output": str(exc), "seconds": 0.0, "made": {},
                    "refused": []}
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
    finally:
        if box is not None:
            box.close()
        drop_folder(folders)
    refused, made = install_changes(worktree, snapshot)
    return {"exit_code": proc.returncode, "timed_out": timed_out, "output": output or "",
            "seconds": round(time.time() - began, 3), "made": made, "refused": refused}


def install_snapshot(worktree, protected=None):
    """The state of a copy right before an install (or any other setup step): what git shows as changed or
    not tracked, and every protected file (`protected`: owned, test, check and confirm files; a folder
    covers every file inside it). Compared afterwards by install_changes. Used by the piece installs here
    and by the contract runs (runner, red team 5, O-C1): the same rule for both."""
    return {"status": _status_codes(worktree), "protected": list(protected or []),
            "guarded": _protected_state(worktree, protected)}


def install_changes(worktree, snapshot):
    """(refused, made) since `snapshot`: refused lists (path, why) for every tracked file the step added,
    changed (content or mode) or removed, and every protected file it touched; made lists what it added
    that git does not track ({path: sha256}). A setup step may only make untracked or ignored output."""
    before = snapshot["status"]
    after = _status_codes(worktree)
    changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
    tracked = _tracked(worktree)
    refused = []
    for name in changed:
        inside = [t for t in tracked if t == name.rstrip("/") or t.startswith(name.rstrip("/") + "/")]
        if inside or (after.get(name) or before.get(name) or ("??", None))[0] != "??":
            refused.append((name, "a file git tracks"))
    guarded = snapshot["guarded"]
    now = _protected_state(worktree, snapshot["protected"])
    for name in sorted(set(guarded) | set(now)):
        if guarded.get(name) != now.get(name) and not any(r[0] == name for r in refused):
            refused.append((name, "a file the piece owns, a test or a file its checks run"))
    made = {}
    for name in changed:
        if name in after and after[name][0] == "??" and not any(r[0] == name for r in refused):
            made[name] = after[name][1]
    return refused, made


def install_changed_problem(plain_name, cmd, result):
    """The stop for an install that changed project files, not only dependency output (red team 4, item 1)."""
    text = cmd if isinstance(cmd, str) else " ".join(str(x) for x in cmd)
    shown = _names(["%s (%s)" % (name, why) for name, why in result.get("refused") or []])
    why = ("The install step (%s) changed project files in the piece's copy: %s. An install may only add "
           "files git does not track, such as installed packages, so Factory would test files it does not "
           "merge" % (text, shown))
    question = ("%s stopped because the project's install step changed the project's own files, not only "
                "the installed packages. Fix the install command in the settings, then give it more tries."
                % plain_name)
    return {"reason": "install_changed_files", "why": why, "question": question}


def install_outside_problem(plain_name, result):
    why = result.get("outside") or "the install would reach into the build folder"
    question = ("%s stopped because a project file or the install command points into Factory's own build "
                "folder. Remove that link or path, then give it more tries." % plain_name)
    return {"reason": "build_folder_link", "why": "Factory refused the install: %s" % why, "question": question}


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


def install_for_tests(cfg, folder, build_dir=None):
    """Install the project's packages in the merge candidate before the fast tests. None when there is
    no install_cmd or it worked; else a plain line saying why the fast tests could not run."""
    cmd, timeout = install_setting(cfg)
    if not cmd:
        return None
    result = run_install(folder, cmd, timeout, build_dir=build_dir, cfg=cfg)
    if result.get("outside"):
        return "Factory refused the install in the merge copy: %s, so the fast tests did not run." % result["outside"]
    if result["refused"]:
        return ("The install step changed project files in the merge copy (%s), not only installed packages, "
                "so the fast tests did not run." % _names([name for name, _why in result["refused"]]))
    if result["exit_code"] == 0 and not result["timed_out"]:
        return None
    tail = "\n".join((result["output"] or "").strip().splitlines()[-INSTALL_TAIL:])
    what = ("ran past its time limit of %s seconds" % timeout if result["timed_out"]
            else "failed with exit %s" % result["exit_code"])
    return "%s\nThe install step %s in the merge copy, so the fast tests did not run." % (tail, what)


def install_output(made, worktree):
    """The entries of `made` that still count as install output (every folder, and files nobody has
    changed since the install): left out of the tested files and the merge alike."""
    out = []
    for entry, sha in sorted((made or {}).items()):
        if entry.endswith("/") or (sha is not None and _sha(Path(worktree) / entry) == sha):
            out.append(entry)
    return out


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
