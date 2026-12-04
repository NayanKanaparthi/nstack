#!/usr/bin/env python3
"""The clean runner (Factory v3, SPEC sections 2 and 4): Factory runs a goal's check itself.

For one run it makes a fresh git worktree of the exact candidate commit in a staging folder, gives it a fresh
HOME, TMPDIR, data folder and port, and installs, builds and sets up there. Then (red team 9, C1) it moves the
staging folder aside, stops the setup processes still running from it (by process id), and builds a new run
folder no setup step could write: the tree under test written from git's own bytes and modes, the sealed setup
output and the sealed data snapshot (red team 10, H1: the data folder as the setup command left it, plain data
only) copied byte for byte. There, on new ports, it starts the app in the background and waits until it is
ready, runs the contract's check with a time limit, runs the independent confirmation, stops only the
processes it started (by their own process group), then writes a sealed evidence manifest into the build
folder (outside the copy) and one `contract_run` line on the record.

Functions Phase B calls:
    run_contract(contract, candidate_commit, mode, env_extra, mutation=None, *, repo, build_dir, ...)
    read_junit(path), classify(exit_code, report, timed_out=False, infra=None)
    seal_manifest(build_dir, manifest), verify_manifest(build_dir, manifest_path)
    check_run_as(user)

Every command of a run starts inside Factory's macOS sandbox when it is on (sandbox.py): it cannot read the
Factory home, the build folder, key files or private folders, writes only in the run's own folder, and
reaches only this computer and approved hosts. With the sandbox on and unusable, no command runs. The started
app cannot write the copy, the check's files or its results, and every locked file is hashed again right
before and after the check (red team 7, C2). Every file in the copy, the data folder, HOME and the results has one
name (no hard link, no file twice by device and inode), the sealed setup output is hashed again around the check,
and the check cannot read the piece's files that are not the goal's subject.files (red team 8, C1 and H1). The fresh copy is compared with git's own bytes, and setup output
may hold code only in the dependency folders, sealed by manifest and named by a pass (red team 7, C3). Only
the contract's setup command may write the data folder (the install and build profiles deny it); when it ends
the data folder is snapshotted (path, sha256, mode and link target of files and links; folders by path), must hold plain data only (no code, executable,
special file or link pointing outside it), and is sealed in the same manifest and named by a pass (red team 10,
H1). The app may change its own copy of that data while it runs.
When the contract names a last step (action.after_cmd) and the check passed, Factory then stops the app and the run's
gateway (gateway_seal), writes this run's gateway record lines byte for byte into a read-only folder that every sandbox
profile is denied but that step's own (sandbox.RECORD_COPY_FILTER), runs the step with FACTORY_GATEWAY_RECORD, counts
its JUnit report with the check's, and seals both the report and the record copy in the evidence (Karamel's
SERVICES.md, sections 1 and 7).
Known limits: the run is on this computer, as your own user unless run_as is set (the labels say so). A setup
process that leaves its process group (setsid, a daemon) and also leaves the staging folder (no working folder,
program or open file there) is not found or stopped; it can write nothing the check reads and cannot listen on
the run's new ports, but it could still call the run's gateway. A result and the owner's report say so plainly
whenever Factory found a setup process still running after setup or could not look for one.
Python 3.9, standard library only.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

OUTCOMES = ("pass", "fail", "couldnt_tell")
OUTCOME_PLAIN = {"pass": "Its check passed", "fail": "Failed", "couldnt_tell": "Couldn't tell"}
MODES = ("normal", "code_break", "wrong_reply", "unavailable", "unrelated")
ISOLATION_NOTE = "Local run on this computer. Not sealed off against harmful code."
SANDBOX_NOTE = ("Local run on this computer, inside Factory's macOS sandbox: no reading of the Factory home, the build "
                "folder, key files or private folders, writing only in the run's own folder, network only to this "
                "computer and approved hosts.")
JUNIT_MAX_BYTES = 10 * 1024 * 1024
LOG_KEEP_BYTES = 2 * 1024 * 1024
# each part of a run and its own TMPDIR (red team 7, C2)
TMP_OF = {"setup": "tmp", "app": "app-tmp", "check": "check-tmp", "confirm": "confirm-tmp", "after": "after-tmp"}
DEFAULT_TIMEOUTS = {"install": 900, "build": 600, "setup": 300, "ready": 60, "check": 600, "confirm": 120,
                    "after": 300}
# the sealed copy of this run's gateway record that the contract's last step reads (FACTORY_GATEWAY_RECORD)
RECORD_COPY_NAME = "gateway.jsonl"
STOP_GRACE_S = 2.0
NEVER_PORTS = (4242, 7878)
ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME", "SHELL", "TZ")
LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
             "package.json", "requirements.txt", "Pipfile.lock", "poetry.lock", "uv.lock", "pyproject.toml",
             "go.mod", "go.sum", "Cargo.lock", "Gemfile.lock", "composer.lock")
RUN_AS_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
# red team 7, C3: files Python, Node and the usual runtimes load as code. Setup output like this is refused
# outside the dependency folders (contracts.DEPENDENCY_DIRS), as is any executable file.
CODE_SUFFIXES = (".py", ".pyc", ".pyo", ".pyd", ".pth", ".so", ".dylib", ".dll", ".node", ".wasm", ".js", ".mjs",
                 ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".jar", ".class", ".rb", ".pl", ".pm", ".php",
                 ".sh", ".bash", ".zsh", ".lua")
# the caches a check may leave in its own folder while it runs (never read back: byte code goes elsewhere)
CHECK_CACHES = ("__pycache__", ".pytest_cache")
# red team 8, C1: cache folders a test runner may write inside the dependency folders while the check runs
# (vitest and babel); new files there are not counted as a change to the sealed setup output
OUTPUT_CACHES = (".cache", ".vite", ".vitest")
SUDO = "/usr/bin/sudo"


class RunProblem(Exception):
    """Something kept the run from reaching a verdict: the result is couldn't tell, with this reason."""


# ---------------------------------------------------------------------------
# reading JUnit XML (SPEC 2)
# ---------------------------------------------------------------------------

_NODE_FAILTYPE_RE = re.compile(r"failureType:\s*'(\w+)'")
_CAUSE_RE = re.compile(r"cause:\s*([A-Za-z_$][\w$.]*)")
_CLASS_PREFIX_RE = re.compile(r"^\s*([A-Za-z_][\w.]*?(?:Error|Exception|Failure|Interrupt|Exit))\b")
_TAIL_RE = re.compile(r":\d+:\s*([A-Za-z_][\w.]*)\s*$")
_TYPE_WORDS = ("testcodefailure", "failure", "failed", "error", "fail", "")
_GENERIC = ("Error", "Exception", "Failure")


def _tag(elem):
    return elem.tag.rsplit("}", 1)[-1] if isinstance(elem.tag, str) else ""


def _exception_class(elem):
    kind = (elem.get("type") or "").strip()
    if (kind and re.match(r"^[A-Za-z_][\w.]*$", kind) and kind.lower() not in _TYPE_WORDS
            and not kind.startswith("pytest.")):
        return kind
    body = elem.text or ""
    match = _CAUSE_RE.search(body)
    if match:
        return match.group(1)
    match = _CLASS_PREFIX_RE.match(elem.get("message") or "")
    if match:
        return match.group(1)
    lines = [line for line in body.splitlines() if line.strip()]
    match = _TAIL_RE.search(lines[-1]) if lines else None
    return match.group(1) if match else None


def _failure_outcome(elem):
    """A <failure> is a failed assertion, unless it names a non-assertion exception (then an error)."""
    found = _NODE_FAILTYPE_RE.search(elem.text or "")
    if found and found.group(1) == "subtestsFailed":
        return "aggregate"  # node's parent test: its subtests are counted on their own
    if found and found.group(1) != "testCodeFailure":
        return "error"  # hook failures, time-outs, cancelled or uncaught errors
    name = _exception_class(elem)
    if not name:
        return "failed"
    short = name.rsplit(".", 1)[-1]
    if "assert" in short.lower() or short in _GENERIC or short in ("ComparisonFailure", "ExpectationFailed"):
        return "failed"
    if re.search(r"(Error|Exception|Interrupt|Exit)$", short):
        return "error"
    return "failed"


def _int_attr(elem, name):
    try:
        return int(float(elem.get(name)))
    except (TypeError, ValueError):
        return None


def read_junit(path):
    """Read one JUnit XML report strictly. Counts come from the listed test cases, never from totals.

    Returns {"readable", "problem", "tests", "failures", "errors", "skipped", "passed", "cases", "sha256"}.
    Unreadable: missing, a link, not a plain file, empty, over JUNIT_MAX_BYTES, declares a DOCTYPE or
    entities, not XML, trailing content, a root other than testsuites or testsuite, or totals that claim
    more tests or more failures than the cases show."""
    out = {"readable": False, "problem": None, "tests": 0, "failures": 0, "errors": 0, "skipped": 0,
           "passed": 0, "cases": [], "sha256": None}

    def refuse(text):
        out["problem"] = text
        return out

    data, problem = read_report_bytes(path)
    if data is None:
        return refuse(problem)
    return parse_junit(data)


