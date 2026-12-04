#!/usr/bin/env python3
"""The contract gate (Factory v3, SPEC sections 6 and 7): Factory checks every goal a piece owns itself.

After a piece's round passes its own check, the engine calls run_gate(). For each goal the piece owns
it runs the goal's owner-approved contract in clean runs (runner.run_contract): the normal run
(judge.repeats times), Factory's own breaks in the piece's files (mutate), the outside services giving
a wrong answer and being unavailable (gateway), and one harmless control change, in an order shuffled
by a seed from the gate's run id. Then it decides one result per goal and writes it on the record:

    Its check passed      every normal run passed, every fault run did what the contract asks, the
                          harmless change passed, and (when the contract asks for breaks) the check
                          caught enough of them (the "Caught Factory's code changes" badge).
    Failed                a normal run failed, or a fault run did the opposite of the contract (a
                          break survived often enough to miss the badge, the check still passed with a
                          wrong or missing service, or the harmless change failed).
    Couldn't tell         anything else: trouble on this computer or at the service, too few breaks
                          that could be judged, a time limit.
    Not checked for real  the owner waived the goal with a reason (`factory contracts waive`).

A piece may be approved and merged only when every goal it owns passed or was waived by the owner.

Interface for the engine:
    block_reason(build_dir, folder, goals, settings, plain_name=None) -> None or {"reason", "question"}
    run_gate(ctx) -> {"ok", "stop", "question", "goals", "passed", "failed", "sent_back", "summary", ...}
    candidate_commit(worktree, install_output=None) -> (commit, tree)
    proof_problem(build_dir, node, goals, content_hash, folder, tree) -> None or a plain reason (the merge guard)
    goal_board(build_dir, repo=None) -> the board's goal rows and build summary

Record lines written here (SPEC 7): `contract_run` (one per run, with node and gate) and `goal_result`
(one per goal per gate). Python 3.9, standard library only. Nothing here deletes a file the owner made.
"""

import hashlib
import json
import os
import random
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402
import contracts as contracts_mod  # noqa: E402

RESULTS = ("passed", "failed", "couldnt_tell", "not_checked")
RESULT_PLAIN = {"passed": "Its check passed", "failed": "Failed", "couldnt_tell": "Couldn't tell",
                "not_checked": "Not checked for real", "not_run": "Not run yet",
                # Factory 5: a goal checked by the owner or the AI explorer, built and waiting for the owner
                "waiting": "Waiting for you"}
BADGE_SERVICE = "Used the real service"
BADGE_BREAKS = "Caught Factory's code changes"
# Records written before this name say "Tests catch breaks"; the board still reads that old name.
BADGE_SANDBOX = "Not sandboxed"
BADGE_SANDBOXED = "Sandboxed (macOS)"
RESULT_KIND = "goal_result"
RUN_KIND = "contract_run"
GATEWAY_DIR = "gateway"
OPERATOR_PLAIN = {
    "comparison": "a comparison turned around", "boolean": "true and false swapped",
    "logic": "an and swapped with an or", "arithmetic": "a plus, minus, times or divide swapped",
    "number": "a number changed", "negate-if": "a condition turned around",
    "delete-line": "a line removed", "control": "a harmless line that does nothing added", "custom": "a change by hand",
    "return-value": "an empty value returned", "string": "a piece of text changed",
    "regex": "a text pattern changed", "chain-call": "one call in a chain removed",
    "argument-swap": "two arguments swapped", "index": "an index moved by one", "slice": "a slice bound moved",
}
TOO_SMALL = ("the code for this goal is too small for Factory to test the check: add the goal's other files to "
             "subject.files, or waive the break check for this goal with a reason")
WHAT_PLAIN = {"normal": "normal run", "break": "break", "wrong_reply": "wrong answer from a service",
              "unavailable": "service unavailable", "control": "harmless change"}
RUNNER_MODE = {"normal": "normal", "break": "code_break", "wrong_reply": "wrong_reply",
               "unavailable": "unavailable", "control": "unrelated"}
# Test cases that are not tests: a test file that could not even be loaded. A crash there means the
# break was stillborn (the code never reached a test), never that the check noticed it.
_STILLBORN_NAMES = ("unittest.loader._FailedTest", "unittest.loader.ModuleImportFailure")
_STILLBORN_MESSAGES = ("collection failure", "importerror while importing test module",
                       "error while importing test module")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._/ -]")


class GateProblem(Exception):
    """The gate could not even start for a piece (no commit could be made)."""


def _sched():
    return contracts_mod._sched()


def _now():
    try:
        return lib.now()
    except lib.FactoryError:
        return time.strftime(lib.TS_FORMAT, time.gmtime())


def _safe(text, limit=80):
    """File names and similar for a prompt: plain characters only, short."""
    return _SAFE_NAME.sub("?", str(text or ""))[:limit]


# ---------------------------------------------------------------------------
# approvals: may this piece run at all?
# ---------------------------------------------------------------------------

def _waivers(build_dir):
    """{goal: {"reason", "ts"}} for goals whose latest owner decision is a waiver."""
    latest = {}
    for line in contracts_mod.approval_lines(build_dir):
        decision = line.get("decision")
        for goal in (line.get("contracts") or {}):
            if decision in ("approved", "waived"):
                latest[goal] = {"decision": decision, "reason": line.get("reason"), "ts": line.get("ts")}
    return {g: v for g, v in latest.items() if v["decision"] == "waived"}


def _service_limit(line, name):
    """The limit an approval line set for one service, or None. Only the per-service limits written with the
    approved contract hashes count (red team 3, item 11); older lines without them set none."""
    per = line.get("service_limits") if isinstance(line.get("service_limits"), dict) else {}
    value = per.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def approved_call_limits(build_dir, services, folder):
    """{service: calls} for every service, or None when one has no limit that counts.

    A limit counts only from the owner's CURRENT approval of a contract that declares that service: the
    newest decision for that goal is that approval, the goal's contract is still the one approved (same
    hash), and the approval set a limit for that service. Among several such, the newest approval wins."""
    try:
        items = contracts_mod.contract_list(contracts_mod.load_contracts(folder))
    except contracts_mod.Problem:
        return None
    lines = contracts_mod.approval_lines(build_dir)
    newest = {}
    for index, line in enumerate(lines):
        if line.get("decision") in ("approved", "waived"):
            for goal in (line.get("contracts") or {}):
                newest[goal] = index
    out = {}
    for name in services:
        best = None
        for goal, index in newest.items():
            line = lines[index]
            contract = contracts_mod.find_contract(items, goal)
            if line.get("decision") != "approved" or contract is None or name not in _services_of(contract):
                continue
            if (line.get("contracts") or {}).get(goal) != contracts_mod.contract_hash(contract):
                continue
            value = _service_limit(line, name)
            if value is not None and (best is None or index > best[0]):
                best = (index, value)
        if best is None:
            return None
        out[name] = best[1]
    return out


def goal_states(build_dir, folder, goals):
    """{goal: {"state", "contract", "reason"}} for each goal.

    state: approved, not_approved, changed (edited after the owner's yes), waived, no_contract, or
    no_file (the plan folder has no readable CONTRACTS.json)."""
    waived = _waivers(build_dir)
    try:
        items = contracts_mod.contract_list(contracts_mod.load_contracts(folder))
        file_ok = True
    except contracts_mod.Problem:
        items, file_ok = [], False
    states = contracts_mod.approval_state(build_dir, items) if items else {}
    out = {}
    for goal in goals:
        contract = contracts_mod.find_contract(items, goal)
        if goal in waived and (contract is None or states.get(goal, {}).get("state") == "waived"):
            out[goal] = {"state": "waived", "contract": contract, "reason": waived[goal].get("reason")}
        elif not file_ok:
            out[goal] = {"state": "no_file", "contract": None, "reason": None}
        elif contract is None:
            out[goal] = {"state": "no_contract", "contract": None, "reason": None}
        else:
            item = states.get(goal) or {}
            out[goal] = {"state": item.get("state", "not_approved"), "contract": contract,
                         "reason": item.get("reason"), "hash": item.get("current_hash")}
    return out


