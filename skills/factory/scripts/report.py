#!/usr/bin/env python3
"""Owner messages written from the sealed record (issue 30, red team 4 items 5 and 6).

    factory report --for owner [--json] [--build project/id]
    factory report --for owner --message [--dry-run] [--build project/id]
    factory report --check-message <file> [--build project/id]
    factory report --show-message <outbox file> [--build project/id]

`--for owner` prints the facts the code computes from the build's sealed record: counts, the models
each role used, the company behind every review and how it ended, test results, goal results,
departures from the rules, what was not checked, and the flags (independent reviews, all tests
pass, all goals passed, finished, ready to ship). Every line of the record must carry a seal that
holds: when any line is not sealed, was changed, or the chain of seals is broken, no facts are
computed and the report refuses with one plain message.

`--for owner --message` writes the message to the owner from a fixed template filled only from
those facts (results per goal, what failed, what was not checked, counts and limits) and saves it
as a new file in the build's outbox folder, with its fingerprint on the record. Only messages made
this way reach the outbox. `--dry-run` prints the message and saves nothing.

`--show-message` is the one way to read an outbox message before sending it: right before use it checks
the record (every line sealed, the chain and its anchor whole) and that the file's fingerprint is the one on
its sealed owner_message line, then prints it; a changed or unknown file is refused and nothing is printed.

`--check-message` reads a draft written by hand or by an agent and checks it against the facts. It
never saves the draft. Each number must name what it counts in words the facts use (for example
"4 agent calls", "2 of 6 goals passed") and match that field; claim words and their usual synonyms
(done, complete, ready to ship, secure, correct, green, every requirement, succeeded, verified,
proven, independent, all tests pass) are allowed only when the matching flag computed from the
record is true; every model name must be one the record shows.

Python 3.9, standard library only.
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import factorylib as lib  # noqa: E402

REVIEW_ROLES = ("checker", "plan-reviewer", "test-writer", "stuck-diagnosis", "final-reviewer", "public-reviewer")
BUILDER_ROLES = ("maker", "builder")
CLOSED = ("done", "failed", "stopped")
MODEL_WORD_RE = re.compile(
    r"\b(?:claude|opus|sonnet|haiku|fable|gpt|codex|gemini|qwen|llama|deepseek|mistral|grok|kimi|glm|o[134])"
    r"(?:[\w.:/-]*\w)?", re.I)
NUMBER_RE = re.compile(r"(?<![\w.:/-])(\d+(?:[.,]\d+)?)(?![\w]|[.,:/-]\d)")
NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
                "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}
# Number words that are too common to stand for a count on their own: checked only before a known noun.
LOOSE_WORDS = ("one",)

# What a number may count, in the words the facts use. Each entry: (field, pattern of the words after the
# number). The first pattern that matches the words after a number decides the field.
_OUTCOME = {
    "passed": r"(?:passed|pass|passing|succeeded|met)",
    "failed": r"(?:failed|fail|failing|did not pass|didn't pass)",
}
COUNT_WORDS = (
    ("goals passed", r"(?:goals?|requirements?|criteria)\s+(?:have\s+|has\s+)?%s" % _OUTCOME["passed"]),
    ("goals failed", r"(?:goals?|requirements?|criteria)\s+(?:have\s+|has\s+)?%s" % _OUTCOME["failed"]),
    ("goals couldn't tell", r"goals?\s+(?:could\s*n[o']t\s+(?:tell|be\s+told)|couldn't\s+tell)"),
    ("goals not checked for real", r"goals?\s+(?:were\s+|was\s+)?not\s+checked\s+for\s+real"),
    ("goals not checked yet", r"goals?\s+(?:were\s+|was\s+)?not\s+checked(?:\s+yet)?"),
    ("goals", r"(?:goals?|requirements?|criteria)\b"),
    ("test results passed", r"(?:tests?|test\s+results?|test\s+steps?|checks?)\s+(?:have\s+|has\s+)?%s"
     % _OUTCOME["passed"]),
    ("test results failed", r"(?:tests?|test\s+results?|test\s+steps?|checks?)\s+(?:have\s+|has\s+)?%s"
     % _OUTCOME["failed"]),
    ("test results", r"(?:tests?|test\s+results?|test\s+steps?)\b"),
    ("independent reviews", r"independent\s+reviews?\b"),
    ("reviews", r"(?:reviews?|reviewers?)\b"),
    ("agent calls finished", r"(?:agent\s+)?calls?\s+(?:finished|ended\s+well|completed)"),
    ("agent calls failed or stopped", r"(?:agent\s+)?calls?\s+(?:failed|stopped)"),
    ("agent calls still open", r"(?:agent\s+)?calls?\s+(?:are\s+|is\s+)?(?:still\s+)?open"),
    ("agent calls", r"(?:agent\s+)?calls?\b"),
    ("pieces in the plan", r"pieces?\s+(?:in\s+the\s+plan|planned)"),
    ("pieces", r"pieces?\b"),
    ("commands", r"commands?\b"),
    ("questions still open", r"questions?\s+(?:are\s+|is\s+)?(?:still\s+)?open"),
    ("questions to the owner", r"questions?\b"),
    ("departures unexplained", r"(?:departures?|rules?\s+not\s+kept)\s+(?:are\s+|is\s+)?(?:unexplained|without\s+(?:a\s+)?reason)"),
    ("departures", r"(?:departures?|rules?\s+not\s+kept)\b"),
)
_LEAD_RE = re.compile(r"^\s*(?:(?:of\s+(?:them|those|these|which|the|its|their)|of|out\s+of)\s+)?"
                      r"(?:the\s+|its\s+|their\s+|our\s+)?", re.I)
_FRACTION_RE = re.compile(r"^\s*(?:of|out\s+of)\s+(\d+|%s)\s+" % "|".join(NUMBER_WORDS), re.I)

# Claim words: (flag, pattern, the words named in the refusal, why the flag must hold).
CLAIMS = (
    ("independent_reviews", r"\bindependent(?:ly)?\b|\bunbiased\b", "independent",
     "every review must have ended well and come from another company than the builder"),
    ("all_tests_pass", r"\b(?:all|every)(?: of)?(?: the)? tests?(?: steps?| results?)?\s+(?:have\s+|are\s+|were\s+)?"
     r"(?:pass|passed|passes|passing|green|good|ok)\b|\b(?:test\s+)?suite\s+(?:is\s+|was\s+)?(?:green|passing|passes|"
     r"passed)\b|\bno (?:failing|failed) tests?\b|\bgreen\b|\ball green\b",
     "all tests pass or green",
     "every planned test step and every planned piece must have a result, and every result must have passed"),
    ("all_goals_passed", r"\bprove[dn]?\b|\bproof\b|\bverified\b|\bconfirmed\b|"
     r"\b(?:every|all)(?: of)?(?: the)? (?:requirements?|goals?|criteria|acceptance criteria)\b(?! (?:still|not))",
     "proven, verified or every requirement", "every goal's check must have passed"),
    ("works", r"\bcorrect(?:ly|ness)?\b|\bbug[- ]free\b|\bworks\b|\bsucceed(?:s|ed)?\b|\bsuccess(?:ful|fully)?\b|"
     r"\bflawless(?:ly)?\b", "correct, works or succeeded",
     "every goal's check must have passed and every planned test must have passed"),
    ("finished", r"\bdone\b|\bcomplete[ds]?\b|\bcompletion\b|\bfinished\b",
     "done, complete or finished", "the build must be closed with factory finish"),
    ("ready_to_ship", r"\bready to (?:ship|release|deploy|merge|launch|go)\b|\b(?:can|could|should) (?:ship|be shipped|"
     r"release|be released|deploy|go live)\b|\bship(?:pable| it| now)\b|\brelease[- ]ready\b|\bproduction[- ]ready\b|"
     r"\bgood to go\b", "ready to ship",
     "the build must be finished, every goal must have passed, every planned test must have passed, every review "
     "must be independent and every departure explained; the release is still your decision"),
    ("secure", r"\bsecure(?:ly|d)?\b|\bsecurity\b|\bsafe(?:ly|ty)?\b|\bvulnerab\w*\b|\bhardened\b",
     "secure or safe", "Factory does not check security, and the runs still run as your own user"),
)
CLAIMS = tuple((flag, re.compile(pattern, re.I), label, why) for flag, pattern, label, why in CLAIMS)
LIMITS_SANDBOXED = (
    "The checks ran on this computer inside Factory's macOS sandbox, as your own user. Code made to fool them "
    "could still do so.",
    "A pass means the goal's locked check reported the expected results in every run. Factory does not judge "
    "the contract's words, and a pass does not cover cases the check leaves out.",
    "The record is sealed with a key kept in the build folder. The sandbox keeps agents and project commands out "
    "of that folder; a program you run yourself outside the sandbox could still read the key.",
    "Agents can still send the code they were given to their model provider; their network stays open.",
)
LIMITS = (
    "The checks ran on this computer, not sandboxed. Code made to fool them could still do so.",
    "A pass means the goal's locked check reported the expected results in every run. Factory does not judge "
    "the contract's words, and a pass does not cover cases the check leaves out.",
    "The record is sealed with a key kept in the build folder. An agent running as your own user could read "
    "that key, so the seals show careless changes, not every deliberate one.",
)


class RecordNotTrusted(lib.FactoryError):
    def __init__(self, message):
        lib.FactoryError.__init__(self, lib.EXIT.NO, message, "record not sealed")


def _family(span):
    family = lib.model_family(span.get("runner"), span.get("model"))
    return family or "unknown"


def sealed_record(build_dir):
    """The text of a build's record when every line is sealed and the chain holds; raises RecordNotTrusted
    with a plain message otherwise. Read only: it never makes a record key. Sealed lines after the anchor are
    read again a few times first (an append writes its lines, then the anchor), as lib._walk_record does."""
    for _attempt in range(lib.ANCHOR_RETRIES - 1):
        try:
            return _sealed_record_once(build_dir)
        except _OnlyAfterAnchor:
            time.sleep(0.05)
    return _sealed_record_once(build_dir, last=True)


class _OnlyAfterAnchor(Exception):
    pass


def _sealed_record_once(build_dir, last=False):
    build_dir = Path(build_dir)
    name = "%s/%s" % (build_dir.parent.name, build_dir.name)
    try:
        raw = (build_dir / "trace.jsonl").read_bytes().decode("utf-8", "replace")
    except OSError:
        raise lib.BuildNotFound("factory: report: no record found for %s" % name)
    key = lib._record_key_readonly(build_dir)
    problems = []
    previous = ""
    kept = []
    seals = []
    for number, text in enumerate(raw.split("\n"), 1):
        if not text.strip():
            continue
        try:
            line = json.loads(text)
        except ValueError:
            problems.append("line %d is not a record line" % number)
            continue
        if not isinstance(line, dict):
            problems.append("line %d is not a record line" % number)
            continue
        seal = line.pop("seal", None)
        if not isinstance(seal, str):
            problems.append("line %d has no seal, so it was typed by hand or added outside the factory" % number)
            continue
        if not key:
            problems.append("the build has no record key, so no seal can be checked")
            break
        if not hmac.compare_digest(seal, lib._seal_of(key, previous, line)):
            problems.append("line %d was changed, or a line before it was removed or typed by hand" % number)
        previous = seal
        seals.append(seal)
        kept.append(text)
    if key:
        # the anchor kept outside the build folder: lines removed from the end are found too (red team 5, S-H2)
        why, extra = lib._anchor_finding(build_dir, seals)
        if why:
            if extra and not problems and not last:
                raise _OnlyAfterAnchor()
            problems.append(why.split(": ", 1)[-1])
    if problems:
        more = " (and %d more)" % (len(problems) - 1) if len(problems) > 1 else ""
        raise RecordNotTrusted(
            "factory: report: the record of %s cannot be trusted: %s%s. No facts were computed and nothing was "
            "written. Run factory check to see every problem." % (name, problems[0], more))
    return "\n".join(kept) + ("\n" if kept else "")


def _departures(lines):
    items = [line for line in lines if line.get("kind") in lib.DEPARTURE_KINDS]
    unexplained = [line for line in items
                   if str(line.get("approved_by") or "").strip().lower() in lib._NO_APPROVAL
                   or not str(line.get("reason") or "").strip()
                   or str(line.get("owner_told") or "").strip().lower() in ("", "no")]
    return items, unexplained


def _planned_steps(build_dir, meta):
    """The test steps the project's settings plan (tests.<name>), or [] when they cannot be read."""
    folder = meta.get("repo") if isinstance(meta.get("repo"), str) else None
    try:
        cfg = lib.lenient_config(Path(folder)) if folder and Path(folder).is_dir() else lib.lenient_config()
    except Exception:
        cfg = {}
    tests = cfg.get("tests") if isinstance(cfg, dict) else None
    return ["tests.%s" % name for name in sorted(tests)] if isinstance(tests, dict) else []


