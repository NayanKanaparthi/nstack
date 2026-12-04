#!/usr/bin/env python3
"""The goal loop for one piece (E2): build, check, fix, until the criteria pass or a stop rule fires.

Seam: ``run_piece(spec, hooks)``. All effects (starting agents, running the piece's check,
the clock, stopping processes, locking tests, hashing files, asking the owner) live behind
``hooks``; the rules live here. ``hooks`` must provide:

    launch(role, prompt_path, rejected_rounds=0, session=None, **fields) -> dict with
        "text", "session", "pid" (and "company" for the diagnosis role)
    run_check(node, round) -> {"passed": [...], "failed": [...], "output": "..."}
        (a result without passed/failed is read from its output's result lines; the real hooks
        read the JUnit report the check writes to $FACTORY_RESULTS with goals_from_junit, and add
        "unnamed": True when the report's tests name no criterion)
    prepare_copy(node, moment) -> None or {"reason", "question", "why"}   (optional) before the
                                  tests-first step and before every round: bring the copy up to the
                                  latest finished work and install packages; a dict stops the piece
    now() -> float seconds        stop_process(pid)      process_alive(pid) -> bool
    files_hash(paths) -> hex      lock_test(path, sha256) open_decision(question) -> dict or None
    record(item)                  (optional) called for every record as it is made
    contract_block(node) -> None or {"question"}   (Factory v3) contracts not approved as they are now:
                                  no agent runs; the piece waits for the owner (no stop is written)
    contract_gate(node, round, content_hash) -> proof.run_gate() result   (Factory v3) after the kit
                                  check passes and before the checker: the round is approved only when
                                  every goal's check passed or it was waived (the real hooks always
                                  provide both; workspace.py)

``spec`` is a plain dict: node, plain_name, repo, build_dir, criteria {id: text}, max_rounds,
max_minutes, no_progress_rounds, owns_files, test_files, tests_by, builder_company,
checker_company, dependents, goals_file, existing_records, criteria_kind {id: the contract's
subject.kind} and strengthen_rounds (settings limits.strengthen_rounds, default 2).

Weak tests (Factory's planted breaks survived and nothing else failed): the loop, never a builder,
sends the surviving breaks and the contract back to the test writer, records the planner's ruling
and the writer's edit, locks the new tests again and runs the check and the contract again in the
same round, at most strengthen_rounds times; then the piece stops and asks the owner.

Also here: ``factory reopen <piece> --reason ...`` (``main``), ``blocked(piece)`` and the real
``files_hash(root, paths)``. Python 3.9 standard library only.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lock as lockpolicy

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TAIL_LINES = 40
# Told to every builder (sandbox.reserve_builder_ports): it may run its app on its own private ports to try it.
BUILDER_PORTS_NOTE = (
    "You may start the app you are building and try it: run its own commands in your copy (for example npm run dev "
    "or python app.py) on the ports listed in the environment variable FACTORY_BUILDER_PORTS (comma separated; "
    "use 127.0.0.1). Only you can listen on or reach those ports; no other port can be used. Factory stops everything "
    "you started when your call ends. What you see there is not proof: Factory's own contract runs decide.")
RESULT_RE = re.compile(r"\.\.\.\s*(ok|FAIL|ERROR|skipped)\b.*$")
FAILED_NAME_RE = re.compile(r"^(?:FAIL|ERROR): (\S+)")

REASON_WORDS = {
    "locked_test_changed": "a locked test was changed or is missing",
    "round_limit": "it used all its attempts",
    "time_limit": "it ran out of time",
    "no_progress": "its last attempts made no progress",
    "no_verdict": "the checker's answer could not be read",
    "no_outside_help": "no helper from another company could look at it",
    "no_separate_checker": "the checker was not separate from the builder",
    "no_test_file": "the tests it needs were never written",
    "tests_unnamed": "the tests do not name their criteria",
    "call_limit": "it reached your limit on real calls to outside services",
    "contract_not_approved": "its contracts are not approved",
    "copy_out_of_date": "its working copy could not take the work other pieces finished",
    "install_failed": "the project's install step failed in its working copy",
    "tests_too_weak": "its tests still miss too many of the small bugs Factory plants on purpose",
    "writer_changed_code": "the test writer changed the piece's own code",
}
# stops whose own question (from the hooks) says what happened; used when it reads plainly
OWN_QUESTION_REASONS = ("call_limit", "contract_not_approved", "copy_out_of_date", "install_failed",
                        "tests_too_weak", "writer_changed_code")
# One strengthening round of the tests, written by the loop only. Kept out of factorylib.KINDS on purpose,
# so `factory log event` can never write one; the count on the record can only use up rounds, never start one.
STRENGTHEN_KIND = "tests_strengthened"
STRENGTHEN_DEFAULT = 2
# the role whose edit may replace a lock (lock.py): only it strengthens tests
TEST_WRITER_ROLE = "test-writer"
# Told to the test writer up front (tests first) and again when it makes weak tests stronger. Short on purpose.
TEST_GUIDANCE = [
    "How Factory judges these tests: after the build it plants small bugs in this goal's files, one at a time "
    "(a comparison turned around, a number changed, a line removed), and runs your tests on each. If too many "
    "bugs pass your tests (at least %d percent must be caught), the goal does not pass.",
    "- Assert exact values and behaviour, never only that something came back or nothing crashed.",
    "- Include the negative and edge cases the contract names: wrong or empty input, limits, what must not happen.",
    "- Never mock or fake the thing the goal is about; exercise the real thing the contract names.",
]
TEST_GUIDANCE_STRENGTHEN = [
    "Add or sharpen tests so each bug above makes a test fail: assert exact values and behaviour, and add the "
    "negative and edge cases the contract names. Keep the tests that are right.",
    "Never mock or fake the thing the goal is about; exercise the real thing the contract names.",
]
# Factory 5, build mode: Factory plants no breaks unless the owner asks, so the test writer is not told it does.
TEST_GUIDANCE_BUILD = (
    "How Factory judges these tests: Factory runs them itself, in a fresh copy, and only its own run counts. Test the "
    "real journey the goal names, the way a person would use it.")
OTHER_KIND_NOTE = {
    "owner": "This goal is checked by the owner in real life after the build, not by these tests. Write a test for "
             "it only for a part a test can really check, and never a stand-in for the journey itself.",
    "explorer": "This goal is checked by an AI that uses the running app like a person after the build, and the owner "
                "accepts its run. Write a test for it only for a part a test can really check.",
}
WEB_GUIDANCE = ("- This goal has a web page: its test must drive the real page in a headless browser (Playwright, or "
                "the project's own browser test tool), never a copy or a mock of the page.")

# stops whose reason alone does not say what went wrong in the last try
VAGUE_REASONS = ("round_limit", "no_progress", "time_limit", "no_outside_help")
NO_CHANGE_TEXT = ("The builder made no changes to the piece's files. It may not be allowed to edit files; "
                  "check runners.%s.cmd in factory.json.")
NO_CHANGE_PLAIN = ("The builder made no changes to its files, so it may not be allowed to edit them; "
                   "check the command for the builder in the settings.")
NO_TESTS_TEXT = ("The check command ran no tests, so the tests may not be written in a form "
                 "that command can find.")
WHY_LIMIT = 200
_ERROR_LINE_RE = re.compile(r"^\s*(?:[\w.]+\.)?(\w+(?:Error|Exception)): (.+)$")
_REASON_RE = re.compile(r"^Reason(?: [A-Za-z]+\d+\.\d+)?: (.+)$")

_BLOCKED = set()


def _pending_groups(records):
    """Per stopped piece: the group its newest stop holds, until that piece's own answer or round."""
    pending = {}
    for item in records or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        node = item.get("node")
        if kind == "loop_stop":
            pending[node] = list(item.get("group") or [node])
        elif node in pending and (kind in ("verdict", "check") or (
                kind == "deviation" and item.get("failure_class") in ("reopened", "more_rounds", "rule_changed"))):
            del pending[node]
    return pending


def blocked(piece, records=None):
    """True while a piece, or a piece that waits on it, is held for an owner decision.

    After a restart pass the recorded lines: a stop with no later answer still holds its pieces."""
    if piece in _BLOCKED:
        return True
    return any(piece in group for group in _pending_groups(records).values())


def unblock(piece):
    _BLOCKED.discard(piece)


# ---------------------------------------------------------------------------
# files hash (Words: sha256 over sorted path, zero byte, file sha256 hex, newline)
# ---------------------------------------------------------------------------

def _expand(root, paths):
    root = Path(root)
    found = {}
    for value in paths:
        path = Path(value)
        full = path if path.is_absolute() else root / path
        if full.is_dir():
            members = [item for item in sorted(full.rglob("*")) if item.is_file()]
        else:
            members = [full]
        for member in members:
            try:
                name = member.relative_to(root).as_posix()
            except ValueError:
                name = str(member)
            found[name] = member
    return found


def files_hash(root, paths):
    """The files hash of `paths` under `root`. A missing file raises OSError."""
    found = _expand(root, paths)
    manifest = []
    for name in sorted(found):
        digest = hashlib.sha256(found[name].read_bytes()).hexdigest()
        manifest.append("%s\0%s\n" % (name, digest))
    return hashlib.sha256("".join(manifest).encode("utf-8")).hexdigest()


