#!/usr/bin/env python3
"""Owner messages checked against the record (issue 30).

    factory report --for owner [--json] [--build project/id]
    factory report --check-message <file> [--dry-run] [--build project/id]

`--for owner` prints the facts the code computes from the build's record: counts, the models
each role used, the company behind every review, test results, goal results, departures from the
rules, and four flags (independent reviews, all tests pass, all goals passed, finished).

`--check-message` reads a draft message to the owner and compares it with those facts. Every
number and every model name in it must appear in the facts, and these words are allowed only
when their flag is true: "independent" (independent reviews), "all tests pass" (all tests pass),
"proven" and "verified" (all goals passed), "done" (finished). A message that passes is saved in
the build's outbox folder as a new file; nothing else writes there. A message that fails gets one
plain line per problem and nothing is saved.

Python 3.9, standard library only.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import factorylib as lib  # noqa: E402

REVIEW_ROLES = ("checker", "plan-reviewer", "test-writer", "stuck-diagnosis", "final-reviewer", "public-reviewer")
BUILDER_ROLES = ("maker", "builder")
CLOSED = ("done", "failed", "stopped")
MODEL_WORD_RE = re.compile(
    r"\b(?:claude|opus|sonnet|haiku|fable|gpt|codex|gemini|qwen|llama|deepseek|mistral|grok|kimi|glm|o[134])"
    r"(?:[\w.:/-]*\w)?", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(?![\w])")
NUMBER_WORDS = {"zero": 0, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
                "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}
GUARDED = (
    (re.compile(r"\bindependent(?:ly)?\b", re.I), "independent_reviews", "independent",
     "every review on the record must come from another company than the builder"),
    (re.compile(r"\b(?:all|every)(?: of)?(?: the)? tests? (?:pass|passed|passes|passing|are passing|were passing|"
                r"are green|green)\b", re.I),
     "all_tests_pass", "all tests pass", "the latest run of every test step on the record must have passed"),
    (re.compile(r"\bprove[dn]\b", re.I), "all_goals_passed", "proven",
     "every goal must have passed its contract"),
    (re.compile(r"\bverified\b", re.I), "all_goals_passed", "verified",
     "every goal must have passed its contract"),
    (re.compile(r"\bdone\b", re.I), "finished", "done", "the build must be closed with factory finish"),
)


def _family(span):
    family = lib.model_family(span.get("runner"), span.get("model"))
    return family or "unknown"


def facts(build_dir):
    """Everything the owner may be told about a build, computed from its record. Read only."""
    build_dir = Path(build_dir)
    read = lib.read_build(build_dir)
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
        reviews.append({"role": role, "piece": span.get("node"), "try": span.get("iteration"),
                        "model": span.get("model"), "company": family,
                        "same_company_as_builder": family in builder_families or family == "unknown"})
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
    goals = lib.goals_board(build_dir, plan if isinstance(plan, list) else [])
    summary = goals.get("summary") or {}
    departures = lib.departures(build_dir)
    questions = [s for s in spans if s.get("kind") == "wait" and s.get("waiting_on") == "human"]
    finished = any(s.get("kind") == "feature" and status_of(s) == "done" for s in spans)
    counts = {
        "agent calls": len(calls),
        "agent calls finished": len([s for s in calls if status_of(s) == "done"]),
        "agent calls failed or stopped": len([s for s in calls if status_of(s) in ("failed", "stopped")]),
        "agent calls still open": len([s for s in calls if status_of(s) not in CLOSED]),
        "pieces worked on": len({s.get("node") for s in calls if s.get("node")}),
        "pieces in the plan": len(plan) if isinstance(plan, list) else 0,
        "reviews": len(reviews),
        "commands": len(commands),
        "test results": len(results),
        "questions to the owner": len(questions),
        "questions still open": len([s for s in questions if status_of(s) not in CLOSED]),
        "goals": summary.get("total", 0),
        "goals passed": summary.get("passed", 0),
        "goals failed": summary.get("failed", 0),
        "goals couldn't tell": summary.get("couldnt_tell", 0),
        "goals not checked for real": summary.get("not_checked", 0),
        "goals not checked yet": summary.get("waiting", 0),
        "departures": departures["total"],
        "departures unexplained": departures["unexplained"],
    }
    flags = {
        "independent_reviews": bool(reviews) and bool(builder_families)
        and not any(item["same_company_as_builder"] for item in reviews),
        "all_tests_pass": bool(results) and all(item["passed"] for item in results),
        "all_goals_passed": bool(summary.get("total")) and summary.get("passed") == summary.get("total"),
        "finished": finished,
    }
    meta = read.get("meta") or {}
    return {
        "build": "%s/%s" % (build_dir.parent.name, build_dir.name),
        "title": meta.get("title"),
        "counts": counts,
        "models_by_role": by_role,
        "builder_companies": builder_families,
        "reviews": reviews,
        "tests": results,
        "goals": {"summary": summary.get("text"), "total": summary.get("total", 0)},
        "departures": [lib.departure_text(line) for line in departures["items"]],
        "flags": flags,
    }


def facts_text(data):
    out = ["Facts for %s, computed from the record by factory report --for owner." % data["build"]]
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
        out.append("  %s, %s: %s%s" % (item["role"], where, item["company"],
                                       ", the builder's company or not known" if item["same_company_as_builder"]
                                       else ", another company than the builder"))
    out.append("Test results (latest of each):")
    if not data["tests"]:
        out.append("  none on the record")
    for item in data["tests"]:
        out.append("  %s: %s" % (item["step"], "passed" if item["passed"] else "failed"))
    out.append("Goals: %s" % (data["goals"]["summary"] or "no goal results on the record"))
    out.append("Departures from the rules:")
    if not data["departures"]:
        out.append("  none on the record")
    for text in data["departures"]:
        out.append("  " + text)
    flags = data["flags"]
    out.append("Flags: independent reviews %s; all tests pass %s; all goals passed %s; finished %s." % tuple(
        "yes" if flags[key] else "no" for key in ("independent_reviews", "all_tests_pass", "all_goals_passed",
                                                  "finished")))
    return "\n".join(out)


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
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return int(value) if value.is_integer() else value


def check_message(message, data):
    """[plain problem lines] for a draft message; empty when it matches the facts."""
    problems = []
    models = _models_in_facts(data)
    stripped = message
    for match in MODEL_WORD_RE.finditer(message):
        word = match.group(0)
        if not any(word.lower() in known for known in models):
            problems.append("The model name \"%s\" is not in the facts: no call on the record used it." % word)
        stripped = stripped.replace(word, " ")
    text = facts_text(data)
    fact_text = text
    for known in models:
        fact_text = re.sub(re.escape(known), " ", fact_text, flags=re.I)
    allowed = {_number(found) for found in NUMBER_RE.findall(fact_text)}
    allowed.discard(None)
    reported = set()
    for found in NUMBER_RE.findall(stripped):
        value = _number(found)
        if value is not None and value not in allowed and found not in reported:
            reported.add(found)
            problems.append("The number %s is not in the facts for this build." % found)
    for word, value in NUMBER_WORDS.items():
        if re.search(r"\b%s\b" % word, stripped, re.I) and value not in allowed and word not in reported:
            reported.add(word)
            problems.append("The number \"%s\" (%d) is not in the facts for this build." % (word, value))
    for pattern, flag, label, why in GUARDED:
        if pattern.search(message) and not data["flags"][flag]:
            problems.append("The words \"%s\" are not allowed here: %s, and the record does not show that."
                            % (label, why))
    return problems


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
    parser.add_argument("--check-message", dest="message")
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
    if (args.audience is None) == (args.message is None):
        sys.stderr.write("factory: report: give --for owner to print the facts, or --check-message <file> to "
                         "check a draft against them\n")
        return lib.EXIT.USAGE
    if args.audience is not None and args.audience != "owner":
        sys.stderr.write("factory: report: the only report so far is --for owner\n")
        return lib.EXIT.USAGE
    try:
        build = lib.select_build(args.build)
        data = facts(build.dir)
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        return exc.code
    if args.audience == "owner":
        sys.stdout.write((json.dumps(data, indent=2, sort_keys=True) if args.json else facts_text(data)) + "\n")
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
        sys.stdout.write("The message does not match the record for %s. Nothing was put in the outbox.\n"
                         % data["build"])
        for line in problems:
            sys.stdout.write("  - %s\n" % line)
        sys.stdout.write("Run factory report --for owner to see the facts.\n")
        return lib.EXIT.NO
    if args.dry_run:
        sys.stdout.write("The message matches the record for %s. Not saved (--dry-run).\n" % data["build"])
        return lib.EXIT.OK
    target = _outbox_name(build.dir)
    with open(str(target), "x", encoding="utf-8") as stream:
        stream.write(message)
    facts_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
    stamp = lib.now()
    lib.append(build.dir, {"kind": "owner_message", "actor": "kit", "status": "done", "start": stamp,
                           "end": stamp, "file": "outbox/" + target.name,
                           "sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
                           "facts_sha256": facts_hash})
    sys.stdout.write("The message matches the record for %s. Saved to the outbox: %s\n" % (data["build"], target))
    return lib.EXIT.OK


if __name__ == "__main__":
    sys.exit(main())