def process_limit(lines):
    """Red team 9, C1: the plain limit the owner is told when a contract run found setup processes still running
    after its setup steps, or could not look for them; None when every run looked and found none."""
    runs = [line for line in lines if line.get("kind") == "contract_run" and isinstance(line.get("setup_processes"), dict)]
    found = [r for r in runs if r["setup_processes"].get("found")]
    unchecked = [r for r in runs if not r["setup_processes"].get("checked")]
    if not found and not unchecked:
        return None
    goals = sorted({str(r.get("goal")) for r in found + unchecked if r.get("goal")})
    parts = []
    if found:
        parts.append("%s found setup processes still running after setup and stopped them"
                     % lib._count_phrase(len(found), "%d contract run", "%d contract runs"))
    if unchecked:
        parts.append("%s could not look for them" % lib._count_phrase(len(unchecked), "%d contract run",
                                                                       "%d contract runs"))
    said = "; ".join(parts)
    if all(r["setup_processes"].get("sandboxed", True) for r in found + unchecked):
        rest = ("Those checks ran in a new folder and on new ports no setup process could write or listen on, but a "
                "setup process that escaped could not be ruled out: it could still call its run's gateway while the "
                "check ran.")
    else:
        rest = ("Those checks ran in a new folder and on new ports, but some ran with the sandbox off, so a setup "
                "process that escaped could not be ruled out: it could still change that folder.")
    return "%s (%s). %s" % (said[0].upper() + said[1:], ", ".join(goals) or "no goal named", rest)