def read_report_bytes(path):
    """(bytes, None) of a report read once, or (None, plain problem). A link or a non-plain file is refused."""
    path = Path(path)
    try:
        info = os.lstat(str(path))
    except OSError:
        return None, "the check wrote no report where Factory asked (FACTORY_RESULTS)"
    if stat.S_ISLNK(info.st_mode):
        return None, "the report is a link to another file, not a report the check wrote"
    if not stat.S_ISREG(info.st_mode):
        return None, "the report is not a plain file"
    if info.st_size > JUNIT_MAX_BYTES:
        return None, "the report is larger than %d MB" % (JUNIT_MAX_BYTES // (1024 * 1024))
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(JUNIT_MAX_BYTES + 1)
    except OSError:
        return None, "the report could not be read"
    return data, None


def parse_junit(data):
    """Read one JUnit XML report from the exact bytes given (the same rules as read_junit)."""
    out = {"readable": False, "problem": None, "tests": 0, "failures": 0, "errors": 0, "skipped": 0,
           "passed": 0, "cases": [], "sha256": None}

    def refuse(text):
        out["problem"] = text
        return out

    out["sha256"] = hashlib.sha256(data).hexdigest()
    if len(data) > JUNIT_MAX_BYTES:
        return refuse("the report is larger than %d MB" % (JUNIT_MAX_BYTES // (1024 * 1024)))
    if not data.strip():
        return refuse("the report is empty")
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        return refuse("the report declares its own document type or entities, which a test report never needs")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        return refuse("the report is not valid XML (%s)" % exc)
    if _tag(root) not in ("testsuites", "testsuite"):
        return refuse("the report's top element is <%s>, not <testsuites> or <testsuite>" % _tag(root))
    for case in root.iter():
        if _tag(case) != "testcase":
            continue
        outcome, detail = "passed", None
        for child in case:
            tag = _tag(child)
            if tag == "failure":
                outcome, detail = _failure_outcome(child), child
                if outcome in ("failed", "error"):
                    break
            elif tag == "error":
                outcome, detail = "error", child
                break
            elif tag == "skipped" and outcome == "passed":
                outcome, detail = "skipped", child
        if outcome == "aggregate":
            continue
        out["cases"].append({"name": case.get("name") or "", "classname": case.get("classname") or "",
                             "outcome": outcome,
                             "message": ((detail.get("message") if detail is not None else None) or "")[:300]})
    counted = {"failed": 0, "error": 0, "skipped": 0, "passed": 0}
    for case in out["cases"]:
        counted[case["outcome"]] += 1
    out.update(tests=len(out["cases"]), failures=counted["failed"], errors=counted["error"],
               skipped=counted["skipped"], passed=counted["passed"])
    suites = [root] if _tag(root) == "testsuite" else []
    suites += [s for s in root.iter() if _tag(s) == "testsuite" and s is not root]
    for suite in suites:
        cases = [c for c in suite.iter() if _tag(c) == "testcase"]
        bad = [c for c in cases if any(_tag(x) in ("failure", "error") for x in c)]
        claimed_tests = _int_attr(suite, "tests")
        claimed_bad = sum(_int_attr(suite, name) or 0 for name in ("failures", "errors"))
        if claimed_tests is not None and claimed_tests > len(cases) and cases:
            return refuse("the report claims %d tests in a suite but lists %d" % (claimed_tests, len(cases)))
        if claimed_bad > len(bad):
            return refuse("the report claims %d failed tests in a suite but lists %d" % (claimed_bad, len(bad)))
    out["readable"] = True
    return out


def _names(report, outcome, limit=3):
    names = [c["name"] for c in report["cases"] if c["outcome"] == outcome][:limit]
    return ", ".join(names)


def _n(count, one, many):
    return "%d %s" % (count, one if count == 1 else many)


def classify(exit_code, report, timed_out=False, infra=None):
    """(outcome, plain reason) for one check run, per SPEC section 2.

    pass: a readable report, at least one test, no failures, errors or skips, and exit 0.
    fail: at least one failed assertion, and a non-zero exit.
    couldnt_tell: everything else (infrastructure trouble, time limit, missing or unreadable report,
    zero tests, errors only, skips, or an exit code that disagrees with the report)."""
    if infra:
        return "couldnt_tell", "Couldn't tell: %s." % str(infra).rstrip(".")
    if timed_out:
        return "couldnt_tell", "Couldn't tell: the check ran past its time limit and was stopped."
    if not report or not report.get("readable"):
        return "couldnt_tell", "Couldn't tell: the check's report could not be used (%s)." % (
            (report or {}).get("problem") or "no report")
    if report["tests"] == 0:
        return "couldnt_tell", "Couldn't tell: the report lists no tests, so nothing was checked."
    if report["failures"]:
        if exit_code == 0:
            return "couldnt_tell", ("Couldn't tell: the report shows %s but the check command said it "
                                    "succeeded (exit 0)." % _n(report["failures"], "failed test", "failed tests"))
        return "fail", "%s of %d failed: %s." % (_n(report["failures"], "test", "tests"), report["tests"],
                                                 _names(report, "failed"))
    if report["errors"]:
        return "couldnt_tell", ("Couldn't tell: %s stopped with an error (an exception, not a failed "
                                "assertion), so the check never reached its judgement: %s." % (
                                    _n(report["errors"], "test", "tests"), _names(report, "error")))
    if report["skipped"]:
        return "couldnt_tell", ("Couldn't tell: %s skipped, and a skipped test proves nothing: %s." % (
            _n(report["skipped"], "test was", "tests were"), _names(report, "skipped")))
    if exit_code != 0:
        return "couldnt_tell", ("Couldn't tell: every test in the report passed, but the check command "
                                "ended with exit %s." % exit_code)
    if report["tests"] == 1:
        return "pass", "The one test passed."
    return "pass", "All %d tests passed." % report["tests"]


# ---------------------------------------------------------------------------
# the sealed manifest
# ---------------------------------------------------------------------------

def _sha_file(path):
    digest = hashlib.sha256()
    with open(str(path), "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_body(manifest):
    body = {k: v for k, v in manifest.items() if k != "hmac"}
    return json.dumps(body, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def seal_manifest(build_dir, manifest):
    """HMAC-SHA256 of the manifest (without its own hmac field) with the build's record key."""
    key = lib._record_key(build_dir)
    if not key:
        raise RunProblem("the build's record key could not be read, so the evidence cannot be sealed")
    return hmac.new(key, _manifest_body(manifest), hashlib.sha256).hexdigest()


def _manifest_files(manifest):
    files = []
    for step in manifest.get("steps") or []:
        for stream in ("stdout", "stderr"):
            if step.get(stream + "_file"):
                files.append((step[stream + "_file"], step.get(stream + "_sha256"), "%s %s" % (step.get("name"), stream)))
    junit = manifest.get("junit") or {}
    if junit.get("file"):
        files.append((junit["file"], junit.get("sha256"), "junit report"))
    output = manifest.get("setup_output") or {}
    if output.get("file"):
        files.append((output["file"], output.get("sha256"), "setup output"))
    after = manifest.get("after") or {}
    if after.get("file"):
        files.append((after["file"], (after.get("junit") or {}).get("sha256"), "last step's report"))
    record = manifest.get("gateway_record") or {}
    if record.get("file"):
        files.append((record["file"], record.get("sha256"), "sealed gateway record"))
    return files


def verify_manifest(build_dir, manifest_path):
    """(ok, problems): the seal holds, every stored evidence file is unchanged, and the record agrees."""
    build_dir = Path(build_dir)
    path = Path(manifest_path)
    if not path.is_absolute():
        path = build_dir / path
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, ["the manifest %s could not be read" % manifest_path]
    problems = []
    try:
        expected = seal_manifest(build_dir, manifest)
    except RunProblem as exc:
        return False, [str(exc)]
    if not isinstance(manifest.get("hmac"), str) or not hmac.compare_digest(manifest["hmac"], expected):
        problems.append("the manifest was changed after it was sealed")
    for relative, digest, what in _manifest_files(manifest):
        target = build_dir / relative
        try:
            actual = _sha_file(target)
        except OSError:
            problems.append("%s (%s) is missing" % (relative, what))
            continue
        if actual != digest:
            problems.append("%s (%s) was changed after the run" % (relative, what))
    for line in lib._trusted_lines(build_dir):
        if line.get("kind") == "contract_run" and line.get("run_id") == manifest.get("run_id"):
            if line.get("manifest_hmac") != manifest.get("hmac"):
                problems.append("the record names a different seal for run %s" % manifest.get("run_id"))
    return not problems, problems


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _git(repo, *args, timeout=120):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=timeout)


def free_port(avoid=()):
    """A free port on 127.0.0.1 (never 4242 or 7878, a builder's private port, nor one in `avoid`)."""
    from sandbox import in_builder_range
    for _ in range(100):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        finally:
            sock.close()
        if port not in NEVER_PORTS and port not in (avoid or ()) and not in_builder_range(port):
            return port
    raise RunProblem("no free port was found on this computer")


def check_run_as(user):
    """(ok, plain message): can Factory run commands as `user` with `sudo -n -u` (no password)?"""
    if not isinstance(user, str) or not RUN_AS_RE.match(user):
        return False, ("the run_as setting %s is not a user name (letters, digits, dot, dash and "
                       "underscore, starting with a letter)" % json.dumps(user))
    try:
        done = subprocess.run([SUDO, "-n", "-u", user, "--", "/usr/bin/true"], capture_output=True, text=True,
                              timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, ("Factory could not run the project as the user %s: sudo could not be started (%s). "
                       "Set it up, or remove run_as from the settings." % (user, exc))
    if done.returncode != 0:
        said = (done.stderr or done.stdout or "").strip().splitlines()
        return False, ("Factory could not run the project as the user %s: running commands as that user "
                       "without a password is not set up (sudo -n -u %s said: %s). Set it up, or remove "
                       "run_as from the settings." % (user, user, said[0] if said else "exit %d" % done.returncode))
    return True, "Factory can run the project as the user %s." % user


def project_env(home, tmp, extra=None):
    """The environment of every project command Factory runs (red team 4, item 4): contract runs, piece
    checks, installs and the fast tests. A short allowlist of the owner's variables (ENV_KEEP), a fresh
    HOME and TMPDIR, and only the extra values Factory names. Never the owner's full environment, so no
    keys, no FACTORY_HOME and no build name reach project code or package scripts."""
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    for key, value in (extra or {}).items():
        env[str(key)] = str(value)
    tmp = str(tmp)
    env.update({"HOME": str(home), "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp})
    return env


def inside_folder(path, folder):
    """True when `path` (followed through links) is `folder` or inside it."""
    real, top = os.path.realpath(str(path)), os.path.realpath(str(folder))
    return real == top or real.startswith(top.rstrip(os.sep) + os.sep)


def _disk_entry(path):
    """(kind, executable, sha256 or link target) of one path, never following a link. The kind is file,
    link or other; the executable flag is the owner's x bit, as git's 100755 mode."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode):
        try:
            return ("link", False, os.readlink(path))
        except OSError:
            return ("link", False, None)
    if not stat.S_ISREG(info.st_mode):
        return ("other", False, stat.S_IFMT(info.st_mode))
    try:
        digest = _sha_file(path)
    except OSError:
        digest = None
    return ("file", bool(info.st_mode & stat.S_IXUSR), digest)


def disk_state(top, skip_git=False):
    """{relative path: _disk_entry} for every file and link under `top` (links are not followed). With
    skip_git, the top-level .git (the copy's link to its history) is left out; it is compared on its own."""
    top = str(top)
    out = {}
    for here, dirs, files in os.walk(top):
        names = list(files)
        keep = []
        for name in dirs:
            if os.path.islink(os.path.join(here, name)):
                names.append(name)
            elif not (skip_git and here == top and name == ".git"):
                keep.append(name)
        dirs[:] = keep
        for name in names:
            if skip_git and here == top and name == ".git":
                continue
            path = os.path.join(here, name)
            out[os.path.relpath(path, top).replace(os.sep, "/")] = _disk_entry(path)
    return out


def alias_problem(folders):
    """Red team 8, C1: None, or a plain reason when one file in the run's folders has two names. `folders` is
    [(label, path)]. Any regular file whose link count is not one (a hard link: the same bytes reachable through
    a second path, perhaps in a folder another part of the run may write) is refused, and every file and folder
    is identified by device and inode, so the same one found twice across the folders is refused as well."""
    seen = {}
    for label, top in folders:
        top = str(top)
        try:
            info = os.lstat(top)
        except OSError:
            continue
        entries = [(top, info)]
        for here, dirs, files in os.walk(top):
            for name in dirs + files:
                path = os.path.join(here, name)
                try:
                    entries.append((path, os.lstat(path)))
                except OSError:
                    continue
        for path, info in entries:
            shown = ("%s in %s" % (os.path.relpath(path, top), label)) if path != top else label
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                return ("%s is a hard link (%d names for one file): through a second name, perhaps in a folder "
                        "another part of the run may write, it could be changed between Factory's checks"
                        % (shown.replace(os.sep, "/"), info.st_nlink))
            ident = (info.st_dev, info.st_ino)
            if ident in seen and seen[ident] != shown:
                return ("%s and %s are the same file (one device and inode), so a change through one name changes "
                        "the other" % (seen[ident].replace(os.sep, "/"), shown.replace(os.sep, "/")))
            seen[ident] = shown
    return None


def in_output_dirs(name, dirs):
    """True when the project path `name` is inside one of the output folders (contracts.output_dirs_of)."""
    parts = name.split("/")
    for folder in dirs:
        if "/" not in folder:
            if folder in parts[:-1]:
                return True
        elif name.startswith(folder + "/"):
            return True
    return False


def blob_digests(repo, oids):
    """{oid: (sha256 of the blob's bytes, the bytes when small)} read with `git cat-file --batch` from the
    project's own repository (red team 7, C3: the copy is compared with git's own bytes, not only names)."""
    out = {}
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for oid in oids:
            proc.stdin.write((oid + "\n").encode("ascii"))
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) < 3 or header[1] != b"blob":
                out[oid] = (None, None)
                continue
            size = int(header[2])
            digest, keep, left = hashlib.sha256(), [], size
            while left > 0:
                chunk = proc.stdout.read(min(left, 1 << 20))
                if not chunk:
                    break
                digest.update(chunk)
                if size <= 4096:
                    keep.append(chunk)
                left -= len(chunk)
            proc.stdout.read(1)  # the newline after the blob
            out[oid] = (digest.hexdigest(), b"".join(keep) if size <= 4096 else None)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.wait(timeout=60)
        proc.stdout.close()
    return out


def _safe_name(name):
    parts = name.split("/")
    return bool(name) and not name.startswith("/") and all(p and p not in (".", "..") for p in parts) \
        and ".git" not in [p.lower() for p in parts]


def safe_makedirs(top, rel):
    """Make the folder `rel` inside `top`, never through a link and never outside `top`."""
    if not _safe_name(rel):
        raise RunProblem("Factory will not make the folder %s in the run folder" % rel)
    here = str(top)
    for part in rel.split("/"):
        here = os.path.join(here, part)
        try:
            os.mkdir(here, 0o755)
        except FileExistsError:
            pass
        info = os.lstat(here)
        if not stat.S_ISDIR(info.st_mode):
            raise RunProblem("%s in the run folder is not a folder" % os.path.relpath(here, str(top)))


def _write_new(target, data_chunks, executable):
    """Write a new file (never through a link, never over one) and return the sha256 of what was written."""
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                 0o755 if executable else 0o644)
    digest = hashlib.sha256()
    with os.fdopen(fd, "wb") as out:
        for chunk in data_chunks:
            digest.update(chunk)
            out.write(chunk)
    os.chmod(target, 0o755 if executable else 0o644)
    return digest.hexdigest()


def write_git_files(repo, modes, oids, dest):
    """Red team 9, C1: write every entry of a tree ({path: git mode}, {path: blob id}) into `dest` from git's own
    bytes (`git cat-file --batch` in the project's repository): a 100755 file executable, 100644 not, a 120000 link
    with the blob as its target (made last, so no file is ever written through one), a 160000 entry an empty
    folder as a checkout leaves it."""
    names = sorted(modes)
    for name in names:
        if not _safe_name(name):
            raise RunProblem("the commit names a path Factory will not write (%s)" % name)
    links = []
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for name in names:
            mode = modes[name]
            parent = name.rsplit("/", 1)[0] if "/" in name else ""
            if parent:
                safe_makedirs(dest, parent)
            if mode == "160000":
                safe_makedirs(dest, name)
                continue
            proc.stdin.write((oids[name] + "\n").encode("ascii"))
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) < 3 or header[1] != b"blob":
                raise RunProblem("git could not give the bytes of %s" % name)
            size = int(header[2])

            def chunks(left=size):
                while left > 0:
                    chunk = proc.stdout.read(min(left, 1 << 20))
                    if not chunk:
                        raise RunProblem("git gave fewer bytes than it named for %s" % name)
                    left -= len(chunk)
                    yield chunk
            if mode == "120000":
                links.append((name, b"".join(chunks())))
            else:
                _write_new(os.path.join(str(dest), name), chunks(), mode == "100755")
            proc.stdout.read(1)  # the newline after the blob
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.wait(timeout=60)
        proc.stdout.close()
    for name, target in links:
        os.symlink(os.fsdecode(target), os.path.join(str(dest), name))


def copy_sealed(source_top, target_top, name, entry):
    """Copy one sealed setup output entry ({"sha256", "mode", "link"?}, runner._Run.output_entry) from the moved
    staging folder into the run folder. True when what was copied is what was sealed: a link is made again with
    its sealed target (and the staging one must still have it); a file's bytes are hashed as they are copied."""
    if not _safe_name(name):
        return False
    source, target = os.path.join(str(source_top), name), os.path.join(str(target_top), name)
    parent = name.rsplit("/", 1)[0] if "/" in name else ""
    if parent:
        safe_makedirs(target_top, parent)
    if entry.get("mode") == "120000":
        try:
            if os.readlink(source) != entry.get("link"):
                return False
        except OSError:
            return False
        os.symlink(entry["link"], target)
        return True
    try:
        fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return False
        executable = entry.get("mode") == "100755"
        digest = _write_new(target, iter(lambda: handle.read(1 << 20), b""), executable)
    return digest == entry.get("sha256")


LSOF = "/usr/sbin/lsof"
LEFTOVER_ROUNDS = 8


def processes_in(folder, run_as=None):
    """(sorted process ids, None) of the processes with their working folder, program or an open file inside
    `folder` (`lsof -t +D folder`, limited to that folder), Factory's own process left out; or (None, the plain
    reason they could not be listed)."""
    if not os.access(LSOF, os.X_OK):
        return None, "%s is missing on this computer" % LSOF
    argv = [LSOF, "-t", "+D", str(folder)]
    if run_as:
        argv = [SUDO, "-n", "-u", run_as, "--"] + argv
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "lsof could not be run (%s)" % exc
    said = [line for line in (done.stderr or "").splitlines() if line.strip() and "WARNING" not in line]
    found = sorted({int(x) for x in (done.stdout or "").split() if x.isdigit()} - {os.getpid()})
    if done.returncode not in (0, 1) or (said and not found):
        return None, "lsof said: %s" % (said[0] if said else "exit %d" % done.returncode)
    return found, None


def started_since(pids, since):
    """The process ids among `pids` whose process started at or after the time `since` (seconds; `ps -o lstart`,
    to the second): a process left from setup started after the run did, so a program of the owner's that only
    happens to look into the staging folder is never stopped."""
    if not pids:
        return []
    try:
        done = subprocess.run(["/bin/ps", "-o", "pid=,lstart=", "-p", ",".join(str(p) for p in pids)],
                              capture_output=True, text=True, timeout=30, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError):
        return list(pids)
    out = []
    for line in (done.stdout or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        try:
            began = time.mktime(time.strptime(parts[1].strip(), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            began = since
        if began >= since - 1:
            out.append(int(parts[0]))
    return sorted(out)


def _kill(pid, run_as=None):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        if run_as:
            subprocess.run([SUDO, "-n", "-u", run_as, "--", "/bin/kill", "-9", str(pid)], capture_output=True,
                           timeout=10)


def stop_setup_leftovers(folder, run_as=None, since=None):
    """Red team 9, C1: find and stop (SIGKILL, by process id) every process still running from the setup steps
    once they ended: each one whose working folder, program or an open file is inside the moved staging `folder`.
    Never by name. Looked for again until none is found (a process may start another before it stops).
    Returns {"checked", "found" [process ids], "stopped", "left" [process ids still there], "problem", "how"}."""
    out = {"checked": False, "found": [], "stopped": True, "left": [], "problem": None,
           "how": "lsof -t +D on the staging folder (working folder, program and open files)"}
    for _round in range(LEFTOVER_ROUNDS):
        pids, problem = processes_in(folder, run_as)
        if pids is None:
            out.update(checked=False, problem=problem)
            return out
        if since is not None:
            pids = started_since(pids, since)
        out["checked"] = True
        if not pids:
            out["left"] = []
            return out
        for pid in pids:
            if pid not in out["found"]:
                out["found"].append(pid)
            _kill(pid, run_as)
        out["left"] = pids
        time.sleep(0.2)
    pids, _problem = processes_in(folder, run_as)
    out["left"] = started_since(pids or [], since) if since is not None else (pids or [])
    out["stopped"] = not out["left"]
    return out


def output_top(name, dirs):
    """The output folder (contracts.output_dirs_of) that holds the project path `name`, as a project path
    (the outermost match), or None."""
    parts = name.split("/")
    best = None
    for folder in dirs:
        if "/" not in folder:
            if folder in parts[:-1]:
                top = "/".join(parts[:parts.index(folder) + 1])
                if best is None or len(top) < len(best):
                    best = top
        elif name.startswith(folder + "/") and (best is None or len(folder) < len(best)):
            best = folder
    return best


def in_dependency_dirs(name):
    """True when the project path `name` is inside a dependency folder (contracts.DEPENDENCY_DIRS) at any
    depth: node_modules, .venv or venv."""
    from contracts import DEPENDENCY_DIRS
    return any(part in DEPENDENCY_DIRS for part in name.split("/")[:-1])


def is_code(name, entry):
    """True for a file a runtime may load or run: executable, or named like code (CODE_SUFFIXES)."""
    return bool(entry and entry[0] == "file" and (entry[1] or name.lower().endswith(CODE_SUFFIXES)))


def startup_hook(name):
    """True for a file in a run's HOME that Python or Node loads by itself at start-up: a .pth file,
    sitecustomize.py or usercustomize.py anywhere, or anything in ~/.node_modules or ~/.node_libraries."""
    parts = name.split("/")
    return (parts[-1].endswith(".pth") or parts[-1] in ("sitecustomize.py", "usercustomize.py")
            or parts[0] in (".node_modules", ".node_libraries"))


def _cmd_and_timeout(value, default):
    if isinstance(value, dict):
        timeout = value.get("timeout_s")
        return value.get("cmd"), timeout if isinstance(timeout, (int, float)) and timeout > 0 else default
    return value, default


def _substitute(text, values):
    if not isinstance(text, str):
        return text
    for name, value in values.items():
        text = text.replace("${%s}" % name, value).replace("$%s" % name, value)
    return text


def _alive_group(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# ---------------------------------------------------------------------------
# one run
# ---------------------------------------------------------------------------

class _Run(object):
    def __init__(self, contract, mode, env_extra, repo, build_dir, settings, work_root, run_id):
        self.contract = contract
        self.goal = contract.get("goal") if isinstance(contract, dict) else None
        self.mode = mode
        self.env_extra = dict(env_extra or {})
        self.repo = Path(repo)
        self.build_dir = Path(build_dir)
        self.settings = settings if isinstance(settings, dict) else {}
        self.work_root = work_root
        self.run_id = run_id or "run-%s-%s" % (time.strftime("%Y%m%dT%H%M%S", time.gmtime()), secrets.token_hex(4))
        self.fresh = secrets.token_hex(12)
        self.run_as = self.settings.get("run_as") or None
        self.root = None
        self.copy = None
        self.steps = []
        self.processes = []
        self.started = time.time()
        self.started_ts = lib.now()
        self.evidence = self.build_dir / "evidence" / self.run_id
        self.evidence_rel = "evidence/%s" % self.run_id
        self.commit = None
        self.tree = None
        self.tested_tree = None
        self.mutation = None
        self.lockfiles = {}
        self.port = None
        self.ready = None
        self.check_exit = None
        self.timed_out = False
        self.report = None
        self.report_bytes = None
        self.junit = {}
        self.confirm = None
        self.outcome = None
        self.reason = None
        self.background = []
        self.protected = []
        self.setup_refused = None
        self.setup_output = None
        self.setup_output_file = None
        self.trusted = {}
        self.trusted_oids = {}
        self.box = None
        self.boxes = {}
        self.locked = None
        self.lockfiles_changed = None
        self.folder_ids = None
        self.before_setup = None
        self.owned = []
        self.tests = []
        self.closed_reads = []
        self.top = None
        self.setup_ports = []
        self.setup_profile_sha256 = None
        self.build_profile_sha256 = None
        self.data_refused = []
        self.setup_processes = None
        self.run_root = None
        self.results = None
        self.worktrees = []
        self.after_results = None
        self.after = None
        self.gateway_seal = None
        self.gateway_record = None
        self.gateway_record_bytes = None
        self.gateway_record_path = None

    # -- folders and environment -------------------------------------------

    def make_folders(self):
        self.top = Path(tempfile.mkdtemp(prefix="factory-run-", dir=str(self.work_root) if self.work_root else None))
        if inside_folder(self.top, self.build_dir):
            raise RunProblem("the run's own folder %s is inside the build folder, which holds the record and its "
                             "key, so Factory will not run the check" % self.top)
        # red team 9, C1: the install, build and setup steps run in a staging folder. When they end, Factory builds
        # a new folder of its own (switch_to_run_root) and the app, the check and the confirmation run only there.
        self.root = self.top / "stage"
        self.root.mkdir()
        for name in ("home", "tmp", "data", "logs"):
            (self.root / name).mkdir()
        self.copy = self.root / "copy"
        self.port = free_port()
        self.setup_port = self.port
        self.make_box(stage=True)

    def make_run_folders(self, root):
        """The run folder's own parts (red team 7, C2): the started app writes only its data folder and its own
        TMPDIR; the check its results folder (made now, empty, so nothing else can make it first) and its own
        TMPDIR."""
        root.mkdir()
        for name in ("home", "tmp", "data", "logs") + tuple(TMP_OF.values())[1:]:
            (root / name).mkdir()
        results = root / ("results-" + secrets.token_hex(6))
        results.mkdir()
        self.results = results / "junit.xml"
        if self.after_cmd():
            # the last step's own results folder, made now and empty: no other part of the run may write it
            after = root / ("results-" + secrets.token_hex(6))
            after.mkdir()
            self.after_results = after / "junit.xml"

    def make_box(self, stage=False):
        """Factory's sandbox for every command of this run (sandbox.py): it may write only this run's own
        folder, each part in its own places (red team 7, C2: setup steps the staging copy, HOME, TMPDIR and data;
        the started app its data and its own TMPDIR; the check its own TMPDIR and its results), never read the
        Factory home, the build folder, a key file or the owner's private folders, and reach only this computer
        and the hosts the contract (subject.hosts) or the machine settings approve. On but not usable: no command
        runs. stage: the setup steps' box in the staging folder; else the boxes of the run folder, made after
        setup with new ports and a new proxy, so no setup process can listen on or reach them (red team 9, C1)."""
        import sandbox
        subject = (self.contract.get("subject") or {}) if isinstance(self.contract, dict) else {}
        hosts = subject.get("hosts") if isinstance(subject.get("hosts"), list) else []
        root = self.root
        own = lambda *names: [root / n for n in names]
        try:
            # red team 6, H3 and C2: the run reaches only its own app port, spare ports, gateway and proxy on this
            # computer, listens only on its own ports, and never writes the copy's git metadata
            self.box = sandbox.for_project(self.settings, self.build_dir, [self.copy] + own("home", "tmp", "data"),
                                           hosts, "the contract's setup steps" if stage else "the contract's run",
                                           listen=[self.port], reach=sandbox.loopback_ports(self.env_extra.values()),
                                           work=[self.copy], avoid=self.setup_ports)
            if self.box is not None and stage:
                # red team 10, H1: the install and build steps may not write the data folder; only the contract's
                # setup command may (its output there is then sealed). A write there stops the step at once.
                self.boxes = {"setup": self.box,
                              "build": self.box.variant([self.copy] + own("home", "tmp"), own("data"),
                                                        "the install and build steps")}
                self.setup_ports = sorted(set(self.box.ports) | {self.port})
                self.setup_profile_sha256 = hashlib.sha256(self.box.profile.encode("utf-8")).hexdigest()
                self.build_profile_sha256 = hashlib.sha256(self.boxes["build"].profile.encode("utf-8")).hexdigest()
            elif self.box is not None:
                # red team 7, C2: the started app may write only its data folder and its own TMPDIR; a write to the
                # copy, the run's HOME, the setup or check folders or the results stops it (and so the run)
                trap = [self.copy, self.results.parent] + own("home", "tmp", "logs", "check-tmp", "confirm-tmp",
                                                              "after-tmp") + self.after_folders()
                self.boxes = {
                    "setup": self.box,
                    "app": self.box.variant(own("data", "app-tmp"), trap, "the started app"),
                    # the check writes its fresh results and its own TMPDIR; the locked files are hashed again
                    # before and after it, and it may leave caches in the copy (never read back)
                    "check": self.box.variant(self.check_write(), [], "the contract's check"),
                    "confirm": self.box.variant(own("data", "confirm-tmp"), [self.copy, self.results.parent]
                                                + own("home", "tmp", "logs", "check-tmp", "after-tmp")
                                                + self.after_folders(), "the confirmation"),
                }
        except sandbox.SandboxError as exc:
            raise RunProblem(str(exc))

    def after_cmd(self):
        """The contract's last step (action.after_cmd), run after Factory has stopped the app, or None."""
        action = (self.contract.get("action") or {}) if isinstance(self.contract, dict) else {}
        value = action.get("after_cmd")
        return value if value else None

    def after_folders(self):
        return [self.after_results.parent] if getattr(self, "after_results", None) is not None else []

    def check_write(self):
        """Where the check may write: the copy (its caches), its fresh results folder, HOME, data and its TMPDIR."""
        return [self.copy, self.results.parent] + [self.root / n for n in ("home", "data", "check-tmp")]

    def closed_read_files(self):
        """Red team 8, H1: the files the piece owns that are not the code under test, as project paths. The check
        may not read them, so a helper the builder owns cannot decide the result. The code under test is the
        goal's subject.files; without subject.files every file the piece owns is under test and nothing is
        closed. The piece's test files, the check folder and every locked file stay readable. Red team 9, H1: every
        tracked file is taken from the tree under test itself (git, not a walk of the copy), so a tracked file in
        node_modules, .venv or venv is closed like any other; files setup made are found by a walk of the copy."""
        from contracts import DEPENDENCY_DIRS, _owned_by, check_dir_of, contract_files
        subject = (self.contract.get("subject") or {}) if isinstance(self.contract, dict) else {}
        clean = lambda v: (v[2:] if v.startswith("./") else v).rstrip("/")  # noqa: E731
        under = [clean(f) for f in subject.get("files") or [] if isinstance(f, str) and f.strip()]
        owned = [clean(f) for f in self.owned if isinstance(f, str) and f.strip()]
        if not owned or not under:
            return []
        tests = [clean(f) for f in self.tests if isinstance(f, str) and f.strip()]
        keep = set(contract_files(self.contract, self.copy))
        folder = check_dir_of(self.contract)

        def closed(rel):
            return (_owned_by(owned, rel) and not _owned_by(under, rel) and not _owned_by(tests, rel)
                    and rel not in keep and not (folder and rel.startswith(folder + "/")))
        found = set(rel for rel, mode in (self.trusted or {}).items() if mode != "160000" and closed(rel))
        top = str(self.copy)
        for here, dirs, files in os.walk(top):
            dirs[:] = sorted(d for d in dirs if not (here == top and d == ".git") and d not in DEPENDENCY_DIRS)
            for name in sorted(files):
                path = os.path.join(here, name)
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                rel = os.path.relpath(path, top).replace(os.sep, "/")
                if closed(rel):
                    found.add(rel)
        return sorted(found)

    def close_check_reads(self):
        """Red team 8, H1: the check's own sandbox profile, made once setup is done: the same writes as before,
        and no reading of the piece's files that are not under test (closed_read_files), by a Seatbelt rule."""
        self.closed_reads = self.closed_read_files()
        box = getattr(self, "box", None)
        if box is None or not self.closed_reads:
            return
        import sandbox
        try:
            check = box.variant(self.check_write(), [], "the contract's check",
                                deny_read=[self.copy / name for name in self.closed_reads])
        except sandbox.SandboxError as exc:
            raise RunProblem(str(exc))
        old = self.boxes.get("check")
        self.boxes["check"] = check
        if old is not None and old is not box:
            old.close()

    def open_up_for_run_as(self):
        os.chmod(str(self.top), 0o711)
        os.chmod(str(self.root), 0o711)
        names = ("home", "data") + tuple(TMP_OF.values())
        if getattr(self, "results", None) is not None and self.results.parent.parent == self.root:
            names += (self.results.parent.name,)
        for folder in self.after_folders():
            if folder.parent == self.root:
                names += (folder.name,)
        for name in names:
            if (self.root / name).is_dir():
                os.chmod(str(self.root / name), 0o777)
        for top in (self.copy, self.root / "data"):  # the app may change its own copy of the data
            for folder, dirs, files in os.walk(str(top)):
                os.chmod(folder, 0o777)
                for name in files:
                    target = os.path.join(folder, name)
                    if not os.path.islink(target):
                        os.chmod(target, os.stat(target).st_mode | 0o666)

    def env(self, part="setup"):
        """The environment of one part of the run (TMP_OF): its own TMPDIR, and Python's byte code kept there
        (PYTHONPYCACHEPREFIX, red team 7, C3), so no __pycache__ in the copy is ever written or read. Only the
        check gets FACTORY_RESULTS."""
        tmp = self.root / TMP_OF.get(part, TMP_OF["setup"])
        env = project_env(self.root / "home", tmp, self.env_extra)
        env.update({"FACTORY_RUN_ID": self.run_id, "FACTORY_FRESH": self.fresh,
                    "FACTORY_PORT": str(self.port), "FACTORY_DATA": str(self.root / "data"),
                    "PYTHONPYCACHEPREFIX": str(tmp / "pycache")})
        if part == "check":
            env["FACTORY_RESULTS"] = str(self.results)
        if part == "after":
            env["FACTORY_RESULTS"] = str(self.after_results)
            if getattr(self, "gateway_record_path", None) is not None:
                env["FACTORY_GATEWAY_RECORD"] = str(self.gateway_record_path)
        box = self.box_of(part)
        if box is not None:
            env.update(box.env())
        return env

    def box_of(self, part):
        boxes = getattr(self, "boxes", None) or {}
        return boxes.get(part, getattr(self, "box", None))

    def argv(self, cmd, env, part="setup"):
        """(argv, environment for Popen). With run_as: sudo -n -u <user> env -i K=V ... /bin/sh -c cmd."""
        inner = ["/bin/sh", "-c", cmd] if isinstance(cmd, str) else list(cmd)
        box = self.box_of(part)
        if box is not None:
            inner = box.wrap(inner)
        if not self.run_as:
            return inner, env
        pairs = ["%s=%s" % (k, v) for k, v in sorted(env.items())]
        return [SUDO, "-n", "-u", self.run_as, "--", "/usr/bin/env", "-i"] + pairs + inner, {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}

    # -- processes ---------------------------------------------------------

    def stop(self, proc, grace=STOP_GRACE_S):
        """Stop a process group this run started: TERM, then KILL. Never anything else."""
        pgid = proc.pid
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                break
            except PermissionError:
                if self.run_as:
                    subprocess.run([SUDO, "-n", "-u", self.run_as, "--", "/bin/kill", "-%d" % sig, "--",
                                    "-%d" % pgid], capture_output=True, timeout=10)
            end = time.time() + grace
            while time.time() < end:
                proc.poll()
                if not _alive_group(pgid):
                    break
                time.sleep(0.05)
            else:
                continue
            break
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass

    def launch(self, name, cmd, env, part="setup"):
        argv, popen_env = self.argv(cmd, env, part)
        out = open(str(self.root / "logs" / (name + ".out")), "wb")
        err = open(str(self.root / "logs" / (name + ".err")), "wb")
        try:
            proc = subprocess.Popen(argv, cwd=str(self.copy), env=popen_env, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err, start_new_session=True)
        except OSError as exc:
            out.close()
            err.close()
            raise RunProblem("the %s command could not be started (%s)" % (name, exc))
        out.close()
        err.close()
        self.processes.append({"step": name, "pid": proc.pid, "pgid": proc.pid})
        return proc

    def step(self, name, cmd, timeout, part="setup"):
        """Run one command to its end (or its time limit) in its own process group. Returns the step."""
        began = time.time()
        proc = self.launch(name, cmd, self.env(part), part)
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        self.stop(proc)  # also ends anything the command left running in its group
        item = {"name": name, "cmd": cmd, "exit_code": proc.returncode, "timed_out": timed_out,
                "time_limit_s": timeout, "duration_s": round(time.time() - began, 3)}
        self.steps.append(item)
        return item

    def must_pass(self, name, cmd, timeout, what, part="setup"):
        item = self.step(name, cmd, timeout, part)
        if item["timed_out"]:
            raise RunProblem("the %s ran past its time limit of %s seconds" % (what, timeout))
        if part == "build" and item["exit_code"] in (-signal.SIGKILL, 128 + signal.SIGKILL) \
                and self.box_of("build") is not None:
            raise RunProblem("the %s was stopped by Factory's sandbox (exit %s): it tried to write the data folder "
                             "(FACTORY_DATA), which only the contract's setup command may write"
                             % (what, item["exit_code"]))
        if item["exit_code"] != 0:
            raise RunProblem("the %s failed (exit %s)" % (what, item["exit_code"]))
        return item

    # -- the run -----------------------------------------------------------

    def resolve_commit(self, candidate):
        done = _git(self.repo, "rev-parse", "--verify", "--quiet", "%s^{commit}" % candidate)
        if done.returncode != 0 or not done.stdout.strip():
            raise RunProblem("the commit %s was not found in the project" % candidate)
        self.commit = done.stdout.strip()
        self.tree = _git(self.repo, "rev-parse", "%s^{tree}" % self.commit).stdout.strip()

    def make_copy(self):
        done = _git(self.repo, "worktree", "add", "--detach", str(self.copy), self.commit)
        if done.returncode != 0:
            raise RunProblem("Factory could not make a fresh copy of commit %s (%s)" % (
                self.commit[:12], (done.stderr or "").strip()[:200]))
        self.worktrees.append(self.copy)
        head = _git(self.copy, "rev-parse", "HEAD").stdout.strip()
        if head != self.commit:
            raise RunProblem("the fresh copy is on %s, not on the commit asked for" % head[:12])

    def apply_mutation(self, mutation):
        base = self.copy.resolve()
        if callable(mutation):
            info = mutation(self.copy) or {}
            self.mutation = dict(info) if isinstance(info, dict) else {"description": str(info)}
        elif isinstance(mutation, dict):
            files = mutation.get("files")
            if not isinstance(files, dict) or not files:
                raise RunProblem("the break names no files to change")
            fingerprints = {}
            for relative, text in files.items():
                target = (base / str(relative)).resolve()
                if (os.path.isabs(str(relative)) or base not in target.parents or not target.is_file()
                        or not isinstance(text, str)):
                    raise RunProblem("the break may change only existing files inside the copy (%s)" % relative)
            for relative, text in files.items():
                (base / str(relative)).resolve().write_text(text, encoding="utf-8")
                fingerprints[str(relative)] = hashlib.sha256(text.encode("utf-8")).hexdigest()
            self.mutation = {k: mutation[k] for k in ("description", "file", "line", "operator") if k in mutation}
            self.mutation["files"] = fingerprints
        else:
            raise RunProblem("a break must be a dict of files or a function")
        _git(self.copy, "add", "-A")
        self.tested_tree = _git(self.copy, "write-tree").stdout.strip() or None

    def lockfile_prints(self):
        """{lockfile name: sha256} of the dependency lockfiles at the top of the copy."""
        out = {}
        for name in LOCKFILES:
            target = self.copy / name
            if target.is_file() and not target.is_symlink():
                out[name] = _sha_file(target)
        for target in sorted(self.copy.glob("requirements*.txt")):
            if target.is_file() and not target.is_symlink():
                out.setdefault(target.name, _sha_file(target))
        return out

    def fingerprint_inputs(self):
        self.lockfiles = self.lockfile_prints()
        settings_file = self.copy / "factory.json"
        self.settings_print = {
            "factory.json": _sha_file(settings_file) if settings_file.is_file() else None,
            "install_cmd": self.settings.get("install_cmd"), "run_as": self.run_as}

    def wait_ready(self, proc, ready):
        timeout = ready.get("timeout_s") if isinstance(ready.get("timeout_s"), (int, float)) else DEFAULT_TIMEOUTS["ready"]
        values = {"FACTORY_PORT": str(self.port), "FACTORY_RUN_ID": self.run_id}
        url = _substitute(ready.get("url"), values)
        cmd = ready.get("cmd")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        began = time.time()
        end = began + timeout
        tries = 0
        while time.time() < end:
            if proc.poll() is not None:
                self.ready = {"ready": False, "waited_s": round(time.time() - began, 3), "tries": tries}
                raise RunProblem(self.app_gone_reason(proc, "before it was ready"))
            tries += 1
            ok = False
            if url:
                try:
                    with opener.open(url, timeout=max(0.2, min(2.0, end - time.time()))) as reply:
                        ok = 200 <= reply.status < 400
                except (urllib.error.URLError, OSError, ValueError):
                    ok = False
            elif cmd:
                argv, popen_env = self.argv(cmd, self.env("app"), "app")
                try:
                    probe = subprocess.Popen(argv, cwd=str(self.copy), env=popen_env, stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             start_new_session=True)
                    try:
                        ok = probe.wait(timeout=max(0.5, min(10.0, end - time.time()))) == 0
                    except subprocess.TimeoutExpired:
                        ok = False
                    self.stop(probe, grace=0.5)
                except OSError:
                    ok = False
            if ok and proc.poll() is None:
                self.ready = {"ready": True, "waited_s": round(time.time() - began, 3), "tries": tries}
                return
            time.sleep(0.1)
        self.ready = {"ready": False, "waited_s": round(time.time() - began, 3), "tries": tries}
        raise RunProblem("the app never became ready within %s seconds (%s did not answer)" % (
            timeout, url or "the readiness command"))

    def run_check(self):
        action = self.contract.get("action") or {}
        timeout = action.get("timeout_s") if isinstance(action.get("timeout_s"), (int, float)) else DEFAULT_TIMEOUTS["check"]
        try:
            left = os.listdir(str(self.results.parent))
        except OSError:
            left = ["?"]
        if left:
            raise RunProblem("the check's results folder was not empty before the check ran (%s), so Factory "
                             "cannot tell the check wrote its report" % ", ".join(sorted(left)[:3]))
        item = self.step("check", action.get("check_cmd"), timeout, "check")
        self.check_exit = item["exit_code"]
        self.timed_out = item["timed_out"]
        # read once: these exact bytes are classified and these exact bytes are sealed (red team 3, item 13)
        self.report_bytes, problem = read_report_bytes(self.results)
        if self.report_bytes is None:
            self.report = parse_junit(b"")
            self.report.update(problem=problem, sha256=None)
        else:
            self.report = parse_junit(self.report_bytes)
        self.junit = {k: self.report.get(k) for k in ("readable", "problem", "tests", "failures", "errors",
                                                      "skipped", "passed", "sha256")}
        self.junit["cases"] = self.report.get("cases", [])[:200]
        self.junit["file"] = None

    def fresh_seen(self):
        """True when this run's fresh value appears in what the check printed or in its report (red team 3,
        item 6). A check that ignores the fresh input never shows it, so it cannot pass or fail."""
        needle = self.fresh.encode("ascii")
        if needle in (getattr(self, "report_bytes", None) or b""):
            return True
        for suffix in ("out", "err"):
            try:
                with open(str(self.root / "logs" / ("check.%s" % suffix)), "rb") as handle:
                    if needle in handle.read(LOG_KEEP_BYTES * 4):
                        return True
            except OSError:
                continue
        return False

    def refuse_links_into_build(self):
        """Refuse to run when a project file is a link into the build folder (the record and its key live
        there), or a command names a path inside it (red team 3, item 10)."""
        build = os.path.realpath(str(self.build_dir))
        inside = lambda value: value == build or value.startswith(build + os.sep)
        for folder, dirs, files in os.walk(str(self.copy)):
            dirs[:] = [d for d in dirs if d != ".git" or folder != str(self.copy)]
            for name in list(dirs) + files:
                path = os.path.join(folder, name)
                if os.path.islink(path) and inside(os.path.realpath(path)):
                    raise RunProblem("the project file %s points into the build folder, which holds the record and "
                                     "its key, so Factory will not run the check" % os.path.relpath(path, str(self.copy)))
        words = []
        for value in self._commands():
            words.extend(value if isinstance(value, list) else [value])
        for word in words:
            if isinstance(word, str) and (build in word or str(self.build_dir) in word):
                raise RunProblem("a command of the contract names a path inside the build folder, which holds the "
                                 "record and its key, so Factory will not run the check")

    def _commands(self):
        subject = self.contract.get("subject") or {}
        out = [self.settings.get("install_cmd"), subject.get("build_cmd"), subject.get("start_cmd"),
               (subject.get("ready") or {}).get("cmd"), (self.contract.get("start_state") or {}).get("setup_cmd"),
               (self.contract.get("action") or {}).get("check_cmd"), (self.contract.get("action") or {}).get("after_cmd"),
               (self.contract.get("evidence") or {}).get("confirm_cmd")]
        found = []
        for value in out:
            if isinstance(value, dict):
                value = value.get("cmd")
            if value:
                found.append(value)
        return found

    def run_confirm(self):
        evidence = self.contract.get("evidence") or {}
        cmd = evidence.get("confirm_cmd")
        if not cmd:
            return None
        timeout = evidence.get("timeout_s") if isinstance(evidence.get("timeout_s"), (int, float)) else DEFAULT_TIMEOUTS["confirm"]
        item = self.step("confirm", cmd, timeout, "confirm")
        try:
            output = (self.root / "logs" / "confirm.out").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            output = ""
        expected = _substitute(evidence.get("confirm_expect"), {"FACTORY_FRESH": self.fresh,
                                                                "FACTORY_RUN_ID": self.run_id})
        expected = (expected or "").strip()
        self.confirm = {"cmd": cmd, "exit_code": item["exit_code"], "timed_out": item["timed_out"],
                        "output": lib.redact(output[:2000]), "expected": expected,
                        "matched": item["exit_code"] == 0 and not item["timed_out"] and output == expected}
        return self.confirm

    def protected_files(self):
        """The files no setup step may touch: the caller's (the piece's owned and test files), the goal's
        subject.files, the files its check and confirmation run, and its whole check_dir."""
        from contracts import contract_files
        out = list(self.protected)
        subject = self.contract.get("subject") or {}
        out.extend(f for f in subject.get("files") or [] if isinstance(f, str))
        out.extend(contract_files(self.contract, self.copy))
        check_dir = (self.contract.get("action") or {}).get("check_dir")
        if isinstance(check_dir, str) and check_dir.strip():
            out.append(check_dir)  # a folder entry also covers files added inside it
        return out

    # red team 7, C2: the locked files (the check and confirmation files, the whole check folder, the test
    # runner's settings, the dependency manifests and the piece's own files and tests) are hashed once setup is
    # done, and again right before the check starts, right after it ends and after the confirmation.

    def locked_state(self):
        """{project path: _disk_entry} of every locked file in the copy (caches the check may leave apart)."""
        from contracts import check_dir_of, contract_files, runner_config_files
        names = set(contract_files(self.contract, self.copy)) | set(runner_config_files(self.copy))
        entries = list(self.protected_files())
        folder = check_dir_of(self.contract)
        if folder:
            entries.append(folder)
        for entry in entries:
            entry = str(entry).replace("\\", "/").rstrip("/")
            entry = entry[2:] if entry.startswith("./") else entry
            target = self.copy / entry
            if not entry or ".." in entry.split("/"):
                continue
            if target.is_dir() and not target.is_symlink():
                for here, dirs, files in os.walk(str(target)):
                    dirs[:] = [d for d in dirs if d not in CHECK_CACHES and d != ".git"]
                    for name in files + [d for d in dirs if os.path.islink(os.path.join(here, d))]:
                        names.add(os.path.relpath(os.path.join(here, name), str(self.copy)).replace(os.sep, "/"))
            elif os.path.lexists(str(target)):
                names.add(entry)
        out = {}
        for name in sorted(names):
            entry = _disk_entry(str(self.copy / name))
            try:
                info = os.lstat(str(self.copy / name))
                ident = (info.st_dev, info.st_ino)
            except OSError:
                ident = None
            # red team 8, C1: the same bytes in another file (a new inode) is a change too
            out[name] = (entry, ident)
        return out

    def recheck_locked(self, when):
        """Stop (couldn't tell) when a locked file changed, appeared or went away since setup was checked."""
        if self.locked is None:
            return
        now = self.locked_state()
        moved = sorted(n for n in set(now) | set(self.locked) if now.get(n) != self.locked.get(n))
        if moved:
            raise RunProblem("the locked check files changed %s (%s%s), so the check that ran may not be the "
                             "owner's" % (when, ", ".join(moved[:5]), " and %d more" % (len(moved) - 5)
                                          if len(moved) > 5 else ""))

    def alias_folders(self):
        """The folders whose files must each have one name (red team 8, C1): the copy, the data folder, the
        run's HOME and the check's results folder."""
        out = [("the copy", self.copy), ("the data folder", self.root / "data"), ("the run's HOME", self.root / "home")]
        if self.results is not None:
            out.append(("the results folder", self.results.parent))
        return out

    def refuse_aliases(self, when):
        """Red team 8, C1: stop (couldn't tell) when a file in the run's folders is a hard link or the same file
        appears under two names, or when one of those folders was replaced by another (its device and inode)."""
        ids = {}
        for label, folder in self.alias_folders():
            try:
                info = os.lstat(str(folder))
                ids[label] = (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode))
            except OSError:
                ids[label] = None
        if self.folder_ids is None:
            self.folder_ids = ids
        elif ids != self.folder_ids:
            moved = sorted(k for k in ids if ids[k] != self.folder_ids.get(k))
            raise RunProblem("%s was replaced %s, so the files Factory checked may not be the ones the run uses"
                             % (", ".join(moved), when))
        why = alias_problem(self.alias_folders())
        if why:
            raise RunProblem("%s %s, so the check that ran may not be the owner's or the code may not be the "
                             "commit's" % (why, when))

    def output_now(self):
        """The setup output as it is now, in the same form as setup_output (red team 8, C1)."""
        dirs = self.setup_output["dirs"]
        before = (self.before_setup or {}).get("copy") or {}
        sealed = self.setup_output["files"]
        files = {}
        for name, entry in disk_state(self.copy, skip_git=True).items():
            if name not in sealed:
                if name in before or not in_output_dirs(name, dirs):
                    continue
                # a new file in a test runner's cache folder is not a change to the sealed output
                if any(part in OUTPUT_CACHES or part in CHECK_CACHES for part in name.split("/")[:-1]):
                    continue
            files[name] = self.output_entry(self.copy, name, entry) if entry else None
        home = {}
        for name in self.setup_output["home_files"]:
            entry = _disk_entry(str(self.root / "home" / name))
            home[name] = self.output_entry(self.root / "home", name, entry) if entry else None
        return files, home

    def recheck_output(self, when):
        """Red team 8, C1: the sealed setup output (dependency and build output in the copy, and what setup left
        in the run's HOME) is hashed again before and after the check: a file changed, removed or added since it
        was sealed stops the run, so the manifest names what was really tested."""
        if not self.setup_output:
            return
        files, home = self.output_now()
        sealed = {k: dict(v) for k, v in self.setup_output["files"].items()}
        moved = sorted(n for n in set(files) | set(sealed) if files.get(n) != sealed.get(n))
        moved += sorted("~/" + n for n, v in home.items() if v != self.setup_output["home_files"].get(n))
        if moved:
            raise RunProblem("the sealed setup output changed %s (%s%s), so what the check ran with is not what the "
                             "setup manifest names" % (when, ", ".join(moved[:5]), " and %d more" % (len(moved) - 5)
                                                       if len(moved) > 5 else ""))

    def recheck_all(self, when):
        self.refuse_aliases(when)
        self.recheck_locked(when)
        self.recheck_output(when)

    def app_gone_reason(self, proc, when):
        code = proc.returncode
        if code in (-signal.SIGKILL, 128 + signal.SIGKILL) and self.box_of("app") is not None:
            return ("the started app was stopped by Factory's sandbox %s: it tried to write where only the check "
                    "or the setup may (its copy, the check's files, the run's HOME or the check's results)" % when)
        return "the app stopped %s (exit %s)" % (when, code)

    def refuse_app_gone(self, when):
        """The started app must run through the whole check: an app that stopped (or was stopped by the
        sandbox for writing where it may not) leaves a result Factory cannot trust."""
        for proc, _began in self.background:
            if proc.poll() is not None:
                raise RunProblem(self.app_gone_reason(proc, when))

    def refuse_changed_check_dir(self):
        """Red team 5, O-H2: the check folder (action.check_dir) in the commit under test must be the project's
        own, file for file, apart from the piece's own test files (locked when written). A file the work added
        to it, changed in it or removed from it changes what the check runs, so Factory does not run the check.
        Red team 6, H2: both sides are compared (a removal is caught), and the test runner's settings files
        anywhere in the project (pytest.ini, conftest.py, jest.config.js, package.json, ...) are held the same way."""
        from contracts import check_dir_of, is_runner_config

        def listing(repo, rev, folder=None):
            args = ["git", "-C", str(repo), "ls-tree", "-r", "-z", "--full-tree", rev]
            done = subprocess.run(args + (["--", folder] if folder else []), capture_output=True, text=True,
                                  timeout=120)
            out = {}
            for entry in done.stdout.split("\0"):
                if "\t" in entry:
                    meta, name = entry.split("\t", 1)
                    out[name] = meta
            return out

        allowed = set(self.protected)

        def changed(ours, project):
            return sorted(name for name in set(ours) | set(project)
                          if ours.get(name) != project.get(name) and name not in allowed)

        def shown(names):
            return ", ".join(names[:5]) + (" and %d more" % (len(names) - 5) if len(names) > 5 else "")

        folder = check_dir_of(self.contract)
        if folder:
            moved = changed(listing(self.repo, self.commit, folder), listing(self.repo, "HEAD", folder))
            if moved:
                raise RunProblem("the work added, changed or removed files in the check folder %s (%s), which holds "
                                 "the whole check and is locked; the check would not be the owner's, so Factory did "
                                 "not run it" % (folder, shown(moved)))
        ours = {k: v for k, v in listing(self.repo, self.commit).items() if is_runner_config(k)}
        project = {k: v for k, v in listing(self.repo, "HEAD").items() if is_runner_config(k)}
        moved = changed(ours, project)
        if moved:
            raise RunProblem("the work added, changed or removed the test runner's settings files (%s), which decide "
                             "which tests run and are locked with the tests, so Factory did not run the check"
                             % shown(moved))

    # red team 6, C2: after the install, build and setup steps the copy is compared file by file with what
    # Factory itself read before them: the list of tracked files from the project's own git (never the copy's
    # .git, which a step could point elsewhere) and every file's sha256, mode and link target. A tracked file
    # changed, re-moded or removed, a changed link to git, a new file outside the dependency and build output
    # folders, or a Python start-up file in the run's HOME stops the run. What the steps left inside the output
    # folders and in HOME is part of what is tested, is never merged, and is sealed by manifest in the evidence.

    def trusted_files(self):
        """{path: git mode} of the tested tree, read from the project's own repository."""
        done = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "-r", "-z", "--full-tree", self.tested_tree],
                              capture_output=True, text=True, timeout=300)
        if done.returncode != 0:
            raise RunProblem("Factory could not list the files of the commit under test (%s)"
                             % (done.stderr or "").strip()[:200])
        out = {}
        self.trusted_oids = {}
        for entry in done.stdout.split("\0"):
            if "\t" in entry:
                meta, name = entry.split("\t", 1)
                fields = meta.split()
                out[name] = fields[0]
                if len(fields) >= 3:
                    self.trusted_oids[name] = fields[2]
        return out

    def git_link(self):
        """What the copy's .git is (a small file naming the git folder, for a worktree): kind and content."""
        return _disk_entry(str(self.copy / ".git"))

    def setup_snapshot(self):
        self.trusted = self.trusted_files()
        state = disk_state(self.copy, skip_git=True)
        missing = sorted(n for n, mode in self.trusted.items() if mode != "160000" and n not in state)
        if missing:
            raise RunProblem("the fresh copy does not hold every file of the commit (%s)" % ", ".join(missing[:5]))
        self.refuse_copy_not_commit(state)
        return {"copy": state, "git": self.git_link(), "home": disk_state(self.root / "home"),
                "data": disk_state(self.root / "data")}

    def refuse_copy_not_commit(self, state):
        """Red team 7, C3: every tracked file of the fresh copy holds git's own bytes and mode for the tree under
        test (the blob's sha256, 100755 executable or 100644 not, 120000 a link with the blob as its target).
        A checkout filter (smudge, line endings) or anything else that changed a file stops the run."""
        wanted = {n: o for n, o in self.trusted_oids.items() if self.trusted.get(n) != "160000"}
        blobs = blob_digests(self.repo, sorted(set(wanted.values())))
        wrong = []
        for name, oid in sorted(wanted.items()):
            mode, entry = self.trusted[name], state.get(name)
            digest, small = blobs.get(oid, (None, None))
            if mode == "120000":
                ok = (entry is not None and entry[0] == "link" and small is not None
                      and os.fsencode(entry[2] or "") == small)
            else:
                ok = (entry is not None and entry[0] == "file" and entry[2] == digest
                      and entry[1] == (mode == "100755"))
            if not ok:
                wrong.append(name)
        if wrong:
            raise RunProblem("the fresh copy does not match the commit byte for byte (%s%s): a checkout filter or "
                             "something else changed what git holds, so Factory would test other code than the "
                             "commit" % (", ".join(wrong[:5]), " and %d more" % (len(wrong) - 5) if len(wrong) > 5
                                         else ""))

    def setup_changes(self, snapshot, what="setup step"):
        """The refused [(path, why)] in the copy and HOME since `snapshot`; sets setup_output (the copy's output,
        HOME and the data folder) and data_refused (the data folder's own refusals, data_changes)."""
        from contracts import output_dirs_of
        dirs = output_dirs_of(self.contract)
        protected = []
        for entry in self.protected_files():
            entry = str(entry).replace("\\", "/").rstrip("/")
            protected.append(entry[2:] if entry.startswith("./") else entry)
        now = disk_state(self.copy, skip_git=True)
        before = snapshot["copy"]
        refused = []
        if self.git_link() != snapshot["git"]:
            refused.append((".git", "the copy's link to its git history"))
        output = {}
        for name in sorted(set(before) | set(now)):
            if before.get(name) == now.get(name):
                continue
            if name in before:
                refused.append((name, "a file git tracks" if name in self.trusted else "a file there before setup"))
            elif any(name == p or name.startswith(p + "/") for p in protected if p):
                refused.append((name, "a file the piece owns, a test or a file its checks run"))
            elif in_output_dirs(name, dirs):
                why = self.output_problem(name, now[name], self.copy, output_top(name, dirs), in_dependency_dirs(name))
                if why:
                    refused.append((name, why))
                else:
                    output[name] = self.output_entry(self.copy, name, now[name])
            else:
                refused.append((name, "a new file outside the dependency and build output folders"))
        home_before = snapshot["home"]
        home = {}
        for name, entry in sorted(disk_state(self.root / "home").items()):
            if home_before.get(name) == entry:
                continue
            if startup_hook(name):
                refused.append(("~/" + name, "a Python or Node start-up file in the run's own HOME"))
                continue
            dependency = any(part in ("site-packages", "dist-packages", "node_modules") for part in name.split("/")[:-1])
            why = self.output_problem(name, entry, self.root / "home", "", dependency)
            if why:
                refused.append(("~/" + name, why))
            else:
                home[name] = self.output_entry(self.root / "home", name, entry)
        data, data_dirs, self.data_refused = self.data_changes(snapshot, what)
        self.setup_output = {"dirs": dirs, "files": output, "home_files": home, "data_files": data,
                             "data_dirs": data_dirs}
        return refused

    # red team 10, H1: the data folder (FACTORY_DATA) is written only by the contract's setup command. The install
    # and build steps' sandbox profile denies it (a write stops the step), and with the sandbox off anything they
    # left there is refused here. When the setup command ends, the data folder is snapshotted (path, sha256, mode
    # and link target of every entry, and its folders) and must hold plain data only; that snapshot is sealed in
    # setup-output.json, copied into the run folder by copy_sealed and named by a pass. The app may change its own
    # copy at runtime, so it is not hashed again around the check.

    def data_changes(self, snapshot, what):
        """(sealed {name: entry}, folders [name], refused [(path, why)]) of the data folder after `what`."""
        top = self.root / "data"
        before = snapshot.get("data") or {}
        now = disk_state(top)
        refused = []
        if what != "setup step":
            for name in sorted(set(before) | set(now)):
                if before.get(name) != now.get(name):
                    refused.append(("FACTORY_DATA/" + name, "written by the %s; only the contract's setup command "
                                    "may write the data folder" % what))
            return {}, [], refused
        data = {}
        for name, entry in sorted(now.items()):
            why = self.data_problem(name, entry, top)
            if why:
                refused.append(("FACTORY_DATA/" + name, why))
            else:
                data[name] = self.output_entry(top, name, entry)
        folders = []
        for here, dirs, _files in os.walk(str(top)):
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(here, d)))
            for name in dirs:
                rel = os.path.relpath(os.path.join(here, name), str(top)).replace(os.sep, "/")
                if _safe_name(rel):
                    folders.append(rel)
                else:
                    refused.append(("FACTORY_DATA/" + rel, "a folder name Factory will not copy"))
        return data, folders, refused

    @staticmethod
    def data_problem(name, entry, top):
        """Why one entry the setup command left in the data folder must be refused, or None: the setup output
        rules outside the dependency folders (red team 7, C3), with the data folder as the only place a link may
        point. Code, an executable, a special file, a link named like code or pointing outside the data folder,
        and a name Factory will not copy are refused."""
        if not _safe_name(name):
            return "a name Factory will not copy"
        if entry is None or (entry[0] == "file" and entry[2] is None):
            return "a file Factory could not read"
        if entry[0] == "other":
            return "not a plain file or link (a socket, pipe or device)"
        if entry[0] == "link":
            if not inside_folder(os.path.join(str(top), name), top):
                return "a link that points outside the data folder"
            if name.lower().endswith(CODE_SUFFIXES):
                return "a link named like code; the data folder may hold only plain data"
            return None
        if is_code(name, entry):
            return "code (an executable file or a file named like code); the data folder may hold only plain data"
        return None

    def output_problem(self, name, entry, base, top, dependency):
        """Red team 7, C3: why one new file a setup step left must be refused, or None. Anywhere: a link that
        points outside its own output folder (a venv's python link to the interpreter apart), or something
        that is not a plain file or link. Outside the dependency folders (node_modules, .venv, venv): any code,
        an executable file or a file named like code (CODE_SUFFIXES), since it is tested but never merged."""
        if entry is None:
            return None
        if entry[0] == "other":
            return "not a plain file or link"
        if entry[0] == "link":
            target = os.path.realpath(os.path.join(str(base), name))
            folder = os.path.join(str(base), top) if top else str(base)
            if inside_folder(target, folder) or self.interpreter_link(name, target):
                return None
            return "a link that points outside its output folder"
        if not dependency and is_code(name, entry):
            return "code outside the dependency folders (an executable file or a file named like code)"
        return None

    def interpreter_link(self, name, target):
        """True for a virtual environment's link to its Python (.venv/bin/python3 -> the interpreter): a plain
        executable file outside the run and the project."""
        parts = name.split("/")
        if len(parts) < 3 or parts[-2] != "bin" or parts[-3] not in (".venv", "venv") \
                or not re.match(r"^python[0-9.]*$", parts[-1]):
            return False
        return (os.path.isfile(target) and os.access(target, os.X_OK) and not inside_folder(target, self.root)
                and not inside_folder(target, self.repo))

    @staticmethod
    def output_entry(base, name, entry):
        """One setup output file as sealed in the manifest: sha256 of its bytes, git-style mode and link target."""
        if entry[0] == "link":
            target = os.path.join(str(base), name)
            try:
                digest = _sha_file(os.path.realpath(target)) if os.path.isfile(target) else None
            except OSError:
                digest = None
            return {"sha256": digest, "mode": "120000", "link": entry[2]}
        return {"sha256": entry[2], "mode": "100755" if entry[1] else "100644"}

    def refuse_lockfile_changes(self, what):
        """Red team 7, C3: the dependency lockfiles (LOCKFILES, requirements*.txt) are sealed into the evidence
        before the install; a setup step that changes, adds or removes one stops the run, since what it then
        installs is not what the commit's lockfiles reproduce."""
        now = self.lockfile_prints()
        changed = sorted(n for n in set(now) | set(self.lockfiles) if now.get(n) != self.lockfiles.get(n))
        if changed:
            self.lockfiles_changed = changed
            raise RunProblem("the %s changed the dependency lockfile %s; the dependencies it installed would not be "
                             "the ones the commit's lockfiles reproduce, so Factory did not run the check"
                             % (what, ", ".join(changed[:5])))

    def refuse_setup_changes(self, snapshot, what):
        """Stop the run when a setup step changed project files or left code outside the output folders, or left
        a file with two names (red team 8, C1)."""
        self.refuse_aliases("after the %s" % what)
        self.refuse_lockfile_changes(what)
        refused = self.setup_changes(snapshot, what)
        if refused:
            shown = ", ".join("%s (%s)" % (name, why) for name, why in refused[:5])
            more = " and %d more" % (len(refused) - 5) if len(refused) > 5 else ""
            self.setup_refused = [name for name, _why in refused + self.data_refused]
            raise RunProblem("the %s changed project files, not only installed packages or build output: %s%s. "
                             "Factory would then test code that is not the recorded commit and not what merges, "
                             "so it did not run the check" % (what, shown, more))
        if self.data_refused:
            refused = self.data_refused
            shown = ", ".join("%s (%s)" % (name, why) for name, why in refused[:5])
            more = " and %d more" % (len(refused) - 5) if len(refused) > 5 else ""
            self.setup_refused = [name for name, _why in refused]
            raise RunProblem("the %s left in the data folder what Factory will not seal as data: %s%s. The app and "
                             "the check would read it while it is never merged, so Factory did not run the check"
                             % (what, shown, more))

    # red team 9, C1: a setup process that leaves its process group (setsid, a daemon) keeps the setup profile,
    # which may write the staging copy, HOME and data folder. So once setup is checked and sealed, Factory itself
    # (outside every sandbox) moves the staging folder aside, finds and stops what still runs from it, and builds a
    # new folder no setup profile ever named: the tested tree written from git's own bytes and modes, and the sealed
    # setup output copied byte for byte (never linked). The app, the check and the confirmation run only there, on
    # new ports with a new proxy. Seatbelt matches the path a write really reaches, so the setup profile can write
    # nothing in the moved staging folder, nothing in the new folder, and nothing through the old staging path
    # (which now leads to the new folder, so a path setup wrote down still reads the same files).

    def switch_to_run_root(self):
        stage, stage_copy = self.root, self.copy
        for box in set((getattr(self, "boxes", None) or {}).values()) | {getattr(self, "box", None)}:
            if box is not None:
                box.close()  # setup's own proxy stops: its token opens nothing any more
        self.boxes, self.box = {}, None
        gone = self.top / ("stage-done-" + secrets.token_hex(6))
        os.rename(str(stage), str(gone))
        self.setup_processes = stop_setup_leftovers(gone, self.run_as, since=self.started)
        if self.setup_processes.get("left"):
            raise RunProblem("%d setup process%s kept running from the staging folder after Factory stopped %s "
                             "(process ids %s), so Factory cannot tell what the check would run with"
                             % (len(self.setup_processes["left"]), "" if len(self.setup_processes["left"]) == 1
                                else "es", "it" if len(self.setup_processes["left"]) == 1 else "them",
                                ", ".join(str(p) for p in self.setup_processes["left"][:10])))
        root = self.top / ("run-" + secrets.token_hex(8))
        self.make_run_folders(root)
        copy = root / "copy"
        self.build_run_copy(copy)
        self.copy_setup_output(gone, root)  # with the sealed data snapshot (red team 10, H1)
        for item in sorted(os.listdir(str(gone / "logs"))):
            source = gone / "logs" / item
            if source.is_file() and not source.is_symlink():
                shutil.copyfile(str(source), str(root / "logs" / item))
        os.symlink(root.name, str(stage))  # the old staging path now leads to the run folder
        self.root, self.copy = root, copy
        self.port = free_port(avoid=list(self.setup_ports) + [self.setup_port])
        self.run_root = {"fresh": True, "staging": str(stage), "staging_moved_to": gone.name, "run": root.name,
                         "setup_port": self.setup_port, "port": self.port,
                         "setup_profile_sha256": self.setup_profile_sha256,
                         "build_profile_sha256": self.build_profile_sha256}
        if self.run_as:
            self.open_up_for_run_as()
        self.folder_ids = None
        self.make_box(stage=False)
        self.refuse_aliases("in the run folder")

    def build_run_copy(self, copy):
        """The run folder's copy: a git worktree with no checkout, every tracked file of the tree under test written
        by Factory from git's own bytes and modes, then compared with git again, file for file."""
        done = _git(self.repo, "worktree", "add", "--detach", "--no-checkout", str(copy), self.commit)
        if done.returncode != 0:
            raise RunProblem("Factory could not make the run folder's copy of commit %s (%s)" % (
                self.commit[:12], (done.stderr or "").strip()[:200]))
        self.worktrees.append(copy)
        write_git_files(self.repo, self.trusted, self.trusted_oids, copy)
        _git(copy, "read-tree", self.tested_tree)
        _git(copy, "update-index", "-q", "--refresh")
        state = disk_state(copy, skip_git=True)
        extra = sorted(n for n in state if n not in self.trusted)
        if extra:
            raise RunProblem("the run folder's copy holds files git does not name (%s)" % ", ".join(extra[:5]))
        missing = sorted(n for n, mode in self.trusted.items() if mode != "160000" and n not in state)
        if missing:
            raise RunProblem("the run folder's copy does not hold every file of the commit (%s)" % ", ".join(missing[:5]))
        self.refuse_copy_not_commit(state)

    def copy_setup_output(self, gone, root):
        """The sealed setup output (setup_changes) copied from the moved staging folder into the run folder: each
        file's bytes are hashed as they are copied and must be the sealed sha256 and mode, each link is made again
        with its sealed target, and the folders setup made in the output folders and HOME are made again. The data
        folder is made from its sealed snapshot the same way, and nothing else the staging data folder holds is
        copied (red team 10, H1). A file that changed after it was sealed stops the run."""
        if not self.setup_output:
            return
        dirs = self.setup_output["dirs"]
        changed = []
        for base, place, sealed in (("copy", "copy", self.setup_output["files"]),
                                    ("home", "home", self.setup_output["home_files"])):
            source_top, target_top = gone / base, root / place
            for here, folders, _files in os.walk(str(source_top)):
                folders[:] = [d for d in folders if not os.path.islink(os.path.join(here, d))
                              and not (here == str(source_top) and d == ".git")]
                for name in folders:
                    rel = os.path.relpath(os.path.join(here, name), str(source_top)).replace(os.sep, "/")
                    if base == "home" or rel in self.trusted_dirs() or in_output_dirs(rel + "/x", dirs):
                        safe_makedirs(target_top, rel)
            for name, entry in sorted(sealed.items()):
                if not copy_sealed(source_top, target_top, name, entry):
                    changed.append(name if base == "copy" else "~/" + name)
        # red team 10, H1: the data folder as the setup command left it, from its sealed snapshot only
        for rel in self.setup_output.get("data_dirs") or []:
            safe_makedirs(root / "data", rel)
        for name, entry in sorted((self.setup_output.get("data_files") or {}).items()):
            if not copy_sealed(gone / "data", root / "data", name, entry):
                changed.append("FACTORY_DATA/" + name)
        if changed:
            raise RunProblem("the sealed setup output changed after it was sealed (%s%s), so Factory did not run the "
                             "check" % (", ".join(changed[:5]), " and %d more" % (len(changed) - 5)
                                        if len(changed) > 5 else ""))

    def trusted_dirs(self):
        if getattr(self, "_trusted_dirs", None) is None:
            found = set()
            for name in self.trusted:
                parts = name.split("/")[:-1]
                for index in range(1, len(parts) + 1):
                    found.add("/".join(parts[:index]))
            self._trusted_dirs = found
        return self._trusted_dirs

    def leftover_note(self):
        """The plain words a result carries about setup processes that outlived setup (red team 9, C1), or ""."""
        info = self.setup_processes
        if not info:
            return ""
        if getattr(self, "box", None) is not None:
            rest = ("The check ran in a new folder and on new ports that no setup process could write or listen on, "
                    "but a setup process that escaped could not be ruled out: one Factory did not find could still "
                    "call this run's gateway while the check ran.")
        else:
            rest = ("The check ran in a new folder and on new ports, but with the sandbox off a setup process that "
                    "escaped could not be ruled out: one Factory did not find could still change that folder.")
        if not info.get("checked"):
            return "Factory could not check for setup processes still running after setup (%s). %s" % (
                info.get("problem") or "no reason given", rest)
        if info.get("found"):
            count = len(info["found"])
            return ("Factory found %d setup process%s still running after setup (process id%s %s) and stopped %s. %s"
                    % (count, "" if count == 1 else "es", "" if count == 1 else "s",
                       ", ".join(str(p) for p in info["found"][:10]), "it" if count == 1 else "them", rest))
        return ""

    # Karamel's SERVICES.md, sections 1 and 7: the contract's last step (action.after_cmd). Factory stops the app by
    # its own process group, then the run's gateway (gateway_seal, from proof.py), so no call can be added to the
    # run's record any more. It writes this run's record lines, the gateway's own bytes, into a new folder in the run
    # folder that no part of the run can write (the folder is not in any profile's writable list, and the files are
    # read only) and that every sandbox profile is denied (sandbox.RECORD_COPY_FILTER), except the one rule that lets
    # this last step read it. The same bytes go into the sealed evidence, and the manifest holds their sha256.

    def seal_gateway_record(self):
        import sandbox
        try:
            data = self.gateway_seal(self.run_id)
        except Exception as exc:  # the gateway's own trouble: this run cannot tell
            raise RunProblem("the gateway's record could not be sealed (%s)" % (str(exc).rstrip(".") or type(exc).__name__))
        if not isinstance(data, bytes):
            raise RunProblem("the gateway's record could not be sealed (the gateway did not stop)")
        folder = self.root / (sandbox.RECORD_COPY_PREFIX + secrets.token_hex(16))
        folder.mkdir(mode=0o700)
        target = folder / RECORD_COPY_NAME
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(str(target), 0o444)
        os.chmod(str(folder), 0o555)
        self.gateway_record_bytes = data
        self.gateway_record_path = target
        self.gateway_record = {"folder": folder.name, "sha256": hashlib.sha256(data).hexdigest(),
                               "lines": data.count(b"\n"), "bytes": len(data), "file": None}

    def recheck_gateway_record(self):
        """The sealed copy must still be the very bytes sealed, one name, read only. With the sandbox on nothing can
        change it; with it off only file modes guard it, so a change is found here and the run is couldn't tell."""
        path = getattr(self, "gateway_record_path", None)
        if path is None:
            return
        try:
            info = os.lstat(str(path))
            data = path.read_bytes()
        except OSError:
            data, info = None, None
        if (info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o444
                or data != self.gateway_record_bytes):
            raise RunProblem("the sealed gateway record changed while the check's last step ran")

    def run_last_step(self):
        """(outcome, reason) of the whole check with its last step: the app stopped, the gateway's record sealed,
        action.after_cmd run in its own profile, and its report counted with the check's."""
        action = self.contract.get("action") or {}
        self.stop_background()
        if callable(self.gateway_seal):
            self.seal_gateway_record()
        box = getattr(self, "box", None)
        if box is not None:
            import sandbox
            read = [self.gateway_record_path] if self.gateway_record_path is not None else []
            try:
                self.boxes["after"] = box.variant(
                    [self.copy, self.after_results.parent] + [self.root / n for n in ("home", "data", "after-tmp")],
                    [], "the check's last step", deny_read=[self.copy / n for n in self.closed_reads],
                    read_only=read)
            except sandbox.SandboxError as exc:
                raise RunProblem(str(exc))
        try:
            left = os.listdir(str(self.after_results.parent))
        except OSError:
            left = ["?"]
        if left:
            raise RunProblem("the last step's results folder was not empty before it ran (%s)" % ", ".join(sorted(left)[:3]))
        timeout = action.get("after_timeout_s")
        timeout = timeout if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0 \
            else DEFAULT_TIMEOUTS["after"]
        item = self.step("after", action.get("after_cmd"), timeout, "after")
        self.recheck_all("while the check's last step ran")
        self.recheck_gateway_record()
        data, problem = read_report_bytes(self.after_results)
        report = parse_junit(data if data is not None else b"")
        if data is None:
            report.update(problem=problem, sha256=None)
        self.after = {"cmd": action.get("after_cmd"), "exit_code": item["exit_code"], "timed_out": item["timed_out"],
                      "junit": {k: report.get(k) for k in ("readable", "problem", "tests", "failures", "errors",
                                                           "skipped", "passed", "sha256")},
                      "report_bytes": data, "file": None}
        merged = dict(self.report or {})
        for key in ("tests", "failures", "errors", "skipped", "passed"):
            merged[key] = (merged.get(key) or 0) + (report.get(key) or 0)
        merged["cases"] = list(merged.get("cases") or []) + list(report.get("cases") or [])
        if not report.get("readable"):
            merged.update(readable=False, problem="the last step's report could not be used (%s)" % (
                report.get("problem") or "no report"))
        self.report = merged
        for key in ("readable", "problem", "tests", "failures", "errors", "skipped", "passed"):
            self.junit[key] = merged.get(key)
        self.junit["cases"] = merged["cases"][:200]
        # the counts and cases are the check's report (junit.xml) plus the last step's (after-junit.xml, in "after")
        self.junit["with_last_step"] = True
        exit_code = self.check_exit if self.check_exit else item["exit_code"]
        outcome, reason = classify(exit_code, merged, timed_out=item["timed_out"])
        if item["timed_out"]:
            reason = "Couldn't tell: the check's last step (after the app stopped) ran past its time limit."
        return outcome, reason

    def execute(self, candidate, mutation, infra_check):
        from contracts import check_one, lock_needed, lock_problems
        # Factory 5: a build-mode project (settings "mode": "build") needs only the essentials of a contract, and
        # locks the check's folder only when the contract names one
        mode = lib.factory_mode(self.settings)
        problems = check_one(self.contract, mode) if isinstance(self.contract, dict) else ["the contract is not an object"]
        if problems:
            raise RunProblem("the contract is not whole: %s" % " | ".join(problems))
        if lib.check_kind_of(self.contract) != "factory":
            raise RunProblem("this goal is checked by %s, so Factory does not run a check for it" % (
                "the owner" if lib.check_kind_of(self.contract) == "owner" else "the AI explorer and the owner"))
        # red team 7, H1: every check names its folder and runs inside it
        problems = lock_problems(self.contract) if lock_needed(self.contract, mode) else []
        if problems:
            raise RunProblem("Factory cannot lock what judges the goal: %s" % " | ".join(problems))
        if self.mode not in MODES:
            raise RunProblem("the mode %s is not one of %s" % (json.dumps(self.mode), ", ".join(MODES)))
        if self.run_as:
            ok, message = check_run_as(self.run_as)
            if not ok:
                raise RunProblem(message)
        self.resolve_commit(candidate)
        self.make_copy()
        self.refuse_changed_check_dir()
        self.tested_tree = self.tree
        if mutation is not None:
            self.apply_mutation(mutation)
        self.refuse_links_into_build()
        self.fingerprint_inputs()
        if self.port is None:
            self.port = free_port()
        if self.run_as:
            self.open_up_for_run_as()
        subject = self.contract.get("subject") or {}
        # red team 5, O-C1: the install, build and setup may only add untracked or ignored output. Git's
        # state is taken right before the install; a step that changes, removes or re-modes a tracked file,
        # or touches a protected file, stops the run, and tested_tree is measured after all of them.
        snapshot = self.setup_snapshot()
        self.before_setup = snapshot
        self.refuse_aliases("in the fresh copy")  # also notes each folder's identity
        install, install_t = _cmd_and_timeout(self.settings.get("install_cmd"), DEFAULT_TIMEOUTS["install"])
        if install:
            self.must_pass("install", install, install_t, "install step", "build")
            self.refuse_setup_changes(snapshot, "install step")
        if subject.get("build_cmd"):
            self.must_pass("build", subject["build_cmd"], subject.get("build_timeout_s") or DEFAULT_TIMEOUTS["build"],
                           "build step", "build")
            self.refuse_setup_changes(snapshot, "build step")
        state = self.contract.get("start_state") or {}
        if state.get("setup_cmd"):
            self.must_pass("setup", state["setup_cmd"], state.get("timeout_s") or DEFAULT_TIMEOUTS["setup"],
                           "setup step")
            self.refuse_setup_changes(snapshot, "setup step")
        if self.setup_output is None:
            self.refuse_setup_changes(snapshot, "checkout")  # no setup step: what is there is still checked and written down
        # tested_tree stays the tree Factory read before setup: every tracked file was found unchanged.
        # Red team 9, C1: from here on everything runs in a new folder no setup profile could write.
        self.switch_to_run_root()
        self.locked = self.locked_state()
        self.close_check_reads()
        if subject.get("start_cmd"):
            began = time.time()
            proc = self.launch("start", subject["start_cmd"], self.env("app"), "app")
            self.background.append((proc, began))
            self.wait_ready(proc, subject.get("ready") or {})
        self.refuse_app_gone("before the check ran")
        self.recheck_all("before the check ran")
        self.run_check()
        self.refuse_app_gone("while the check ran")
        self.recheck_all("while the check ran")
        infra = infra_check(self.run_id) if callable(infra_check) else None
        outcome, reason = classify(self.check_exit, self.report, timed_out=self.timed_out, infra=infra)
        if outcome in ("pass", "fail") and (self.contract.get("action") or {}).get("fresh_input") is True \
                and not self.fresh_seen():
            outcome, reason = "couldnt_tell", (
                "Couldn't tell: the contract gives the check a fresh input each run (FACTORY_FRESH), but neither "
                "the check's output nor its report shows it, so Factory cannot tell the check used it.")
        if outcome in ("pass", "fail"):
            confirm = self.run_confirm()
            if confirm is not None:
                self.refuse_app_gone("while the confirmation ran")
                self.recheck_all("while the confirmation ran")
            if confirm is not None and outcome == "pass":
                if confirm["timed_out"] or confirm["exit_code"] != 0:
                    outcome, reason = "couldnt_tell", ("Couldn't tell: the check passed, but the independent "
                                                       "confirm command failed (exit %s%s)." % (
                                                           confirm["exit_code"],
                                                           ", time limit" if confirm["timed_out"] else ""))
                elif not confirm["matched"]:
                    outcome, reason = "fail", ("The check passed, but the independent confirmation printed %s "
                                               "and the contract expects %s." % (
                                                   json.dumps(confirm["output"][:200]), json.dumps(confirm["expected"])))
        if outcome == "pass" and self.after_cmd():
            # Karamel's SERVICES.md, section 7: the check's last step runs once the app (and the run's gateway) has
            # stopped, and reads the sealed gateway record. It runs only after a pass: a failed check stays failed.
            outcome, reason = self.run_last_step()
        if outcome != "pass" and self.closed_reads and self.box_of("check") is not None:
            # red team 8, H1: say why a check that loads a closed file could not reach its judgement
            reason = ("%s The check may not read %s: the piece owns these files but the goal's subject.files does "
                      "not name them, so they are not the code under test and cannot decide the check. If the "
                      "code under test loads one, add it to subject.files." % (
                          (reason or "").rstrip(), ", ".join(self.closed_reads[:5])))
        note = self.leftover_note()
        if note:
            reason = "%s %s" % ((reason or "").rstrip(), note)
        sealed = (len(self.setup_output["files"]) + len(self.setup_output["home_files"])) if self.setup_output else 0
        data = len(self.setup_output.get("data_files") or {}) if self.setup_output else 0
        if outcome == "pass" and (sealed or data):
            # red team 7, C3 and red team 10, H1: what passed is the commit plus the sealed setup output and the
            # sealed data snapshot; the pass says so
            parts = []
            if sealed:
                parts.append("the setup output (%d files; dependencies are tested, not merged)" % sealed)
            if data:
                parts.append("the data folder as the setup command left it (%d files, plain data only; the app may "
                             "change its own copy while it runs)" % data)
            reason = "%s Tested with the commit plus %s, sealed in %s/setup-output.json." % (
                (reason or "").rstrip(), " and ".join(parts), self.evidence_rel)
        self.outcome, self.reason = outcome, reason

    # -- after the run -----------------------------------------------------

    def stop_background(self):
        for proc, began in self.background:
            self.stop(proc)
            self.steps.append({"name": "start", "cmd": (self.contract.get("subject") or {}).get("start_cmd"),
                               "exit_code": proc.returncode, "timed_out": False, "background": True,
                               "duration_s": round(time.time() - began, 3)})
        self.background = []

    def keep_evidence(self):
        """Copy logs and the report into the build folder (redacted logs, capped) and hash each file."""
        self.evidence.mkdir(parents=True, exist_ok=False)
        for item in self.steps:
            for stream, suffix in (("stdout", "out"), ("stderr", "err")):
                source = self.root / "logs" / ("%s.%s" % (item["name"], suffix)) if self.root else None
                text = ""
                if source is not None and source.is_file():
                    with open(str(source), "rb") as handle:
                        raw = handle.read(LOG_KEEP_BYTES + 1)
                    text = raw[:LOG_KEEP_BYTES].decode("utf-8", "replace")
                    if len(raw) > LOG_KEEP_BYTES:
                        text += "\n[factory: output cut at %d bytes]\n" % LOG_KEEP_BYTES
                name = "%s.%s.txt" % (item["name"], stream)
                target = self.evidence / name
                with open(str(target), "x", encoding="utf-8") as handle:
                    handle.write(lib.redact(text))
                item[stream + "_file"] = "%s/%s" % (self.evidence_rel, name)
                item[stream + "_sha256"] = _sha_file(target)
        if self.setup_output is not None:
            listing = {"dirs": self.setup_output["dirs"],
                       "files": [dict(v, path=k) for k, v in sorted(self.setup_output["files"].items())],
                       "home_files": [dict(v, path=k) for k, v in sorted(self.setup_output["home_files"].items())],
                       "data_files": [dict(v, path=k) for k, v in
                                      sorted((self.setup_output.get("data_files") or {}).items())],
                       "data_dirs": list(self.setup_output.get("data_dirs") or []),
                       "lockfiles": self.lockfiles,
                       "note": "Tested with the commit and never merged: reproduce these dependencies from the "
                               "commit's lockfiles. data_files is the data folder (FACTORY_DATA) as the contract's "
                               "setup command left it, plain data only, copied into the run folder from this "
                               "snapshot; the app may change its own copy while it runs."}
            target = self.evidence / "setup-output.json"
            with open(str(target), "x", encoding="utf-8") as handle:
                handle.write(json.dumps(listing, indent=1, sort_keys=True) + "\n")
            self.setup_output_file = {"file": "%s/setup-output.json" % self.evidence_rel, "sha256": _sha_file(target),
                                      "dirs": listing["dirs"], "files": len(listing["files"]),
                                      "home_files": len(listing["home_files"]),
                                      "data_files": len(listing["data_files"])}
        after = getattr(self, "after", None)
        if after is not None:
            raw = after.pop("report_bytes", None)
            if raw is not None and len(raw) <= JUNIT_MAX_BYTES:
                target = self.evidence / "after-junit.xml"
                with open(str(target), "xb") as handle:
                    handle.write(raw)
                after["file"] = "%s/after-junit.xml" % self.evidence_rel
                after["junit"]["sha256"] = hashlib.sha256(raw).hexdigest()
        record = getattr(self, "gateway_record", None)
        if record is not None and getattr(self, "gateway_record_bytes", None) is not None:
            target = self.evidence / "gateway-record.jsonl"
            with open(str(target), "xb") as handle:
                handle.write(self.gateway_record_bytes)  # the very bytes the last step was given
            record["file"] = "%s/gateway-record.jsonl" % self.evidence_rel
        data = getattr(self, "report_bytes", None)
        if data is not None and len(data) <= JUNIT_MAX_BYTES:
            target = self.evidence / "junit.xml"
            with open(str(target), "xb") as handle:
                handle.write(data)  # the bytes that were classified, never the file read again
            self.junit["file"] = "%s/junit.xml" % self.evidence_rel
            self.junit["sha256"] = hashlib.sha256(data).hexdigest()

    def manifest(self, gateway_lines):
        from contracts import contract_hash
        lines = []
        if callable(gateway_lines):
            try:
                lines = list(gateway_lines(self.run_id) or [])
            except Exception as exc:  # the gateway's own trouble is written down, never hidden
                lines = [{"problem": "the gateway lines could not be read: %s" % exc}]
        elif isinstance(gateway_lines, list):
            lines = gateway_lines
        action = self.contract.get("action") if isinstance(self.contract, dict) else {}
        value = {
            "v": 1, "run_id": self.run_id, "goal": self.goal, "mode": self.mode,
            "contract_sha256": contract_hash(self.contract) if isinstance(self.contract, dict) else None,
            "contract": self.contract, "check_cmd": (action or {}).get("check_cmd"),
            "commit": self.commit, "source_tree": self.tree, "tested_tree": self.tested_tree,
            "setup_output": self.setup_output_file,
            "lockfiles": self.lockfiles, "settings": getattr(self, "settings_print", {
                "install_cmd": self.settings.get("install_cmd"), "run_as": self.run_as}),
            "mutation": self.mutation, "port": self.port, "fresh": self.fresh,
            "check_closed_reads": list(getattr(self, "closed_reads", None) or []),
            "run_root": getattr(self, "run_root", None),
            "setup_processes": getattr(self, "setup_processes", None),
            "services_env": {k: lib.redact(str(v)) for k, v in self.env_extra.items()},
            "ready": self.ready, "steps": self.steps, "processes": self.processes, "junit": self.junit,
            "confirm": self.confirm, "gateway_lines": json.loads(lib.redact(json.dumps(lines, default=str))),
            "after": getattr(self, "after", None), "gateway_record": getattr(self, "gateway_record", None),
            "outcome": self.outcome, "reason": self.reason, "labels": self.labels(),
            "isolation": SANDBOX_NOTE if getattr(self, "box", None) is not None else ISOLATION_NOTE,
            "sandbox": ({"on": True, "profile_sha256": hashlib.sha256(self.box.profile.encode("utf-8")).hexdigest(),
                         "setup_profile_sha256": getattr(self, "setup_profile_sha256", None),
                         "profiles": {part: hashlib.sha256(box.profile.encode("utf-8")).hexdigest()
                                      for part, box in sorted((getattr(self, "boxes", None) or {}).items())}}
                        if getattr(self, "box", None) is not None else {"on": False}),
            "user": self.run_as or "same user",
            "started": self.started_ts, "ended": lib.now(), "duration_s": round(time.time() - self.started, 3),
        }
        value["hmac"] = seal_manifest(self.build_dir, value)
        target = self.evidence / "manifest.json"
        with open(str(target), "x", encoding="utf-8") as handle:
            handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
        return value

    def labels(self):
        out = ["Sandboxed (macOS)" if getattr(self, "box", None) is not None else "Not sandboxed"]
        out.append("Separate user: %s" % self.run_as if self.run_as else "Same user")
        return out

    def cleanup(self, keep):
        path = getattr(self, "gateway_record_path", None)
        if path is not None and not keep:
            try:
                os.chmod(str(path.parent), 0o700)  # read only for the run; Factory itself removes it with the run
            except OSError:
                pass
        for box in (getattr(self, "boxes", None) or {}).values():
            if box is not getattr(self, "box", None):
                box.close()
        if getattr(self, "box", None) is not None:
            self.box.close()
        for copy in reversed(getattr(self, "worktrees", None) or []):
            # the moved staging copy is no longer where git has it (that path now leads to the run folder): it goes
            # with the run's folder, and prune then forgets it
            if not os.path.islink(str(copy.parent)) and os.path.isdir(str(copy)):
                _git(self.repo, "worktree", "remove", "--force", str(copy))
        if getattr(self, "top", None) is not None and not keep:
            shutil.rmtree(str(self.top), ignore_errors=True)
        _git(self.repo, "worktree", "prune")


def run_contract(contract, candidate_commit, mode, env_extra, mutation=None, *, repo, build_dir, settings=None,
                 work_root=None, record=True, keep=False, infra_check=None, gateway_lines=None, run_id=None,
                 protected=None, owned=None, tests=None, gateway_seal=None):
    """Run one goal's check for real, once, on one commit, and return the result.

    contract: one contract from CONTRACTS.json. candidate_commit: any name git can resolve in `repo`.
    mode: normal, code_break, wrong_reply, unavailable or unrelated (written down; the gateway mode and
    the break are set by the caller). env_extra: extra environment for the project's commands, for
    example each service's gateway address (never a key). mutation: None, {"description", "file",
    "line", "files": {path: new text}} or a function(copy_folder) -> description dict.
    infra_check(run_id): None, or a plain reason the run could not tell (service down, rate limited).
    gateway_lines(run_id) or a list: the gateway's call lines, sealed into the manifest.
    gateway_seal(run_id): stops the run's gateway and returns the exact bytes of this run's record lines
    (gateway.run_record_bytes). When the contract has a last step (action.after_cmd), Factory calls it after it has
    stopped the app, writes those bytes where only that step may read them, and gives it FACTORY_GATEWAY_RECORD.
    settings: the effective factory.json (install_cmd, run_as).
    protected: extra files no install, build or setup step may touch (the piece's owned and test files).
    owned, tests: the piece's owned files and its test files (red team 8, H1): with the sandbox on, the check may
    not read an owned file that is not in the goal's subject.files (closed_read_files).

    Returns {"run_id", "goal", "mode", "outcome" (pass | fail | couldnt_tell), "reason", "exit_code",
    "timed_out", "duration_s", "junit", "confirm", "manifest" (path inside build_dir), "manifest_hmac",
    "commit", "tree", "tested_tree", "labels", "approval", "fresh", "port"}."""
    run = _Run(contract, mode, env_extra, repo, build_dir, settings, work_root, run_id)
    run.gateway_seal = gateway_seal
    run.protected = [str(x) for x in protected or [] if isinstance(x, str)]
    run.owned = [str(x) for x in owned or [] if isinstance(x, str)]
    run.tests = [str(x) for x in tests or [] if isinstance(x, str)]
    for name in run.owned + run.tests:
        if name not in run.protected:
            run.protected.append(name)
    try:
        try:
            run.make_folders()
            run.execute(candidate_commit, mutation, infra_check)
        except RunProblem as exc:
            run.outcome, run.reason = "couldnt_tell", "Couldn't tell: %s." % str(exc).rstrip(".")
        except (OSError, subprocess.SubprocessError) as exc:
            run.outcome, run.reason = "couldnt_tell", "Couldn't tell: the run hit a problem on this computer (%s)." % exc
        finally:
            run.stop_background()
        run.keep_evidence()
        manifest = run.manifest(gateway_lines)
    finally:
        run.cleanup(keep)
    approval = None
    if isinstance(contract, dict):
        try:
            from contracts import approval_state
            approval = approval_state(run.build_dir, [contract]).get(run.goal, {}).get("state")
        except Exception:
            approval = None
    result = {"run_id": run.run_id, "goal": run.goal, "mode": run.mode, "outcome": run.outcome,
              "reason": run.reason, "exit_code": run.check_exit, "timed_out": run.timed_out,
              "duration_s": manifest["duration_s"], "junit": run.junit, "confirm": run.confirm,
              "manifest": "%s/manifest.json" % run.evidence_rel, "manifest_hmac": manifest["hmac"],
              "commit": run.commit, "tree": run.tree, "tested_tree": run.tested_tree,
              "labels": manifest["labels"], "approval": approval, "fresh": run.fresh, "port": run.port}
    if record:
        fields = {"kind": "contract_run", "goal": run.goal, "mode": run.mode, "outcome": run.outcome,
                  "reason": run.reason, "duration_s": manifest["duration_s"], "manifest": result["manifest"],
                  "manifest_hmac": manifest["hmac"], "run_id": run.run_id, "commit": run.commit,
                  "contract_sha256": manifest["contract_sha256"], "labels": manifest["labels"],
                  "approval": approval, "start": run.started_ts}
        if isinstance(run.check_exit, int):
            fields["exit_code"] = run.check_exit
        output = manifest.get("setup_output") or {}
        if output.get("file"):
            # red team 7, C3: the record names the sealed setup output and the lockfiles the run was tested with
            fields.update(setup_manifest=output["file"], setup_manifest_sha256=output.get("sha256"))
        fields["lockfiles"] = manifest.get("lockfiles") or {}
        leftovers = manifest.get("setup_processes")
        if isinstance(leftovers, dict):
            # red team 9, C1: whether setup processes outlived setup, so the owner's report can say so plainly
            fields["setup_processes"] = {"checked": bool(leftovers.get("checked")),
                                         "found": len(leftovers.get("found") or []),
                                         "sandboxed": bool((manifest.get("sandbox") or {}).get("on"))}
        lib.append(run.build_dir, fields)
    return result