def _subject_files(contract):
    """subject.files of a contract (the files that make this goal work), or None when it names none."""
    subject = contract.get("subject") if isinstance(contract, dict) else None
    files = subject.get("files") if isinstance(subject, dict) else None
    if not isinstance(files, list) or not files:
        return None
    return [f for f in files if isinstance(f, str) and f]


def _services_of(contract):
    subject = contract.get("subject") if isinstance(contract, dict) else None
    names = subject.get("services") if isinstance(subject, dict) else None
    return [n for n in names if isinstance(n, str) and n] if isinstance(names, list) else []


def block_reason(build_dir, folder, goals, settings, plain_name=None):
    """Why a piece may not start, or None. {"reason": technical words with ids, "question": plain}."""
    name = plain_name or "This piece"
    states = goal_states(build_dir, folder, goals)
    problems, kinds = [], set()
    for goal in goals:
        state = states[goal]["state"]
        if state in ("approved", "waived"):
            continue
        kinds.add(state)
        problems.append({
            "no_file": "%s: the plan folder has no readable CONTRACTS.json. Write CONTRACTS.json for every "
                       "goal; see factory contracts help" % goal,
            "no_contract": "%s: CONTRACTS.json has no contract for this goal" % goal,
            "not_approved": "%s: the contract is not approved by the owner yet" % goal,
            "changed": "%s: the contract changed after the owner approved it" % goal,
        }.get(state, "%s: the contract is not approved" % goal))
    if not problems:
        services = []
        declared = gateway_services(settings)
        for goal in goals:
            if states[goal]["state"] != "approved":
                continue
            unlocked = (contracts_mod.lock_problems(states[goal]["contract"])
                        if contracts_mod.lock_needed(states[goal]["contract"], lib.factory_mode(settings)) else [])
            if unlocked:  # red team 4, item 3: never run a check whose files Factory cannot lock
                problems.extend(unlocked)
                kinds.add("unlocked")
            for service in _services_of(states[goal]["contract"]):
                if service not in declared:
                    problems.append("%s: the contract uses the service %s, which factory.json does not declare "
                                    "under services" % (goal, service))
                    kinds.add("service")
                elif service not in services:
                    services.append(service)
        if services and not problems and approved_call_limits(build_dir, services, folder) is None:
            problems.append("the contracts use outside services (%s) but the owner's approval sets no call "
                            "limit. Approve again with --call-limit N" % ", ".join(services))
            kinds.add("limit")
    if not problems:
        return None
    if "changed" in kinds:
        question = ("%s cannot start because one of its checks changed after you approved it. Read it again, "
                    "then approve it if it is right." % name)
    elif kinds & {"no_file", "no_contract"}:
        question = ("%s cannot start because the plan has no contract for one of its goals. Write one for "
                    "every goal, then approve it." % name)
    elif "limit" in kinds:
        question = ("%s cannot start because you have not set a limit on real calls to outside services. "
                    "Approve the contracts again with a limit." % name)
    elif "unlocked" in kinds:
        question = ("%s cannot start because one of its checks runs files that are not named in its contract, "
                    "so they cannot be locked. Name them in the contract, then approve it again." % name)
    elif "service" in kinds:
        question = ("%s cannot start because its checks use an outside service the settings do not name. "
                    "Add it to the settings, or change the checks." % name)
    else:
        question = ("%s cannot start because its checks are not approved yet. Read them, then approve them "
                    "if they say the right thing." % name)
    if len(question) > 300 or lib.plain_check(question):
        question = "This piece cannot start because its checks are not approved. Read them, then approve them."
    return {"reason": "; ".join(problems), "question": question, "states": {g: s["state"] for g, s in states.items()}}


def gateway_services(settings):
    services = settings.get("services") if isinstance(settings, dict) else None
    return services if isinstance(services, dict) else {}


# ---------------------------------------------------------------------------
# the candidate: the piece's files exactly as they are, as a commit nobody's branch points at
# ---------------------------------------------------------------------------

_JUNK = (":(exclude)**/__pycache__/**", ":(exclude)**/*.pyc", ":(exclude)**/.DS_Store",
         ":(exclude).factory-break-copy")