def facts(build_dir):
    """Everything the owner may be told about a build, computed from its sealed record. Read only.

    Raises RecordNotTrusted when any line is not sealed or the chain is broken."""
    build_dir = Path(build_dir)
    text = sealed_record(build_dir)
    lines = [json.loads(raw) for raw in text.splitlines() if raw.strip()]
    for line in lines:
        line.pop("seal", None)
    read = lib._read_text(text, build_dir)
    meta = lib.load_meta(build_dir)
    spans = read["spans"]
    calls = [s for s in spans if s.get("kind") == "agent_call" and not lib.kit_helper_call(s)]
    status_of = lambda s: str(s.get("status") or "running").split(" ")[0]  # noqa: E731
    by_role = {}
    for span in calls:
        role = str(span.get("actor") or "unknown")
        entry = by_role.setdefault(role, {"calls": 0, "models": [], "runners": [], "companies": []})
        entry["calls"] += 1
        for key, value in (("models", span.get("model")), ("runners", span.get("runner")),
                           ("companies", _family(span))):
            if isinstance(value, str) and value and value not in entry[key]:
                entry[key].append(value)
    builder_families = sorted({_family(s) for s in calls if str(s.get("actor") or "").lower().startswith(BUILDER_ROLES)})
    reviews = []
    for span in calls:
        role = str(span.get("actor") or "")
        if role not in REVIEW_ROLES:
            continue
        family = _family(span)
        status = status_of(span)
        same = family in builder_families or family == "unknown"
        reviews.append({"role": role, "piece": span.get("node"), "try": span.get("iteration"),
                        "call": span.get("call"), "model": span.get("model"), "company": family,
                        "status": status if status in CLOSED else "open",
                        "same_company_as_builder": same,
                        # a failed or open outside call never counts as an independent review
                        "counts_as_independent": status == "done" and not same and bool(builder_families)})
    commands = [s for s in spans if s.get("kind") == "command"]
    test_steps = {}
    for span in commands:
        step = span.get("step")
        if isinstance(step, str) and step.startswith("tests.") and status_of(span) in CLOSED:
            test_steps[step] = {"step": step, "passed": status_of(span) == "done" and span.get("exit_code") in (0, None),
                                "exit_code": span.get("exit_code")}
    runs = [s for s in spans if s.get("kind") == "tests_run"]
    checks = {}
    for span in spans:
        if span.get("kind") == "check" and isinstance(span.get("node"), str):
            checks[span["node"]] = {"piece": span["node"], "passed": list(span.get("passed") or []),
                                    "failed": list(span.get("failed") or [])}
    results = list(test_steps.values())
    if runs:
        results.append({"step": "the engine's fast tests", "passed": runs[-1].get("exit_code") == 0,
                        "exit_code": runs[-1].get("exit_code")})
    for item in checks.values():
        results.append({"step": "piece %s's own check" % item["piece"], "passed": not item["failed"],
                        "exit_code": None, "goals_passed": len(item["passed"]), "goals_failed": len(item["failed"])})
    plan = []
    try:
        plan = json.loads((build_dir / "plan.json").read_text(encoding="utf-8")).get("pieces") or []
    except (OSError, ValueError, AttributeError):
        plan = []
    plan = plan if isinstance(plan, list) else []
    planned_pieces = [str(p.get("id")) for p in plan if isinstance(p, dict) and p.get("id")]
    planned_steps = _planned_steps(build_dir, meta)
    not_checked = []
    for step in planned_steps:
        if step not in test_steps:
            not_checked.append("The test step %s in the settings has no result on the record." % step)
    for piece in planned_pieces:
        if piece not in checks:
            not_checked.append("Piece %s in the plan has no check result on the record." % piece)
    goals = lib.goals_board(build_dir, plan)
    summary = goals.get("summary") or {}
    goal_items = goals.get("items") or []
    for item in goal_items:
        if item["result"] in ("undecided", "not_yet"):
            not_checked.append("Goal %s has not been checked yet." % item["id"])
        elif item["result"] == "waiting":  # Factory 5: built, and its check is the owner's (or the AI's, then the owner's)
            not_checked.append("Goal %s waits for you to try it." % item["id"])
        elif item["result"] == "not_checked":
            reason = (item.get("waiver") or {}).get("reason")
            not_checked.append("Goal %s was not checked for real, by your choice%s." % (
                item["id"], ": %s" % reason.rstrip(".") if reason else ""))
    open_reviews = [r for r in reviews if r["status"] != "done"]
    if open_reviews:
        not_checked.append("%s did not end well or %s still open, so %s not counted as %s." % (
            lib._count_phrase(len(open_reviews), "%d review call", "%d review calls"),
            "is" if len(open_reviews) == 1 else "are", "it is" if len(open_reviews) == 1 else "they are",
            "a review" if len(open_reviews) == 1 else "reviews"))
    items, unexplained = _departures(lines)
    questions = [s for s in spans if s.get("kind") == "wait" and s.get("waiting_on") == "human"]
    finished = any(s.get("kind") == "feature" and status_of(s) == "done" for s in spans)
    counts = {
        "agent calls": len(calls),
        "agent calls finished": len([s for s in calls if status_of(s) == "done"]),
        "agent calls failed or stopped": len([s for s in calls if status_of(s) in ("failed", "stopped")]),
        "agent calls still open": len([s for s in calls if status_of(s) not in CLOSED]),
        "pieces worked on": len({s.get("node") for s in calls if s.get("node")}),
        "pieces in the plan": len(plan),
        "reviews": len(reviews),
        "independent reviews": len([r for r in reviews if r["counts_as_independent"]]),
        "commands": len(commands),
        "test results": len(results),
        "test results passed": len([r for r in results if r["passed"]]),
        "test results failed": len([r for r in results if not r["passed"]]),
        "questions to the owner": len(questions),
        "questions still open": len([s for s in questions if status_of(s) not in CLOSED]),
        "goals": summary.get("total", 0),
        "goals passed": summary.get("passed", 0),
        "goals failed": summary.get("failed", 0),
        "goals couldn't tell": summary.get("couldnt_tell", 0),
        "goals not checked for real": summary.get("not_checked", 0),
        "goals not checked yet": summary.get("waiting", 0),
        "departures": len(items),
        "departures unexplained": len(unexplained),
    }
    every_planned = all(step in test_steps for step in planned_steps) and all(p in checks for p in planned_pieces)
    all_tests = bool(results) and every_planned and all(item["passed"] for item in results)
    all_goals = bool(summary.get("total")) and summary.get("passed") == summary.get("total")
    independent = (bool(reviews) and bool(builder_families) and all(r["counts_as_independent"] for r in reviews))
    flags = {
        "independent_reviews": independent,
        "all_tests_pass": all_tests,
        "all_goals_passed": all_goals,
        "works": all_goals and all_tests,
        "finished": finished,
        "ready_to_ship": finished and all_goals and all_tests and independent and not unexplained,
        "secure": False,
    }
    failed = []
    for item in goal_items:
        if item["result"] == "failed":
            failed.append("Goal %s failed: %s" % (item["id"], item["result_text"]))
    for item in results:
        if not item["passed"]:
            failed.append("The test result %s failed." % item["step"])
    for span in calls:
        if status_of(span) in ("failed", "stopped"):
            failed.append("The agent call %s (%s) %s." % (span.get("call") or span.get("span_id"),
                                                          span.get("actor") or "unknown role", status_of(span)))
    return {
        "build": "%s/%s" % (build_dir.parent.name, build_dir.name),
        "title": meta.get("title"),
        "counts": counts,
        "models_by_role": by_role,
        "builder_companies": builder_families,
        "reviews": reviews,
        "tests": results,
        "planned_test_steps": planned_steps,
        "planned_pieces": planned_pieces,
        "goals": {"summary": summary.get("text"), "total": summary.get("total", 0),
                  "items": [{"id": i["id"], "result": i["result"], "label": i.get("check_label") if i["result"] == "checked" else i["result_label"],
                             "text": i["result_text"], "reasons": list(i.get("reasons") or []),
                             "claim": i.get("claim"), "badges": [b["label"] for b in i.get("badges") or []]}
                            for i in goal_items]},
        "failed": failed,
        "not_checked": not_checked,
        "departures": [lib.departure_text(line) for line in items],
        "warnings": list(goals.get("warnings") or []),
        "flags": flags,
        "sandboxed": (goals.get("sandbox") or {}).get("label") == lib.SANDBOX_LABEL,
        "process_limit": process_limit(lines),
        "owner_decisions": _owner_decisions(build_dir),
    }


