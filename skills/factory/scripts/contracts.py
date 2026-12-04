#!/usr/bin/env python3
"""Acceptance contracts (Factory v3, SPEC section 1): `factory contracts check|show|approve|waive|run`.

A contract says, per goal, what is done to which real thing, with what input, what must be seen and
how it is judged. It lives in CONTRACTS.json in the plan folder, next to GOALS.md and GRAPH.yaml.
The owner approves it; the approval line on the record holds the sha256 of each contract's canonical
JSON, so a contract changed after approval is "changed" until the owner says yes again.

Functions Phase B calls: load_contracts, check_contracts, contract_hash, approval_state, find_contract.
The engine (proof.py) runs the approved contracts; `review` sends them, in plain words, to the plan
reviewer (another company than the maker, text only) and keeps its notes in the build folder.
Python 3.9, standard library only. Nothing here deletes or rewrites a file.
"""

import argparse
import ast
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

FILE_NAME = "CONTRACTS.json"
GOAL_RE = re.compile(r"^G\d+\.\d+$")
KINDS = ("web", "api", "cli", "library", "data", "ai", "other")
FAULT_KEYS = ("code_break", "wrong_reply", "unavailable", "unrelated")
FAULT_VALUES = ("fail", "pass", "n/a")
REVIEW_KINDS = ("person", "security", "accessibility", "performance")
KIND_WORDS = {"web": "a web app", "api": "a service with an API", "cli": "a command line tool",
              "library": "a library", "data": "a data job", "ai": "a feature with an AI model inside",
              "other": "something else"}
# The nine fields of REVIEW 2 (identity is goal + version; approval lives on the record).
REQUIRED = ("goal", "version", "claim", "not_claimed", "subject", "start_state", "action", "expect",
            "judge", "faults", "evidence")
OWNER = "owner"
APPROVAL_KIND = "contract_approval"
RUN_KIND = "contract_run"
STATES_PLAIN = {
    "approved": "Approved by the owner",
    "not_approved": "Not approved yet",
    "changed": "Changed after approval: needs the owner's yes again",
    "waived": "Not checked for real (owner's reason: %s)",
}
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


class Problem(Exception):
    """A plain refusal with an exit code."""

    def __init__(self, message, code=lib.EXIT.USAGE):
        Exception.__init__(self, message)
        self.code = code


# ---------------------------------------------------------------------------
# weak judging (SPEC 1: no health-only or "no error"-only judging)
# ---------------------------------------------------------------------------

_WEAK_PATTERNS = [re.compile(p) for p in (
    r"\bhealth\s*-?\s*checks?\b", r"\bhealthy\b", r"\bhealth\b", r"\bping(s|ed)?\b", r"\bpong\b",
    r"\b(is|are)\s+(up|running|alive|reachable|available|listening|online)\b",
    r"\b(up|running|alive|reachable|available|listening|online)\b",
    r"\bresponds?\b", r"\bresponded\b", r"\bresponding\b", r"\banswers?\b", r"\banswered\b",
    r"\bconnect(s|ed|ion|ions|ing)?\b", r"\breach(es|ed)?\b",
    r"\b(http|status|code)\s*:?\s*[1-5]\d\d\b", r"\b[1-5]\d\d\b", r"\bok\b",
    r"\bnon\s*-?\s*empty\b", r"\bnot\s+(be\s+)?(empty|null|none|blank|nil|undefined)\b", r"\bempty\b",
    r"\b(is|are)\s+(defined|present|set)\b", r"\bexists?\b", r"\bsomething\b", r"\banything\b",
    r"\bsome\s+(output|text|reply|response|result|data)\b", r"\bany\s+(output|text|reply|response|result|data)\b",
    r"\bvalid\s+(json|xml|html|yaml)\b", r"\b(json|xml|html)\b", r"\bparses?\b",
    r"\bno\s+(errors?|exceptions?|crash(es)?|failures?|problems?|warnings?)\b",
    r"\bwithout\s+(an?\s+)?(errors?|exceptions?|crash(ing|es)?|failures?|failing|problems?)\b",
    r"\berror\s*-?\s*free\b",
    r"\b(does|did|do|will|should|must)\s*(n[o']?t|not)\s+(crash|throw|fail|error|break|raise)\w*\b",
    r"\b(doesn't|didn't|don't|won't|never)\s+(crash|throw|fail|error|break|raise)\w*\b",
    r"\bexit(s|ed)?\s+(with\s+)?(code\s+|status\s+)?0\b", r"\bexit\s+(code|status)\s+(is\s+)?0\b",
    r"\bzero\s+exit\b",
    r"\b(succeeds?|succeeded|success|successful(ly)?|passes|passed|works?|worked|working)\b",
    r"\b(loads?|loaded|loading|starts?|started|boots?|booted|opens?|opened|runs?|ran)\b",
    r"\b(returns?|returned|gives?|gave|gets?|got|sends?|sent)\s+(a\s+|an\s+)?(response|reply|result|answer)\b",
)]
_FILLER = set("""
a an the it its this that these those is are be been being was were am and or but with without of to
for on in at by from as into onto then than so too also just only simply should must will would can could
may might does do did done has have had there here any all both each every some request requests response
responses reply replies return returns returned result results app application service services server
servers api apis endpoint endpoints page pages site website cli command commands tool tools program programs
library job jobs model models thing things code codes status http https call calls called calling check checks
checked checking test tests tested testing judge judged judging how we see seen shown shows show properly
correctly fine well good exact exactly log logs console output stdout stderr body message messages get got
gives given expected expect expects when after before while if true false yes no not one zero ok via using
use used way query queries row rows its they them their our you your made make makes established
""".split())


def weak_text(text):
    """True when a judging sentence only says the thing responded, connected, returned 200, is not
    empty, worked or had no error: nothing is left once those phrases and filler words are taken out."""
    if not isinstance(text, str):
        return True
    rest = text.lower()
    for pattern in _WEAK_PATTERNS:
        rest = pattern.sub(" ", rest)
    words = [w for w in re.findall(r"[a-z][a-z'_-]*", rest) if len(w) >= 3 and w not in _FILLER]
    return not words


# ---------------------------------------------------------------------------
# the file
# ---------------------------------------------------------------------------

def canonical(contract):
    return json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def contract_hash(contract):
    """sha256 of the contract's canonical JSON: what an approval is for."""
    return hashlib.sha256(canonical(contract).encode("utf-8")).hexdigest()


def plan_folder(cwd, where=None):
    """The plan folder: `where` (a folder or a CONTRACTS.json path), else plan_dir from factory.json."""
    cwd = Path(cwd)
    if where:
        target = Path(where)
        if not target.is_absolute():
            target = cwd / target
        return target.parent if target.suffix.lower() == ".json" else target
    cfg = lib.lenient_config(cwd)
    plan_dir = cfg.get("plan_dir") if isinstance(cfg, dict) else None
    return cwd / plan_dir if isinstance(plan_dir, str) and plan_dir else cwd


def load_contracts(path):
    """The parsed CONTRACTS.json (a dict). Raises Problem (exit 1) when missing or not valid JSON."""
    path = Path(path)
    if path.is_dir():
        path = path / FILE_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise Problem("the contract file %s was not found in %s" % (FILE_NAME, path.parent), lib.EXIT.NO)
    try:
        return json.loads(text, object_pairs_hook=lib._no_repeated_keys)
    except ValueError as exc:
        raise Problem("%s is not valid JSON (%s)" % (FILE_NAME, exc), lib.EXIT.NO)


def contract_list(data):
    items = data.get("contracts") if isinstance(data, dict) else None
    return [c for c in items if isinstance(c, dict)] if isinstance(items, list) else []


def find_contract(data_or_list, goal):
    items = data_or_list if isinstance(data_or_list, list) else contract_list(data_or_list)
    for item in items:
        if item.get("goal") == goal:
            return item
    return None