def candidate_commit(worktree, install_output=None):
    """(commit, tree) holding every file of the work copy as it is now, on top of its HEAD.

    `install_output`: what the project's install step added that git does not track (node_modules/, ...).
    It is left out, so the tested tree holds only the piece's work, exactly what a merge can take (red team
    4, item 1); every contract run installs the packages again in its own fresh copy.
    Uses a temporary index, so the work copy, its index and its branch do not change."""
    worktree = str(worktree)
    left_out = tuple(":(exclude,literal)%s" % str(entry).rstrip("/") for entry in install_output or []
                     if str(entry).rstrip("/"))
    with tempfile.TemporaryDirectory(prefix="factory-gate-index-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        env.pop("GIT_DIR", None)

        def git(*args):
            return subprocess.run(["git", "-C", worktree] + list(args), capture_output=True, text=True,
                                  env=env, timeout=120)

        head = git("rev-parse", "--verify", "HEAD")
        if head.returncode != 0:
            raise GateProblem("the piece's copy has no commit to start from")
        steps = [("read-tree", "HEAD"), ("add", "-A", "--", ".") + _JUNK + left_out]
        for step in steps:
            done = git(*step)
            if done.returncode != 0:
                raise GateProblem("Factory could not take the piece's files (%s)" % (done.stderr or "").strip()[:200])
        tree = git("write-tree")
        if tree.returncode != 0 or not tree.stdout.strip():
            raise GateProblem("Factory could not take the piece's files (write-tree failed)")
        made = git("-c", "user.name=factory", "-c", "user.email=factory" + chr(64) + "localhost.invalid",
                   "commit-tree", tree.stdout.strip(), "-p", head.stdout.strip(), "-m",
                   "factory: the piece's files for its contract runs")
        if made.returncode != 0 or not made.stdout.strip():
            raise GateProblem("Factory could not record the piece's files (%s)" % (made.stderr or "").strip()[:200])
        return made.stdout.strip(), tree.stdout.strip()


# ---------------------------------------------------------------------------
# reading one run
# ---------------------------------------------------------------------------

def _stillborn(case):
    name = "%s.%s" % (case.get("classname") or "", case.get("name") or "")
    if any(marker in name for marker in _STILLBORN_NAMES):
        return True
    message = (case.get("message") or "").strip().lower()
    return any(message.startswith(m) for m in _STILLBORN_MESSAGES)


def real_cases(result):
    junit = result.get("junit") or {}
    if not junit.get("readable"):
        return None
    return [c for c in junit.get("cases") or [] if not _stillborn(c)]


def noticed(result):
    """True when the check reached its tests and one failed or crashed inside a test (or the runner
    says the run failed). None when no test was reached."""
    if result.get("outcome") == "fail":
        return True
    cases = real_cases(result)
    if not cases:
        return None
    return any(c.get("outcome") in ("failed", "error") for c in cases)


def _manifest(build_dir, result):
    path = result.get("manifest")
    if not path:
        return {}
    try:
        return json.loads((Path(build_dir) / path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def break_outcome(build_dir, result, mutant, infra=None):
    """The outcome dict mutate.classify() reads, for one run with a break (or the control) in place.

    Caught: the check reached its tests and a test failed or crashed. Discarded: the build or setup
    failed, the app never became ready, there was no report, or no test ran (a crash before any test
    means the break was stillborn). Survived: the check passed with the break in place."""
    manifest = _manifest(build_dir, result)
    build_ok = True
    for step in manifest.get("steps") or []:
        if step.get("name") in ("install", "build", "setup") and (step.get("exit_code") != 0 or step.get("timed_out")):
            build_ok = False
    ready = manifest.get("ready")
    ready_ok = None if ready is None else bool(ready.get("ready"))
    note = None
    if infra:
        result_word, note = "couldnt_tell", infra
    elif result.get("timed_out"):
        result_word, note = "couldnt_tell", "the check ran past its time limit"
    elif noticed(result):
        result_word = "fail"
    elif result.get("outcome") == "pass":
        result_word = "pass"
    else:
        result_word = "couldnt_tell"
        cases = real_cases(result)
        note = ("the check wrote no usable report" if cases is None else
                "no test was reached" if not cases else "the check did not reach a pass or a fail")
    out = {"mutant": mutant, "build_ok": build_ok, "ready_ok": ready_ok, "result": result_word,
           "run_id": result.get("run_id")}
    if note:
        out["note"] = note
    return out


def fault_evidence(what, service, lines):
    """True when the gateway's own record shows the fault really happened in this run (red team 3, item 7):
    for a wrong answer, a call the gateway forwarded to the service whose reply it really changed; for an
    unavailable service, a call the gateway answered with 503."""
    for line in lines or []:
        if not isinstance(line, dict) or (service and line.get("service") != service):
            continue
        if (what == "wrong_reply" and line.get("mode") == "wrong" and line.get("changed") is True
                and line.get("upstream_called")):
            return True
        if what == "unavailable" and line.get("mode") == "unavailable" and line.get("status") == 503:
            return True
    return False


def fault_verdict(result, expect, infra=None, what=None, service=None, lines=None):
    """("match" | "opposite" | "couldnt_tell", plain why) for a wrong-answer, unavailable or control run.

    A wrong-answer or unavailable run counts only with the gateway's record of the fault in that run
    (fault_evidence); without it the run is couldn't tell, whatever the check did."""
    if infra:
        return "couldnt_tell", infra
    if result.get("timed_out"):
        return "couldnt_tell", "the check ran past its time limit"
    if what in ("wrong_reply", "unavailable") and not fault_evidence(what, service, lines):
        return "couldnt_tell", ("the gateway recorded no %s in this run, so the check's result says nothing about "
                                "it" % ("wrong answer delivered by the service" if what == "wrong_reply"
                                        else "refused call (503)"))
    seen = noticed(result)
    if expect == "fail":
        if seen:
            return "match", "the check failed, as the contract asks"
        if result.get("outcome") == "pass":
            return "opposite", "the check still passed"
        return "couldnt_tell", result.get("reason") or "the check did not reach a result"
    if result.get("outcome") == "pass":
        return "match", "the check still passed, as the contract asks"
    if seen:
        return "opposite", "the check failed"
    return "couldnt_tell", result.get("reason") or "the check did not reach a result"


# ---------------------------------------------------------------------------
# the gateway around one run
# ---------------------------------------------------------------------------

def _gateway():
    import gateway
    return gateway


def _infra_from_lines(lines):
    for line in lines:
        if line.get("limit_reached"):
            return "limit", "the owner's limit on real calls to %s was reached" % line.get("service")
    for line in lines:
        if line.get("couldnt_tell"):
            return "trouble", "the gateway could not tell: %s" % (line.get("note") or "the outside service had trouble")
    return None, None


def _new_run_id():
    return "run-%s-%s" % (time.strftime("%Y%m%dT%H%M%S", time.gmtime()), secrets.token_hex(4))


# ---------------------------------------------------------------------------
# the gate
# ---------------------------------------------------------------------------

class _Gate(object):
    def __init__(self, ctx):
        self.ctx = ctx
        self.build_dir = Path(ctx["build_dir"])
        self.repo = Path(ctx["repo"])
        self.worktree = Path(ctx.get("worktree") or ctx["repo"])
        self.folder = Path(ctx["folder"])
        self.settings = ctx.get("settings") if isinstance(ctx.get("settings"), dict) else {}
        self.node = ctx["node"]
        self.goals = list(ctx.get("goals") or [])
        self.owned = list(ctx.get("owned") or [])
        self.tests = list(ctx.get("tests") or [])
        self.round = ctx.get("round")
        self.content_hash = ctx.get("content_hash")
        self.gate_id = ctx.get("gate_id") or "%s-r%s-%s" % (self.node, self.round, secrets.token_hex(4))
        limits = self.settings.get("limits") if isinstance(self.settings.get("limits"), dict) else {}
        self.break_limit = limits.get("breaks", 8) if isinstance(limits.get("breaks", 8), int) else 8
        # Factory 5: build mode plants no breaks unless the owner sets limits.breaks above 0
        self.mode = lib.factory_mode(self.settings)
        if self.mode == "build":
            self.break_limit = lib.mode_limit(self.settings, "breaks")
        # fixed in code, never read from the settings (red team 3, item 9): a setting such as
        # limits.breaks_caught_min is ignored, so nobody can lower the rule for a build
        self.min_ratio = lib.BREAKS_MIN_RATIO
        self.min_valid = lib.BREAKS_MIN_VALID
        self.tree = None
        self.record_path = self.build_dir / GATEWAY_DIR / ("%s.jsonl" % self.gate_id)
        self.stop = None
        self.question = None
        self.commit = None
        self.run_ids = {}

    # -- one run -----------------------------------------------------------

    def _record_run(self, goal, plan, result, verdict, note=None, outcome=None):
        """One contract_run line. `outcome` is what Factory counted (pass, fail or couldnt_tell; for a
        break: fail = caught, pass = survived, couldnt_tell = thrown out); the runner's own reading of
        the report is kept as runner_outcome."""
        self.run_ids.setdefault(goal, []).append(result.get("run_id"))
        fields = {"kind": RUN_KIND, "node": self.node, "piece": self.node, "goal": goal, "gate": self.gate_id,
                  "round": self.round, "mode": result.get("mode"), "what": plan["what"],
                  "outcome": outcome or result.get("outcome"), "runner_outcome": result.get("outcome"),
                  "reason": result.get("reason"), "duration_s": result.get("duration_s"),
                  "manifest": result.get("manifest"), "manifest_hmac": result.get("manifest_hmac"),
                  "run_id": result.get("run_id"), "commit": result.get("commit"),
                  "contract_sha256": plan.get("contract_sha256"), "labels": result.get("labels") or [],
                  "approval": result.get("approval"), "expect": plan.get("expect"), "counted_as": verdict,
                  "start": _now()}
        if plan.get("service"):
            fields["service"] = plan["service"]
        if plan.get("mutant"):
            mutant = plan["mutant"]
            fields["break"] = {"file": mutant.get("file"), "line": mutant.get("line"),
                               "operator": mutant.get("operator")}
        if isinstance(result.get("exit_code"), int):
            fields["exit_code"] = result["exit_code"]
        if note:
            fields["note"] = note
        lib.append(self.build_dir, fields)

    def _mutation(self, mutant):
        import mutate

        def put_in(copy):
            mutate.mark_copy(copy)
            try:
                mutate.apply(mutant, copy)
            finally:
                marker = Path(copy) / mutate.COPY_MARK
                if marker.is_file():
                    marker.unlink()  # Factory's own marker, made a moment ago: the check must not see it
            return {k: mutant.get(k) for k in ("description", "file", "line", "operator")}
        return put_in

    def _whitespace_control(self, files=None):
        """A harmless change when no owned file is in a language the break maker knows: one blank line
        added at the end of the first owned text file. Factory cannot write a statement that does nothing
        in a language it does not know, so this control only changes whitespace (red team 4, item 8)."""
        for entry in (self.owned if files is None else files):
            path = self.worktree / entry
            if not path.is_file():
                continue
            try:
                data = path.read_bytes()
                data.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            return {"id": "ws-" + hashlib.sha1(entry.encode()).hexdigest()[:8], "file": entry, "line": 0,
                    "operator": "control", "whitespace": True,
                    "description": "%s: add one blank line at the end (a harmless change the check must still "
                                   "pass)" % entry}
        return None

    def _control_mutation(self, control):
        if not control.get("whitespace"):
            return self._mutation(control)
        relative = control["file"]

        def put_in(copy):
            target = Path(copy) / relative
            target.write_bytes(target.read_bytes() + b"\n")
            return {"description": control["description"], "file": relative, "operator": "control"}
        return put_in

    def run_one(self, goal, contract, plan, services, limits):
        import runner
        gateway = _gateway()
        run_id = _new_run_id()
        proc = None
        env_extra = {}
        result = None
        start_problem = None
        if services:
            modes = {name: "pass" for name in services}
            if plan.get("service"):
                modes[plan["service"]] = {"wrong_reply": "wrong", "unavailable": "unavailable"}[plan["what"]]
            sub = {"services": {name: gateway_services(self.settings)[name] for name in services}}
            try:
                proc, urls = gateway.start(sub, modes, run_id, self.record_path, build_dir=self.build_dir,
                                           limits=limits, env=dict(os.environ))
                for name in services:
                    var = sub["services"][name].get("base_url_env")
                    if isinstance(var, str) and var:
                        env_extra[var] = urls[name]
            except Exception as exc:  # the gateway's own trouble: this run cannot tell
                start_problem = "the gateway for the outside service could not start (%s)" % (
                    str(exc).rstrip(".") or type(exc).__name__)

        def lines_of(rid):
            return gateway.read_calls(self.record_path, rid) if services else []

        def infra(rid):
            return _infra_from_lines(lines_of(rid))[1]

        def seal(rid):
            # the app has stopped: stop this run's gateway too, so no call can join its record, then hand the runner
            # the record's own bytes for this run (runner.seal_gateway_record)
            if proc is not None and not (gateway.stop(proc) and gateway.stopped_cleanly(proc)):
                raise RuntimeError("the gateway did not stop by itself, so its record may miss a call")
            return gateway.run_record_bytes(self.record_path, rid)

        try:
            if start_problem is None:
                mutation = None
                if plan["what"] == "break":
                    mutation = self._mutation(plan["mutant"])
                elif plan["what"] == "control":
                    mutation = self._control_mutation(plan["mutant"])
                result = runner.run_contract(contract, self.commit, RUNNER_MODE[plan["what"]], env_extra, mutation,
                                             repo=self.repo, build_dir=self.build_dir, settings=self.settings,
                                             record=False, infra_check=infra if services else None,
                                             gateway_lines=lines_of if services else None, run_id=run_id,
                                             protected=self.owned + self.tests, owned=self.owned,
                                             tests=self.tests, gateway_seal=seal if services else None)
        finally:
            if proc is not None:
                gateway.stop(proc)
        if result is None:
            result = {"run_id": run_id, "outcome": "couldnt_tell", "reason": "Couldn't tell: %s." % start_problem,
                      "mode": RUNNER_MODE[plan["what"]], "labels": [], "junit": {}, "timed_out": False}
        result["mode"] = RUNNER_MODE[plan["what"]]
        lines = lines_of(run_id)
        kind, why = _infra_from_lines(lines)
        if kind == "limit":
            self.stop = "call_limit"
        result["gateway"] = lines
        result["infra"] = why or start_problem
        return result

    # -- one goal ----------------------------------------------------------

    def faults_of(self, contract):
        """The faults the runs follow. Strict: the contract's. Build mode (Factory 5): the contract's where it names
        them; a deliberate break only while the owner allows breaks (limits.breaks above 0)."""
        faults = dict(contract.get("faults") or {})
        if self.mode == "build":
            if self.break_limit and self.break_limit > 0:
                faults.setdefault("code_break", "fail")
            else:
                faults["code_break"] = "n/a"
        return faults

    def plan_runs(self, goal, contract, services, mutants, control):
        mutants = mutants or []
        judge = contract.get("judge") or {}
        first = 1 if self.mode == "build" else 2  # build mode: one normal run unless the contract asks for more
        repeats = judge.get("repeats", first) if isinstance(judge.get("repeats", first), int) else first
        faults = self.faults_of(contract)
        digest = contracts_mod.contract_hash(contract)
        runs = [{"what": "normal", "expect": "pass"} for _ in range(max(1, repeats))]
        if faults.get("code_break") == "fail":
            runs += [{"what": "break", "mutant": m, "expect": "fail"} for m in mutants]
        for service in services:
            for key in ("wrong_reply", "unavailable"):
                if faults.get(key) in ("fail", "pass"):
                    runs.append({"what": key, "service": service, "expect": faults[key]})
        if control is not None:
            runs.append({"what": "control", "mutant": control, "expect": "pass"})
        for item in runs:
            item["contract_sha256"] = digest
        order = random.Random(int(hashlib.sha256(("order:%s:%s" % (self.gate_id, goal)).encode()).hexdigest(), 16))
        order.shuffle(runs)
        return runs

    def run_goal(self, goal, contract, mutants, control):
        import mutate
        services = _services_of(contract)
        limits = approved_call_limits(self.build_dir, services, self.folder) if services else None
        runs = self.plan_runs(goal, contract, services, mutants, control)
        normal, breaks, faults = [], [], []
        control_out = None
        skipped = 0
        labels = []
        for index, plan in enumerate(runs):
            if self.stop or any(n["outcome"] == "fail" for n in normal):
                skipped = len(runs) - index
                break
            result = self.run_one(goal, contract, plan, services, limits)
            labels = result.get("labels") or labels
            infra = result.get("infra")
            if plan["what"] == "normal":
                outcome = "couldnt_tell" if infra else result.get("outcome")
                normal.append({"outcome": outcome, "reason": infra or result.get("reason"),
                               "gateway": result.get("gateway") or []})
                self._record_run(goal, plan, result, outcome, outcome=outcome)
            elif plan["what"] == "break":
                item = break_outcome(self.build_dir, result, plan["mutant"], infra)
                breaks.append(item)
                self._record_run(goal, plan, result, {"fail": "caught", "pass": "survived"}.get(item["result"], "thrown out"),
                                 item.get("note"), outcome=item["result"])
            elif plan["what"] == "control":
                verdict, why = fault_verdict(result, "pass", infra)
                control_out = {"verdict": verdict, "why": why,
                               "for_badge": {"result": {"match": "pass", "opposite": "fail"}.get(verdict, "couldnt_tell"),
                                             "build_ok": break_outcome(self.build_dir, result, None)["build_ok"]}}
                self._record_run(goal, plan, result, verdict, outcome=_seen_outcome(verdict, "pass"))
            else:
                lines = result.get("gateway") or []
                verdict, why = fault_verdict(result, plan["expect"], infra, plan["what"], plan["service"], lines)
                calls = [l for l in lines if l.get("service") == plan["service"]]
                faults.append({"what": plan["what"], "service": plan["service"], "expect": plan["expect"],
                               "verdict": verdict, "why": why, "calls": len(calls),
                               "evidence": fault_evidence(plan["what"], plan["service"], lines)})
                self._record_run(goal, plan, result, verdict, outcome=_seen_outcome(verdict, plan["expect"]))
        sorted_breaks = mutate.classify(breaks)
        badge = None
        if self.faults_of(contract).get("code_break") == "fail":
            if mutants is None:
                badge = {"status": "unattributed", "caught": 0, "valid": 0, "discarded": 0,
                         "min_valid": self.min_valid, "message": None}
            else:
                badge = mutate.badge(sorted_breaks, self.min_ratio, self.min_valid,
                                     control=control_out["for_badge"] if control_out else None)
                # every possible break was tried (fewer than the limit were planned) and still too few judged
                badge["all_tried"] = not self.break_limit or self.break_limit < 1 or len(mutants) < self.break_limit
        return self.decide(goal, contract, services, normal, sorted_breaks, badge, faults, control_out,
                           skipped, labels, control_planned=control is not None)

    def decide(self, goal, contract, services, normal, sorted_breaks, badge, faults, control_out, skipped, labels,
               control_planned=True):
        reasons, survivors, plain = [], [], []
        failed = couldnt = False
        # True once anything but the missed breaks fails or cannot be told: then stronger tests alone cannot help
        other = False
        n_pass = sum(1 for n in normal if n["outcome"] == "pass")
        for item in normal:
            if item["outcome"] == "fail":
                failed = other = True
                reasons.append("%s: the normal run failed. %s" % (goal, _reason_text(item["reason"])))
                plain.append("The normal run of the check did not see what the contract asks for.")
                break
        if not normal or any(n["outcome"] != "pass" for n in normal):
            couldnt = other = True
            if not failed:
                bad = [n for n in normal if n["outcome"] != "pass"]
                reasons.append("%s: Factory could not tell whether the normal run passes. %s" % (
                    goal, _reason_text(bad[0]["reason"]) if bad else "No normal run finished."))
                plain.append("Factory could not tell whether the normal run of the check passes.")
        for item in faults:
            what = ("when the service %s gave a wrong answer" if item["what"] == "wrong_reply"
                    else "when the service %s was unavailable") % _safe(item["service"], 40)
            if item["verdict"] == "opposite":
                failed = other = True
                if item["expect"] == "fail":
                    extra = (" The code never called the service in that run." if not item["calls"] else
                             " So the check does not depend on what the service really answers.")
                    reasons.append("%s: %s, the check still passed, but the contract says it must fail.%s"
                                   % (goal, what, extra))
                    plain.append("When the service gave a wrong answer on purpose, the check still passed, so it "
                                 "does not depend on the real reply." if item["what"] == "wrong_reply" else
                                 "When the service was made unavailable on purpose, the check still passed.")
                else:
                    reasons.append("%s: %s, the check failed, but the contract says it must still pass."
                                   % (goal, what))
                    plain.append("When the service was changed on purpose, the check failed, but the contract "
                                 "says it must still pass.")
            elif item["verdict"] == "couldnt_tell":
                couldnt = other = True
                reasons.append("%s: %s, Factory could not tell the result. %s" % (goal, what, _reason_text(item["why"])))
                plain.append("Factory could not tell what the check did when the service was changed on purpose.")
        if control_out is not None:
            if control_out["verdict"] == "opposite":
                failed = other = True
                reasons.append("%s: the check failed after a harmless change (one added line that does nothing, "
                               "or a comment or blank line where no statement fits), so its failures do not show "
                               "that it tests the behaviour." % goal)
                plain.append("The check failed after a harmless change, so its failures do not show much.")
            elif control_out["verdict"] == "couldnt_tell":
                couldnt = other = True
                reasons.append("%s: Factory could not tell whether the check passes after a harmless change. %s"
                               % (goal, _reason_text(control_out["why"])))
                plain.append("Factory could not tell whether the check still passes after a harmless change.")
        elif not failed and (self.mode != "build" or control_planned):
            couldnt = other = True
            reasons.append("%s: Factory could not make a harmless control change in the piece's files." % goal)
            plain.append("Factory could not make a harmless change in the piece's files to try the check.")
        details = []
        for entry in sorted_breaks.get("survived", []):
            survivors.append(break_words(entry.get("mutant")))
            details.append(break_detail(entry.get("mutant")))
        if badge is not None:
            if badge["status"] == "missed":
                failed = True
                reasons.append("%s: Factory broke the code on purpose and the check missed too many breaks "
                               "(caught %d of %d, at least %d percent needed). Still passing with: %s." % (
                                   goal, badge["caught"], badge["valid"], int(round(self.min_ratio * 100)),
                                   "; ".join(survivors) or "none"))
                plain.append("Factory broke the code on purpose, and the check missed too many of the breaks.")
            elif badge["status"] == "unattributed":
                couldnt = other = True
                reasons.append("%s: Factory couldn't tell which goal the breaks belong to: the piece has %d goals and "
                               "this contract names no subject.files, so no break counts for it. Name the files "
                               "that make this goal work in subject.files." % (goal, len(self.goals)))
                plain.append("Factory couldn't tell which goal the breaks belong to, so the breaks cannot count "
                             "for this goal.")
            elif badge["status"] != "caught" and badge["valid"] < badge["min_valid"] and badge.get("all_tried"):
                couldnt = other = True
                reasons.append("%s: %s (Factory could make %d break%s in these files and judge %d; at least %d "
                               "needed)." % (goal, TOO_SMALL, badge["valid"] + badge["discarded"],
                                             "" if badge["valid"] + badge["discarded"] == 1 else "s", badge["valid"],
                                             badge["min_valid"]))
                plain.append(TOO_SMALL[0].upper() + TOO_SMALL[1:] + ".")
            elif badge["status"] != "caught":
                couldnt = other = True
                reasons.append("%s: too few of Factory's breaks could be judged (%d of %d; at least %d needed)." % (
                    goal, badge["valid"], badge["valid"] + badge["discarded"], badge["min_valid"]))
                plain.append("Too few of the breaks Factory made could be judged.")
        if skipped and not failed:
            couldnt = other = True
        if self.stop == "call_limit":
            couldnt = other = True
            plain.append("Your limit on real calls to the outside service was reached.")
        result = "failed" if failed else ("couldnt_tell" if couldnt else "passed")
        # the only thing wrong is that the tests let too many of Factory's breaks pass: stronger tests can fix it
        # (the loop sends these goals back to the test writer, never to the builder)
        weak = result == "failed" and badge is not None and badge["status"] == "missed" and not other
        badges = []
        if result == "passed":
            if badge is not None and badge["status"] == "caught":
                badges.append(BADGE_BREAKS)
            if services and self._used_service(services, normal, faults):
                badges.append(BADGE_SERVICE)
        # Sandboxed (macOS) replaces Not sandboxed and Same user when the runs were sandboxed (sandbox.py)
        boxed = BADGE_SANDBOXED in labels
        badges.append(BADGE_SANDBOXED if boxed else BADGE_SANDBOX)
        for label in labels:
            if label in (BADGE_SANDBOX, BADGE_SANDBOXED) or (boxed and label == "Same user"):
                continue
            if label not in badges:
                badges.append(label)
        if contract.get("kind_of_review"):
            badges.append("Needs review: %s" % contract["kind_of_review"])
        counts = {
            "normal_runs": len(normal), "normal_passed": n_pass,
            "breaks_caught": len(sorted_breaks.get("caught", [])),
            "breaks_survived": len(sorted_breaks.get("survived", [])),
            "breaks_discarded": len(sorted_breaks.get("discarded", [])),
            "fault_runs": len(faults), "fault_matched": sum(1 for f in faults if f["verdict"] == "match"),
            "control": control_out["verdict"] if control_out else None, "not_run": skipped,
        }
        return {"goal": goal, "result": result, "label": RESULT_PLAIN[result], "badges": badges,
                "counts": counts, "reasons": reasons if result != "passed" else [],
                "survivors": survivors, "survivor_details": details, "weak_tests": weak,
                "faults": [{k: f[k] for k in ("what", "service", "expect", "verdict")} for f in faults],
                "breaks_message": badge["message"] if badge else None,
                "reason_plain": _plain_reason(plain) if result != "passed" else None,
                "contract_sha256": contracts_mod.contract_hash(contract)}

    @staticmethod
    def _used_service(services, normal, faults):
        """A real call with the service's own request id in the normal runs, and a wrong answer the gateway
        really delivered (its record shows the reply changed) made the check fail, for every service the
        contract declares."""
        for name in services:
            real = any(l.get("service") == name and l.get("upstream_called") and l.get("request_id")
                       and l.get("request_id_from") == "upstream" and 200 <= (l.get("status") or 0) < 300
                       for n in normal for l in n.get("gateway") or [])
            wrong = [f for f in faults if f["service"] == name and f["what"] == "wrong_reply"]
            if not real or not wrong or not all(f["verdict"] == "match" and f["expect"] == "fail" and f.get("evidence")
                                                for f in wrong):
                return False
        return True

    # -- the whole gate ----------------------------------------------------

    def run(self):
        import mutate
        states = goal_states(self.build_dir, self.folder, self.goals)
        blocked = block_reason(self.build_dir, self.folder, self.goals, self.settings, self.ctx.get("plain_name"))
        out = {"gate": self.gate_id, "goals": {}, "passed": [], "failed": [], "sent_back": [], "summary": [],
               "stop": None, "question": None, "commit": None}
        if blocked:
            out.update(ok=False, stop="contract_not_approved", question=blocked["question"],
                       failed=list(self.goals), sent_back=["The contracts are not approved: %s." % blocked["reason"]])
            return out
        needs_runs = [g for g in self.goals if states[g]["state"] == "approved"]
        try:
            # taken even when every goal is waived: the merge compares what it merges with this tree
            self.commit, self.tree = candidate_commit(self.worktree, self.ctx.get("install_output"))
        except GateProblem as exc:
            for goal in needs_runs:
                states[goal]["problem"] = str(exc)
        out["commit"] = self.commit
        exclude = list(self.tests) + [self._relative(self.folder / contracts_mod.FILE_NAME)]
        breaks_for = {}
        # Factory 5: a goal the owner or the AI explorer checks gets no run here; it waits for the owner
        others = [g for g in needs_runs if lib.check_kind_of(states[g]["contract"]) != "factory"]
        needs_runs = [g for g in needs_runs if g not in others]
        no_breaks = self.mode == "build" and not (self.break_limit and self.break_limit > 0)
        if self.commit and needs_runs and no_breaks:
            for goal in needs_runs:
                breaks_for[goal] = ([], None)
        elif self.commit and needs_runs:
            shared = None
            for goal in needs_runs:
                files = _subject_files(states[goal]["contract"])
                if files is not None:
                    # the goal names the files that make it work: breaks only there (red team 3, item 8)
                    seed = "%s:%s" % (self.gate_id, goal)
                    breaks_for[goal] = (
                        mutate.generate(files, self.worktree, seed, self.break_limit, exclude=exclude),
                        mutate.make_control(files, self.worktree, seed, exclude=exclude)
                        or self._whitespace_control(files))
                    continue
                if shared is None:
                    shared = (mutate.generate(self.owned, self.worktree, self.gate_id, self.break_limit,
                                              exclude=exclude),
                              mutate.make_control(self.owned, self.worktree, self.gate_id, exclude=exclude)
                              or self._whitespace_control())
                # several goals and no subject.files: Factory cannot tell whose breaks they are
                breaks_for[goal] = (None if len(self.goals) > 1 else shared[0], shared[1])
        for goal in self.goals:
            state = states[goal]
            if goal in others and self.commit:
                kind = lib.check_kind_of(state["contract"])
                item = {"goal": goal, "result": "waiting", "label": RESULT_PLAIN["waiting"], "badges": [],
                        "counts": {}, "reasons": [], "survivors": [], "faults": [], "check_kind": kind,
                        "reason_plain": ("Factory built it. You check it yourself, then record what you saw."
                                         if kind == "owner" else
                                         "Factory built it. The AI tries it like a person, then you accept its run."),
                        "contract_sha256": contracts_mod.contract_hash(state["contract"])}
            elif state["state"] == "waived":
                item = {"goal": goal, "result": "not_checked", "label": RESULT_PLAIN["not_checked"],
                        "badges": [], "counts": {}, "reasons": [], "survivors": [], "faults": [],
                        "waiver": state.get("reason") or "no reason given",
                        "contract_sha256": None}
            elif self.stop or not self.commit:
                why = ("the owner's limit on real calls was reached" if self.stop
                       else state.get("problem") or "no commit could be made")
                item = {"goal": goal, "result": "couldnt_tell", "label": RESULT_PLAIN["couldnt_tell"],
                        "badges": [BADGE_SANDBOXED if _sandbox_on(self.settings) else BADGE_SANDBOX],
                        "counts": {}, "survivors": [], "faults": [],
                        "reasons": ["%s: not run, because %s." % (goal, why)],
                        "reason_plain": ("Your limit on real calls to the outside service was reached." if self.stop
                                         else "Factory could not take the piece's files to run the check."),
                        "contract_sha256": contracts_mod.contract_hash(state["contract"])}
            else:
                mutants, control = breaks_for.get(goal, ([], None))
                item = self.run_goal(goal, state["contract"], mutants, control)
            out["goals"][goal] = item
            self._record_result(item)
        for goal in self.goals:
            item = out["goals"][goal]
            (out["passed"] if item["result"] in ("passed", "not_checked", "waiting") else out["failed"]).append(goal)
            out["sent_back"].extend(item.get("reasons") or [])
        out["ok"] = not out["failed"] and not self.stop
        # goals that failed only because the tests missed too many breaks, with each surviving break
        out["weak_tests"] = [g for g in self.goals if out["goals"][g].get("weak_tests")]
        out["survivor_details"] = {g: list(out["goals"][g].get("survivor_details") or [])
                                   for g in out["weak_tests"]}
        if self.stop == "call_limit":
            out["stop"] = "call_limit"
            name = self.ctx.get("plain_name") or "This piece"
            out["question"] = ("%s reached your limit on real calls to outside services, so its checks stopped and "
                               "none was skipped. Raise the limit, or stop it?" % name)
            out["sent_back"].append("The owner's limit on real calls to outside services was reached, so the "
                                    "contract runs stopped.")
        out["summary"] = checker_summary(out)
        return out

    def _relative(self, path):
        try:
            return Path(path).resolve().relative_to(self.repo.resolve()).as_posix()
        except ValueError:
            return str(path)

    def _record_result(self, item):
        reasons = [lib.redact(r)[:400] for r in item.get("reasons") or []][:10]
        fields = {"kind": RESULT_KIND, "goal": item["goal"], "result": item["result"],
                  "badges": list(item.get("badges") or []), "counts": item.get("counts") or {},
                  "piece": self.node, "node": self.node, "label": item["label"],
                  "run_ids": [r for r in self.run_ids.get(item["goal"], []) if r],
                  "reason": reasons[0] if reasons else None, "reasons": reasons,
                  "survivors": list(item.get("survivors") or [])[:10],
                  "survivor_details": list(item.get("survivor_details") or [])[:10],
                  "weak_tests": bool(item.get("weak_tests")), "gate": self.gate_id, "round": self.round,
                  "commit": self.commit, "tested_tree": self.tree, "content_hash": self.content_hash,
                  "contract_sha256": item.get("contract_sha256"),
                  "breaks_rule": {"min_ratio": self.min_ratio, "min_valid": self.min_valid}, "start": _now()}
        if self.mode == "build":
            # Factory 5: the sealed line says which mode decided it and how the goal is checked
            fields["mode"] = "build"
            fields["check_kind"] = item.get("check_kind") or "factory"
            fields["breaks_limit"] = self.break_limit
        if item.get("reason_plain"):
            fields["reason_plain"] = item["reason_plain"]
        if item.get("waiver"):
            fields["waiver"] = item["waiver"]
            fields["reason_plain"] = "You chose not to check this goal for real yet: %s" % str(item["waiver"])[:150]
        lib.append(self.build_dir, fields)


def _seen_outcome(verdict, expect):
    """What the check did in a fault or control run, as pass, fail or couldnt_tell."""
    if verdict == "match":
        return expect
    if verdict == "opposite":
        return "pass" if expect == "fail" else "fail"
    return "couldnt_tell"


def _reason_text(text):
    text = " ".join(str(text or "").split())
    return (text[:300].rstrip(" .") + ".") if text else ""


def _plain_reason(sentences):
    """The first sentence that passes the plain-words check, at most 200 characters (for the board)."""
    for text in sentences:
        if len(text) <= 200 and not lib.plain_check(text):
            return text
    return None


def break_words(mutant):
    """A surviving break in plain words, with no code text: "app.py line 12 (a comparison turned around)"."""
    mutant = mutant or {}
    where = _safe(mutant.get("file") or "a file")
    if mutant.get("line"):
        where += " line %s" % mutant["line"]
    return "%s (%s)" % (where, OPERATOR_PLAIN.get(mutant.get("operator"), "a small change"))


def break_detail(mutant):
    """One surviving break for the test writer: the file, the line, what kind of change and the change itself
    (mutate's own one-line description, redacted). Written by Factory only."""
    mutant = mutant or {}
    line = mutant.get("line")
    return {"file": _safe(mutant.get("file") or "a file"),
            "line": line if isinstance(line, int) and not isinstance(line, bool) else None,
            "what": OPERATOR_PLAIN.get(mutant.get("operator"), "a small change"),
            "change": lib.redact(" ".join(str(mutant.get("description") or "").split()))[:200]}


def _sandbox_on(settings):
    import sandbox
    return sandbox.is_on(settings)


def checker_summary(gate):
    """Factory's own short summary of the contract runs, for the checker's prompt.

    Structured, written by Factory only: results, counts and surviving breaks in plain words. Never
    the check's output, test names or anything else the project or an agent wrote."""
    lines = ["Factory's own contract runs (run and counted by Factory, not by any agent):"]
    for goal in sorted(gate.get("goals") or {}):
        item = gate["goals"][goal]
        counts = item.get("counts") or {}
        parts = ["Goal %s, %s." % (_safe(goal, 12), RESULT_PLAIN.get(item["result"], "Unknown"))]
        if item["result"] == "not_checked":
            parts.append("The owner waived it, so it was not checked for real.")
        elif item["result"] == "waiting":
            parts.append("Factory does not check this goal itself: %s checks it after the merge, so judge it from "
                         "the work only." % ("the owner" if item.get("check_kind") == "owner" else
                                             "the AI explorer, then the owner,"))
        elif counts:
            parts.append("Normal runs: %d of %d passed." % (counts.get("normal_passed", 0), counts.get("normal_runs", 0)))
            valid = counts.get("breaks_caught", 0) + counts.get("breaks_survived", 0)
            if valid or counts.get("breaks_discarded"):
                parts.append("Breaks: %d of %d caught, %d thrown out." % (
                    counts.get("breaks_caught", 0), valid, counts.get("breaks_discarded", 0)))
            for fault in item.get("faults") or []:
                parts.append("%s for %s: %s." % (
                    "Wrong answer" if fault["what"] == "wrong_reply" else "Unavailable",
                    _safe(fault["service"], 40),
                    {"match": "as the contract asks", "opposite": "the opposite of the contract",
                     "couldnt_tell": "could not tell"}.get(fault["verdict"], "unknown")))
            if counts.get("control"):
                parts.append("Harmless change: %s." % {"match": "still passed", "opposite": "failed",
                                                       "couldnt_tell": "could not tell"}.get(counts["control"], "unknown"))
        if item.get("survivors"):
            parts.append("Breaks the check missed: %s." % "; ".join(item["survivors"][:5]))
        if item.get("badges"):
            parts.append("Badges: %s." % ", ".join(_safe(b, 60) for b in item["badges"]))
        lines.append("* " + " ".join(parts))
    return lines


def run_gate(ctx):
    """Run the contract gate for one piece. ctx: build_dir, repo (the owner's project), worktree (the
    piece's copy), folder (the plan folder), settings, node, plain_name, goals, owned, tests, round,
    content_hash."""
    return _Gate(ctx).run()


# ---------------------------------------------------------------------------
# the merge guard and the board
# ---------------------------------------------------------------------------

def latest_results(build_dir, node=None):
    """{goal: the newest goal_result line} (for one piece when node is given). Sealed lines only."""
    out = {}
    for line in lib._trusted_lines(build_dir):
        if line.get("kind") == RESULT_KIND and isinstance(line.get("goal"), str):
            if node is None or (line.get("piece") or line.get("node")) == node:
                out[line["goal"]] = line
    return out


def proof_problem(build_dir, node, goals, content_hash=None, folder=None, tree=None):
    """None when every goal of the piece has a current result for exactly these files; otherwise a plain
    reason. Read from sealed record lines only, and failing closed (red team 3, item 5):

    - the approval's content hash must be there, and each goal's newest result must name the same one;
    - a passed result counts only while its contract is approved as it is now and the result was for that
      very contract (its contract hash equals the approved one);
    - a "not checked for real" result counts only while the owner's newest decision for the goal is the waiver;
    - each result must name the tree it tested, and that must be `tree`, the tree about to be merged (red
      team 4, old item 5: a missing tree on either side fails closed).
    `folder` is the plan folder; without it no result can be shown current, so nothing merges."""
    found = latest_results(build_dir, node)
    states = goal_states(build_dir, folder, goals) if folder is not None else {}
    missing, bad, stale, old_contract, no_waiver, other_tree = [], [], [], [], [], []
    for goal in goals:
        line = found.get(goal)
        state = (states.get(goal) or {}).get("state")
        waiting_ok = (line is not None and line.get("result") == "waiting"
                      and line.get("check_kind") in ("owner", "explorer") and line.get("mode") == "build")
        if line is None:
            missing.append(goal)
        elif waiting_ok and (state != "approved" or not line.get("contract_sha256")
                             or line["contract_sha256"] != (states.get(goal) or {}).get("hash")):
            old_contract.append(goal)
        elif waiting_ok and (not content_hash or line.get("content_hash") != content_hash):
            stale.append(goal)
        elif waiting_ok and (not tree or line.get("tested_tree") != tree):
            other_tree.append(goal)
        elif waiting_ok:
            continue  # Factory 5: built, and it waits for the owner's own check after the merge
        elif line.get("result") not in ("passed", "not_checked"):
            bad.append("%s (%s)" % (goal, RESULT_PLAIN.get(line.get("result"), line.get("result"))))
        elif not content_hash or not line.get("content_hash") or line["content_hash"] != content_hash:
            stale.append(goal)
        elif line["result"] == "passed" and (
                state != "approved" or not line.get("contract_sha256")
                or line["contract_sha256"] != (states.get(goal) or {}).get("hash")):
            old_contract.append(goal)
        elif line["result"] == "not_checked" and state != "waived":
            no_waiver.append(goal)
        elif not tree or not line.get("tested_tree") or line["tested_tree"] != tree:
            other_tree.append(goal)
    parts = []
    if missing:
        parts.append("no contract result on the record for %s" % ", ".join(missing))
    if bad:
        parts.append("not passed: %s" % ", ".join(bad))
    if stale:
        parts.append("the contract result is not for exactly the approved files (or a fingerprint is missing): %s"
                     % ", ".join(stale))
    if old_contract:
        parts.append("the result is not for the contract the owner approved as it is now: %s" % ", ".join(old_contract))
    if no_waiver:
        parts.append("the owner's waiver is no longer the current decision: %s" % ", ".join(no_waiver))
    if other_tree:
        parts.append("the files to merge changed after they were tested, so they are not the tested tree (or a "
                     "result names no tested tree): %s" % ", ".join(other_tree))
    return ("PROOF: nothing was merged, because %s." % "; ".join(parts)) if parts else None


def _plan_goals(build_dir, repo=None):
    """[(piece, [goals])] from the build's plan (GRAPH.yaml in the project's plan folder), or []."""
    try:
        meta = json.loads((Path(build_dir) / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    repo = repo or (meta.get("repo") if isinstance(meta, dict) else None)
    if not repo or not Path(repo).is_dir():
        return []
    try:
        cfg = lib.lenient_config(Path(repo))
        folder = Path(repo) / cfg["plan_dir"] if isinstance(cfg.get("plan_dir"), str) and cfg.get("plan_dir") else Path(repo)
        text = (folder / "GRAPH.yaml").read_text(encoding="utf-8")
        pieces = _sched().parse_pieces(text)
    except Exception:
        return []
    return [(p["id"], list(p["lists"].get("criteria") or [])) for p in pieces]


def goal_board(build_dir, repo=None):
    """{"goals": [row...], "summary": {...}} for the board, the dashboard and `factory status`.

    A row: goal, piece, result (passed, failed, couldnt_tell, not_checked or not_run), label (plain),
    badges, counts, reasons, survivors, waiver, when. Never raises."""
    empty = {"goals": [], "summary": {"total": 0, "line": None}}
    try:
        # reading only: a build that never used contracts (older builds) shows nothing, and nothing is
        # written (the sealed-line reader would make a record key)
        if not any(l.get("kind") in lib.CONTRACT_KINDS for l in lib.raw_lines(build_dir)):
            return empty
        results = latest_results(build_dir)
        planned = _plan_goals(build_dir, repo)
        waived = _waivers(build_dir)
    except Exception:
        return empty
    rows, seen = [], set()
    order = [(piece, goal) for piece, goals in planned for goal in goals]
    for goal, line in sorted(results.items()):
        if goal not in {g for _p, g in order}:
            order.append((line.get("piece") or line.get("node"), goal))
    for piece, goal in order:
        if goal in seen:
            continue
        seen.add(goal)
        line = results.get(goal)
        if line is None:
            result = "not_checked" if goal in waived else "not_run"
            rows.append({"goal": goal, "piece": piece, "result": result, "label": RESULT_PLAIN[result],
                         "badges": [], "counts": {}, "reasons": [], "survivors": [],
                         "waiver": (waived.get(goal) or {}).get("reason"), "when": None})
            continue
        rows.append({"goal": goal, "piece": line.get("piece") or line.get("node") or piece, "result": line.get("result"),
                     "label": RESULT_PLAIN.get(line.get("result"), "Unknown"), "badges": list(line.get("badges") or []),
                     "counts": dict(line.get("counts") or {}), "reasons": list(line.get("reasons") or []),
                     "survivors": list(line.get("survivors") or []), "waiver": line.get("waiver"),
                     "when": line.get("ts") or line.get("start")})
    tally = {key: sum(1 for r in rows if r["result"] == key) for key in RESULTS + ("not_run",)}
    total = len(rows)
    line = None
    if total:
        bits = ["%d of %d goal%s passed %s contract%s" % (tally["passed"], total, "" if total == 1 else "s",
                                                         "its" if total == 1 else "their", "" if total == 1 else "s")]
        if tally["failed"]:
            bits.append("%d failed" % tally["failed"])
        if tally["couldnt_tell"]:
            bits.append("%d could not be told" % tally["couldnt_tell"])
        if tally["not_checked"]:
            reasons = sorted({r["waiver"] for r in rows if r["result"] == "not_checked" and r.get("waiver")})
            bits.append("%d not checked for real%s" % (tally["not_checked"],
                                                       " (%s)" % "; ".join(reasons) if reasons else ""))
        if tally["not_run"]:
            bits.append("%d not run yet" % tally["not_run"])
        boxed = [r for r in rows if r["result"] in RESULTS and r["result"] != "not_checked"]
        if boxed and all(BADGE_SANDBOXED in r["badges"] for r in boxed):
            line = ". ".join(bits) + ". Local runs on this computer, inside Factory's macOS sandbox."
        else:
            line = ". ".join(bits) + ". Local runs on this computer, not sandboxed."
    summary = dict(tally, total=total, line=line)
    return {"goals": rows, "summary": summary}


# ---------------------------------------------------------------------------
# counts for factory conform and factory check
# ---------------------------------------------------------------------------

def record_counts(lines, plan=None):
    """What `factory conform` and `factory check` report about contracts, from the record's lines.

    contract runs by outcome and by what was run, the newest goal result per goal, and every merge of
    a piece whose goals had not all passed their checks (or been waived) when it was merged. `plan`:
    {piece: [goals]} from the plan (plan_goal_map); with it every goal the piece owns must have had a
    passing or waived result for the merged files before the merge (red team 3, item 14). Only for builds
    that use contracts (any contract line on the record); None otherwise."""
    if not any(isinstance(l, dict) and l.get("kind") in lib.CONTRACT_KINDS for l in lines):
        return None
    plan = plan if isinstance(plan, dict) else {}
    runs = [l for l in lines if l.get("kind") == RUN_KIND]
    by_outcome = {key: sum(1 for l in runs if l.get("outcome") == key) for key in ("pass", "fail", "couldnt_tell")}
    by_what = {}
    for line in runs:
        what = line.get("what") or line.get("mode") or "normal"
        by_what[what] = by_what.get(what, 0) + 1
    newest, at_merge, bad_merges = {}, {}, []
    for line in lines:
        kind = line.get("kind")
        if kind == RESULT_KIND and isinstance(line.get("goal"), str):
            newest[line["goal"]] = line
            at_merge.setdefault(line.get("piece") or line.get("node"), {})[line["goal"]] = line
        elif kind == "merge" and line.get("node"):
            node = line["node"]
            results = at_merge.get(node) or {}
            expected = [g for g in plan.get(node) or [] if isinstance(g, str)]
            wrong = sorted(g for g, r in results.items() if r.get("result") not in ("passed", "not_checked")
                           and not (r.get("result") == "waiting" and r.get("mode") == "build"
                                    and r.get("check_kind") in ("owner", "explorer")))
            absent = [g for g in expected if g not in results]
            other = sorted(g for g, r in results.items() if r.get("result") in ("passed", "not_checked")
                           and line.get("content_hash") and r.get("content_hash") != line.get("content_hash"))
            if not results:
                bad_merges.append("%s was merged with no contract result on the record" % node)
                continue
            if absent:
                bad_merges.append("%s was merged while %s had no contract result" % (node, ", ".join(absent)))
            if wrong:
                bad_merges.append("%s was merged while the check of %s had not passed" % (node, ", ".join(wrong)))
            if other:
                bad_merges.append("%s was merged while the result for %s was for other files" % (node, ", ".join(other)))
    results = {key: sum(1 for l in newest.values() if l.get("result") == key) for key in RESULTS}
    return {"runs": len(runs), "runs_by_outcome": by_outcome, "runs_by_what": by_what,
            "goal_results": results, "goals": len(newest), "merged_without_proof": bad_merges}


def plan_goal_map(build_dir, repo=None):
    """{piece: [goals]} from the build's plan (empty when the plan cannot be read)."""
    return {piece: goals for piece, goals in _plan_goals(build_dir, repo)}


def counts_text(found):
    """One plain line for the counts above (None when the build uses no contracts)."""
    if not found:
        return None
    o, g = found["runs_by_outcome"], found["goal_results"]
    return ("Contract runs by Factory: %d (%d passed, %d failed, %d could not tell). Goals: %d passed their "
            "contract, %d failed, %d could not be told, %d not checked for real." % (
                found["runs"], o["pass"], o["fail"], o["couldnt_tell"], g["passed"], g["failed"],
                g["couldnt_tell"], g["not_checked"]))