def _owner_decisions(build_dir):
    """Issues 13 and 35: the owner's recorded decisions in the owner's words with what each covers, and the spending
    rules and usage answers (decide.echo_lines, spend.summary_lines), from the sealed record."""
    out = []
    for name, getter in (("decide", "echo_lines"), ("spend", "summary_lines")):
        try:
            module = __import__(name)
            out.extend(getattr(module, getter)(build_dir))
        except Exception:
            continue
    return out


def facts_text(data):
    out = ["Facts for %s, computed from the sealed record by factory report --for owner." % data["build"]]
    out.append("Counts: " + "; ".join("%s %d" % (name, value) for name, value in data["counts"].items()) + ".")
    out.append("Models by role:")
    if not data["models_by_role"]:
        out.append("  none on the record")
    for role, entry in sorted(data["models_by_role"].items()):
        out.append("  %s: %s (%s)" % (role, ", ".join(entry["models"]) or "model not recorded",
                                      ", ".join(entry["companies"]) or "company not known"))
    out.append("Reviews (the company behind each one; the builder's company is %s):" % (
        ", ".join(data["builder_companies"]) or "not on the record"))
    if not data["reviews"]:
        out.append("  none on the record")
    for item in data["reviews"]:
        where = "piece %s" % item["piece"] if item.get("piece") else "the build"
        if item.get("try"):
            where += " try %s" % item["try"]
        if item["same_company_as_builder"]:
            who = ", the builder's company or not known"
        else:
            who = ", another company than the builder"
        ended = "" if item["status"] == "done" else ", %s, so not counted" % (
            "still open" if item["status"] == "open" else item["status"])
        out.append("  %s, %s: %s%s%s" % (item["role"], where, item["company"], who, ended))
    out.append("Test results (latest of each):")
    if not data["tests"]:
        out.append("  none on the record")
    for item in data["tests"]:
        out.append("  %s: %s" % (item["step"], "passed" if item["passed"] else "failed"))
    out.append("Goals: %s" % (data["goals"]["summary"] or "no goal results on the record"))
    out.append("What was not checked:")
    for text in data["not_checked"] or ["nothing planned is missing a result"]:
        out.append("  " + text)
    out.append("Departures from the rules:")
    if not data["departures"]:
        out.append("  none on the record")
    for text in data["departures"]:
        out.append("  " + text)
    if data.get("process_limit"):
        out.append("Setup processes: %s" % data["process_limit"])
    out.append("What the owner decided, as recorded:")
    for text in data.get("owner_decisions") or ["nothing recorded"]:
        out.append("  " + text)
    flags = data["flags"]
    out.append("Flags: independent reviews %s; all tests pass %s; all goals passed %s; finished %s; ready to ship %s."
               % tuple("yes" if flags[key] else "no" for key in ("independent_reviews", "all_tests_pass",
                                                                 "all_goals_passed", "finished", "ready_to_ship")))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# the message to the owner: a fixed template filled from the facts