def hash_paths(repo, owned, test_files):
    """(paths to hash, names that are missing) for a piece's owned and test files under `repo`.
    A glob is expanded; one with no match is missing."""
    repo = Path(repo)
    paths, missing = [], []
    for entry in sorted(set(owned or []) | set(test_files or [])):
        if any(ch in entry for ch in "*?["):
            base = Path(entry)
            hits = sorted(repo.glob(entry)) if not base.is_absolute() else []
            if not hits:
                missing.append(entry)
            for hit in hits:
                try:
                    paths.append(hit.relative_to(repo).as_posix())
                except ValueError:
                    paths.append(str(hit))
        else:
            full = Path(entry) if Path(entry).is_absolute() else repo / entry
            if not full.exists():
                missing.append(entry)
            paths.append(entry)
    return paths, missing


def content_hash(repo, owned, test_files, hasher=None):
    """The content hash of a piece: a hex hash of its owned and tested files under `repo`, or None when
    it cannot be made. The loop records it on an approval; the merge recomputes it on the exact files it
    merges. A file that is not there yet is hashed as missing, so the hash still changes when it appears
    or vanishes; a file that exists but cannot be read gives None."""
    repo = Path(repo)
    paths, missing = hash_paths(repo, owned, test_files)
    if not missing:
        try:
            value = hasher(paths) if callable(hasher) else files_hash(repo, paths)
            return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else None
        except OSError:
            pass
    manifest = []
    for name in sorted(set(paths) | set(missing)):
        full = Path(name) if Path(name).is_absolute() else repo / name
        try:
            digest = hashlib.sha256(full.read_bytes()).hexdigest() if full.exists() else "missing"
        except OSError:
            return None
        manifest.append("%s\0%s\n" % (name, digest))
    return hashlib.sha256("".join(manifest).encode("utf-8")).hexdigest()


def file_sha256(root, path):
    full = Path(path) if Path(path).is_absolute() else Path(root) / path
    return hashlib.sha256(full.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# reading a check and a checker reply
# ---------------------------------------------------------------------------

def _id_pattern(cid):
    return re.compile(r"(?<![A-Za-z0-9])%s(?!\d)" % re.escape(cid).replace(r"\.", "[._]"))


def _result_texts(output):
    """(text before the dots, result match) for each result line. When the result line is a
    docstring line and the line above is a test name line, the name joins the text (as
    _failing_lines pairs them)."""
    lines = str(output or "").splitlines()
    found = []
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        result = RESULT_RE.search(line)
        if not result:
            continue
        text = line[:result.start()]
        if (i > 0 and not line.lstrip().startswith("test_") and lines[i - 1].lstrip().startswith("test_")
                and not RESULT_RE.search(lines[i - 1])):
            text = lines[i - 1].rstrip() + "\n" + text
        found.append((text, result))
    return found


_SETUP_PREFIXES = ("setUpClass (", "setUpModule (", "tearDownClass (", "tearDownModule (")


def _real_results(output):
    """Result lines of real tests: load failures and class or module setup lines are left out."""
    keep = []
    for text, result in _result_texts(output):
        if "unittest.loader._FailedTest" in text or any(
                l.strip().startswith(_SETUP_PREFIXES) for l in text.splitlines()):
            continue
        keep.append((text, result))
    return keep


def read_results(output, criteria):
    """(passed, failed) ids from result lines, read like bootstrap.read_results.

    The id may sit anywhere before the dots (a docstring line or a test name); a FAIL or ERROR
    header line also fails every id in its test name. Passes only when every line naming it is ok."""
    patterns = {cid: _id_pattern(cid) for cid in criteria}
    state = {}
    for raw in str(output or "").splitlines():
        head = FAILED_NAME_RE.match(raw.rstrip())
        if head:
            for cid, pat in patterns.items():
                if pat.search(head.group(1)):
                    state[cid] = False
    for text, result in _result_texts(output):
        good = result.group(1) == "ok"
        for cid, pat in patterns.items():
            if pat.search(text):
                state[cid] = state.get(cid, True) and good
    passed = [cid for cid in criteria if state.get(cid)]
    return passed, [cid for cid in criteria if cid not in passed]


def parse_result_lines(output, criteria):
    """(passed, failed) from result lines; see read_results."""
    return read_results(output, list(criteria))


JUNIT_WORD = {"passed": "ok", "failed": "FAIL", "error": "ERROR", "skipped": "skipped"}
# A case that only says a test file could not load is not a test result (before the build, the code
# under test does not exist yet): unittest's load failures, pytest's collection errors, and node:test
# or Jest naming the whole file. Like _real_results for result lines.
_LOAD_FAIL_NAMES = ("unittest.loader._FailedTest", "unittest.loader.ModuleImportFailure",
                    "Test suite failed to run")
_LOAD_FAIL_MESSAGES = ("collection failure", "importerror while importing test module",
                       "error while importing test module")
_FILE_NAME_RE = re.compile(r"^[\w.@/\\-]+\.(?:[cm]?js|jsx|tsx?|py)$")


def _load_failure(case):
    if case.get("outcome") not in ("failed", "error"):
        return False
    name = "%s.%s" % (case.get("classname") or "", case.get("name") or "")
    if any(marker in name for marker in _LOAD_FAIL_NAMES) or _FILE_NAME_RE.match(case.get("name") or ""):
        return True
    message = (case.get("message") or "").strip().lower()
    return any(message.startswith(m) for m in _LOAD_FAIL_MESSAGES)


def goals_from_junit(report, criteria):
    """Per-goal results from a JUnit report read by runner.read_junit, for any language.

    A test case belongs to a goal when the goal id (G1.2, or G1_2) is in its name or class name.
    A goal passes only when at least one case names it and every case that names it passed; a
    failure or an error fails it; a skipped case, or no case at all, leaves it not passed.
    Returns {"passed", "failed", "unnamed", "lines"}; "unnamed" is True when the report lists real
    tests (not only test files that could not load) but none names any goal. An unreadable report
    passes nothing and says why."""
    ids = list(criteria)
    if not report or not report.get("readable"):
        problem = (report or {}).get("problem") or "no report"
        return {"passed": [], "failed": ids, "unnamed": False,
                "lines": ["JUnit report could not be used: %s." % problem]}
    cases = list(report.get("cases") or [])
    patterns = {cid: _id_pattern(cid) for cid in ids}
    passed, lines, named_any = [], [], False
    lines.append("JUnit report: %d tests: %d passed, %d failed, %d errors, %d skipped." % (
        report.get("tests", 0), report.get("passed", 0), report.get("failures", 0),
        report.get("errors", 0), report.get("skipped", 0)))
    for case in cases:
        label = case.get("name") or "?"
        if case.get("classname"):
            label = "%s (%s)" % (label, case["classname"])
        word = JUNIT_WORD.get(case.get("outcome"), "ERROR")
        message = " ".join(str(case.get("message") or "").split())[:200]
        lines.append("%s ... %s%s" % (label, word, (": " + message) if message and word != "ok" else ""))
    for cid in ids:
        mine = [c for c in cases if patterns[cid].search(c.get("name") or "")
                or patterns[cid].search(c.get("classname") or "")]
        if mine:
            named_any = True
        if mine and all(c.get("outcome") == "passed" for c in mine):
            passed.append(cid)
        elif not mine:
            lines.append("%s: no test in the report names this goal, so it is not passed." % cid)
        elif any(c.get("outcome") == "skipped" for c in mine) and not any(
                c.get("outcome") in ("failed", "error") for c in mine):
            lines.append("%s: a test for this goal was skipped, and a skipped test proves nothing." % cid)
    real = [c for c in cases if not _load_failure(c)]
    return {"passed": passed, "failed": [c for c in ids if c not in passed],
            "unnamed": bool(real) and not named_any, "lines": lines}


def read_check(result, criteria):
    """Normalise a check result into (passed, failed, output); every criterion lands in one list."""
    result = result if isinstance(result, dict) else {}
    output = str(result.get("output") or "")
    ids = list(criteria)
    if "passed" in result or "failed" in result:
        passed = [c for c in ids if c in set(result.get("passed") or [])]
        bad = set(result.get("failed") or [])
        passed = [c for c in passed if c not in bad]
    else:
        passed, _ = parse_result_lines(output, ids)
    failed = [c for c in ids if c not in passed]
    return passed, failed, output


def parse_verdicts(text):
    """Every JSON object in `text` that carries an approved/rejected verdict, in order."""
    text = str(text or "")
    decoder = json.JSONDecoder()
    found = []
    index = text.find("{")
    while index != -1:
        try:
            value, end = decoder.raw_decode(text[index:])
        except ValueError:
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict) and value.get("verdict") in ("approved", "rejected"):
            found.append(value)
            index = text.find("{", index + end)
        else:
            index = text.find("{", index + 1)
    return found


def parse_verdict(text):
    """The verdict block in `text`, or None. Blocks that disagree are not readable (None)."""
    found = parse_verdicts(text)
    if not found:
        return None
    first = json.dumps(found[0], sort_keys=True)
    if any(json.dumps(v, sort_keys=True) != first for v in found[1:]):
        return None
    return found[0]