def _sched():
    """The kit's plan reader (scripts/sched.py), never the standard library module of the same name."""
    import importlib.util
    loaded = sys.modules.get("sched")
    if loaded is not None and hasattr(loaded, "parse_pieces"):
        return loaded
    spec = importlib.util.spec_from_file_location("factory_sched", str(SCRIPT_DIR / "sched.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plan_criteria(folder):
    """Every criterion id the plan's GRAPH.yaml gives a piece, or None when there is no GRAPH.yaml."""
    sched = _sched()
    try:
        text = (Path(folder) / "GRAPH.yaml").read_text(encoding="utf-8")
    except OSError:
        return None
    found = []
    for piece in sched.parse_pieces(text):
        for crit in piece["lists"].get("criteria") or []:
            if crit not in found:
                found.append(crit)
    return found


def _is_pos(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _cmd(value):
    return _text(value) or (isinstance(value, list) and bool(value) and all(isinstance(x, str) for x in value))


def _file_list(value):
    return (isinstance(value, list) and bool(value) and all(
        _text(f) and not os.path.isabs(f) and ".." not in Path(f).parts and not f.endswith("/")
        and not any(ch in f for ch in "*?[") for f in value))


def _folder(value):
    """True for a project folder path: inside the project, no "..", no wildcards, not the project itself."""
    if not _text(value) or os.path.isabs(value) or any(ch in value for ch in "*?["):
        return False
    rel = Path(value.strip().rstrip("/"))
    return bool(rel.parts) and ".." not in rel.parts and rel.as_posix() not in (".", "")


# Where an install, build or setup step may leave new files in a contract run (red team 6, C2): dependency and
# build output. A name of one part matches a folder of that name at any depth (a/node_modules/...); a longer
# path matches that folder only. subject.output_dirs adds to these.
DEFAULT_OUTPUT_DIRS = ("node_modules", ".venv", "venv", "dist", "build", "__pycache__", "target")
# Red team 7, C3: the dependency folders among them. Only there may setup output hold code (an executable file or
# a file named like code); it is tested, sealed by manifest and never merged. In the other output folders it is
# refused, and Python's byte code never lands in the copy (each run keeps it in its own folder).
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv")


def in_dependency_folder(name):
    """True when the project path or owned-files entry `name` is a dependency folder (DEPENDENCY_DIRS) or inside
    one, at any depth."""
    return any(part in DEPENDENCY_DIRS for part in str(name).replace("\\", "/").split("/"))


def output_dirs_of(contract):
    """The folders where a contract run's setup steps may leave new files: the defaults and subject.output_dirs."""
    subject = contract.get("subject") if isinstance(contract, dict) and isinstance(contract.get("subject"), dict) else {}
    out = list(DEFAULT_OUTPUT_DIRS)
    for value in subject.get("output_dirs") or [] if isinstance(subject.get("output_dirs"), list) else []:
        if _folder(value) and ".git" not in Path(value.strip()).parts:
            name = Path(value.strip().rstrip("/")).as_posix()
            name = name[2:] if name.startswith("./") else name
            if name not in out:
                out.append(name)
    return out


def check_dir_of(contract):
    """The contract's action.check_dir as a clean relative folder ("checks"), or None."""
    action = contract.get("action") if isinstance(contract, dict) and isinstance(contract.get("action"), dict) else {}
    value = action.get("check_dir")
    if not _folder(value):
        return None
    name = Path(value.strip().rstrip("/")).as_posix()
    return name[2:] if name.startswith("./") else name


# The project's dependency manifests and lockfiles: they decide which code a check imports, so they are
# locked with the check (red team 5, O-H2). requirements*.txt covers requirements-dev.txt and the like.
MANIFESTS = ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "requirements*.txt",
             "pyproject.toml", "poetry.lock", "Pipfile.lock", "go.mod", "go.sum", "Gemfile.lock")


# The test runner's own settings files: they decide which tests run, which are skipped and what loads first,
# so they are locked with the check (red team 6, H2). conftest.py is found in every folder of the project;
# the others at its top. package.json (its "scripts") is among the MANIFESTS above.
RUNNER_CONFIGS = ("pytest.ini", "setup.cfg", "tox.ini", "conftest.py", "jest.config.*", "vitest.config.*",
                  "vitest.workspace.*", "playwright.config.*", ".mocharc*", "package.json")
_SKIP_FOLDERS = (".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target")


def is_runner_config(name):
    """True when the project path `name` is one of the test runner's settings files (RUNNER_CONFIGS)."""
    rel = Path(name)
    if rel.name == "conftest.py":
        return True
    return len(rel.parts) == 1 and any(fnmatch.fnmatchcase(rel.name, pattern) for pattern in RUNNER_CONFIGS)


def runner_config_files(repo):
    """The test runner's settings files in the project (RUNNER_CONFIGS), as relative paths, sorted."""
    root = Path(repo)
    found = set()
    for pattern in RUNNER_CONFIGS:
        for path in root.glob(pattern):
            if path.is_file() and not path.is_symlink():
                found.add(path.name)
    for here, dirs, files in os.walk(str(root)):
        dirs[:] = [d for d in dirs if d not in _SKIP_FOLDERS]
        if "conftest.py" in files:
            found.add((Path(here) / "conftest.py").relative_to(root).as_posix())
    return sorted(found)


def manifest_files(repo):
    """The dependency manifests and lockfiles at the top of the project, as relative paths, sorted."""
    root = Path(repo)
    found = []
    for pattern in MANIFESTS:
        for path in sorted(root.glob(pattern)):
            if path.is_file() and not path.is_symlink():
                found.append(path.name)
    return sorted(set(found))


def folder_files(repo, folder):
    """Every file inside the project folder `folder` (recursively, links included as files), sorted. Git's
    own folders and Python's byte-code caches are left out."""
    root = Path(repo)
    top = root / folder
    if not top.is_dir() or top.is_symlink():
        return []
    out = []
    for here, dirs, files in os.walk(str(top)):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__"))
        for name in sorted(files):
            if name.endswith((".pyc", ".pyo")):
                continue
            out.append((Path(here) / name).relative_to(root).as_posix())
    return out


# Programs that run a script file named after them (python3 checks/run.py). Anything else (npm test, make,
# pytest, python3 -m ..., a shell line with ; or |) runs files Factory cannot see in the command.
_INTERPRETERS = re.compile(r"^(python[0-9.]*|node|nodejs|deno|bun|ruby|perl|php|sh|bash|zsh|dash)$")
_SHELL_JOIN = re.compile(r"[;&|`<>]|\$\(")
_RUN_OTHER_CODE = ("-m", "-c", "-e", "--eval", "-r", "--require", "--import", "--loader", "-p", "--print",
                   "--test", "run", "test", "x")


def direct_script(cmd):
    """The project file a command runs directly (`checks/run.py` for `python3 checks/run.py x`, or
    `./check.sh` for `./check.sh`), or None when the command runs other code: a module (-m), a package
    script (npm test), a make target, a tool such as pytest, an absolute program, or a shell line joining
    several commands (red team 4, item 3)."""
    if isinstance(cmd, str):
        if _SHELL_JOIN.search(cmd):
            return None
        try:
            words = shlex.split(cmd)
        except ValueError:
            return None
    elif isinstance(cmd, list) and all(isinstance(w, str) for w in cmd):
        words = list(cmd)
    else:
        return None
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]  # VAR=value before the program
    if not words:
        return None

    def project_path(word):
        if not word or os.path.isabs(word) or word.startswith("-") or "$" in word:
            return None
        rel = Path(word[2:] if word.startswith("./") else word)
        if ".." in rel.parts or not rel.parts or ("/" not in word and "." not in rel.name):
            return None  # a word that does not look like a file (a test name, a value)
        return rel.as_posix()

    program = words[0]
    if "/" in program:
        return project_path(program) if not os.path.isabs(program) else None
    if not _INTERPRETERS.match(program):
        return None
    for word in words[1:]:
        if word in _RUN_OTHER_CODE or any(word.startswith(flag + "=") for flag in _RUN_OTHER_CODE if flag.startswith("--")):
            return None
        if word.startswith("-"):
            continue
        return project_path(word)
    return None


def lock_problems(contract):
    """Plain problems when a contract's check or confirmation runs files Factory cannot lock (red team 4,
    item 3): every check_cmd needs action.check_dir, the folder that holds the whole check (red team 7, H1:
    a direct script imports helpers too, so a script alone is not its closure), and a script it runs directly
    must be inside that folder. A confirm_cmd that is not a direct project file needs evidence.confirm_files,
    naming every project file the command runs."""
    if not isinstance(contract, dict):
        return []
    goal = contract.get("goal") if isinstance(contract.get("goal"), str) else "a contract"
    action = contract.get("action") if isinstance(contract.get("action"), dict) else {}
    evidence = contract.get("evidence") if isinstance(contract.get("evidence"), dict) else {}
    out = []
    check = action.get("check_cmd")
    folder = check_dir_of(contract)
    if check and not folder:
        shown = check if isinstance(check, str) else " ".join(str(x) for x in check)
        out.append('%s: the check %s names no check folder. Name the folder that holds the whole check (its '
                   'runner, its tests and their helpers) in "action.check_dir"; every file in it is locked with '
                   'the tests, so a helper the check imports cannot be changed to make it pass. A list in '
                   '"action.check_files" is not enough, because a helper left off it is not locked.'
                   % (goal, json.dumps(shown[:120])))
    for cmd in (check, action.get("after_cmd")):
        script = direct_script(cmd) if cmd else None
        if script and folder and not script.startswith(folder + "/"):
            out.append('%s: the check runs %s, which is outside its check folder %s. Move the file the check runs '
                       'into the check folder, so it and everything next to it are locked with the tests.'
                       % (goal, script, folder))
    # the check is covered by its folder (above); a confirmation that runs other code names its files
    cmd, files = evidence.get("confirm_cmd"), evidence.get("confirm_files")
    if cmd and not direct_script(cmd) and not _file_list(files):
        shown = cmd if isinstance(cmd, str) else " ".join(str(x) for x in cmd)
        out.append('%s: the command %s does not name the project file it runs, so Factory cannot lock what '
                   'judges the goal. List every project file it runs (the test runner script, the test files, '
                   'package.json for npm, the Makefile for make) in "evidence.confirm_files"; they are locked '
                   'with the tests.' % (goal, json.dumps(shown[:120])))
    return out


# A goal about a web page is checked by driving the real page in a headless browser. A check counts as a browser
# test when its check folder holds one of these tools' settings files, or its command names the tool or such a file.
BROWSER_CONFIGS = ("playwright.config.*", "cypress.config.*", "cypress.json", "wdio.conf.*", "nightwatch.conf.*",
                   "nightwatch.json", ".testcaferc.*", "jest-puppeteer.config.*", ".puppeteerrc.*",
                   "puppeteer.config.*", "codecept.conf.*")
BROWSER_TOOLS = ("playwright", "cypress", "webdriverio", "wdio", "nightwatch", "testcafe", "puppeteer", "selenium",
                 "codeceptjs")


def _names_browser_tool(cmd):
    words = cmd if isinstance(cmd, list) else (str(cmd).split() if cmd else [])
    for word in words:
        low = str(word).lower()
        name = low.rsplit("/", 1)[-1]
        if any(tool in low for tool in BROWSER_TOOLS) or any(fnmatch.fnmatchcase(name, p) for p in BROWSER_CONFIGS):
            return True
    return False


def browser_configs(contract, repo):
    """The browser test settings files inside the contract's check folder (BROWSER_CONFIGS), as project paths."""
    folder = check_dir_of(contract)
    if not folder or repo is None:
        return []
    return [name for name in folder_files(repo, folder)
            if any(fnmatch.fnmatchcase(name.rsplit("/", 1)[-1], p) for p in BROWSER_CONFIGS)]


def browser_problems(contract, repo=None):
    """A plain refusal when a goal about a web page (subject.kind web) has a check that runs no browser test:
    neither its check folder holds a browser test config nor its command names one. The owner may allow it with
    a reason in action.browser_waiver, which the owner's approval of the contract covers."""
    if not isinstance(contract, dict):
        return []
    subject = contract.get("subject") if isinstance(contract.get("subject"), dict) else {}
    if subject.get("kind") != "web":
        return []
    action = contract.get("action") if isinstance(contract.get("action"), dict) else {}
    if _text(action.get("browser_waiver")):
        return []
    if _names_browser_tool(action.get("check_cmd")) or browser_configs(contract, repo):
        return []
    goal = contract.get("goal") if isinstance(contract.get("goal"), str) else "a contract"
    folder = check_dir_of(contract)
    return ["%s: this goal is about a web page, but its check runs no browser test. Drive the real page in a headless "
            "browser: put a Playwright (or other browser test) config in the check folder%s, or name the browser test "
            "in action.check_cmd (for example npx playwright test). If the page cannot be tested in a browser yet, the "
            "owner can allow it with the reason in action.browser_waiver." % (goal, " " + folder if folder else "")]


def _host_ok(host):
    import sandbox
    return sandbox.host_ok(host)


BUILD_NOTE = ("Build mode: Factory plants no breaks and changes no service on purpose unless the owner asks for it "
              "in the settings.")


def build_filled(contract):
    """A build-mode contract with every field strict mode needs filled in (Factory 5). Used to check the fields the
    contract does give; it is never what is approved, hashed or run: those are the contract as written."""
    out = json.loads(json.dumps(contract)) if isinstance(contract, dict) else {}
    out.setdefault("version", 1)
    out.setdefault("not_claimed", "Nothing beyond the claim.")
    subject = out.get("subject") if isinstance(out.get("subject"), dict) else {}
    subject.setdefault("kind", "other")
    out["subject"] = subject
    out.setdefault("start_state", {"note": "The project as it is built so far."})
    action = out.get("action") if isinstance(out.get("action"), dict) else {}
    if lib.check_kind_of(out) != "factory" and not action.get("check_cmd"):
        action["check_cmd"] = "true"  # validation only: Factory never runs a check for these kinds
    action.setdefault("fresh_input", False)
    if action["fresh_input"] is False:
        action.setdefault("fresh_input_note", "Build mode asks for no fresh input unless the contract says so.")
    out["action"] = action
    expect = out.get("expect") if isinstance(out.get("expect"), dict) else {}
    expect.setdefault("must_not", [])
    out["expect"] = expect
    out.setdefault("judge", {"how": "Every test of this goal in the check's own test report must see what the "
                                    "contract says the owner will see.", "repeats": 1})
    faults = out.get("faults") if isinstance(out.get("faults"), dict) else {}
    for key in FAULT_KEYS:
        faults.setdefault(key, "pass" if key == "unrelated" else "n/a")
    if any(faults.get(key) == "n/a" for key in FAULT_KEYS):
        faults.setdefault("faults_note", BUILD_NOTE)
    out["faults"] = faults
    out.setdefault("evidence", {})
    out.setdefault("kind_of_review", None)
    return out


def _check_build(contract):
    """Build mode (Factory 5): the essentials only. The goal, the claim in the owner's words, what the owner will see
    (expect.must), the check kind, and the check: a command Factory runs (factory), what the owner does to check it
    (owner, action.how), or the app the AI explorer uses (explorer, subject.start_cmd and subject.ready). Anything
    else the contract gives is checked as in strict mode."""
    if not isinstance(contract, dict):
        return ["a contract must be an object"]
    goal = contract.get("goal")
    name = goal if isinstance(goal, str) and goal else "a contract with no goal"
    out = []

    def bad(text):
        out.append("%s: %s" % (name, text))

    for field in ("goal", "claim", "check_kind", "expect"):
        if field not in contract:
            bad('"%s" is missing%s' % (field, {
                "claim": " (the goal in the owner's words)",
                "check_kind": ' ("factory": Factory runs the check; "explorer": the AI tries the running app like '
                              'a person; "owner": you check it yourself, for example in your own browser)',
                "expect": ' (expect.must: what the owner will see when it works)'}.get(field, "")))
    if out:
        return out
    kind = contract.get("check_kind")
    if kind not in lib.CHECK_KINDS:
        bad('"check_kind" must be one of %s' % ", ".join(lib.CHECK_KINDS))
        return out
    action = contract.get("action") if isinstance(contract.get("action"), dict) else {}
    subject = contract.get("subject") if isinstance(contract.get("subject"), dict) else {}
    if kind == "factory" and not _cmd(action.get("check_cmd")):
        bad('"action.check_cmd" must be the command Factory runs to check the goal (check_kind factory)')
    if kind == "owner" and not _text(action.get("how")):
        bad('"action.how" must say, in the owner\'s words, what to do to check it (check_kind owner), for example '
            '"Open the app in your own browser, sign in and press Sync"')
    if kind == "explorer" and not (_cmd(subject.get("start_cmd")) and isinstance(subject.get("ready"), dict)):
        bad('"subject.start_cmd" and "subject.ready" must start the app the AI explorer uses (check_kind explorer)')
    if action.get("how") is not None and not _text(action.get("how")):
        bad('"action.how" must be a sentence')
    if out:
        return out
    return check_one(build_filled(contract), "filled")


def check_one(contract, mode="strict"):
    """Plain problems with one contract (an empty list when it is whole). mode "build" (Factory 5) asks only for
    the essentials (_check_build); "strict" is every field, as before Factory 5."""
    if mode == "build":
        return _check_build(contract)
    goal = contract.get("goal") if isinstance(contract, dict) else None
    name = goal if isinstance(goal, str) and goal else "a contract with no goal"
    out = []

    def bad(text):
        out.append("%s: %s" % (name, text))

    if not isinstance(contract, dict):
        return ["a contract must be an object"]
    for field in REQUIRED:
        if field not in contract:
            bad('"%s" is missing' % field)
    if "kind_of_review" not in contract:
        bad('"kind_of_review" is missing (null, or one of %s)' % ", ".join(REVIEW_KINDS))
    if mode != "filled" and contract.get("check_kind", "factory") != "factory":
        bad('"check_kind" %s is for build mode only: in strict mode Factory checks every goal itself, or the owner '
            'waives it' % json.dumps(contract.get("check_kind")))
    if out:
        return out
    if not isinstance(goal, str) or not GOAL_RE.match(goal):
        bad('"goal" must look like G1.1')
    version = contract.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        bad('"version" must be a whole number, 1 or more')
    for field in ("claim", "not_claimed"):
        if not _text(contract.get(field)):
            bad('"%s" must be a sentence' % field)
    subject = contract.get("subject")
    if not isinstance(subject, dict):
        bad('"subject" must be an object')
    else:
        if subject.get("kind") not in KINDS:
            bad('"subject.kind" must be one of %s' % ", ".join(KINDS))
        for field in ("build_cmd", "start_cmd"):
            if subject.get(field) is not None and not _cmd(subject.get(field)):
                bad('"subject.%s" must be a command' % field)
        if subject.get("build_timeout_s") is not None and not _is_pos(subject["build_timeout_s"]):
            bad('"subject.build_timeout_s" must be a positive number')
        services = subject.get("services", [])
        if not isinstance(services, list) or not all(_text(s) for s in services):
            bad('"subject.services" must be a list of service names')
        hosts = subject.get("hosts", [])
        if not isinstance(hosts, list) or not all(_host_ok(h) for h in hosts):
            bad('"subject.hosts" must be a list of host names the checks may reach over https through '
                'Factory\'s sandbox, for example ["registry.npmjs.org"]')
        files = subject.get("files")
        if files is not None and (not isinstance(files, list) or not files or not all(
                _text(f) and not os.path.isabs(f) and ".." not in Path(f).parts for f in files)):
            bad('"subject.files" must list the files (inside the project) that make this goal work, for example '
                '["price.py"]')
        dirs = subject.get("output_dirs")
        if dirs is not None and (not isinstance(dirs, list) or not dirs or not all(
                _folder(d) and ".git" not in Path(d.strip()).parts for d in dirs)):
            bad('"subject.output_dirs" must list project folders (paths inside the project, no "..", not the '
                'project itself, not .git) where the install, build or setup step leaves dependency or build '
                'output, for example ["vendor", "web/dist"]; %s are always allowed'
                % ", ".join(DEFAULT_OUTPUT_DIRS))
        ready = subject.get("ready")
        if subject.get("start_cmd"):
            if not isinstance(ready, dict) or not (ready.get("url") or ready.get("cmd")):
                bad('"subject.ready" is needed when there is a start_cmd: a "url" on this computer or a '
                    '"cmd", so Factory knows when the app is ready')
            else:
                url = ready.get("url")
                if url is not None:
                    match = re.match(r"^http://([^/:]+|\[::1\])(:[^/]*)?(/.*)?$", url) if isinstance(url, str) else None
                    if not match or match.group(1) not in _LOCAL_HOSTS:
                        bad('"subject.ready.url" must be an http address on this computer (127.0.0.1), '
                            'for example http://127.0.0.1:$FACTORY_PORT/health')
                if ready.get("cmd") is not None and not _cmd(ready["cmd"]):
                    bad('"subject.ready.cmd" must be a command')
                if ready.get("timeout_s") is not None and not _is_pos(ready["timeout_s"]):
                    bad('"subject.ready.timeout_s" must be a positive number')
    state = contract.get("start_state")
    if not isinstance(state, dict):
        bad('"start_state" must be an object (with "setup_cmd" and a "note", or just a "note")')
    else:
        if state.get("setup_cmd") is not None and not _cmd(state["setup_cmd"]):
            bad('"start_state.setup_cmd" must be a command')
        if not _text(state.get("note")) and not state.get("setup_cmd"):
            bad('"start_state" needs a "note" saying what the starting state is')
        if state.get("timeout_s") is not None and not _is_pos(state["timeout_s"]):
            bad('"start_state.timeout_s" must be a positive number')
    action = contract.get("action")
    if not isinstance(action, dict):
        bad('"action" must be an object with a "check_cmd"')
    else:
        if not _cmd(action.get("check_cmd")):
            bad('"action.check_cmd" must be the command Factory runs to check the goal')
        if not isinstance(action.get("fresh_input"), bool):
            bad('"action.fresh_input" must be true or false')
        elif action["fresh_input"] is False and not _text(action.get("fresh_input_note")):
            bad('"action.fresh_input_note" must say why no fresh input is used each run')
        if action.get("timeout_s") is not None and not _is_pos(action["timeout_s"]):
            bad('"action.timeout_s" must be a positive number')
        if "after_cmd" in action and not _cmd(action.get("after_cmd")):
            bad('"action.after_cmd" must be the command of the check\'s last step, which Factory runs after it has '
                'stopped the app (it reads FACTORY_GATEWAY_RECORD and FACTORY_DATA)')
        if action.get("after_timeout_s") is not None and not _is_pos(action["after_timeout_s"]):
            bad('"action.after_timeout_s" must be a positive number')
        if action.get("check_dir") is not None and not _folder(action["check_dir"]):
            bad('"action.check_dir" must name one project folder (a path inside the project, no "..", no '
                'wildcards) that holds the whole check, for example "checks"')
        if action.get("browser_waiver") is not None and not _text(action["browser_waiver"]):
            bad('"action.browser_waiver" must give the reason this web page is checked without a browser test '
                '(the owner allows it by approving the contract)')
        if action.get("check_files") is not None and not _file_list(action["check_files"]):
            bad('"action.check_files" must list project files (paths inside the project, no folders or "..") '
                'that the check runs, for example ["checks/run.py", "tests/test_export.py"]')
    expect = contract.get("expect")
    if not isinstance(expect, dict):
        bad('"expect" must be an object with "must" and "must_not" lists')
    else:
        must = expect.get("must")
        if not isinstance(must, list) or not must or not all(_text(x) for x in must):
            bad('"expect.must" must list at least one result that must be seen')
        elif all(weak_text(x) for x in must):
            bad('"expect.must" only says the thing responded, connected, returned 200, is not empty or had '
                'no error. Say what result must be seen (for example the exact text or value).')
        must_not = expect.get("must_not")
        if not isinstance(must_not, list) or not all(_text(x) for x in must_not):
            bad('"expect.must_not" must be a list (it may be empty)')
    judge = contract.get("judge")
    if not isinstance(judge, dict):
        bad('"judge" must be an object with "how" and "repeats"')
    else:
        if not _text(judge.get("how")):
            bad('"judge.how" must say how the result is judged')
        elif weak_text(judge["how"]):
            bad('"judge.how" only says the thing responded, connected, returned 200, is not empty or had no '
                'error. That can never prove a goal; say what exact result is compared.')
        repeats = judge.get("repeats", 2)
        if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
            bad('"judge.repeats" must be a whole number, 1 or more')
    faults = contract.get("faults")
    if not isinstance(faults, dict):
        bad('"faults" must be an object with %s' % ", ".join(FAULT_KEYS))
    else:
        for key in FAULT_KEYS:
            if faults.get(key) not in FAULT_VALUES:
                bad('"faults.%s" must be one of %s' % (key, ", ".join(FAULT_VALUES)))
        if faults.get("code_break") == "pass":
            bad('"faults.code_break" must be "fail" (a deliberate break in the code must make the check fail) '
                'or "n/a" with a reason')
        if faults.get("unrelated") not in (None, "pass") and faults.get("unrelated") in FAULT_VALUES:
            bad('"faults.unrelated" must be "pass": an unrelated change must never make the check fail')
        if any(faults.get(key) == "n/a" for key in FAULT_KEYS) and not _text(faults.get("faults_note")):
            bad('"faults.faults_note" must give the reason for each "n/a"')
    evidence = contract.get("evidence")
    if not isinstance(evidence, dict):
        bad('"evidence" must be an object (it may name a "confirm_cmd")')
    else:
        if evidence.get("confirm_cmd") is not None:
            if not _cmd(evidence["confirm_cmd"]):
                bad('"evidence.confirm_cmd" must be a command')
            if not isinstance(evidence.get("confirm_expect"), str):
                bad('"evidence.confirm_expect" must give the exact output the confirm_cmd must print')
        if evidence.get("timeout_s") is not None and not _is_pos(evidence["timeout_s"]):
            bad('"evidence.timeout_s" must be a positive number')
        if evidence.get("confirm_files") is not None and not _file_list(evidence["confirm_files"]):
            bad('"evidence.confirm_files" must list project files (paths inside the project, no folders or "..") '
                'that the confirm_cmd runs')
    review = contract.get("kind_of_review")
    if review is not None and review not in REVIEW_KINDS:
        bad('"kind_of_review" must be null or one of %s' % ", ".join(REVIEW_KINDS))
    import design  # the design step's own fields: design, design_pages
    for text in design.contract_problems(contract):
        bad(text)
    return out


def lock_needed(contract, mode):
    """True when Factory locks the check's files before it runs it: always in strict mode; in build mode only for a
    check Factory runs that names its check folder (Factory 5: check_dir is optional there)."""
    if mode != "build":
        return True
    return lib.check_kind_of(contract) == "factory" and check_dir_of(contract) is not None


def check_contracts(data, criteria=None, pieces=None, repo=None, mode="strict"):
    """Plain problems with a whole contract file. `criteria`: the plan's goal ids (None: not compared).
    `pieces`: the plan's pieces ({"id", "owns_files", "criteria"}) and `repo` the project folder, to check
    subject.files and the files the checks run (None: not checked). `mode`: "build" or "strict" (Factory 5)."""
    if not isinstance(data, dict):
        return ["%s must hold an object with \"version\" and \"contracts\"" % FILE_NAME]
    out = []
    if data.get("version") != 1:
        out.append('%s: "version" must be 1' % FILE_NAME)
    items = data.get("contracts")
    if not isinstance(items, list) or not items:
        return out + ['%s: "contracts" must be a list with one contract per goal' % FILE_NAME]
    seen = []
    for item in items:
        problems = check_one(item, mode)
        out.extend(problems)
        if not problems:
            if lock_needed(item, mode):
                out.extend(lock_problems(item))
            if mode != "build" or lib.check_kind_of(item) == "factory":
                out.extend(browser_problems(item, repo))
        goal = item.get("goal") if isinstance(item, dict) else None
        if isinstance(goal, str):
            if goal in seen:
                out.append("%s: there are two contracts for this goal" % goal)
            seen.append(goal)
    if criteria is None:
        out.append("the plan folder has no GRAPH.yaml, so Factory cannot tell that every goal has a contract")
    else:
        for crit in criteria:
            if crit not in seen:
                out.append("%s: the plan has this goal but there is no contract for it" % crit)
        for goal in seen:
            if goal not in criteria:
                out.append("%s: there is a contract for this goal but the plan has no such goal" % goal)
    if pieces:
        out.extend(_plan_problems([c for c in items if isinstance(c, dict)], pieces, repo))
    return out


def _owned_by(entries, rel):
    for entry in entries or []:
        entry = str(entry).rstrip("/")
        if rel == entry or rel.startswith(entry + "/") or fnmatch.fnmatchcase(rel, entry):
            return True
    return False


def command_files(cmd, repo):
    """The project files a command names (relative paths of files that exist in `repo`), sorted."""
    if isinstance(cmd, str):
        try:
            words = shlex.split(cmd)
        except ValueError:
            words = cmd.split()
    elif isinstance(cmd, list):
        words = [w for w in cmd if isinstance(w, str)]
    else:
        return []
    found = []
    root = Path(repo)
    for word in words:
        word = word.strip()
        if not word or word.startswith("-") or os.path.isabs(word) or "=" in word:
            continue
        rel = Path(word)
        if ".." in rel.parts:
            continue
        name = rel.as_posix()
        if name.startswith("./"):
            name = name[2:]
        target = root / name
        if target.is_file() and not target.is_symlink() and name not in found:
            found.append(name)
    return sorted(found)


def contract_files(contract, repo):
    """The project files the goal's check and its separate confirmation run (locked with the tests): the
    files the commands name, the script a command runs directly, and action.check_files and
    evidence.confirm_files."""
    if not isinstance(contract, dict):
        return []
    action = contract.get("action") if isinstance(contract.get("action"), dict) else {}
    evidence = contract.get("evidence") if isinstance(contract.get("evidence"), dict) else {}
    out = []
    for cmd in (action.get("check_cmd"), action.get("after_cmd"), evidence.get("confirm_cmd")):
        for name in command_files(cmd, repo):
            if name not in out:
                out.append(name)
        script = direct_script(cmd)
        if script and script not in out:
            out.append(script)
    # red team 4, item 3: the files the owner names for an indirect check (npm test, python3 -m ..., make)
    for files in (action.get("check_files"), evidence.get("confirm_files")):
        for name in files if _file_list(files) else []:
            name = Path(name[2:] if name.startswith("./") else name).as_posix()
            if name not in out:
                out.append(name)
    # red team 5, O-H2: every file of the check folder, and the project's dependency manifests and lockfiles;
    # red team 6, H2: and the test runner's settings files (pytest.ini, conftest.py, jest.config.js, ...)
    folder = check_dir_of(contract)
    extra = (folder_files(repo, folder) if folder else []) + manifest_files(repo) + runner_config_files(repo)
    for name in extra:
        if name not in out:
            out.append(name)
    return sorted(out)


def _module_files(repo, base, dotted, names):
    """The project files an import of `dotted` (and `from dotted import names`) may load, looked up from
    the project folder `base` (relative). Best effort: plain files and packages only."""
    root = Path(repo)
    found = []
    parts = [p for p in dotted.split(".") if p] if dotted else []
    candidates = []
    for count in range(1, len(parts) + 1):
        stem = Path(base, *parts[:count]) if base else Path(*parts[:count])
        candidates += [stem.with_suffix(".py"), stem / "__init__.py"]
    stem = Path(base, *parts) if base else Path(*parts) if parts else Path(base or ".")
    for name in names or []:
        if name != "*":
            candidates.append(stem / (name + ".py"))
    for rel in candidates:
        rel = Path(os.path.normpath(rel.as_posix()))
        if ".." in rel.parts:
            continue
        target = root / rel
        if target.is_file() and not target.is_symlink():
            name = rel.as_posix()
            if name not in found:
                found.append(name)
    return found


def import_warnings(contract, repo, pieces=None):
    """Best-effort warnings for a Python check (red team 5, O-H2): a locked check file that imports a project
    module which is not locked with it (not in check_files, check_dir or the files the command names) and is
    not the code under test (subject.files or a piece's owned files). A builder could change such a helper
    to make the check pass. Never a refusal: imports made at run time, by path or by plugins are not seen."""
    if not isinstance(contract, dict) or repo is None:
        return []
    goal = contract.get("goal") if isinstance(contract.get("goal"), str) else "a contract"
    locked = contract_files(contract, repo)
    folder = check_dir_of(contract)
    subject = contract.get("subject") if isinstance(contract.get("subject"), dict) else {}
    under_test = [f for f in subject.get("files") or [] if isinstance(f, str)]
    owned = [entry for piece in pieces or [] for entry in piece.get("owns_files") or []]
    root = Path(repo)
    seen, out = [], []
    for name in locked:
        if not name.endswith(".py"):
            continue
        try:
            tree = ast.parse((root / name).read_text(encoding="utf-8"), filename=name)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        here = Path(name).parent.as_posix()
        here = "" if here == "." else here
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    targets += _module_files(repo, "", alias.name, None) + _module_files(repo, here, alias.name, None)
            elif isinstance(node, ast.ImportFrom):
                names = [alias.name for alias in node.names]
                if node.level:
                    base = Path(here) if here else Path(".")
                    for _ in range(node.level - 1):
                        base = base.parent
                    base = "" if base.as_posix() == "." else base.as_posix()
                    targets += _module_files(repo, base, node.module or "", names)
                else:
                    targets += (_module_files(repo, "", node.module or "", names)
                                + _module_files(repo, here, node.module or "", names))
            for target in targets:
                if (target in locked or target in seen or target in under_test or _owned_by(owned, target)
                        or (folder and target.startswith(folder + "/"))):
                    continue
                seen.append(target)
                out.append('%s: the check file %s imports %s, a project file that is not locked with the check '
                           '(not in action.check_files or action.check_dir) and is not the code under test, so a '
                           'builder could change it to make the check pass. If it is part of the check, put it in '
                           'the check folder named by action.check_dir, or add it to action.check_files.'
                           % (goal, name, target))
    return out


def _plan_problems(items, pieces, repo):
    out = []
    owner_of = {}
    for piece in pieces:
        for goal in piece.get("criteria") or []:
            owner_of.setdefault(goal, piece)
    for item in items:
        goal = item.get("goal")
        piece = owner_of.get(goal)
        subject = item.get("subject") if isinstance(item.get("subject"), dict) else {}
        files = subject.get("files") if isinstance(subject.get("files"), list) else []
        if piece is not None:
            for name in files:
                if isinstance(name, str) and not _owned_by(piece.get("owns_files"), name):
                    out.append('%s: "subject.files" names %s, which the piece %s does not own' % (goal, name, piece["id"]))
        # red team 9, H1: a piece may own files in a dependency folder only as code under test, named in the
        # subject.files of every goal it serves; anything else there could decide its own check
        for other in pieces:
            if goal not in (other.get("criteria") or []):
                continue
            for entry in other.get("owns_files") or []:
                name = str(entry).strip()
                name = (name[2:] if name.startswith("./") else name).rstrip("/")
                if in_dependency_folder(name) and not _owned_by(
                        [str(f).rstrip("/") for f in files if isinstance(f, str)], name):
                    out.append("%s: the piece %s owns %s, inside a dependency folder (%s), and the goal's "
                               "subject.files does not name it. A builder's file there could decide the check "
                               "without being the code under test: name it in subject.files or do not own it"
                               % (goal, other["id"], entry, ", ".join(DEPENDENCY_DIRS)))
        folder = check_dir_of(item)
        if folder:
            if repo is not None and not (Path(repo) / folder).is_dir():
                out.append('%s: "action.check_dir" names %s, which is not a folder in the project' % (goal, folder))
            if repo is not None:
                # red team 7, H1: the files the check command names are in its folder or are a piece's locked tests
                tests = [t for piece in pieces for t in piece.get("test_files") or []]
                action = item.get("action") if isinstance(item.get("action"), dict) else {}
                for name in command_files(action.get("check_cmd"), repo):
                    if not name.startswith(folder + "/") and not _owned_by(tests, name):
                        out.append("%s: the check runs %s, which is neither in its check folder %s nor a piece's "
                                   "locked test file, so what it loads is not locked with the check"
                                   % (goal, name, folder))
            for other in pieces:
                hits = [str(e).rstrip("/") for e in other.get("owns_files") or []
                        if str(e).rstrip("/") == folder or str(e).rstrip("/").startswith(folder + "/")
                        or folder.startswith(str(e).rstrip("/") + "/")
                        or _owned_by([e], folder + "/__any_file__")]
                if hits:
                    out.append("%s: the check folder %s is owned in part by %s (%s). A builder could add or change "
                               "a file the check runs: no piece may own anything in the check folder"
                               % (goal, folder, other["id"], ", ".join(hits)))
        if repo is not None:
            for name in contract_files(item, repo):
                owners = [p["id"] for p in pieces if _owned_by(p.get("owns_files"), name)]
                if owners:
                    out.append("%s: the check or its confirmation runs %s, which is owned by %s. A builder could change "
                               "how its own work is judged: keep the files a check runs out of every piece's owned "
                               "files (they are locked with the tests)" % (goal, name, ", ".join(owners)))
    return out


def plan_notes(data, pieces):
    """Plain notes that do not stop an approval: a goal whose breaks cannot be credited to it."""
    items = contract_list(data)
    notes = []
    for piece in pieces or []:
        goals = list(piece.get("criteria") or [])
        if len(goals) < 2:
            continue
        for goal in goals:
            item = find_contract(items, goal)
            subject = item.get("subject") if isinstance(item, dict) and isinstance(item.get("subject"), dict) else {}
            if item is None or subject.get("files") or (item.get("faults") or {}).get("code_break") != "fail":
                continue
            notes.append("%s: the piece %s has %d goals and this contract names no subject.files, so Factory "
                         "couldn't tell which goal the breaks belong to. This goal gets no break credit and cannot "
                         "pass while its contract asks for breaks. Name the files that make it work in "
                         "subject.files." % (goal, piece["id"], len(goals)))
    return notes


def plan_pieces(folder):
    """The plan's pieces as {"id", "owns_files", "criteria", "test_files"}, or [] when there is no GRAPH.yaml."""
    try:
        text = (Path(folder) / "GRAPH.yaml").read_text(encoding="utf-8")
    except OSError:
        return []
    return [{"id": p["id"], "owns_files": list(p["lists"].get("owns_files") or []),
             "criteria": list(p["lists"].get("criteria") or []),
             "test_files": list(p["lists"].get("test_files") or [])} for p in _sched().parse_pieces(text)]


def small_code_warnings(data, pieces, repo, folder=None):
    """Plan-time warnings: a goal whose files, as they are now, give Factory fewer than the needed breaks.

    The files are the contract's subject.files, else the piece's owned files when the piece has one goal.
    Goals whose files do not exist yet, or whose contract does not ask for breaks, are left out."""
    import mutate
    if repo is None:
        return []
    owner_of = {}
    for piece in pieces or []:
        for goal in piece.get("criteria") or []:
            owner_of.setdefault(goal, piece)
    warnings = []
    for item in contract_list(data):
        if not isinstance(item, dict) or (item.get("faults") or {}).get("code_break") != "fail":
            continue
        goal = item.get("goal")
        piece = owner_of.get(goal) or {}
        subject = item.get("subject") if isinstance(item.get("subject"), dict) else {}
        files = subject.get("files") if isinstance(subject.get("files"), list) else None
        if not files and len(piece.get("criteria") or []) == 1:
            files = piece.get("owns_files")
        files = [f for f in files or [] if isinstance(f, str)]
        if not files:
            continue
        exclude = list(piece.get("test_files") or []) + contract_files(item, repo)
        if folder is not None:
            try:
                exclude.append((Path(folder) / FILE_NAME).resolve().relative_to(Path(repo).resolve()).as_posix())
            except ValueError:
                pass
        try:
            report = mutate.survey(files, repo, exclude=exclude)
        except (OSError, ValueError):
            continue
        used = [row["file"] for row in report["files"] if row["status"] == "used"]
        if not used:
            continue
        count = len(mutate.generate(files, repo, seed="plan", limit=None, exclude=exclude))
        if count < lib.BREAKS_MIN_VALID:
            warnings.append(
                "%s: the code for this goal is too small for Factory to test the check: add the goal's other files to "
                "subject.files, or waive the break check for this goal with a reason (Factory can make %d break%s "
                "in %s now, and needs at least %d; to waive, set faults.code_break to \"n/a\" and say why in "
                "faults.faults_note)" % (goal, count, "" if count == 1 else "s", ", ".join(used),
                                         lib.BREAKS_MIN_VALID))
    return warnings


def project_root(folder):
    """The project folder holding the plan folder (git's top folder, else the folder above the plan)."""
    try:
        done = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True,
                              text=True, timeout=30)
        if done.returncode == 0 and done.stdout.strip():
            return Path(done.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(folder).parent


# ---------------------------------------------------------------------------
# approvals on the record
# ---------------------------------------------------------------------------

def approval_lines(build_dir):
    """Sealed contract_approval lines, oldest first. Hand-typed or changed lines are not trusted."""
    return [line for line in lib._trusted_lines(build_dir) if line.get("kind") == APPROVAL_KIND]


def approval_state(build_dir, contracts):
    """{goal: {"state": approved | not_approved | changed | waived, ...}} from the record.

    The latest decision per goal wins. An approval holds only while the contract's hash is the one
    the owner approved; a waiver stands until the owner approves the goal again."""
    latest = {}
    for line in approval_lines(build_dir):
        decision = line.get("decision")
        for goal, digest in (line.get("contracts") or {}).items():
            if decision in ("approved", "waived"):
                latest[goal] = {"decision": decision, "hash": digest, "by": line.get("by"),
                                "ts": line.get("ts"), "reason": line.get("reason"), "note": line.get("note")}
    out = {}
    for contract in contracts:
        goal = contract.get("goal")
        current = contract_hash(contract)
        found = latest.get(goal)
        item = {"current_hash": current, "approved_hash": None, "by": None, "ts": None, "reason": None}
        if found is None:
            item["state"] = "not_approved"
        elif found["decision"] == "waived":
            item.update(state="waived", by=found["by"], ts=found["ts"], reason=found["reason"])
        else:
            item.update(approved_hash=found["hash"], by=found["by"], ts=found["ts"], note=found["note"])
            item["state"] = "approved" if found["hash"] == current else "changed"
        out[goal] = item
    return out


def state_plain(item):
    if item["state"] == "waived":
        return STATES_PLAIN["waived"] % (item.get("reason") or "none given")
    return STATES_PLAIN[item["state"]]


# Same-user limits (REFERENCE.md, "Known limit"): an agent running as the owner's user could still forge
# an approval by other means. These refusals stop the ways that can be seen from here.
AGENT_ENV_MARKERS = ("FACTORY_STARTED_BY", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX",
                     "CODEX_THREAD_ID", "CURSOR_AGENT", "OPENCODE")
AGENT_PROGRAMS = ("claude", "codex", "opencode", "cursor-agent", "gemini", "aider", "goose")
DRIVER_LOCK = "driver.lock"


def _agent_ancestor(names):
    """The name of an agent program above this process, or None (walks the parent processes with ps)."""
    pid, steps = os.getppid(), 0
    while pid > 1 and steps < 64:
        steps += 1
        try:
            done = subprocess.run(["ps", "-o", "ppid=", "-o", "comm=", "-p", str(pid)], capture_output=True,
                                  text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        parts = done.stdout.strip().split(None, 1)
        if len(parts) < 2:
            return None
        name = os.path.basename(parts[1].strip()).lower()
        if name in names:
            return name
        try:
            pid = int(parts[0])
        except ValueError:
            return None
    return None


def _runner_programs():
    """Agent program names: the known ones, plus those the settings' runners name."""
    names = set(AGENT_PROGRAMS)
    try:
        cfg = lib.lenient_config(Path(os.getcwd()))
    except Exception:
        cfg = {}
    runners = cfg.get("runners") if isinstance(cfg, dict) and isinstance(cfg.get("runners"), dict) else {}
    for entry in runners.values():
        if not isinstance(entry, dict):
            continue
        for value in (entry.get("bin"), (entry.get("cmd") or [None])[0] if isinstance(entry.get("cmd"), list) else None):
            if isinstance(value, str) and value:
                base = os.path.basename(value).lower()
                if base not in ("python", "python3", "node", "sh", "bash", "zsh", "env", "uv", "npx"):
                    names.add(base)
    return names


def driver_running(build_dir):
    """True while a `factory drive` of this build holds its lock."""
    path = Path(build_dir) / DRIVER_LOCK
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def open_agent_calls(build_dir):
    """Agent calls of the build still running (their process is alive)."""
    try:
        spans = lib.read_build(build_dir)["spans"]
    except Exception:
        return []
    found = []
    for span in spans:
        if span.get("kind") != "agent_call" or span.get("status") != "running":
            continue
        pid = span.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except OSError:
            pass
        found.append(span.get("call") or span.get("span_id") or "a call")
    return found


def _refuse_agents(build=None):
    """Refuse an approval or a waiver that may come from an agent (red team 3, items 1 and 2, in part)."""
    marked = [name for name in AGENT_ENV_MARKERS if os.environ.get(name)]
    if marked:
        raise Problem("only the owner can approve or waive a contract, and this command was started by an "
                      "agent (its environment carries %s). Run it yourself in your own terminal. Nothing was "
                      "written." % marked[0])
    above = _agent_ancestor(_runner_programs())
    if above:
        raise Problem("only the owner can approve or waive a contract, and this command runs under the agent "
                      "program %s. Run it yourself in your own terminal. Nothing was written." % above)
    if build is None:
        return
    if driver_running(build.dir):
        raise Problem("only the owner can approve or waive a contract, and the driver of this build is running, so "
                      "an agent it started could be asking. Stop it first (factory stop --driver), then run this "
                      "again. Nothing was written.")
    calls = open_agent_calls(build.dir)
    if calls:
        raise Problem("only the owner can approve or waive a contract, and an agent call of this build is still "
                      "open (%s). Wait for it to end, then run this again. Nothing was written." % calls[0])


# ---------------------------------------------------------------------------
# the plain view
# ---------------------------------------------------------------------------

def _cmd_text(value):
    return value if isinstance(value, str) else " ".join(value or [])


def show_text(contracts, states=None):
    blocks = []
    for item in contracts:
        lines = ["%s (version %s)" % (item.get("goal"), item.get("version"))]
        if states and item.get("goal") in states:
            lines.append("  Approval: %s" % state_plain(states[item["goal"]]))
        lines.append("  What is claimed: %s" % item.get("claim"))
        lines.append("  Not claimed: %s" % item.get("not_claimed"))
        subject = item.get("subject") or {}
        lines.append("  The real thing: %s%s" % (KIND_WORDS.get(subject.get("kind"), "something"),
                                                (", using " + ", ".join(subject["services"]))
                                                if subject.get("services") else ""))
        lines.append("  Starting state: %s" % ((item.get("start_state") or {}).get("note") or "set up by a command"))
        action = item.get("action") or {}
        lines.append("  What Factory does: runs the check %s%s" % (
            _cmd_text(action.get("check_cmd")),
            " with a fresh input each run" if action.get("fresh_input") else " (same input every run)"))
        if action.get("after_cmd"):
            lines.append("  Then, once Factory has stopped the app, its last step %s (it may read the run's sealed "
                         "gateway record)" % _cmd_text(action["after_cmd"]))
        if subject.get("kind") == "web" and _text(action.get("browser_waiver")):
            lines.append("  No browser test for this web page; approving this contract allows that. Reason: %s"
                         % action["browser_waiver"])
        expect = item.get("expect") or {}
        for text in expect.get("must") or []:
            lines.append("  Must see: %s" % text)
        for text in expect.get("must_not") or []:
            lines.append("  Must not see: %s" % text)
        judge = item.get("judge") or {}
        lines.append("  How it is judged: %s Runs: %s." % (judge.get("how"), judge.get("repeats", 2)))
        faults = item.get("faults") or {}
        words = {"fail": "the check must fail", "pass": "the check must still pass", "n/a": "not used"}
        lines.append("  When the code is broken on purpose: %s." % words.get(faults.get("code_break"), "?"))
        lines.append("  When a service gives a wrong answer: %s." % words.get(faults.get("wrong_reply"), "?"))
        lines.append("  When a service is unavailable: %s." % words.get(faults.get("unavailable"), "?"))
        lines.append("  After an unrelated change: %s." % words.get(faults.get("unrelated"), "?"))
        if faults.get("faults_note"):
            lines.append("  Why: %s" % faults["faults_note"])
        evidence = item.get("evidence") or {}
        if evidence.get("confirm_cmd"):
            lines.append("  Confirmed separately by: %s, which must print %s" % (
                _cmd_text(evidence["confirm_cmd"]), json.dumps(evidence.get("confirm_expect"))))
        if item.get("kind_of_review"):
            lines.append("  Also needs a %s review: a pass here never means that review was done."
                         % item["kind_of_review"])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def show_text_build(contracts, states=None):
    """The plan in plain words for build mode (Factory 5): each goal, what the owner will see and how it is checked."""
    blocks = []
    how = {"factory": "Factory runs the check %s itself.", "explorer": "The AI explorer uses the running app like a "
           "person; the owner accepts its run.", "owner": "The owner checks it in real life: %s"}
    for item in contracts:
        kind = lib.check_kind_of(item)
        lines = ["%s" % item.get("goal")]
        if states and item.get("goal") in states:
            lines.append("  Approval: %s" % state_plain(states[item["goal"]]))
        lines.append("  The goal, in the owner's words: %s" % item.get("claim"))
        for text in (item.get("expect") or {}).get("must") or []:
            lines.append("  The owner will see: %s" % text)
        for text in (item.get("expect") or {}).get("must_not") or []:
            lines.append("  Must not see: %s" % text)
        action = item.get("action") or {}
        if kind == "factory":
            lines.append("  How it is checked: " + how[kind] % _cmd_text(action.get("check_cmd")))
        elif kind == "owner":
            lines.append("  How it is checked: " + how[kind] % action.get("how"))
        else:
            lines.append("  How it is checked: " + how[kind])
        services = (item.get("subject") or {}).get("services") or []
        if services:
            lines.append("  Outside services it uses (through Factory's gateway): %s" % ", ".join(services))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Factory 5: the owner approves the whole plan once, and records what an owner or explorer check saw
# ---------------------------------------------------------------------------

APPROVE_USAGE = 'factory approve plan --note "what you read and agree to" [--call-limit N] [--plan folder] [--build project/id]'
CHECKED_USAGE = 'factory checked <goal> --note "what you saw" [--plan folder] [--build project/id]'


def _owner_parser(prog):
    p = _Parser(prog=prog, add_help=False, allow_abbrev=False)
    return p


def approve_main(argv):
    """factory approve plan: one owner approval of the whole plan in build mode, with the same refusals as
    factory contracts approve (never from an agent, its environment, while the driver or an agent call runs)."""
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("usage: %s\n\nBuild mode: approve the whole plan once (owner only). Every goal's contract is approved "
              "as it is now; if one changes later, Factory asks you again." % APPROVE_USAGE)
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    try:
        p = _owner_parser("factory approve")
        p.add_argument("what", choices=["plan"])
        p.add_argument("--note")
        p.add_argument("--by", default=OWNER)
        p.add_argument("--call-limit", dest="call_limit", action="append", default=[])
        p.add_argument("--plan")
        p.add_argument("--build")
        args = p.parse_args(argv)
        _refuse_agents()
        if args.by != OWNER:
            raise Problem("only the owner can approve the plan (got --by %s). Nothing was written." % json.dumps(args.by))
        if not _text(args.note):
            raise Problem("an approval needs --note saying what you read and agree to. Nothing was written.")
        folder = plan_folder(os.getcwd(), args.plan)
        if mode_of(folder) != "build":
            raise Problem("factory approve plan is for build mode, and this project is in strict mode: approve the "
                          "contracts with factory contracts approve --by owner --note \"...\". Nothing was written.")
        data, problems = _load_checked(folder)
        if problems:
            sys.stderr.write("factory: the plan has problems, so nothing was approved:\n")
            for text in problems:
                sys.stderr.write("  - %s\n" % text)
            return lib.EXIT.NO
        args.goals = []
        return _approve(args, folder, data, {"scope": "plan", "mode": "build"}, plan_words=True)
    except Problem as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return exc.code


def _latest_goal_result(build_dir, goal):
    found = None
    for line in lib._trusted_lines(build_dir):
        if line.get("kind") == "goal_result" and line.get("goal") == goal:
            found = line
    return found


def _explorer_runs_after(build_dir, goal, since):
    since_e = lib.to_epoch(since) if since else None
    out = []
    for line in lib._trusted_lines(build_dir):
        if line.get("kind") == "explorer_run" and line.get("result") in ("done", "no_findings") \
                and goal in (line.get("goal_ids") or []):
            when = lib.to_epoch(line.get("ts"))
            if since_e is None or (when is not None and when >= since_e):
                out.append(line)
    return out


def checked_main(argv):
    """factory checked <goal> --note "what I saw": the owner records an owner check (check kind owner) or accepts the
    AI explorer's recorded run (check kind explorer) on the sealed record. Owner only, with the same refusals as
    approve. A goal Factory checks itself is refused: its result comes only from Factory's own runs."""
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("usage: %s\n\nRecord what you saw when you checked a goal yourself (check kind owner), or accept the AI's "
              "run of a goal it tried like a person (check kind explorer). Owner only. The board then shows the goal "
              "as You checked it, or AI tried it like a person; never as Factory ran it." % CHECKED_USAGE)
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    try:
        p = _owner_parser("factory checked")
        p.add_argument("goal")
        p.add_argument("--note")
        p.add_argument("--by", default=OWNER)
        p.add_argument("--plan")
        p.add_argument("--build")
        args = p.parse_args(argv)
        _refuse_agents()
        if args.by != OWNER:
            raise Problem("only the owner can record a check (got --by %s). Nothing was written." % json.dumps(args.by))
        if not _text(args.note):
            raise Problem("a check needs --note saying what you saw. Nothing was written.")
        folder = plan_folder(os.getcwd(), args.plan)
        data, problems = _load_checked(folder)
        if problems:
            raise Problem("the plan has problems, so nothing was recorded: %s" % " | ".join(problems[:3]), lib.EXIT.NO)
        item = find_contract(contract_list(data), args.goal)
        if item is None:
            raise Problem("there is no contract for %s. Nothing was written." % args.goal, lib.EXIT.NO)
        kind = lib.check_kind_of(item)
        if kind == "factory":
            raise Problem("%s is checked by Factory itself, so its result comes only from Factory's own runs. "
                          "Nothing was written." % args.goal, lib.EXIT.NO)
        build = lib.select_build(args.build)
        _refuse_agents(build)
        state = approval_state(build.dir, [item]).get(args.goal) or {}
        if state.get("state") != "approved":
            raise Problem("%s is not approved as it is now (%s). Approve the plan first. Nothing was written."
                          % (args.goal, state_plain(state) if state.get("state") else "not approved"), lib.EXIT.NO)
        result = _latest_goal_result(build.dir, args.goal)
        if result is None or result.get("result") != "waiting":
            raise Problem("%s is not built yet: Factory has not finished the part that holds it. Nothing was written."
                          % args.goal, lib.EXIT.NO)
        if result.get("contract_sha256") != state.get("current_hash"):
            raise Problem("%s was built for another version of its contract. Nothing was written." % args.goal,
                          lib.EXIT.NO)
        fields = {"kind": lib.OWNER_CHECK_KIND, "goal": args.goal, "check_kind": kind, "by": OWNER,
                  "note": lib.redact_plain(" ".join(args.note.split()))[:600],
                  "contract_sha256": state.get("current_hash"), "piece": result.get("piece") or result.get("node"),
                  "commit": result.get("commit"), "start": lib.now()}
        if kind == "explorer":
            runs = _explorer_runs_after(build.dir, args.goal, result.get("ts"))
            if not runs:
                raise Problem("the AI explorer has not tried %s since it was built, so there is no run to accept. "
                              "It runs by itself after the part is built, or start it with factory explore %s. "
                              "Nothing was written." % (args.goal, fields["piece"] or "<piece>"), lib.EXIT.NO)
            fields["session"] = runs[-1].get("session")
            fields["explorer_result"] = runs[-1].get("result")
        lib.append(build.dir, fields)
        print("factory: recorded for %s: %s The board shows it as: %s." % (
            args.goal, fields["note"].rstrip(".") + ".", lib.CHECK_LABELS[kind]))
        return lib.EXIT.OK
    except Problem as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return exc.code


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

USAGE = ("factory contracts check [plan folder or CONTRACTS.json] [--json]\n"
         "       factory contracts show [plan folder] [--build project/id]\n"
         "       factory contracts review [plan folder] [--build project/id]\n"
         "       factory contracts approve [G1.1 ...] --by owner --note \"...\" [--call-limit N] [--call-limit service=N]"
         " [--plan folder] [--build project/id]\n"
         "       factory contracts waive G1.1 [G1.2 ...] --reason \"...\" [--plan folder] [--build project/id]\n"
         "       factory contracts run G1.1 [--commit HEAD] [--mode normal] [--plan folder] [--build project/id] [--json]")
HELP = ("Each goal's acceptance contract, in CONTRACTS.json next to GOALS.md and GRAPH.yaml. check refuses "
        "contracts that are not whole or that only judge that the thing responded or had no error. review sends "
        "them in plain words to the plan reviewer (another company than the maker, text only) to attack them, "
        "and keeps its notes in the build folder. check also refuses subject.files a piece does not own and check "
        "files a piece owns, and notes each goal of a several-goal piece that names no subject.files (it gets no "
        "break credit). approve and waive are for the owner only, and are refused while the build's driver or an "
        "agent call runs or from under an agent program; when a contract uses an outside service, approve needs "
        "--call-limit N, the most real calls per service for the whole build, which the gateway enforces. The engine runs no piece whose contracts are not approved as they "
        "are now, and approves a piece only when the check of every goal it owns passed or the goal was waived. run "
        "checks one goal for real on one commit, in a fresh copy.")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem("%s (try: factory contracts --help)" % message)


def mode_of(folder):
    """"build" or "strict": the mode in the settings of the project that holds this plan folder (Factory 5)."""
    try:
        return lib.factory_mode(lib.lenient_config(project_root(folder)))
    except Exception:
        return "strict"


def _load_checked(folder):
    data = load_contracts(folder)
    problems = check_contracts(data, plan_criteria(folder), plan_pieces(folder), project_root(folder),
                               mode_of(folder))
    return data, problems


def _build_or_none(build_arg):
    try:
        return lib.select_build(build_arg)
    except lib.FactoryError:
        return None


def _cmd_check(args):
    folder = plan_folder(os.getcwd(), args.where)
    data, problems = _load_checked(folder)
    warnings = small_code_warnings(data, plan_pieces(folder), project_root(folder), folder) if not problems else []
    if not problems:
        for item in contract_list(data):
            warnings.extend(import_warnings(item, project_root(folder), plan_pieces(folder)))
    if args.json:
        print(json.dumps({"ok": not problems, "problems": problems, "notes": plan_notes(data, plan_pieces(folder)),
                          "warnings": warnings, "goals": [c.get("goal") for c in contract_list(data)]},
                         sort_keys=True))
    if problems:
        sys.stderr.write("factory: the contracts have %d problem%s:\n" % (len(problems), "" if len(problems) == 1 else "s"))
        for text in problems:
            sys.stderr.write("  - %s\n" % text)
        return lib.EXIT.NO
    if not args.json:
        count = len(contract_list(data))
        print("factory: the contracts are whole: %d contract%s, one for every goal in the plan"
              % (count, "" if count == 1 else "s"))
        for text in plan_notes(data, plan_pieces(folder)):
            print("factory: note: %s" % text)
        for text in warnings:
            print("factory: warning: %s" % text)
    return lib.EXIT.OK


def _cmd_show(args):
    folder = plan_folder(os.getcwd(), args.where)
    data = load_contracts(folder)
    items = contract_list(data)
    build = _build_or_none(args.build)
    states = approval_state(build.dir, items) if build else None
    print(show_text(items, states))
    if build is None:
        print("\n(No build is selected, so approvals are not shown.)")
    return lib.EXIT.OK


def _decide(build, decision, by, goals_hashes, note=None, reason=None, folder=None, extra=None):
    fields = {"kind": APPROVAL_KIND, "decision": decision, "by": by, "contracts": goals_hashes,
              "start": lib.now()}
    fields.update(extra or {})
    if note:
        fields["note"] = note
    if reason:
        fields["reason"] = reason
    if folder is not None:
        fields["plan_file"] = str(Path(folder) / FILE_NAME)
    return lib.append(build.dir, fields)


def _cmd_approve(args):
    _refuse_agents()
    if args.by != OWNER:
        raise Problem("only the owner can approve a contract: use --by owner (got %s). Nothing was written."
                      % json.dumps(args.by))
    if not _text(args.note):
        raise Problem("an approval needs --note saying what the owner read and agreed to. Nothing was written.")
    folder = plan_folder(os.getcwd(), args.plan)
    data, problems = _load_checked(folder)
    if problems:
        sys.stderr.write("factory: the contracts have problems, so nothing was approved:\n")
        for text in problems:
            sys.stderr.write("  - %s\n" % text)
        return lib.EXIT.NO
    return _approve(args, folder, data)


def _approve(args, folder, data, extra_fields=None, plan_words=False):
    items = contract_list(data)
    goals = getattr(args, "goals", None) or [c.get("goal") for c in items]
    hashes = {}
    for goal in goals:
        item = find_contract(items, goal)
        if item is None:
            raise Problem("there is no contract for %s. Nothing was written." % goal)
        hashes[goal] = contract_hash(item)
    services = []
    for item in [find_contract(items, goal) for goal in goals]:
        for name in (item.get("subject") or {}).get("services") or []:
            if name not in services:
                services.append(name)
    base, per = _call_limits(args.call_limit, services)
    build = lib.select_build(args.build)
    _refuse_agents(build)
    resolved = {name: per.get(name, base) for name in services}
    if any(value is None for value in resolved.values()):
        # each approval sets the limit for the services of the contracts it approves (red team 3, item 11)
        raise Problem("the contracts use outside services (%s), so the approval needs --call-limit N: the most "
                      "real calls per service for the whole build. The gateway stops there and Factory asks you. "
                      "Nothing was written." % ", ".join(services))
    extra = {}
    if base is not None:
        extra["call_limit"] = base
    if per:
        extra["call_limits"] = per
    if resolved:
        extra["service_limits"] = resolved
    extra.update(extra_fields or {})
    _decide(build, "approved", OWNER, hashes, note=args.note, folder=folder, extra=extra)
    closed = _close_contract_questions(build)
    if plan_words:
        print("factory: you approved the whole plan: %d goal%s (%s). Factory builds it now, one part at a time." % (
            len(hashes), "" if len(hashes) == 1 else "s", ", ".join(sorted(hashes))))
    else:
        print("factory: the owner approved %d contract%s: %s" % (len(hashes), "" if len(hashes) == 1 else "s",
                                                               ", ".join(sorted(hashes))))
    if base is not None or per:
        print("factory: limit on real calls for this build: %s" % ", ".join(
            ["%s %d" % (name, per.get(name, base)) for name in services] or ["%d per service" % base]))
    if closed:
        print("factory: %d open question%s about these contracts %s answered." % (
            closed, "" if closed == 1 else "s", "was" if closed == 1 else "were"))
    return lib.EXIT.OK


def _call_limits(values, services):
    """(base, {service: N}) from --call-limit N and --call-limit service=N. Raises Problem when unreadable."""
    base, per = None, {}
    for value in values or []:
        name, equals, number = str(value).partition("=")
        if not equals:
            name, number = None, value
        try:
            count = int(str(number).strip())
        except ValueError:
            raise Problem("--call-limit must be a whole number, or service=number (got %s). Nothing was written."
                          % json.dumps(value))
        if count < 0:
            raise Problem("--call-limit must be 0 or more. Nothing was written.")
        if name is None:
            base = count
        else:
            name = name.strip()
            if name not in services:
                raise Problem("--call-limit names the service %s, which no contract uses (%s). Nothing was written."
                              % (json.dumps(name), ", ".join(services) or "none"))
            per[name] = count
    return base, per


def _close_contract_questions(build):
    """Answer the driver's open questions about contracts: the owner just approved them."""
    count = 0
    try:
        spans = lib.read_build(build.dir)["spans"]
    except Exception:
        return 0
    for span in spans:
        gate = span.get("gate")
        if (span.get("kind") == "wait" and span.get("status") == "running" and isinstance(gate, str)
                and gate.endswith(" contracts")):
            end = lib.now()
            closing = {"span_id": span["span_id"], "status": "done", "end": end,
                       "answer": "The owner approved the contracts.", "plain": "You approved the checks.",
                       "plain_source": "auto"}
            start = lib.to_epoch(span.get("start"))
            if start is not None:
                closing["duration_s"] = max(0, int(lib.to_epoch(end) - start))
            lib.append(build.dir, closing)
            count += 1
    return count


def _cmd_waive(args):
    _refuse_agents()
    if args.by != OWNER:
        raise Problem("only the owner can waive a contract (got --by %s). Nothing was written." % json.dumps(args.by))
    if not _text(args.reason):
        raise Problem("a waiver needs --reason saying why this goal cannot be checked for real yet. "
                      "Nothing was written.")
    folder = plan_folder(os.getcwd(), args.plan)
    try:
        items = contract_list(load_contracts(folder))
    except Problem:
        items = []  # a goal can be waived before its contract is written
    criteria = plan_criteria(folder) or []
    hashes = {}
    for goal in args.goals:
        item = find_contract(items, goal)
        if item is None and goal not in criteria:
            raise Problem("the plan has no goal %s. Nothing was written." % goal)
        hashes[goal] = contract_hash(item) if item else None
    build = lib.select_build(args.build)
    _refuse_agents(build)
    _decide(build, "waived", OWNER, hashes, reason=args.reason, folder=folder)
    print("factory: %s %s marked not checked for real. Reason: %s" % (
        ", ".join(args.goals), "is" if len(args.goals) == 1 else "are", args.reason))
    return lib.EXIT.OK


REVIEW_ROLE = "plan-reviewer"
REVIEW_DIR = "contracts-review"
REVIEW_ASK = """You review acceptance contracts for a software build. Each contract below says, in plain words,
how one goal will be checked for real before the work counts as done. Factory runs each check itself, breaks
the code on purpose to see whether the check notices, and can make an outside service answer wrongly or not
at all. Attack these contracts. You only have the text below; do not look for files.

Look for:
1. Weak judging: a check that would pass when the goal is not met (it only looks at a status, that
   something came back, that nothing crashed, or compares the result with itself).
2. Missing negative cases: wrong input, empty input, a service that answers wrongly or not at all.
3. Missing forbidden effects: what must never happen (duplicates, data changed elsewhere, secrets shown).
4. Narrow slicing: a goal cut so small that every contract can pass while the product still does not work.
5. Anything else that would let a check pass for the wrong reason.

Answer with a numbered list. For each finding give the goal, how bad it is (blocker, major or minor), what is
wrong, and the change you suggest. End with one line: "Verdict: ready" or "Verdict: needs changes".
"""


REVIEW_ASK_BUILD = """You review the plan of a software build, once. Each goal below says, in the owner's words, a
real product journey and how it will be checked: Factory runs the check itself (factory), an AI uses the running app
like a person and the owner accepts its run (explorer), or the owner checks it in real life (owner). You only have the
text below; do not look for files.

This is build mode: the build starts right after your review. You may block it for only three reasons:
1. A goal cannot be checked at all, by any of the three kinds.
2. A goal is not what the owner asked for: it was replaced by an easier thing to check, a stand-in, a made-up
   example or a narrower journey than the owner's words.
3. Something is unsafe: it could harm the owner's data, accounts, money or other people.
"A dishonest build could fake this" is not a blocking reason in build mode. Put anything else (weak judging, missing
edge cases, ideas) as a minor note.

Answer with a numbered list. For each finding give the goal, blocker or minor, what is wrong, and the change you
suggest. End with one line: "Verdict: ready" or "Verdict: needs changes" (only for a blocker).
"""


def review_rounds(build_dir):
    """How many plan review rounds this build has used (the contract reviews in the build folder)."""
    where = Path(build_dir) / REVIEW_DIR
    return len(list(where.glob("review-*.md"))) if where.is_dir() else 0


def _cmd_review(args):
    """Send the contracts in plain words to the plan reviewer, text only, and keep its notes."""
    import subprocess
    import workspace
    folder = plan_folder(os.getcwd(), args.where)
    mode = mode_of(folder)
    if mode == "build":
        # Factory 5: planning stops. One planner pass and one review round (limits.plan_rounds, default 2); the
        # planner pass itself is the orchestrator's (on trust), the review rounds are counted here
        cfg_mode = lib.lenient_config(project_root(folder))
        allowed = max(0, lib.mode_limit(cfg_mode, "plan_rounds") - 1)
        build_now = lib.select_build(args.build)
        used = review_rounds(build_now.dir)
        if used >= allowed:
            raise Problem("planning has used its rounds: %d planning round%s (one planner pass and %d review%s), and "
                          "this build already had %d review%s. Build mode moves to building now: the owner approves "
                          "the plan with factory approve plan --note \"...\". Nothing was sent." % (
                              allowed + 1, "" if allowed == 0 else "s", allowed, "" if allowed == 1 else "s",
                              used, "" if used == 1 else "s"), lib.EXIT.NO)
    data, problems = _load_checked(folder)
    if problems:
        sys.stderr.write("factory: the contracts have problems, so they were not sent for review. Fix them first:\n")
        for text in problems:
            sys.stderr.write("  - %s\n" % text)
        return lib.EXIT.NO
    build = lib.select_build(args.build)
    cfg = lib.load_config_full(Path(os.getcwd()))[0]
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    if not isinstance(roles.get(REVIEW_ROLE), dict):
        raise Problem("the settings have no %s role, so nobody can review the contracts. Add it to roles in "
                      "factory.json (a model from another company than the maker)." % REVIEW_ROLE)
    maker = workspace.role_company(cfg, "maker")
    reviewer = workspace.role_company(cfg, REVIEW_ROLE)
    # build mode: one review round is part of planning, not an outside attack review, so any company may do it
    if mode != "build" and (not reviewer or not maker or reviewer == maker):
        raise Problem("the contract review must come from another company than the maker (maker: %s, plan "
                      "reviewer: %s). Change the plan-reviewer role in factory.json." % (maker or "unknown",
                                                                                         reviewer or "unknown"))
    items = contract_list(data)
    states = approval_state(build.dir, items)
    text = ((REVIEW_ASK_BUILD + "\nThe goals:\n\n" + show_text_build(items, states)) if mode == "build" else
            (REVIEW_ASK + "\nThe contracts:\n\n" + show_text(items, states))) + "\n"
    where = build.dir / REVIEW_DIR
    where.mkdir(parents=True, exist_ok=True)
    number = 1 + len([p for p in where.glob("review-*.md")])
    prompt = where / ("prompt-%d.md" % number)
    with open(str(prompt), "x", encoding="utf-8") as handle:
        handle.write(text)
    call = "contracts.%s.%d" % (REVIEW_ROLE, number)
    argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "run", "--role", REVIEW_ROLE, "--text-only",
            "--call", call, "--label", "Contract review", "--input", str(prompt),
            "--build", "%s/%s" % (build.project, build.id)]
    if args.timeout:
        argv += ["--timeout", str(int(args.timeout))]
    done = subprocess.run(argv, cwd=os.getcwd(), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    notes = where / ("review-%d.md" % number)
    with open(str(notes), "x", encoding="utf-8") as handle:
        handle.write("# Contract review %d\n\nBy the %s role (%s), text only.\n\n"
                     % (number, REVIEW_ROLE, "build mode: the one plan review round" if mode == "build"
                        else "another company than the maker"))
        handle.write(lib.redact(done.stdout or "").rstrip() + "\n")
    if done.returncode != 0:
        said = (done.stderr or "").strip() or (done.stdout or "").strip()
        sys.stderr.write("factory: the contract review did not finish (exit %d): %s\n" % (
            done.returncode, lib.redact(said)[-300:]))
        sys.stderr.write("factory: what it said so far is in %s\n" % notes)
        return lib.EXIT.NO
    print(lib.redact(done.stdout or "").rstrip())
    if mode == "build":
        print("\nfactory: the plan reviewer's notes are in %s. Fix only the blockers, then the owner approves the "
              "whole plan with factory approve plan --note \"...\". Planning stops here: no more review rounds."
              % notes)
        return lib.EXIT.OK
    print("\nfactory: the plan reviewer's notes are in %s. Read them, change CONTRACTS.json where they are right, "
          "then the owner approves with factory contracts approve --by owner --note \"...\"." % notes)
    return lib.EXIT.OK


def _cmd_run(args):
    import runner
    folder = plan_folder(os.getcwd(), args.plan)
    data, problems = _load_checked(folder)
    item = find_contract(contract_list(data), args.goal)
    if item is None:
        raise Problem("there is no contract for %s" % args.goal, lib.EXIT.NO)
    own = check_one(item, mode_of(folder))
    if own:
        raise Problem("the contract for %s has problems: %s" % (args.goal, " | ".join(own)), lib.EXIT.NO)
    build = lib.select_build(args.build)
    repo = Path(os.getcwd())
    try:
        meta = json.loads((build.dir / "build.json").read_text(encoding="utf-8"))
        if isinstance(meta.get("repo"), str) and Path(meta["repo"]).is_dir():
            repo = Path(meta["repo"])
    except (OSError, ValueError, AttributeError):
        pass
    cfg = lib.lenient_config(repo)
    # red team 8, H1: the piece that owns this goal, from the plan: its files are protected during setup, and the
    # check may not read the ones that are not the goal's subject.files
    piece = next((p for p in plan_pieces(folder) if args.goal in (p.get("criteria") or [])), None) or {}
    owned, tests = list(piece.get("owns_files") or []), list(piece.get("test_files") or [])
    result = runner.run_contract(item, args.commit, args.mode, {}, None, repo=repo, build_dir=build.dir,
                                 settings=cfg, protected=owned + tests, owned=owned, tests=tests)
    if args.json:
        print(json.dumps(result, sort_keys=True, default=str))
    else:
        print("factory: %s, %s run: %s. %s" % (args.goal, args.mode, runner.OUTCOME_PLAIN[result["outcome"]],
                                               result["reason"]))
        print("Evidence: %s (sealed). %s" % (build.dir / result["manifest"], "; ".join(result["labels"])))
    return {"pass": lib.EXIT.OK, "fail": lib.EXIT.NO}.get(result["outcome"], lib.EXIT.MISSING)


def _parser():
    p = _Parser(prog="factory contracts", add_help=False, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", parser_class=_Parser)
    check = sub.add_parser("check", allow_abbrev=False)
    check.add_argument("where", nargs="?")
    check.add_argument("--json", action="store_true")
    show = sub.add_parser("show", allow_abbrev=False)
    show.add_argument("where", nargs="?")
    show.add_argument("--build")
    approve = sub.add_parser("approve", allow_abbrev=False)
    approve.add_argument("goals", nargs="*")
    approve.add_argument("--by", required=True)
    approve.add_argument("--note")
    approve.add_argument("--call-limit", dest="call_limit", action="append", default=[])
    approve.add_argument("--plan")
    approve.add_argument("--build")
    waive = sub.add_parser("waive", allow_abbrev=False)
    waive.add_argument("goals", nargs="+")
    waive.add_argument("--reason")
    waive.add_argument("--by", default=OWNER)
    waive.add_argument("--plan")
    waive.add_argument("--build")
    review = sub.add_parser("review", allow_abbrev=False)
    review.add_argument("where", nargs="?")
    review.add_argument("--build")
    review.add_argument("--timeout", type=float)
    run = sub.add_parser("run", allow_abbrev=False)
    run.add_argument("goal")
    run.add_argument("--commit", default="HEAD")
    run.add_argument("--mode", default="normal")
    run.add_argument("--plan")
    run.add_argument("--build")
    run.add_argument("--json", action="store_true")
    return p


def main(argv):
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("usage: %s\n\n%s" % (USAGE, HELP))
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    try:
        args = _parser().parse_args(argv)
        handler = {"check": _cmd_check, "show": _cmd_show, "approve": _cmd_approve, "waive": _cmd_waive,
                   "run": _cmd_run, "review": _cmd_review}.get(args.action)
        if handler is None:
            raise Problem("contracts does not know %s (use check, show, review, approve, waive or run)" % argv[0])
        return handler(args)
    except Problem as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return exc.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