# ---------------------------------------------------------------------------

def _quote(text, limit=300):
    return '"%s"' % " ".join(str(text).split())[:limit].replace('"', "'")


def owner_message(data):
    """The message to the owner, written only from the facts. Every sentence comes from this template."""
    counts = data["counts"]
    out = ["Update on build %s, written by Factory from its sealed record." % data["build"], ""]
    out.append("Results per goal:")
    goals = data["goals"]["items"]
    if not goals:
        out.append("- No goal has a result on the record yet.")
    for item in goals:
        line = "- %s: %s." % (item["id"], item["label"])
        if item["result"] == "couldnt_tell" and item["reasons"]:
            line = "- %s: %s, because %s." % (item["id"], item["label"], "; ".join(item["reasons"][:2]))
        if item["badges"]:
            line += " Badges: %s." % ", ".join(item["badges"])
        if item.get("claim"):
            line += " Its contract claims: %s." % _quote(item["claim"])
        out.append(line)
    if data["goals"]["summary"]:
        out.append(data["goals"]["summary"])
    out += ["", "What failed:"]
    out += ["- " + text for text in data["failed"]] or ["- Nothing on the record failed."]
    out += ["", "What was not checked:"]
    out += ["- " + text for text in data["not_checked"]] or ["- Every planned test step, piece and goal has a result "
                                                              "on the record."]
    out += ["", "Counts from the record:"]
    out.append("- %s, %s; %s, %s from another company than the builder that ended well."
               % (lib._count_phrase(counts["agent calls"], "%d agent call", "%d agent calls"),
                  lib._count_phrase(counts["agent calls failed or stopped"], "%d agent call failed or stopped",
                                    "%d agent calls failed or stopped"),
                  lib._count_phrase(counts["reviews"], "%d review", "%d reviews"),
                  lib._count_phrase(counts["independent reviews"], "%d independent review",
                                    "%d independent reviews")))
    out.append("- %s: %s, %s."
               % (lib._count_phrase(counts["test results"], "%d test result", "%d test results"),
                  lib._count_phrase(counts["test results passed"], "%d test result passed",
                                    "%d test results passed"),
                  lib._count_phrase(counts["test results failed"], "%d test result failed",
                                    "%d test results failed")))
    out.append("- %s, %s."
               % (lib._count_phrase(counts["departures"], "%d departure from the rules",
                                    "%d departures from the rules"),
                  lib._count_phrase(counts["departures unexplained"], "%d departure unexplained",
                                    "%d departures unexplained")))
    out += ["", "Limits:"]
    out += ["- " + text for text in (LIMITS_SANDBOXED if data.get("sandboxed") else LIMITS)]
    if data.get("process_limit"):
        out.append("- " + data["process_limit"])
    for warning in data["warnings"]:
        out.append("- " + warning.rstrip(".") + ".")
    if not data["flags"]["finished"]:
        out.append("- The build is not closed yet.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# checking a draft
# ---------------------------------------------------------------------------

def _models_in_facts(data):
    words = set()
    for entry in data["models_by_role"].values():
        for value in entry["models"] + entry["runners"]:
            words.add(value.lower())
    for item in data["reviews"]:
        if isinstance(item.get("model"), str):
            words.add(item["model"].lower())
    return words


def _number(text):
    text = text.lower()
    if text in NUMBER_WORDS:
        return NUMBER_WORDS[text]
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return int(value) if value.is_integer() else value


def _field_after(text):
    """The field the words at the start of `text` count, or None."""
    rest = _LEAD_RE.sub("", text, count=1)
    for field, pattern in COUNT_WORDS:
        if re.match(pattern, rest, re.I):
            return field
    return None


def _field_value(data, field):
    counts = data["counts"]
    if field == "pieces":
        return {counts["pieces worked on"], counts["pieces in the plan"]}
    return {counts.get(field)}


_WHOLE_BEFORE_RE = re.compile(r"\b(?:of|out of)\s+$", re.I)
_WHOLE_OF = {"goals passed": "goals", "goals failed": "goals", "goals couldn't tell": "goals",
             "goals not checked for real": "goals", "goals not checked yet": "goals",
             "test results passed": "test results", "test results failed": "test results",
             "agent calls finished": "agent calls", "agent calls failed or stopped": "agent calls",
             "agent calls still open": "agent calls", "independent reviews": "reviews",
             "pieces in the plan": "pieces", "questions still open": "questions to the owner",
             "departures unexplained": "departures"}
_WORD_NUMBER_RE = re.compile(r"\b(%s)\b" % "|".join(NUMBER_WORDS), re.I)


def _numbers(text):
    """[(start, end, word, value)] for every number written in digits or words, in order."""
    found = []
    for match in NUMBER_RE.finditer(text):
        found.append((match.start(), match.end(), match.group(1), _number(match.group(1))))
    for match in _WORD_NUMBER_RE.finditer(text):
        found.append((match.start(), match.end(), match.group(1), NUMBER_WORDS[match.group(1).lower()]))
    return sorted(found)


def check_message(message, data):
    """[plain problem lines] for a draft message; empty when every claim in it matches the facts."""
    problems = []
    models = _models_in_facts(data)
    stripped = message
    for match in MODEL_WORD_RE.finditer(message):
        word = match.group(0)
        if not any(word.lower() in known for known in models):
            problems.append("The model name \"%s\" is not in the facts: no call on the record used it." % word)
        stripped = stripped.replace(word, " " * len(word))
    # goal ids such as G1.2 and call names such as N1.maker.2 are names, not counts
    stripped = re.sub(r"\b[A-Za-z][\w-]*\d[\w.-]*", lambda m: " " * len(m.group(0)), stripped)
    reported = set()
    numbers = _numbers(stripped)
    for start, end, word, value in numbers:
        after = stripped[end:end + 80]
        before = stripped[max(0, start - 12):start]
        fraction = _FRACTION_RE.match(after)
        if fraction:
            # "2 of 6 goals passed": the 2 counts the outcome
            field = _field_after(after[fraction.end():])
        else:
            field = _field_after(after)
            if field is not None and _WHOLE_BEFORE_RE.search(before):
                # ... and the 6 counts the whole
                field = _WHOLE_OF.get(field, field)
        shown = word if word.isdigit() else "\"%s\" (%s)" % (word, value)
        if field is None:
            if word.lower() in LOOSE_WORDS:
                continue
            if word.lower() not in reported:
                reported.add(word.lower())
                problems.append("The number %s does not say what it counts in words the facts use (for example "
                                "goals passed, test results, agent calls, reviews), so it cannot be checked against "
                                "the record." % shown)
            continue
        allowed = sorted(v for v in _field_value(data, field) if v is not None)
        if value not in allowed:
            problems.append("The number %s is given for %s, but the facts say %s." % (
                shown, field, " or ".join(str(v) for v in allowed) or "nothing"))
    for flag, pattern, label, why in CLAIMS:
        found = pattern.search(message)
        if found and not data["flags"].get(flag):
            problems.append("The words \"%s\" (%s) are not allowed here: %s, and the record does not show that."
                            % (found.group(0).strip(), label, why))
    return problems


class MessageNotTrusted(lib.FactoryError):
    def __init__(self, message):
        lib.FactoryError.__init__(self, lib.EXIT.NO, message, "outbox message not trusted")


def verified_message(build_dir, name):
    """The text of one outbox message, checked right before use (red team 5, S-H2): the record is whole
    (sealed_record), a sealed owner_message line names the file, and the file's fingerprint is still the one
    that line holds. Raises RecordNotTrusted or MessageNotTrusted with a plain message otherwise."""
    build_dir = Path(build_dir)
    sealed_record(build_dir)
    outbox = Path(os.path.realpath(str(build_dir / "outbox")))
    given = Path(str(name))
    target = given if given.is_absolute() else (
        build_dir / given if given.parts[:1] == ("outbox",) else build_dir / "outbox" / given)
    if os.path.islink(str(target)) or Path(os.path.realpath(str(target))).parent != outbox:
        raise MessageNotTrusted("factory: report: %s is not a message in the outbox of this build" % name)
    rel = "outbox/" + target.name
    line = None
    for item in lib._trusted_lines(build_dir):
        if item.get("kind") == "owner_message" and item.get("file") == rel and item.get("generated") is True:
            line = item
    if line is None:
        raise MessageNotTrusted("factory: report: no sealed record line names %s, so it is not a message Factory "
                                "wrote. Nothing was shown." % rel)
    try:
        data = target.read_bytes()
    except OSError:
        raise MessageNotTrusted("factory: report: the outbox message %s cannot be read" % rel)
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), str(line.get("sha256") or "")):
        raise MessageNotTrusted("factory: report: the outbox message %s was changed after Factory wrote it (its "
                                "fingerprint is not the one on the record). Nothing was shown; do not send it. "
                                "Write it again with factory report --for owner --message." % rel)
    # red team 6, H6: the facts the message was written from must still be the facts now. A later failed check,
    # a reopened call or a changed result makes its words false, so it is not shown.
    sealed = line.get("facts_sha256")
    if not isinstance(sealed, str) or not sealed:
        raise MessageNotTrusted("factory: report: the record line for %s holds no fingerprint of the facts the "
                                "message was written from, so Factory cannot tell they still hold. Nothing was "
                                "shown. Write it again with factory report --for owner --message." % rel)
    if not hmac.compare_digest(facts_fingerprint(facts(build_dir)), sealed):
        raise MessageNotTrusted("factory: report: the facts changed since this message was written (%s), so what "
                                "it says may no longer be true. Nothing was shown; do not send it. Write a new one "
                                "with factory report --for owner --message." % rel)
    return data.decode("utf-8", "replace")