def _failing_lines(output):
    """The lines that show a failure: failed result lines (with the test name line above a
    docstring result line) and FAIL:/ERROR: header lines."""
    lines = str(output or "").splitlines()
    found = []
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        result = RESULT_RE.search(line)
        if FAILED_NAME_RE.match(line) or (result and result.group(1) in ("FAIL", "ERROR")):
            if (result and i > 0 and not line.lstrip().startswith("test_") and lines[i - 1].lstrip().startswith("test_")
                    and not RESULT_RE.search(lines[i - 1])):
                found.append(lines[i - 1].rstrip())
            found.append(line)
    return found


def names_any_criterion(output, criteria):
    """True when some result line (or FAIL/ERROR header) names a criterion id."""
    patterns = [_id_pattern(cid) for cid in criteria]
    for raw in str(output or "").splitlines():
        head = FAILED_NAME_RE.match(raw.rstrip())
        if head and any(p.search(head.group(1)) for p in patterns):
            return True
    return any(p.search(text) for text, _r in _result_texts(output) for p in patterns)


def _unnamed(output, ids):
    """True when real test results exist but none names a criterion."""
    return bool(_real_results(output)) and not names_any_criterion(output, ids)


def _report_unnamed(raw_check):
    """True when the check's JUnit report lists tests but none names a criterion."""
    return isinstance(raw_check, dict) and bool(raw_check.get("unnamed"))


def _tail(output):
    return [line.rstrip() for line in str(output or "").splitlines()[-TAIL_LINES:]]


# ---------------------------------------------------------------------------
# the loop
# ---------------------------------------------------------------------------