def facts_fingerprint(data):
    """The sha256 of the canonical facts (sorted keys): sealed on each owner_message line."""
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def _outbox_name(build_dir):
    folder = Path(build_dir) / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    number = 1
    while (folder / ("%03d.md" % number)).exists():
        number += 1
    return folder / ("%03d.md" % number)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="factory report", add_help=False, allow_abbrev=False)
    parser.add_argument("--for", dest="audience")
    parser.add_argument("--message", dest="write_message", action="store_true")
    parser.add_argument("--check-message", dest="message")
    parser.add_argument("--show-message", dest="show")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--build")
    parser.add_argument("-h", "--help", action="store_true")
    try:
        args, extra = parser.parse_known_args(argv)
    except SystemExit:
        sys.stderr.write("factory: report: those flags are not understood (try: factory report --help)\n")
        return lib.EXIT.USAGE
    if args.help:
        sys.stdout.write(__doc__.split("\n\n", 1)[1].split("Python 3.9")[0])
        return lib.EXIT.OK
    if extra:
        sys.stderr.write("factory: report: unknown arguments %s (try: factory report --help)\n" % " ".join(extra))
        return lib.EXIT.USAGE
    if args.show is not None:
        if args.audience is not None or args.message is not None or args.write_message or args.dry_run:
            sys.stderr.write("factory: report: --show-message goes on its own (with --build)\n")
            return lib.EXIT.USAGE
        try:
            build = lib.select_build(args.build)
            # red team 7, M1: one shared record lock through checking the record, hashing the facts and writing
            # every byte, so no line can be added between the check and the words the owner reads
            with lib.shared_record_lock(build.dir):
                sys.stdout.write(verified_message(build.dir, args.show))
                sys.stdout.flush()
        except lib.FactoryError as exc:
            sys.stderr.write(exc.line() + "\n")
            return exc.code
        return lib.EXIT.OK
    if (args.audience is None) == (args.message is None):
        sys.stderr.write("factory: report: give --for owner to print the facts (add --message to write the message "
                         "to the owner), or --check-message <file> to check a draft against them\n")
        return lib.EXIT.USAGE
    if args.audience is not None and args.audience != "owner":
        sys.stderr.write("factory: report: the only report so far is --for owner\n")
        return lib.EXIT.USAGE
    if args.write_message and args.audience is None:
        sys.stderr.write("factory: report: --message goes with --for owner\n")
        return lib.EXIT.USAGE
    if args.message is not None and args.dry_run:
        sys.stderr.write("factory: report: --check-message never saves a draft, so --dry-run is not needed. To put a "
                         "message in the outbox, use factory report --for owner --message.\n")
        return lib.EXIT.USAGE
    try:
        build = lib.select_build(args.build)
        # red team 8, M1: every direct report is computed under one shared record lock, so the record check,
        # the facts and the goals board (lib.goals_board, read inside facts) all come from the same record, and
        # what is printed from them is printed before any line can be added
        with lib.shared_record_lock(build.dir):
            data = facts(build.dir)
            if args.audience == "owner" and not args.write_message:
                sys.stdout.write((json.dumps(data, indent=2, sort_keys=True) if args.json else facts_text(data))
                                 + "\n")
                sys.stdout.flush()
                return lib.EXIT.OK
            message = owner_message(data) if args.write_message else None
            if args.write_message and args.dry_run:
                sys.stdout.write(message)
                sys.stdout.write("(Not saved: --dry-run.)\n")
                sys.stdout.flush()
                return lib.EXIT.OK
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        return exc.code
    if args.write_message:
        target = _outbox_name(build.dir)
        with open(str(target), "x", encoding="utf-8") as stream:
            stream.write(message)
        facts_hash = facts_fingerprint(data)
        stamp = lib.now()
        lib.append(build.dir, {"kind": "owner_message", "actor": "kit", "status": "done", "start": stamp,
                               "end": stamp, "file": "outbox/" + target.name, "generated": True,
                               "sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
                               "facts_sha256": facts_hash})
        # red team 8, M1: the append above takes the record's exclusive lock, so the shared lock is taken again
        # and the new message is printed only through verified_message: a line added since the facts were read
        # makes it refuse, and the owner never sees words the record no longer backs
        try:
            with lib.shared_record_lock(build.dir):
                text = verified_message(build.dir, target.name)
                sys.stdout.write(text)
                sys.stdout.write("Saved to the outbox: %s\n" % target)
                sys.stdout.flush()
        except lib.FactoryError as exc:
            sys.stderr.write(exc.line() + "\n")
            sys.stderr.write("factory: report: the message was saved to %s, but the record changed before it could "
                             "be shown, so it was not shown and must not be sent. Write a new one with factory "
                             "report --for owner --message.\n" % target)
            return exc.code
        return lib.EXIT.OK
    path = Path(args.message)
    try:
        message = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("factory: report: the message file cannot be read: %s\n" % args.message)
        return lib.EXIT.MISSING
    if not message.strip():
        sys.stderr.write("factory: report: the message file is empty: %s\n" % args.message)
        return lib.EXIT.EMPTY
    problems = check_message(message, data)
    if problems:
        sys.stdout.write("The draft does not match the record for %s. Nothing was put in the outbox.\n"
                         % data["build"])
        for line in problems:
            sys.stdout.write("  - %s\n" % line)
        sys.stdout.write("Run factory report --for owner to see the facts.\n")
        return lib.EXIT.NO
    sys.stdout.write("The draft matches the record for %s. It was not saved: only the message Factory writes "
                     "(factory report --for owner --message) goes to the outbox.\n" % data["build"])
    return lib.EXIT.OK


if __name__ == "__main__":
    sys.exit(main())