class _Loop(object):
    def __init__(self, spec, hooks):
        self.spec = spec
        self.hooks = hooks
        self.node = spec["node"]
        self.name = spec.get("plain_name") or self.node
        self.repo = Path(spec.get("repo") or ".")
        self.build_dir = Path(spec.get("build_dir") or ".")
        self.criteria = dict(spec.get("criteria") or {})
        self.owned = list(spec.get("owns_files") or [])
        self.test_files = list(spec.get("test_files") or [])
        self.records = []
        self.allowed = int(spec.get("max_rounds", 5))
        self.limit_s = float(spec.get("max_minutes", 60)) * 60.0
        self.np_limit = int(spec.get("no_progress_rounds", 2))
        self.spent = 0.0
        self.rejected = 0
        self.best = 0
        self.no_progress = 0
        self.fails = {}
        self.window = 0
        self.note = None
        self.locks = {}
        self.round = 0
        self.ran = 0
        self.last_sent_back = []
        self.reopen_reason = None
        self.builder_session = None
        self.prompt_no = 0
        self.stop = None
        self.last_no_change = False
        self.changed_any = False
        self.history = list(spec.get("existing_records") or [])
        self.strengthen_limit = _whole(spec.get("strengthen_rounds"), STRENGTHEN_DEFAULT)
        self.strengthen_note = None
        self.design_brief = None  # the design step's brief (hooks.design_brief), in every builder prompt
        self._restore(self.history)
        self.locks, self.lock_violation = lockpolicy.preflight(
            self.history, self.node, lambda path: file_sha256(self.repo, path))

    # -- records -----------------------------------------------------------

    def add(self, kind, **fields):
        item = {"kind": kind, "node": self.node}
        item.update(fields)
        self.records.append(item)
        self.history.append(item)
        sink = getattr(self.hooks, "record", None)
        if callable(sink):
            sink(item)
        return item

    def _restore(self, existing):
        """Rebuild round count, round window, best, no-progress run and per-criterion failures."""
        top = 0
        self.pending_stop = None
        self.last_fail = []
        self.strengthened = 0
        for item in existing:
            if not isinstance(item, dict) or item.get("node") != self.node:
                continue
            kind = item.get("kind")
            if kind == STRENGTHEN_KIND:
                self.strengthened += 1  # a round used; only the owner's answer below gives them back
            if kind == "verdict" and isinstance(item.get("round"), int):
                top = max(top, item["round"])
                self.last_fail = list(item.get("rubric_fail") or [])
                if item["round"] == 0:
                    continue
                if item.get("verdict") == "rejected":
                    self.rejected += 1
                self.window += 1
                done = [c for c in (item.get("rubric_pass") or []) if c in self.criteria]
                self._progress(len(done))
                for cid in item.get("rubric_fail") or []:
                    if cid in self.criteria:
                        self.fails[cid] = self.fails.get(cid, 0) + 1
            if kind == "loop_stop":
                self.pending_stop = item.get("reason")
            if kind == "agent_call":
                try:
                    self.spent += max(0.0, float(item.get("seconds") or 0))
                except (TypeError, ValueError):
                    pass
            if kind == "deviation" and item.get("failure_class") in ("reopened", "more_rounds", "rule_changed"):
                if isinstance(item.get("next_round"), int):
                    top = max(top, item["next_round"] - 1)
                had_window = self.window
                self.window = 0
                self.no_progress = 0
                try:
                    extra = int(item.get("more_rounds") or 0)
                except (TypeError, ValueError):
                    extra = 0
                if item.get("failure_class") == "reopened":
                    self.allowed = int(self.spec.get("max_rounds", 5))
                else:
                    self.allowed = extra if had_window else int(self.spec.get("max_rounds", 5)) + extra
                self.spent = 0.0
                self.pending_stop = None
                self.strengthened = 0
                if item.get("failure_class") == "reopened":
                    self.reopen_reason = item.get("reason")
        self.round = top
        self.resumed = bool(existing) and top > 0

    def _progress(self, count):
        if count > self.best:
            self.best = count
            self.no_progress = 0
        else:
            self.no_progress += 1

    # -- calls -------------------------------------------------------------

    def _prompt_file(self, label, text):
        folder = self.build_dir / "prompts"
        os.makedirs(str(folder), exist_ok=True)
        self.prompt_no += 1
        path = folder / ("%s-%s-%02d.md" % (self.node, label, self.prompt_no))
        with open(str(path), "w", encoding="utf-8") as stream:
            stream.write(text)
        return str(path)

    def call(self, role, label, text, **fields):
        """One timed agent call. Time counts only while the call is open (G1.8).

        The launch is told how much of the budget is left (`time_left_s`); a launch that reports
        `timed_out`, or one that returns after the budget is gone, stops its process by saved pid."""
        left = self.limit_s - self.spent
        if left <= 0:
            self.stop = "time_limit"
            return {"text": ""}
        path = self._prompt_file(label, text)
        started = self.hooks.now()
        launch_fields = {k: v for k, v in fields.items() if k != "paths"}
        answer = self.hooks.launch(role, path, time_left_s=left, **launch_fields)
        ended = self.hooks.now()
        self.spent += max(0.0, ended - started)
        answer = answer if isinstance(answer, dict) else {"text": str(answer)}
        paths = fields.get("paths")
        extra = {"paths": list(paths)} if paths else {}
        self.add("agent_call", actor=role, round=self.round, session=answer.get("session"),
                 pid=answer.get("pid"), prompt=path, seconds=round(max(0.0, ended - started), 3),
                 status="done", **extra)
        if paths and role != "builder":
            # the loop's own agent_call is not kept in the build trace; this record is
            self.add("test_edit", actor=role, round=self.round, paths=list(paths), status="done",
                     prompt=path)
        if self.spent > self.limit_s or answer.get("timed_out"):
            pid = answer.get("pid")
            if pid is not None and self.hooks.process_alive(pid):
                self.hooks.stop_process(pid)
            self.stop = "time_limit"
        return answer

    # -- prompts -----------------------------------------------------------

    def _criterion_text(self, cid):
        return self.criteria.get(cid) or cid

    def builder_prompt(self, failed_ids):
        lines = ["Piece: %s" % self.name, "Round: %d" % self.round,
                 "Rejected rounds so far: %d" % self.rejected, ""]
        purpose = self.spec.get("purpose")
        if purpose:
            lines += ["Purpose: %s" % str(purpose)[:300], ""]
        if self.reopen_reason and self.ran == 1:
            lines += ["This piece was opened again. Reason: %s" % self.reopen_reason, ""]
        lines.append("Criteria to meet:" if self.ran == 1 and not self.last_sent_back
                     else "Criteria still missed:")
        for cid in failed_ids:
            lines.append("- %s: %s" % (cid, self._criterion_text(cid)))
        lines.append("Each criterion's Proof text is in GOALS.md under its id; read it before building.")
        if self.last_sent_back:
            lines += ["", "Sent back last round:"] + list(self.last_sent_back)
        if self.note:
            lines += ["", self.note]
        if self.research_notes:
            lines += ["", self.research_notes]
        if self.design_brief:
            lines += ["", self.design_brief.rstrip()]
        lines += ["", "Change only these files: %s" % ", ".join(self.owned),
                  "Do not edit any test file."]
        lines += ["", BUILDER_PORTS_NOTE]
        return "\n".join(lines) + "\n"

    def checker_prompt(self, passed, failed, output, contract_summary=None):
        lines = ["Piece: %s" % self.name, "Round: %d" % self.round, "", "Criteria:"]
        for cid in self.criteria:
            lines.append("- %s: %s" % (cid, self._criterion_text(cid)))
        lines += ["", "Kit check passed: %s" % (", ".join(passed) or "none"),
                  "Kit check failed: %s" % (", ".join(failed) or "none"), "",
                  "Last lines of the check output:"] + _tail(output)
        if contract_summary:
            # Written by Factory from its own counts (proof.checker_summary): never captured output.
            lines += [""] + [str(x) for x in contract_summary]
        lines += ["", 'Reply with one JSON object: {"verdict": "approved" or "rejected", '
                      '"rubric_pass": [ids], "rubric_fail": [ids], "reasons": {id: short reason}}. '
                      'Every criterion goes in exactly one list. Give one short reason for each failed criterion in "reasons".']
        return "\n".join(lines) + "\n"

    # -- one round ---------------------------------------------------------

    def verdict(self, verdict, judged_by, passed, failed, sent_back, **extra):
        extra_fail = [x for x in failed]
        item = self.add("verdict", round=self.round, verdict=verdict, judged_by=judged_by,
                        rubric_pass=list(passed), rubric_fail=extra_fail,
                        sent_back=list(sent_back), **extra)
        if verdict == "rejected" and self.round != 0:
            self.rejected += 1
        self.last_sent_back = list(sent_back)
        return item

    @staticmethod
    def _exit_code(result):
        code = result.get("exit_code") if isinstance(result, dict) else None
        return code if isinstance(code, int) and not isinstance(code, bool) else None

    def _hash_paths(self):
        """(paths to hash, names that are missing). A glob is expanded; one with no match is missing."""
        return hash_paths(self.repo, self.owned, self.test_files)

    def _hash(self):
        """A hex hash of the owned and tested files, or None when it cannot be made (content_hash)."""
        return content_hash(self.repo, self.owned, self.test_files, self.hooks.files_hash)

    def _missing_note(self):
        _paths, missing = self._hash_paths()
        return ("The files could not be read to hash them, so nothing can be approved. %s"
                % ("Missing: " + ", ".join(missing) if missing else "Check that every owned and tested file can be read."))

    def _lock_mismatch(self):
        changed = []
        for path, sha in self.locks.items():
            try:
                now_sha = file_sha256(self.repo, path)
            except OSError:
                now_sha = None
            if now_sha != sha:
                changed.append(path)
        return changed

    def rule_test_wrong(self, path, reason):
        """Record the planner's approved ruling that a locked test is wrong."""
        if path not in self.locks:
            return False
        return self.add("deviation", failure_class="test-wrong", state="approved", path=path,
                        decided_by="planner", approved_by="planner", reason=reason,
                        rule="a locked test changes only by a planner ruling and a test-writer edit",
                        owner_told="no")

    def replace_lock(self, path):
        """Replace one lock. Needs: the current lock, a planner test-wrong approval after it,
        a finished test-writer edit of this exact path after that, and a changed file hash."""
        if path not in self.locks:
            return False
        found = dict(lockpolicy.replacements(
            self.history, self.node, {path: self.locks[path]},
            lambda p: file_sha256(self.repo, p)))
        if path not in found:
            return False
        self.locks[path] = found[path]
        self.add("test_lock", path=path, sha256=found[path])
        self.hooks.lock_test(path, found[path])
        return True

    def _lock_stop(self, violation):
        """Terminal stop: no owner decision, no more rounds."""
        record = dict(violation)
        kind = record.pop("kind")
        record.pop("node", None)
        self.add(kind, **record)
        self.stop = lockpolicy.STOP_REASON
        group = [self.node] + list(self.spec.get("dependents") or [])
        self.add("loop_stop", reason=self.stop, round=self.round, group=group)
        _BLOCKED.update(group)
        return self._end(self.stop, [])

    def _startup_lock_check(self):
        """Apply authorized replacements, then re-check. Returns a violation record or None."""
        if not self.lock_violation:
            for path, _now in lockpolicy.replacements(
                    self.history, self.node, self.locks, lambda p: file_sha256(self.repo, p)):
                self.replace_lock(path)
        self.locks, violation = lockpolicy.preflight(
            self.history, self.node, lambda p: file_sha256(self.repo, p))
        return violation

    def prepare_copy(self, moment):
        """Optional hook: bring the piece's copy up to the latest finished work and install the
        project's packages there. False (with self.stop set) when the piece must stop and ask."""
        fn = getattr(self.hooks, "prepare_copy", None)
        if not callable(fn):
            return True
        problem = fn(self.node, moment)
        if not problem:
            return True
        self.stop = problem.get("reason") or "copy_out_of_date"
        self.gate_question = problem.get("question")
        self.stop_why = problem.get("why")
        return False

    def play_round(self, failed_ids):
        if not self.prepare_copy(self.round + 1):
            return None  # no round is used: the copy is not ready, the piece asks the owner
        self.round += 1
        self.ran += 1
        self.window += 1
        before = self._hash()
        answer = self.call("builder", "builder", self.builder_prompt(failed_ids),
                           rejected_rounds=self.rejected)
        self.builder_session = answer.get("session")
        self.last_no_change = before is not None and self._hash() == before
        self.changed_any = self.changed_any or not self.last_no_change
        changed = self._lock_mismatch()
        if changed:
            self.lock_violation = lockpolicy.violation_record(
                self.node, changed[0], "the builder changed a locked test file")
            self.stop = lockpolicy.STOP_REASON
            # G1.14 keeps its rejected-with-LOCK line; no check, checker or later round follows
            raw_check = self.hooks.run_check(self.node, self.round)
            passed, failed, output = read_check(raw_check, list(self.criteria))
            self.add("check", round=self.round, passed=list(passed), failed=list(failed),
                     rubric_pass=list(passed), rubric_fail=list(failed),
                     exit_code=self._exit_code(raw_check), output_tail=_tail(output))
            self.verdict("rejected", "kit", passed, failed + ["LOCK"], [
                "A locked test file changed, which the builder may not do: %s" % ", ".join(changed)])
            return None
        if self.stop:
            self._abort_round("the time limit was reached during the build")
            return None
        self.strengthen_note = None
        while True:
            # the check, the contract gate and the checker; "again" after the test writer made the tests
            # stronger and they were locked again: the same round runs the check and the contracts again
            outcome = self._judge()
            if outcome != "again":
                return outcome

    def _not_factory(self):
        """Criteria checked by the owner or the AI explorer (Factory 5, build mode), not by the piece's tests."""
        kinds = self.spec.get("criteria_check") or {}
        return [c for c in self.criteria if kinds.get(c, "factory") != "factory"]

    def _settle_other_kinds(self, raw_check, passed, failed, output):
        """A goal the owner or the explorer checks is not failed by the kit check only because no test names it;
        a test that names it and fails still fails it."""
        others = self._not_factory()
        if not others:
            return passed, failed
        listed = isinstance(raw_check, dict) and ("passed" in raw_check or "failed" in raw_check)
        moved = []
        for cid in failed:
            if cid not in others:
                continue
            # a JUnit report lists every goal it does not pass as failed, also one no test names; the result lines
            # (the report's lines are in the output) say whether a test really named it
            if str(output or "").strip():
                named = names_any_criterion(output, [cid])
            else:
                named = listed and cid in set(raw_check.get("failed") or [])
            if not named:
                moved.append(cid)
        return passed + moved, [c for c in failed if c not in moved]

    def _judge(self):
        ids = list(self.criteria)
        raw_check = self.hooks.run_check(self.node, self.round)
        passed, failed, output = read_check(raw_check, ids)
        passed, failed = self._settle_other_kinds(raw_check, passed, failed, output)
        content_hash = self._hash()
        extra = {"after_strengthening": self.strengthened} if self.strengthen_note else {}
        self.add("check", round=self.round, passed=list(passed), failed=list(failed),
                 rubric_pass=list(passed), rubric_fail=list(failed),
                 exit_code=self._exit_code(raw_check), output_tail=_tail(output), **extra)
        sent = []
        if self.note:
            sent.append(self.note)
        if self.strengthen_note:
            sent.append(self.strengthen_note)
        changed = self._lock_mismatch()
        if changed:
            sent = ["A locked test file changed, which the builder may not do: %s" % ", ".join(changed)] + sent
            self.verdict("rejected", "kit", passed, failed + ["LOCK"], sent)
            return self._finish_round(passed, failed)
        code = self._exit_code(raw_check)
        if (failed and _report_unnamed(raw_check)) or (
                failed and (code == 0 or _real_results(output))
                and isinstance(raw_check, dict)
                and "passed" not in raw_check and "failed" not in raw_check
                and not names_any_criterion(output, ids)):
            lead = "The tests ran fine but" if code == 0 else "The tests ran but"
            self.verdict("rejected", "kit", [], list(ids), sent + _failing_lines(output) + [
                lead + " the tests do not name their criteria, so no result can be "
                "matched to a rule. Each test's name or first docstring line must contain its criterion id."]
                + _tail(output))
            self.stop = "tests_unnamed"
            self._finish_round([], list(ids))
            return None
        if failed:
            bad = _failing_lines(output)
            self.verdict("rejected", "kit", passed, failed,
                         sent + bad + [l for l in _tail(output) if l not in bad])
            return self._finish_round(passed, failed)
        if content_hash is None:
            self.verdict("rejected", "kit", [], list(ids), sent + [self._missing_note()])
            return self._finish_round([], ids)
        summary = None
        gate_fn = getattr(self.hooks, "contract_gate", None)
        if callable(gate_fn):
            # Factory runs every goal's approved contract itself before any checker sees the round.
            gate = gate_fn(self.node, self.round, content_hash)
            if isinstance(gate, dict):
                if not gate.get("ok"):
                    step = self.strengthen(gate) if weak_gate(gate) else None
                    if step == "again":
                        return "again"
                    g_pass = [c for c in ids if c in set(gate.get("passed") or [])]
                    g_fail = [c for c in ids if c not in g_pass]
                    if step == "stop":
                        # the tests are still too weak after the last strengthening round allowed, or the
                        # strengthening itself broke a rule: no builder round can fix that
                        self.verdict("rejected", "kit", g_pass, g_fail, sent + list(gate.get("sent_back") or [])
                                     + [self.stop_why or REASON_WORDS.get(self.stop, "")], gate=gate.get("gate"))
                        self._finish_round(g_pass, g_fail)
                        return None
                    self.verdict("rejected", "kit", g_pass, g_fail, sent + list(gate.get("sent_back") or []),
                                 gate=gate.get("gate"))
                    if gate.get("stop"):
                        self.stop = gate["stop"]
                        self.gate_question = gate.get("question")
                        self._finish_round(g_pass, g_fail)
                        return None
                    return self._finish_round(g_pass, g_fail)
                summary = gate.get("summary")
        reply = self._ask_checker(passed, failed, output, summary)
        if self.stop:
            self._abort_round("the time limit was reached during the check")
            return None
        if reply is None:
            self.verdict("rejected", "kit", [], ids, sent + ["The checker's reply could not be read."])
            self.stop = "no_verdict"
            return None
        said_pass = set(reply.get("rubric_pass") or [])
        said_fail = set(reply.get("rubric_fail") or [])
        v_pass = [c for c in ids if c in said_pass and c not in said_fail]
        v_fail = [c for c in ids if c not in v_pass]
        problems = []
        shared = False
        if reply.get("verdict") == "approved" and v_fail:
            problems.append("The checker said approved but did not pass: %s" % ", ".join(v_fail))
        checker_session = self.hooks_session(reply)
        if (self.builder_session is None or checker_session is None
                or checker_session == self.builder_session):
            problems.append("The checker was not shown to be separate from the builder, so it cannot approve.")
            self.add("deviation", round=self.round, failure_class="rule-override", state="rejected",
                     rule="the checker is a separate session from the builder",
                     expected="two different sessions",
                     actual="builder session %s, checker session %s" % (self.builder_session, checker_session),
                     decided_by="kit", reason="checker session is missing or equals the builder session",
                     owner_told="no", approved_by="none")
            shared = True
        after = self._hash()
        if after is None:
            problems.append(self._missing_note())
        elif after != content_hash:
            problems.append("The files changed while they were being checked.")
        if reply.get("verdict") == "approved" and not v_fail and not problems:
            self.verdict("approved", "checker", v_pass, [], [], content_hash=content_hash)
            self.stop = None
            return "approved"
        if not v_fail and reply.get("verdict") == "rejected":
            v_fail = list(ids)
            v_pass = []
        sent_back = sent + problems + ["Checker rejected: %s" % ", ".join(
            self._criterion_text(c) for c in v_fail)]
        reasons = reply.get("reasons")
        if isinstance(reasons, dict):
            for cid in v_fail:
                if reasons.get(cid):
                    sent_back.append("Reason %s: %s" % (cid, " ".join(str(reasons[cid]).split())[:300]))
        elif isinstance(reasons, list):
            for item in reasons[:5]:
                sent_back.append("Reason: %s" % " ".join(str(item).split())[:300])
        elif isinstance(reasons, str) and reasons.strip():
            sent_back.append("Reason: %s" % " ".join(reasons.split())[:300])
        if problems and not v_fail:
            v_fail = list(ids)
            v_pass = []
        self.verdict("rejected", "checker", v_pass, v_fail, sent_back)
        if shared:
            self.stop = "no_separate_checker"
            return None
        return self._finish_round(v_pass, v_fail)

    # -- weak tests: back to the test writer ---------------------------------

    stop_why = None

    def can_strengthen(self):
        """True when the piece's tests were written and locked by the test writer, so it can make them stronger."""
        return (self.spec.get("tests_by") == TEST_WRITER_ROLE and bool(self.test_files)
                and all(path in self.locks for path in self.test_files))

    def _breaks_min_percent(self):
        lib = _factorylib()
        ratio = getattr(lib, "BREAKS_MIN_RATIO", 0.8) if lib is not None else 0.8
        return int(round(ratio * 100))

    def strengthen_prompt(self, gate, goals, number):
        """What the test writer is sent: the surviving breaks (file, line, what changed) and each goal's contract.
        Written by Factory from its own counts; never the check's output."""
        details = gate.get("survivor_details") or {}
        lines = ["Piece: %s" % self.name,
                 "Make the tests stronger (strengthening round %d of %d)." % (number, self.strengthen_limit),
                 "Factory planted small bugs in this goal's files, one at a time, and ran the locked tests on "
                 "each. The tests still passed with these bugs in place, so they missed them:"]
        for goal in goals:
            for item in details.get(goal) or []:
                where = "%s line %s" % (item.get("file"), item.get("line")) if item.get("line") else item.get("file")
                change = item.get("change")
                lines.append("- %s: %s%s" % (where, item.get("what") or "a small change",
                                             " (%s)" % change if change else ""))
            counts = ((gate.get("goals") or {}).get(goal) or {}).get("counts") or {}
            valid = counts.get("breaks_caught", 0) + counts.get("breaks_survived", 0)
            if valid:
                lines.append("Goal %s: the tests caught %d of %d; at least %d percent must be caught."
                             % (goal, counts.get("breaks_caught", 0), valid, self._breaks_min_percent()))
        proofs = self.spec.get("criteria_proof") or {}
        for goal in goals:
            lines.append("- %s: %s" % (goal, self._criterion_text(goal)))
            if proofs.get(goal):
                lines.append("  Proof: %s" % proofs[goal])
            contract = (self.spec.get("criteria_contract") or {}).get(goal)
            if contract:
                lines.append("  Contract: %s" % contract)
        lines.append("Change only these test files, and no others:")
        lines += ["- %s" % path for path in self.test_files]
        lines.append("Do not change the code under test (%s) or any other file." % ", ".join(self.owned or ["none"]))
        lines += TEST_GUIDANCE_STRENGTHEN
        if self._web_goals(goals):
            lines.append(WEB_GUIDANCE)
        if self.spec.get("check_cmd"):
            lines.append("Factory runs the tests with this command: %s" % self.spec["check_cmd"])
        lines.append("Each test's name or first docstring line must contain its criterion id (%s)."
                     % ", ".join(self.criteria))
        lines.append("Factory then locks your tests again and runs the goal again.")
        return "\n".join(lines) + "\n"

    def _web_goals(self, goals=None):
        kinds = self.spec.get("criteria_kind") or {}
        return [g for g in (goals if goals is not None else list(self.criteria)) if kinds.get(g) == "web"]

    def _weak_question(self):
        lib = _factorylib()
        for text in ("%s stopped because its tests still miss too many of the small bugs Factory plants on purpose, "
                     "after the test writer made them stronger %d %s. Do you want to give it more tries, stop it, "
                     "or change what done means?" % (self.name, self.strengthened,
                                                     "time" if self.strengthened == 1 else "times"),
                     "%s stopped because its tests still miss too many of the small bugs Factory plants on purpose. "
                     "What should happen next?" % self.name):
            if len(text) <= 300 and (lib is None or not lib.plain_check(text)):
                return text
        return "This piece stopped because its tests are too weak. What should happen next?"

    def _strengthen_stop(self, reason, why, question=None):
        self.stop = reason
        self.stop_why = why
        self.gate_question = question
        return "stop"

    def strengthen(self, gate):
        """The tests let too many of Factory's breaks pass and nothing else failed. Only this loop (run by
        Factory's driver) starts this, from Factory's own gate result; a builder never can. For each round:
        the planner role's ruling that the tests are too weak goes on the record, the test writer gets the
        surviving breaks and the contract, the new tests are locked again (lock.py: ruling, then the writer's
        edit, then the new lock) and the round runs the check and the contracts again ("again"). None when
        the piece has no locked tests from the test writer (the old path: the verdict goes to the builder);
        "stop" when the limit is used up or a rule broke."""
        if not self.can_strengthen():
            return None
        goals = [g for g in gate.get("failed") or [] if g in (gate.get("weak_tests") or [])]
        plain_breaks = []
        for goal in goals:
            for item in (gate.get("survivor_details") or {}).get(goal) or []:
                plain_breaks.append("%s%s (%s)" % (item.get("file"), " line %s" % item["line"] if item.get("line")
                                                   else "", item.get("what") or "a small change"))
        while True:
            if self.strengthened >= self.strengthen_limit:
                return self._strengthen_stop(
                    "tests_too_weak",
                    "The tests still missed too many of Factory's planted breaks after %d strengthening round%s "
                    "by the test writer (the limit is %d)." % (self.strengthened, "" if self.strengthened == 1 else "s",
                                                              self.strengthen_limit),
                    self._weak_question())
            number = self.strengthened + 1
            reason = ("Factory planted small bugs in the code for %s and the locked tests missed too many of them "
                      "(%s), so the planner role rules the tests too weak and the test writer makes them stronger "
                      "(round %d of %d)." % (", ".join(goals), "; ".join(plain_breaks[:5]) or "see the goal result",
                                            number, self.strengthen_limit))
            for path in self.test_files:
                self.add("deviation", failure_class="test-wrong", state="approved", path=path, round=self.round,
                         decided_by="planner", approved_by="planner", reason=reason, gate=gate.get("gate"),
                         rule="a locked test changes only by a planner ruling and a test-writer edit",
                         expected="locked tests that catch at least %d percent of Factory's planted breaks"
                                  % self._breaks_min_percent(),
                         actual="the tests missed: %s" % ("; ".join(plain_breaks[:5]) or "too many breaks"),
                         owner_told="yes", strengthen_round=number)
            before = content_hash(self.repo, self.owned, [], self.hooks.files_hash)
            self.call(TEST_WRITER_ROLE, "strengthen", self.strengthen_prompt(gate, goals, number),
                      paths=list(self.test_files))
            self.strengthened = number
            record = {"round": self.round, "strengthen_round": number, "limit": self.strengthen_limit,
                      "goals": list(goals), "survivors": plain_breaks[:10], "gate": gate.get("gate"),
                      "decided_by": "factory", "actor": "kit"}
            if self.stop:  # the time limit was reached during the call
                self.add(STRENGTHEN_KIND, paths=[], result="stopped", plain=(
                    "%s: the test writer ran out of time while it made the tests stronger (round %d of %d)."
                    % (self.name, number, self.strengthen_limit)), **record)
                return self._strengthen_stop(self.stop, "The time limit was reached while the test writer made "
                                                        "the tests stronger.")
            if content_hash(self.repo, self.owned, [], self.hooks.files_hash) != before:
                self.add(STRENGTHEN_KIND, paths=[], result="refused", plain=(
                    "%s: the test writer changed the piece's own code while it made the tests stronger, which it "
                    "may not do (round %d of %d)." % (self.name, number, self.strengthen_limit)), **record)
                return self._strengthen_stop("writer_changed_code", "The test writer changed the piece's own code "
                                             "while it made the tests stronger.",
                                             "%s stopped because the test writer changed the piece's own code while "
                                             "it made the tests stronger. What should happen next?" % self.name)
            changed = []
            for path in self.test_files:
                try:
                    now = file_sha256(self.repo, path)
                except OSError:
                    now = None
                if now == self.locks.get(path):
                    continue
                if now is None or not self.replace_lock(path):
                    self.lock_violation = lockpolicy.violation_record(
                        self.node, path, "the test file is missing after the test writer made the tests stronger")
                    return self._strengthen_stop(lockpolicy.STOP_REASON, "A locked test file is missing.")
                changed.append(path)
            others = self._lock_mismatch()
            if others:  # the writer changed another locked file (a check file): never allowed
                self.lock_violation = lockpolicy.violation_record(
                    self.node, others[0], "the test writer changed a locked file that is not one of its test files")
                return self._strengthen_stop(lockpolicy.STOP_REASON, "The test writer changed a locked file that "
                                                                     "is not one of its test files.")
            if changed:
                plain = ("%s: Factory's planted breaks survived, so the test writer made the tests stronger (round %d "
                         "of %d); the new tests were locked again and the goal runs again." % (
                             self.name, number, self.strengthen_limit))
            else:
                plain = ("%s: Factory's planted breaks survived, and the test writer did not change the tests (round "
                         "%d of %d)." % (self.name, number, self.strengthen_limit))
            self.add(STRENGTHEN_KIND, paths=changed, result="locked again" if changed else "unchanged", plain=plain,
                     **record)
            if changed:
                self.strengthen_note = ("The test writer made the tests stronger after Factory's planted breaks "
                                        "survived; they are locked again. Make the code pass them.")
                return "again"

    def hooks_session(self, reply):
        return self._checker_session

    _checker_session = None

    def _ask_checker(self, passed, failed, output, contract_summary=None):
        prompt = self.checker_prompt(passed, failed, output, contract_summary)
        for attempt in (1, 2):
            answer = self.call("checker", "checker", prompt, rejected_rounds=self.rejected)
            self._checker_session = answer.get("session")
            if self.stop:
                return None
            reply = parse_verdict(answer.get("text"))
            if reply is not None:
                return reply
            prompt += "\nYour last reply had no readable verdict block. Reply with the JSON object only.\n"
        return None

    def _abort_round(self, why):
        self.verdict("rejected", "kit", [], list(self.criteria), [why])

    def _finish_round(self, passed, failed):
        for cid in self.criteria:
            if cid in failed:
                self.fails[cid] = self.fails.get(cid, 0) + 1
        self._progress(len([c for c in passed if c in self.criteria]))
        return "rejected"

    # -- stop rules, diagnosis, decisions ---------------------------------

    def stop_rule(self):
        if self.stop:
            return self.stop
        if self.window >= self.allowed:
            return "round_limit"
        if self.np_limit and self.no_progress >= self.np_limit:
            return "no_progress"
        return None

    def diagnose(self):
        """Outside help before the next builder when a criterion has failed twice (G1.13)."""
        stuck = [c for c, n in self.fails.items() if n >= 2 and c in self.criteria]
        self.note = None
        if not stuck:
            return True
        if self.spec.get("outside_help") is False:
            return True  # Factory 5, build mode: no outside diagnosis unless the owner turns outside reviews on
        company = self.spec.get("checker_company")
        if not company or company == self.spec.get("builder_company"):
            self.stop = "no_outside_help"
            return False
        text = ("Piece: %s\nThese criteria failed in two rounds:\n%s\n\nLast sent back:\n%s\n\n"
                "Say what is wrong and what to try. Begin with: Outside diagnosis:\n" % (
                    self.name, "\n".join("- %s: %s" % (c, self._criterion_text(c)) for c in stuck),
                    "\n".join(self.last_sent_back)))
        self._research(stuck)
        if self.stop:
            return False
        if self.research_notes:
            text += "\n" + self.research_notes + "\n"
        try:
            answer = self.call("stuck-diagnosis", "diagnosis", text, company=company)
        except Exception:
            self.stop = "no_outside_help"
            return False
        if self.stop:
            return False
        if answer.get("company") in (None, self.spec.get("builder_company")):
            self.stop = "no_outside_help"
            return False
        note = str(answer.get("text") or "").strip()
        if not note:
            self.stop = "no_outside_help"
            return False
        self.note = note if note.startswith("Outside diagnosis") else "Outside diagnosis: " + note
        return True

    research_notes = None

    def _research(self, stuck):
        """Before the outside diagnosis, once per newly stuck goal: research on the plain failure reason
        (research.py, only when the settings turn it on). Only the quoted notes are kept, never web pages."""
        done = getattr(self, "_researched", set())
        if set(stuck) <= done:
            return
        self._researched = done | set(stuck)
        try:
            import research
            started = time.monotonic()
            result = research.stuck_research(self.spec, [self._criterion_text(c) for c in stuck],
                                             self._plain_reasons())
            self.spent += time.monotonic() - started
        except Exception:
            return
        if self.spent > self.limit_s:
            self.stop = "time_limit"
        if isinstance(result, dict) and result.get("notes"):
            self.research_notes = result["notes"]

    def _plain_reasons(self):
        """Plain failure reasons from what was sent back last, most specific first (no test output)."""
        found = []
        for item in self.last_sent_back:
            match = _REASON_RE.match(str(item).strip())
            if match:
                found.append(match.group(1))
        for item in reversed(self.last_sent_back):
            match = _ERROR_LINE_RE.match(str(item))
            if match:
                found.append("the tests fail with this message: %s" % match.group(2))
        return found

    @staticmethod
    def _sentence(text, limit=WHY_LIMIT):
        """One short sentence: spaces joined, cut to `limit` characters, ending with one period."""
        text = " ".join(str(text or "").split()).strip()
        if len(text) > limit:
            text = text[:limit - 3].rstrip() + "..."
        text = text.rstrip(" .")
        return text + "." if text else ""

    def last_try_problem(self, reason):
        """(technical sentence, plain sentence) about what went wrong in the last try, or (None, None)."""
        if reason not in VAGUE_REASONS:
            return None, None
        if self.last_no_change and not self.changed_any:
            runner = self.spec.get("builder_runner") or "<runner of the maker role>"
            return NO_CHANGE_TEXT % runner, NO_CHANGE_PLAIN
        verdicts = [r for r in self.history if isinstance(r, dict) and r.get("kind") == "verdict"
                    and r.get("node") == self.node and r.get("round")]
        if not verdicts:
            return None, None
        sent = verdicts[-1].get("sent_back") or []
        sent = [sent] if isinstance(sent, str) else [str(x) for x in sent if x]
        for item in sent:
            match = _REASON_RE.match(item.strip())
            if match:
                text = "The checker said: %s" % match.group(1)
                return text, text
        if any(item.strip() in ("NO TESTS RAN", "Ran 0 tests in 0.000s") or item.strip().startswith("Ran 0 tests")
               for item in sent):
            return NO_TESTS_TEXT, NO_TESTS_TEXT
        for item in reversed(sent):
            match = _ERROR_LINE_RE.match(item)
            if match:
                return ("The tests failed with %s: %s" % (match.group(1), match.group(2)),
                        "The tests failed with this message: %s" % match.group(2))
        for item in sent:
            text = item.strip()
            if (text[:1].isupper() and text.endswith(".") and not text.startswith(("Checker rejected", "FAIL", "ERROR"))
                    and "Traceback" not in text):
                return text, text
        return None, None

    def why_text(self, reason):
        """The technical sentence for the stop record and the driver's message (redacted, short)."""
        tech, _plain = self.last_try_problem(reason)
        if not tech:
            return None
        return self._sentence(_redact(tech))

    def question(self, reason, failed_ids):
        lib = _factorylib()

        def plain(text):
            return len(text) <= 300 and (lib is None or not lib.plain_check(text))

        own = getattr(self, "gate_question", None)
        if reason in ("call_limit", "contract_not_approved") and own:
            return own
        if reason in OWN_QUESTION_REASONS and own and plain(own):
            return own
        why = REASON_WORDS.get(reason, "it hit a stop rule")

        def rules(texts):
            return "; ".join(t for t in (" ".join(str(x).split()).rstrip(" .") for x in texts) if t)

        plain_names = self.spec.get("plain_criteria") or {}
        shown = failed_ids[:3]
        options = []
        _tech, wrong = self.last_try_problem(reason)
        if wrong:
            options.append("What went wrong in the last try: %s" % self._sentence(_redact(wrong), 160))
        if shown:
            options.append("These rules still fail: %s." % rules(self._criterion_text(c) for c in shown))
            if plain_names:
                options.append("These rules still fail: %s." % rules(plain_names.get(c) or c for c in shown))
            options.append("%d of its rules still fail." % len(failed_ids) if len(failed_ids) > 1
                           else "One of its rules still fails.")
        options.append("")
        head = "%s stopped because %s." % (self.name, why)
        for middle in options:
            for tail in ("Do you want to give it more tries, stop it, or change what done means?",
                         "What should happen next?"):
                text = " ".join(part for part in (head, middle, tail) if part)
                if plain(text):
                    return text
        return "This piece stopped and needs your decision."

    def decide(self, reason, failed_ids):
        group = [self.node] + list(self.spec.get("dependents") or [])
        why = self.why_text(reason) or (self._sentence(_redact(getattr(self, "stop_why", None)))
                                        if reason in OWN_QUESTION_REASONS and getattr(self, "stop_why", None)
                                        else None)
        self.add("loop_stop", reason=reason, round=self.round, group=group, **({"why": why} if why else {}))
        _BLOCKED.update(group)
        decision = self.hooks.open_decision(self.question(reason, failed_ids))
        if isinstance(decision, dict):
            if decision.get("more_rounds"):
                try:
                    extra = max(1, int(decision["more_rounds"]))
                except (TypeError, ValueError):
                    extra = 1
                self._answered("more_rounds", "the owner asked for %d more rounds" % extra, extra)
                self.strengthened = 0  # the owner's answer gives the strengthening rounds back too
                return self._resume(group, extra)
            if isinstance(decision.get("change_criterion"), dict):
                for cid, text in decision["change_criterion"].items():
                    self.criteria[cid] = text
                    self.fails[cid] = 0
                self._answered("rule_changed", "the owner changed a criterion")
                self.strengthened = 0
                return self._resume(group, 1)
        return False

    def _answered(self, kind, reason, extra=1):
        self.add("deviation", failure_class=kind, state="sent_back", next_round=self.round + 1,
                 more_rounds=extra,
                 rule="a stopped piece waits for the owner", expected="an owner decision",
                 actual=reason, decided_by="owner", reason=reason, owner_told="yes",
                 approved_by="owner")

    def _resume(self, group, extra):
        base = self.window if self.window else int(self.spec.get("max_rounds", 5))
        self.allowed = base + extra
        self.no_progress = 0
        self.spent = 0.0
        self.stop = None
        for piece in group:
            _BLOCKED.discard(piece)
        return True

    # -- tests first -------------------------------------------------------

    def tests_first(self):
        role = self.spec.get("tests_by")
        if not role:
            return True
        todo = [path for path in self.test_files if path not in self.locks]
        if self.test_files:
            if not todo:
                return True
        elif any(p not in (self.spec.get("check_files") or []) for p in self.locks) or self.resumed:
            return True
        proofs = self.spec.get("criteria_proof") or {}
        lines = ["Piece: %s" % self.name]
        if self.spec.get("purpose"):
            lines.append("Purpose: %s" % str(self.spec["purpose"])[:300])
        lines.append("Write the tests for these criteria first:")
        for c, t in self.criteria.items():
            lines.append("- %s: %s" % (c, t))
            if proofs.get(c):
                lines.append("  Proof: %s" % proofs[c])
            contract = (self.spec.get("criteria_contract") or {}).get(c)
            kind = (self.spec.get("criteria_check") or {}).get(c, "factory")
            if kind != "factory":
                lines.append("  " + OTHER_KIND_NOTE[kind])
            elif contract and self.spec.get("mode") == "build":
                lines.append("  Contract (Factory runs this check itself): %s" % contract)
            elif contract:
                lines.append("  Contract (Factory runs this check itself and breaks the code on purpose to see "
                             "that the tests notice): %s" % contract)
        locked = [path for path in self.test_files if path in self.locks]
        if self.test_files and locked:
            lines.append("These test files are locked already; do not change them:")
            lines += ["- %s" % path for path in locked]
            lines.append("Write the new tests in exactly these files, and no others:")
            lines += ["- %s" % path for path in todo]
        elif self.test_files:
            lines.append("Write the tests in exactly these files, and no others:")
            lines += ["- %s" % path for path in self.test_files]
        for task in self.spec.get("explorer_tests") or []:
            # a problem Factory's explorer found using the app, which the owner accepted as a new test (explore.py)
            if isinstance(task, dict) and task.get("path") in todo:
                lines.append("The owner accepted this problem as a new test: %s" % str(task.get("task"))[:1500])
        if self.owned:
            lines.append("The builder will write the code for this piece in these files, and only these:")
            lines += ["- %s" % path for path in self.owned]
            lines.append("Import the code under test from these files, using the names the Proof text gives. "
                         "Do not invent another module or file name, because the builder may change only "
                         "the files listed here.")
        if self.spec.get("check_cmd"):
            lines.append("Factory runs the tests with this command, so write them so that it finds and runs "
                         "every one of them: %s" % self.spec["check_cmd"])
        lines.append("Each test's name or first docstring line must contain its criterion id "
                     "(%s), so results can be matched to criteria." % ", ".join(self.criteria))
        if self.spec.get("mode") == "build" and not self.spec.get("breaks_on"):
            lines.append(TEST_GUIDANCE_BUILD)
        else:
            lines.append(TEST_GUIDANCE[0] % self._breaks_min_percent())
        lines += TEST_GUIDANCE[1:]
        if self._web_goals():
            lines.append(WEB_GUIDANCE)
        lines.append("Do not write the build.")
        text = "\n".join(lines) + "\n"
        self.call(role, "tests", text, paths=list(self.test_files))
        if self.stop:
            return False
        raw_check = self.hooks.run_check(self.node, 0)
        passed, failed, _out = read_check(raw_check, list(self.criteria))
        self.add("check", round=0, baseline=True, passed=list(passed), failed=list(failed),
                 rubric_pass=list(passed), rubric_fail=list(failed),
                 exit_code=self._exit_code(raw_check), output_tail=_tail(_out))
        named_ids = [c for c in self.criteria if c not in self._not_factory()]
        if named_ids and (_report_unnamed(raw_check) or (
                isinstance(raw_check, dict) and "passed" not in raw_check and "failed" not in raw_check
                and _unnamed(_out, named_ids))):
            self.verdict("rejected", "kit", [], list(self.criteria), [
                "The tests ran but the tests do not name their criteria, so no result can be "
                "matched to a rule. Each test's name or first docstring line must contain its criterion id."])
            self.stop = "tests_unnamed"
            self.baseline_failed = list(self.criteria)
            return False
        for path in todo:
            try:
                sha = file_sha256(self.repo, path)
            except OSError:
                self.add("deviation", failure_class="test-wrong", state="stopped",
                         rule="the tests are written before the build",
                         expected="the test file %s exists" % path,
                         actual="the test file was not written",
                         decided_by="kit", reason="the test file %s was not written" % path,
                         owner_told="no", approved_by="none")
                self.stop = "no_test_file"
                return False
            self.locks[path] = sha
            self.add("test_lock", path=path, sha256=sha)
            self.hooks.lock_test(path, sha)
        return True

    def lock_check_files(self):
        """Lock the project files the goals' checks and confirmations run (spec "check_files"), with the
        tests, before any builder runs: a builder that changes one stops the piece (red team 3, item 6)."""
        for path in self.spec.get("check_files") or []:
            if path in self.locks:
                continue
            try:
                sha = file_sha256(self.repo, path)
            except OSError:
                continue  # not in this copy: the contract run says so when it needs it
            self.locks[path] = sha
            self.add("test_lock", path=path, sha256=sha)
            self.hooks.lock_test(path, sha)

    # -- main --------------------------------------------------------------

    def _contract_wait(self, question):
        """The contracts are not approved (or changed): no agent runs and no stop is written, so the
        piece starts again by itself once the owner approves them. The driver asks the owner."""
        result = {"records": self.records, "rounds": self.round, "piece_state": "waiting",
                  "contract_block": question}
        return result

    def run(self):
        self.hooks.now()  # the piece's own start; calls are timed one by one
        block_fn = getattr(self.hooks, "contract_block", None)
        found = block_fn(self.node) if callable(block_fn) else None
        if found:
            return self._contract_wait(found.get("question") if isinstance(found, dict) else str(found))
        violation = self._startup_lock_check()
        if violation:
            return self._lock_stop(violation)
        self.lock_violation = None
        self.lock_check_files()
        if self.pending_stop == lockpolicy.STOP_REASON:
            self.pending_stop = None  # the lock was lawfully replaced; nothing to ask the owner
        if self.pending_stop:
            reason = self.pending_stop
            shown = [c for c in self.last_fail if c in self.criteria]
            self.pending_stop = None
            if not self.decide(reason, shown):
                return self._end(reason, shown)
        while not self.prepare_copy("start"):
            # the copy must hold the latest finished work and the installed packages before any
            # agent or test runs in it (before the tests-first baseline)
            reason = self.stop
            if not self.decide(reason, []):
                return self._end(reason, [])
        while not self.tests_first():
            reason = self.stop
            shown = list(getattr(self, "baseline_failed", []))
            if not self.decide(reason, shown):
                return self._end(reason, shown)
        self.design_brief = self._design_brief()
        failed_ids = list(self.criteria)
        while True:
            reason = self.stop_rule()
            if reason is None and not self.diagnose():
                reason = self.stop
            if reason is None:
                outcome = self.play_round(failed_ids)
                if self.stop == lockpolicy.STOP_REASON and self.lock_violation:
                    return self._lock_stop(self.lock_violation)
                if self.stop == "contract_not_approved":
                    return self._contract_wait(getattr(self, "gate_question", None))
                if outcome == "approved":
                    self._design_review()
                    return self._end(None, [])
                latest = [r for r in self.records if r["kind"] == "verdict"]
                failed_ids = [c for c in (latest[-1]["rubric_fail"] if latest else [])
                              if c in self.criteria] or list(self.criteria)
                continue
            if not self.decide(reason, failed_ids):
                return self._end(reason, failed_ids)
            failed_ids = [c for c in failed_ids if c in self.criteria] or list(self.criteria)

    def _design_brief(self):
        """Optional hook (design.py): for a web piece, the designer's brief before the first builder round. Every
        builder prompt of the piece carries it. None for any other piece."""
        fn = getattr(self.hooks, "design_brief", None)
        text = fn(self.node) if callable(fn) else None
        return text if isinstance(text, str) and text.strip() else None

    def _design_review(self):
        """Optional hook (design.py): after the goals passed, screenshots of the real app and the design reviewer's
        findings go on the record. It is never a pass or a fail: nothing it says, and nothing that goes wrong in it,
        changes the approved verdict already recorded."""
        fn = getattr(self.hooks, "design_review", None)
        if not callable(fn):
            return
        try:
            fn(self.node, self.round)
        except Exception:  # noqa: BLE001  a design review can never change a goal result
            pass

    def _end(self, reason, failed_ids):
        result = {"records": self.records, "rounds": self.round,
                  "piece_state": "stopped" if reason else "approved"}
        if reason:
            result["loop_stop"] = reason
        else:
            for piece in [self.node] + list(self.spec.get("dependents") or []):
                _BLOCKED.discard(piece)
        return result


def weak_gate(gate):
    """True when every goal the contract gate failed, failed only because its tests missed too many breaks."""
    failed = [g for g in gate.get("failed") or []]
    weak = set(gate.get("weak_tests") or [])
    return bool(failed) and not gate.get("stop") and all(g in weak for g in failed)


def _whole(value, default):
    """A whole number of 0 or more from the settings, else the default."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def _factorylib():
    try:
        if SCRIPT_DIR not in sys.path:
            sys.path.insert(0, SCRIPT_DIR)
        import factorylib
        return factorylib
    except Exception:
        return None


def _redact(text):
    lib = _factorylib()
    return lib.redact(text) if lib is not None else text


def run_piece(spec, hooks):
    """Run the goal loop for one piece; returns {"records", "piece_state", "loop_stop"?}."""
    return _Loop(spec, hooks).run()


# ---------------------------------------------------------------------------
# factory reopen <piece> --reason "..."  (G1.15)
# ---------------------------------------------------------------------------

def _lib():
    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    import factorylib
    return factorylib


class _QuietParser(argparse.ArgumentParser):
    def error(self, message):  # no usage text; main() says it in one plain line
        raise ValueError(message)


def _piece_state(build_dir, piece):
    """(state, top round, seen a verdict) from the trace: approved, rejected, stopped, reopened.

    A piece whose launch failed before any round counts as seen: it is stopped and can be reopened."""
    state, top, seen, stop_round, later_work = None, 0, False, None, False
    with open(str(Path(build_dir) / "trace.jsonl"), encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(line, dict) or line.get("node") != piece:
                continue
            kind = line.get("kind")
            if kind == "verdict" and isinstance(line.get("round"), int):
                seen = True
                top = max(top, line["round"])
                if line.get("verdict") == "approved":
                    state = "approved"
                elif state == "stopped" and not later_work:
                    pass  # the verdict of the round that stopped: still stopped
                else:
                    state = "rejected"
            elif kind in ("agent_call", "check") and state == "stopped":
                if isinstance(line.get("round"), int) and line["round"] > (stop_round or 0):
                    later_work = True
            elif kind == "loop_stop":
                later_work = False
                state = "stopped"
                stop_round = line.get("round") if isinstance(line.get("round"), int) else None
                if line.get("reason") == "launch_failed":
                    seen = True  # stopped before its first try: nothing ran, but it waits for the owner
            elif kind == "deviation":
                if isinstance(line.get("next_round"), int):
                    top = max(top, line["next_round"] - 1)
                if line.get("failure_class") == "reopened":
                    state = "reopened"
                elif line.get("failure_class") in ("more_rounds", "rule_changed"):
                    state = "rejected"
                    stop_round = None
    return state, top, seen


def main(argv=None):
    lib = _lib()
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _QuietParser(prog="factory reopen", add_help=False, allow_abbrev=False)
    parser.add_argument("piece", nargs="?")
    parser.add_argument("--reason")
    parser.add_argument("--build")
    try:
        args, extra = parser.parse_known_args(argv)
    except ValueError:
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: reopen: could not read the arguments "
                               "(use: factory reopen <piece> --reason \"why\")", "invalid arguments")
    if extra or not args.piece:
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: reopen needs a piece and a reason "
                               "(use: factory reopen <piece> --reason \"why\")", "invalid arguments")
    if not args.reason or not args.reason.strip():
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: reopen needs a reason; pass --reason \"why\"",
                               "no reason given")
    build = lib.select_build(args.build)
    state, top, seen = _piece_state(build.dir, args.piece)
    if not seen:
        raise lib.FactoryError(lib.EXIT.MISSING, "factory: reopen: piece %s has no finished rounds in this build"
                               % args.piece, "piece not found")
    if state == "reopened":
        raise lib.FactoryError(lib.EXIT.NO, "factory: reopen: piece %s is already open again" % args.piece,
                               "piece already reopened")
    if state not in ("approved", "stopped"):
        raise lib.FactoryError(lib.EXIT.NO, "factory: reopen: piece %s is still in progress; only a finished "
                               "or stopped piece can be opened again" % args.piece, "piece not finished")
    reason = args.reason.strip()
    lib.append(build.dir, {"kind": "deviation", "node": args.piece, "failure_class": "reopened",
                           "reason": reason, "next_round": top + 1, "state": "sent_back",
                           "rule": "a finished piece stays finished",
                           "expected": "no more rounds on a %s piece" % state,
                           "actual": "opened again: %s" % reason, "decided_by": "owner",
                           "owner_told": "yes", "approved_by": "owner"})
    print("factory: %s is open again; its next round is %d." % (args.piece, top + 1))
    return lib.EXIT.OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # FactoryError carries its own line and code
        line = getattr(exc, "line", None)
        sys.stderr.write((line() if callable(line) else "factory: %s" % exc) + "\n")
        sys.exit(getattr(exc, "code", 1))
