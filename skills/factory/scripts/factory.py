#!/usr/bin/env python3
"""factory: the one entry point of the factory kit.

    python3 <kit>/scripts/factory.py <command> [args]

This file owns argument dispatch for every command. The commands init, new,
phase, log and status live here. The others are imported lazily from their own
module (each exposes main(argv) -> int); when a module file is missing the
command says so and exits 2 (SPEC 1.1).

Python 3.9, standard library only. Nothing here deletes or rewrites a file.
"""

import argparse
import importlib
import json
import os
import re
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

COMMAND_HELP = (
    ("init", "write factory.json for this project"),
    ("new", "start a build (or adopt an existing log)"),
    ("phase", "change the build's phase"),
    ("log", "write one line to the log: start, end, event, beat"),
    ("run", "run a program and log it automatically"),
    ("step", "run a command the project's settings define"),
    ("wait", "the wake timer: block until something changes"),
    ("gate", "ask the owner a decision: open, close, sent"),
    ("check", "find agent calls that were missed or never finished"),
    ("status", "show the live board in the terminal"),
    ("dashboard", "open the board in your browser (this computer only, read-only)"),
    ("finish", "mark the build finished (refuses while work is open)"),
    ("hide", "hide a build from the dashboard's build list (nothing is deleted)"),
    ("unhide", "show a hidden build in the build list again"),
    ("preflight", "check that the machine is ready"),
    ("trace-report", "write the run's trace report"),
    ("report-card", "write the run's report card"),
    ("eval", "run and improve deterministic evals: run, show, diagnose, improve"),
    ("plain", "write plain summaries for steps that have none"),
    ("graph", "read and check the plan graph"),
    ("next", "list the pieces that are ready"),
    ("loop", "show the goal loop"),
    ("reopen", "open a piece again"),
    ("start", "start the driver"),
    ("drive", "run the driver"),
    ("stop", "stop the driver"),
    ("tests", "run the project's tests"),
    ("roles", "show which model each role uses"),
    ("lock", "lock the test files"),
    ("conform", "check the build against the rules"),
    ("notice", "send a notice to the owner"),
    ("rules", "the kit's rules: list, audit (which are on trust, and when each was last broken)"),
    ("guard", "block edits outside a piece's files"),
    ("bootstrap", "check the pieces built by hand: run-check, audit"),
    ("contracts", "each goal's acceptance contract: check, show, approve, waive, run"),
    ("services", "check the outside services the gateway carries"),
    ("breaks", "preview the small deliberate breaks Factory makes to test a check"),
    ("research", "look up how others solve a problem: options with sources and one recommendation"),
    ("report", "the facts for the owner, and a check of a draft message against them"),
    ("explore", "let an AI explorer use the app like a person; its findings become proposed tests, never a pass"),
    ("spend", "the owner's spending and usage rules, and the answer to a usage question"),
    ("decide", "record an owner instruction in the owner's words, and what it covers"),
    ("design", "the look of web pieces: status, approve (owner only), fix"),
    ("approve", "build mode: approve the whole plan once (owner only): factory approve plan --note \"...\""),
    ("checked", "record what you saw when you checked a goal yourself, or accept the AI's run (owner only)"),
)
# One fixed table from command to file. A part that is not built yet says so, and a file added
# later is found without changing this file (G0.2).
SEAMS = {
    "graph": "sched", "next": "sched", "loop": "loopview", "reopen": "loop",
    "start": "drive", "drive": "drive", "stop": "drive", "tests": "workspace",
    "roles": "roles", "lock": "lock", "conform": "conform", "notice": "notices",
    "rules": "rules", "guard": "guard", "bootstrap": "bootstrap", "contracts": "contracts",
    "breaks": "mutate",
}
SEAMS["services"] = "gateway"
SEAMS["research"] = "research"
SEAMS["report"] = "report"
SEAMS["explore"] = "explore"
SEAMS["spend"] = "spend"
SEAMS["decide"] = "decide"
SEAMS["design"] = "design"
# Help for the engine commands, printed by factory itself: asking for help never runs a command.
SEAM_HELP = {
    "graph": ("factory graph check [plan folder or GRAPH.yaml] [--json]",
              "Read the plan (GOALS.md and GRAPH.yaml) and report every problem in plain words."),
    "next": ("factory next [--json] [--build project/id]",
             "List which pieces are ready to start, running, or waiting. Needs a build (factory new)."),
    "loop": ("factory loop [--json] [--build project/id]",
             "Show each piece's tries: what was built, which goals passed or failed, what was sent back."),
    "reopen": ("factory reopen <piece> --reason \"why\" [--build project/id]",
               "Give a stopped or finished piece another go. Then run factory drive again."),
    "start": ("factory start [--build project/id]",
              "Run the driver in the background. It starts ready pieces, three at most, until all are done "
              "or something needs you."),
    "drive": ("factory drive [--build project/id]",
              "Run the driver here until every piece is done (exit 0), something needs you (exit 3), "
              "or you stop it (exit 4)."),
    "stop": ("factory stop --driver [--build project/id]",
             "Stop the running driver on purpose. Pieces in progress stop too."),
    "tests": ("factory tests [--times N] [--build project/id]",
              "Run the project's fast tests and record the result."),
    "conform": ("factory conform [--json] [--build project/id]",
                "Compare the plan with what really happened: what was skipped, what was added, "
                "and every departure from the rules."),
    "lock": ("factory lock [add <file>... --node <piece> | change <file> --node <piece> --reason \"why\" "
             "--ruling <planner call> --writer-call <test writer call>] [--build project/id]",
             "List the locked test files and whether each one is still unchanged. On a build run by hand, "
             "add locks test files, and change is the only way to change one: after a planner call that rules "
             "the test wrong and a test writer call that edits it."),
    "rules": ("factory rules list [--status enforced|on-trust] [--json] | audit [--json]",
              "The kit's rules: which ones code enforces (and the named tests that check each) and which are on "
              "trust. audit lists every rule on trust with the last time an incident broke it."),
    "roles": ("factory roles check",
              "Check which model each role uses and that the settings are valid."),
    "bootstrap": ("factory bootstrap run-check <piece> --round N | audit [--before <piece>] | tests-first",
                  "Checks for pieces that were built by hand."),
    "contracts": ("factory contracts check|show|approve|waive|run (see factory contracts help)",
                  "Each goal's acceptance contract in CONTRACTS.json: check that it is whole, show it in plain "
                  "words, approve or waive it (owner only), or run one goal's check for real on one commit."),
    "breaks": ("factory breaks preview <file>... [--root DIR] [--seed S] [--limit N] [--exclude PATH] "
               "[--keep-print] [--json]",
               "List the small deliberate breaks Factory would make in these files to see whether a check "
               "notices them. Test files are never broken. Changes nothing."),
}
SEAM_HELP["research"] = (
    "factory research \"<question>\" [--for plan | --for piece <id>] [--goal <goal id>] "
    "[--build project/id] [--timeout S]",
    "Ask the researcher role to look up, on the web, how others solve this. The question must be listed under "
    "\"research\" in a goal's contract that the owner approved; only that question and the goal's approved "
    "claim are sent, to the researcher's model company and the web services it uses. It returns 2 to 4 options "
    "with sources and one recommendation, saved as research/<id>.md in the build folder. A source counts only "
    "when the researcher's tool trace shows it fetched the page; others are shown as not confirmed.")
SEAM_HELP["report"] = (
    "factory report --for owner [--json] [--message [--dry-run]] [--build project/id] | --check-message <file>",
    "--for owner prints the facts computed from the sealed record: counts, models by role, the company behind "
    "each review and how it ended, test results, goal results, what was not checked, departures and the flags. "
    "It refuses when any record line is not sealed or was changed. --message writes the message to the owner "
    "from a fixed template filled from those facts and saves it in the build's outbox folder; only messages made "
    "this way go there. --check-message checks a draft and never saves it: each number must match the field it "
    "names, model names must be in the facts, and claim words such as independent, all tests pass, proven, "
    "verified, done, ready to ship or secure, and their synonyms, need their flag.")
SEAM_HELP["explore"] = (
    "factory explore <piece> [--commit C] [--timeout S] | list [--json] | accept <finding> --by owner --note \"...\" "
    "--as amendment|test [--goal G1.1]  [--build project/id]",
    "Start the piece's app from a fresh copy of the merged code on a private port and let the explorer role (Claude "
    "with only a headless browser tool) use it like a person, from the owner's approved contracts. Each problem it "
    "reports is sealed as a finding: what it did, what it expected, what happened, a proposed test and a screenshot. "
    "A finding never changes a goal result. accept (owner only) turns one into a proposed contract change or a new "
    "test for the test writer.")
SEAM_HELP["spend"] = (
    "factory spend set --mode keep|save [--lower ROLE=MODEL ...] --note \"...\" | show [--json] | "
    "answer <question id> --choice wait|fallback|raise|stop [--model NAME] [--until TIME]",
    "Your spending and usage rules, set at plan approval and run by you, never by an agent: keep (no role is moved to "
    "a smaller model to save usage) or save (only the roles you list, in that order, never below the model you name). "
    "When a model call stops for a usage limit, Factory launches nothing smaller and skips no step: it asks you once "
    "(wait until the reset time, allow a named fallback once, raise the limit, or stop), and answer records your "
    "choice.")
SEAM_HELP["decide"] = (
    "factory decide \"<the owner's words>\" [--roles maker,planner] [--pieces P1] | confirm <decision> --role R | "
    "--piece P | show [--json]",
    "Record an instruction in your own words and what it covers. A role is covered only when the words name it "
    "(builder, planner, checker, ...) or you confirm it yourself with confirm; anything else asked for is refused and "
    "a ready question is printed. A launch or a settings entry that relies on a decision is refused for a role it does "
    "not cover. factory status and the owner report show what was recorded.")
SEAM_HELP["design"] = (
    "factory design status [--json] | approve <piece> --note \"...\" [--by owner] | fix <piece> [--note \"...\"] "
    "[--build project/id]",
    "The design step for web pieces. Before the builder starts, a designer writes a brief (DESIGN.md) from real "
    "references it finds in one design reference library; after the piece's goals pass, a design reviewer from "
    "another model looks at screenshots of the real app and answers a fixed checklist. Its answer is a finding, never "
    "a pass. A web piece shows Needs a person to check: the look until the owner approves it with design approve "
    "(owner only). design fix sends the findings back to the builder as a new round.")
SEAM_HELP["services"] = (
    "factory services check [--connect] [--json]",
    "List each outside service in the settings: whether the gateway can carry it (anything it cannot carry "
    "is listed as not routed), where its key comes from and whether it is there, and its call limit. "
    "--connect also makes a real connection to each one, without the key.")

MODULES = {
    "run": ("agents", "agents.py"), "step": ("agents", "agents.py"), "wait": ("agents", "agents.py"),
    "gate": ("agents", "agents.py"), "check": ("agents", "agents.py"),
    "preflight": ("preflight", "preflight.py"),
    "trace-report": ("trace_report", "trace_report.py"), "report-card": ("trace_report", "trace_report.py"),
    "eval": ("evals", "evals.py"),
    "plain": ("agents", "agents.py"),
}
READS_CONFIG = ("run", "step", "wait", "gate", "check", "preflight", "eval", "plain")
RECORDS_FAILURES = ("log", "run", "step", "gate", "phase", "check", "eval")


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    """Argument errors become plain `factory:` lines with exit 2, never a usage dump."""

    def error(self, message):
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: %s (try: factory %s --help)" % (
            message, self.prog.replace("factory ", "", 1)), "invalid arguments")


def _parser(prog, description=None):
    return _Parser(prog="factory " + prog, description=description, allow_abbrev=False)


def _fail(code, message, reason=None):
    raise lib.FactoryError(code, "factory: " + message, reason)


def _peek_build(argv):
    for index, item in enumerate(argv):
        if item == "--build" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--build="):
            return item.split("=", 1)[1]
    return None


def _error_target(argv):
    try:
        return lib.select_build(_peek_build(argv)).dir
    except lib.FactoryError:
        return None


def _earliest_time(trace):
    """Earliest timestamp (start or ts) on any readable line of an existing log, or None."""
    best = None
    try:
        with open(str(trace), encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(line, dict):
                    continue
                for key in ("start", "ts"):
                    value = line.get(key)
                    epoch = lib.to_epoch(value) if isinstance(value, str) else None
                    if epoch is not None and (best is None or epoch < best[0]):
                        best = (epoch, value)
    except OSError:
        return None
    return best[1] if best else None


def _read_text_input(value, what):
    """Text for --input / --output: a file path, or - for stdin."""
    if value == "-":
        try:
            text = sys.stdin.read() if sys.stdin is not None else ""
        except (OSError, ValueError, AttributeError):
            text = ""
        if not text:
            _fail(lib.EXIT.EMPTY, "%s - was given but nothing arrived on stdin" % what, "empty input on stdin")
        return text
    path = Path(value)
    if not path.is_file():
        _fail(lib.EXIT.MISSING, "%s file not found: %s" % (what, value), "input file not found")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _fail(lib.EXIT.MISSING, "%s file can't be read: %s" % (what, exc.strerror or exc), "input file unreadable")
    if not text:
        _fail(lib.EXIT.EMPTY, "%s file is empty: %s" % (what, value), "input file is empty")
    return text


def _split_list(text):
    if text is None:
        return None
    return [item.strip() for item in text.split(",") if item.strip()]


# ---------------------------------------------------------------------------
# factory init
# ---------------------------------------------------------------------------

INIT_NEXT = "Next: open factory.json and set tests.fast.cmd, then run factory preflight."
NEW_NEXT = "Next: run factory drive, or ask Claude to run the build. Watch it with factory dashboard."


def cmd_init(argv):
    p = _parser("init", "Write factory.json in the current folder from the kit's template.")
    p.add_argument("--project", help="project name (default: the folder name)")
    args = p.parse_args(argv)
    cwd = Path(os.getcwd())
    target = cwd / "factory.json"
    if target.exists():
        lib.load_config_full(cwd)
        print("factory.json ok")
        return lib.EXIT.OK
    name = args.project if args.project is not None else cwd.name
    if not lib.valid_name(name):
        if args.project is None:
            _fail(lib.EXIT.USAGE, 'the folder name "%s" can\'t be used as a project name (letters, digits, '
                  'dot, dash, underscore only). Run: factory init --project <name>' % name,
                  "folder name can't be used as a project name")
        _fail(lib.EXIT.USAGE, 'the project name "%s" can\'t be used (letters, digits, dot, dash, '
              'underscore only)' % name, "project name can't be used")
    example = lib.kit_dir() / "factory.example.json"
    try:
        config = json.loads(example.read_text(encoding="utf-8"))
    except OSError:
        _fail(lib.EXIT.MISSING, "the kit file factory.example.json is missing (%s)" % example,
              "kit template missing")
    except ValueError:
        _fail(lib.EXIT.USAGE, "the kit file factory.example.json is not valid JSON", "kit template invalid")
    config["project"] = name
    lib.validate_project_settings(config, cwd, "factory.example.json")
    try:
        with open(str(target), "x", encoding="utf-8") as stream:
            stream.write(json.dumps(config, indent=2) + "\n")
    except FileExistsError:
        print("factory.json ok")
        return lib.EXIT.OK
    print("factory.json written for project %s" % name)
    print(INIT_NEXT)
    return lib.EXIT.OK


# ---------------------------------------------------------------------------
# factory new
# ---------------------------------------------------------------------------

def _parse_stop(text):
    label, equals, clock = text.rpartition("=")
    match = re.match(r"^(\d{1,2}):(\d{2})$", clock.strip())
    if not equals or not label.strip() or not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        _fail(lib.EXIT.USAGE, '--stop must look like "LABEL=HH:MM" (local time today)', "invalid --stop")
    local = time.localtime(lib.now_epoch())
    epoch = time.mktime((local.tm_year, local.tm_mon, local.tm_mday,
                         int(match.group(1)), int(match.group(2)), 0, 0, 0, -1))
    return {"label": label.strip(), "at": lib.from_epoch(epoch)}


def _normalize_graph(text):
    """Dash-per-line lists rewritten on one line, the same way `factory graph check` reads them."""
    return importlib.import_module("sched").normalize_lists(text)


def _graph_pieces(path, skip):
    """Piece ids of a GRAPH.yaml by plain line matching (no YAML library). See SPEC 4.2."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        _fail(lib.EXIT.MISSING, "graph file not found: %s" % path, "graph file not found")
    text = _normalize_graph(text)
    pieces = []
    in_nodes = False
    current = None
    for raw in text.splitlines():
        if re.match(r"^nodes\s*:", raw):
            in_nodes = True
            continue
        if in_nodes and raw and not raw[0].isspace() and not raw.startswith("#") and not raw.startswith("-"):
            in_nodes = False
        if not in_nodes:
            continue
        match = re.match(r"^\s*-\s*id:\s*([A-Za-z0-9._-]+)", raw)
        if match:
            current = {"id": match.group(1), "empty": False}
            pieces.append(current)
        elif current is not None and re.match(r"^\s*owns_files:\s*\[\s*\]\s*(#.*)?$", raw):
            current["empty"] = True
    chosen = []
    for piece in pieces:
        if piece["empty"] or piece["id"] in skip or piece["id"] in chosen:
            continue
        chosen.append(piece["id"])
    if not chosen:
        _fail(lib.EXIT.EMPTY, "no pieces found in the graph file: %s" % path, "no pieces in graph file")
    return chosen


def _apply_stop_plain(stops, items, allowed):
    """Attach `plain` words to stop times: --stop-plain "GATE B=Release decision" (PAGE-SPEC 4.7)."""
    for item in items:
        label, equals, words = item.rpartition("=")
        label, words = label.strip(), lib.plain_clean(words.strip())
        if not equals or not label or not words:
            _fail(lib.EXIT.USAGE, '--stop-plain must look like "LABEL=WORDS"', "invalid --stop-plain")
        target = [stop for stop in stops if stop["label"] == label]
        if not target:
            _fail(lib.EXIT.USAGE, '--stop-plain names "%s", which no --stop uses' % label, "invalid --stop-plain")
        reasons = lib.plain_label_check(words, allowed)
        if reasons:
            _fail(lib.EXIT.USAGE, "--stop-plain for %s: %s" % (label, reasons[0]), "invalid --stop-plain")
        for stop in target:
            stop["plain"] = words


def _graph_plan(path, skip, allowed):
    """The plan of a staged GRAPH.yaml, checked before anything is created. None for an old-style graph."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        _fail(lib.EXIT.MISSING, "graph file not found: %s" % path, "graph file not found")
    plan, problems = lib.graph_plan(_normalize_graph(text), skip, allowed)
    if problems:
        _fail(lib.EXIT.USAGE, "the graph file has problems:\n  - " + "\n  - ".join(problems),
              "graph file has problems")
    if plan is None:
        print("factory: no stages block in the graph, so the plan has no stages and a plan view shows a flat list of pieces",
              file=sys.stderr)
    return plan


def _store_plan(build_dir, plan):
    if plan is None:
        return
    _path, notice = lib.write_plan(build_dir, plan)
    if notice:
        print(notice, file=sys.stderr)


CONTRACTS_NEEDED = "Write CONTRACTS.json for every goal; see factory contracts help"


def _require_contracts(graph_path):
    """Factory v3: a plan the engine runs needs CONTRACTS.json next to GRAPH.yaml. No setting turns this off."""
    folder = Path(graph_path).parent
    if not (folder / "CONTRACTS.json").is_file():
        _fail(lib.EXIT.NO, "the plan folder %s has no CONTRACTS.json. %s." % (folder, CONTRACTS_NEEDED),
              "plan has no contracts")


def _seed_expected(build_dir, pieces):
    path = build_dir / "expected.jsonl"
    present = set()
    for entry in lib.read_jsonl_tail(path):
        if isinstance(entry.get("call"), str):
            present.add(entry["call"])
    stamp = lib.now()
    for piece in pieces:
        for role in ("maker", "checker"):
            call = "%s.%s.1" % (piece, role)
            if call in present:
                continue
            lib.append_jsonl_locked(path, {"call": call, "node": piece, "role": role, "try": 1,
                                           "added": stamp, "added_by": "graph"})


def _save_request(build_dir, request):
    """The owner's request, once per build, on the sealed record (kind owner_request). A build that already has one
    keeps it: the first words stand."""
    with lib.transaction(build_dir) as tx:
        if any(line.get("kind") == "owner_request" for line in lib.raw_lines(build_dir)):
            print("factory: this build already has the owner's request; it was kept as it is", file=sys.stderr)
            return False
        tx.add({"kind": "owner_request", "actor": "owner", "text": request})
    return True


def owner_request(build_dir):
    """The owner's request from the sealed record, or None (a record with any finding shows none)."""
    return importlib.import_module("steps").owner_request_of(lib.trusted_record(build_dir, readonly=True)[0])


def cmd_new(argv):
    p = _parser("new", "Start a build, or adopt an existing log with --adopt.")
    p.add_argument("build_id")
    p.add_argument("--title")
    p.add_argument("--request", help="the owner's request in his own words, saved once on the sealed record")
    p.add_argument("--project")
    p.add_argument("--repo")
    p.add_argument("--stop", action="append", default=[], metavar="LABEL=HH:MM")
    p.add_argument("--stop-plain", dest="stop_plain", action="append", default=[], metavar="LABEL=WORDS")
    p.add_argument("--adopt", action="store_true")
    p.add_argument("--from-graph", dest="from_graph", metavar="FILE")
    p.add_argument("--skip", action="append", default=[], metavar="ID")
    args = p.parse_args(argv)
    cwd = Path(os.getcwd())

    project = args.project
    if project is None and (cwd / "factory.json").is_file():
        project = lib.load_config_full(cwd)[0].get("project")
    elif (cwd / "factory.json").is_file():
        lib.load_config_full(cwd)
    if not project:
        _fail(lib.EXIT.USAGE, "no project name. Run this in a folder with factory.json, or pass --project.",
              "no project name")
    if not lib.valid_name(project):
        _fail(lib.EXIT.USAGE, 'the project name "%s" can\'t be used (letters, digits, dot, dash, '
              'underscore only)' % project, "project name can't be used")
    if not lib.valid_name(args.build_id):
        _fail(lib.EXIT.USAGE, 'the build id "%s" can\'t be used (letters, digits, dot, dash, '
              'underscore only)' % args.build_id, "build id can't be used")
    stops = [_parse_stop(item) for item in args.stop]
    request = None
    if args.request is not None:
        request = importlib.import_module("steps").request_text(args.request)
        if request is None:
            _fail(lib.EXIT.USAGE, "--request is empty. Give the owner's request in his own words.", "empty --request")
    allowed = lib.plain_words_of(lib.lenient_config(cwd))
    _apply_stop_plain(stops, args.stop_plain, allowed)
    if args.adopt and (not args.title or not stops):
        _fail(lib.EXIT.USAGE, "--adopt needs --title and at least one --stop, so the adopted build "
              "has a headline and stop times.", "--adopt needs a title and a stop time")
    pieces = _graph_pieces(args.from_graph, set(args.skip)) if args.from_graph else None
    plan = _graph_plan(args.from_graph, set(args.skip), allowed) if args.from_graph else None
    if args.from_graph:
        _require_contracts(args.from_graph)

    build_dir = lib.build_dir_of(project, args.build_id)
    trace = build_dir / "trace.jsonl"
    meta_path = build_dir / "build.json"

    def write_meta():
        meta = {"project": project, "build": args.build_id, "title": args.title or args.build_id,
                "repo": args.repo if args.repo else os.getcwd(), "started": lib.now(), "stop_times": stops}
        if args.adopt:
            # the build began when its log began, not when it was taken over
            meta.pop("started")
            first = _earliest_time(trace)
            if first:
                meta["started"] = first
        try:
            with open(str(meta_path), "x", encoding="utf-8") as stream:
                stream.write(json.dumps(meta, indent=2) + "\n")
            return True
        except FileExistsError:
            return False

    if args.adopt:
        if not trace.is_file():
            _fail(lib.EXIT.MISSING, "nothing to adopt: no log at %s" % trace, "nothing to adopt")
        (build_dir / "messages").mkdir(exist_ok=True)
        if not write_meta():
            print("factory: build.json already exists and was kept as it is", file=sys.stderr)
        phase = "intake"
        try:
            phase = lib.board(build_dir, None, lib.lenient_config(cwd))["build"]["phase"] or "intake"
        except lib.FactoryError:
            pass
        lib.append_current(project, args.build_id, phase)
        if request is not None:
            _save_request(build_dir, request)
        if pieces:
            _seed_expected(build_dir, pieces)
        _store_plan(build_dir, plan)
        print(build_dir)
        return lib.EXIT.OK

    if trace.exists():
        _fail(lib.EXIT.NO, "build %s/%s already exists. To take over an existing log, add --adopt."
              % (project, args.build_id), "build already exists")
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / "messages").mkdir(exist_ok=True)
    try:
        with open(str(trace), "x", encoding="utf-8"):
            pass
    except FileExistsError:
        _fail(lib.EXIT.NO, "build %s/%s already exists." % (project, args.build_id), "build already exists")
    write_meta()
    lib.append(build_dir, {"kind": "feature", "actor": "orchestrator", "status": "running",
                           "start": lib.now(), "phase": "intake"})
    if request is not None:
        _save_request(build_dir, request)
    lib.append_current(project, args.build_id, "intake")
    if pieces:
        _seed_expected(build_dir, pieces)
    _store_plan(build_dir, plan)
    print(build_dir)
    print(NEW_NEXT, file=sys.stderr)  # stdout stays the build folder alone, for scripts that read it
    return lib.EXIT.OK


# ---------------------------------------------------------------------------
# factory phase
# ---------------------------------------------------------------------------

def cmd_phase(argv):
    p = _parser("phase", "Change the build's phase.")
    p.add_argument("name")
    p.add_argument("--build")
    args = p.parse_args(argv)
    name = args.name.strip()
    if not name or any(ord(ch) < 32 for ch in name):
        _fail(lib.EXIT.USAGE, "the phase needs a plain name, for example: factory phase build",
              "phase name is empty")
    build = lib.select_build(args)
    cfg = lib.load_config(Path(os.getcwd()))[0]
    findings = lib.unfinished(build.dir, lib.now(), cfg)
    for item in findings:
        print("WARNING " + item["text"])
    with lib.transaction(build.dir) as tx:
        stamp = lib.now()
        closed_open = False
        for span in tx.read()["spans"]:
            if span.get("kind") == "phase" and span.get("status") == "running":
                closed_open = True
                start = lib.to_epoch(span.get("start"))
                closing = {"span_id": span["span_id"], "kind": "phase", "status": "done", "end": stamp}
                if start is not None:
                    closing["duration_s"] = max(0, int(lib.to_epoch(stamp) - start))
                if findings:
                    closing["warn"] = True
                tx.add(closing)
        if findings and not closed_open:
            cur = lib.read_current() or {}
            left = cur.get("phase") if cur.get("build") == build.id else None
            tx.add({"kind": "phase", "actor": "orchestrator", "status": "done", "end": stamp,
                    "phase": left or "unknown", "warn": True})
        tx.add({"kind": "phase", "actor": "orchestrator", "status": "running", "start": stamp,
                "phase": name})
    lib.append_current(build.project, build.id, name)
    print("phase: %s" % name)
    return lib.EXIT.OK


# ---------------------------------------------------------------------------
# factory log
# ---------------------------------------------------------------------------

def _add_span_flags(p):
    p.add_argument("--call")
    p.add_argument("--node")
    p.add_argument("--label")
    p.add_argument("--iteration", type=int)
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--runner")
    p.add_argument("--parent")
    p.add_argument("--waiting-on", dest="waiting_on")
    p.add_argument("--notes")
    p.add_argument("--last")
    p.add_argument("--group")
    p.add_argument("--session")


def _plain_flags(p):
    p.add_argument("--plain")
    p.add_argument("--stop-reason", dest="stop_reason")
    p.add_argument("--next-step", dest="next_step")


def _check_stop_reason(status, stop_reason):
    if stop_reason is None:
        return
    if stop_reason not in lib.STOP_REASONS:
        _fail(lib.EXIT.USAGE, "--stop-reason must be one of: %s" % ", ".join(lib.STOP_REASONS),
              "invalid --stop-reason")
    if status not in ("failed", "stopped"):
        _fail(lib.EXIT.USAGE, "--stop-reason only goes with --status failed or --status stopped",
              "--stop-reason without a failed or stopped status")


def _plain_fields(args, status, kind):
    """Plain fields for a closing line; the notices go to stderr, the exit code is not changed."""
    allowed = lib.plain_words_of(lib.lenient_config(Path(os.getcwd())))
    fields, notices = lib.closing_plain_fields(
        status, kind, args.plain, args.stop_reason, args.next_step, allowed,
        auto_done=lib.AUTO_COMMAND_PLAIN if kind == "command" else None)
    return fields, notices


def _span_fields(args):
    if args.iteration is not None and args.iteration < 1:
        _fail(lib.EXIT.USAGE, "--iteration must be 1 or more", "invalid --iteration")
    if args.waiting_on is not None and not re.match(r"^(human|node:\S+|tool:\S+)$", args.waiting_on):
        _fail(lib.EXIT.USAGE, "--waiting-on must be human, node:<id> or tool:<name>", "invalid --waiting-on")
    return {
        "call": args.call, "node": args.node, "node_label": args.label, "iteration": args.iteration,
        "model": args.model, "effort": args.effort, "runner": args.runner, "parent_id": args.parent,
        "waiting_on": args.waiting_on, "notes": args.notes,
        "last": args.last[:200] if args.last else None,
        "group": lib.plain_clean(args.group, 80) if args.group else None,
    }


def _check_kind(kind):
    if kind not in lib.KINDS:
        _fail(lib.EXIT.USAGE, "--kind must be one of: %s" % ", ".join(lib.KINDS), "invalid --kind")


def _check_closing(status, failure_class, verdict=None):
    if status not in ("done", "failed", "stopped"):
        _fail(lib.EXIT.USAGE, "--status must be one of: done, failed, stopped", "invalid --status")
    if failure_class is not None and failure_class not in lib.FAILURE_CLASSES:
        _fail(lib.EXIT.USAGE, "--failure-class must be one of: %s" % ", ".join(lib.FAILURE_CLASSES),
              "invalid --failure-class")
    if status == "failed" and failure_class is None:
        _fail(lib.EXIT.USAGE, "--status failed needs --failure-class (%s)" % ", ".join(lib.FAILURE_CLASSES),
              "failed status without failure class")
    if verdict is not None and verdict not in lib.VERDICTS:
        _fail(lib.EXIT.USAGE, "--verdict must be approved or rejected", "invalid --verdict")


def _log_start(args):
    _check_kind(args.kind)
    fields = _span_fields(args)
    if args.session:
        fields["session"] = args.session
    if args.kind == "agent_call" and (not args.call or args.input is None):
        _fail(lib.EXIT.USAGE, "an agent call needs --call <id> and --input <prompt file>, so what it was "
              "told is on record.", "agent call without call id or input")
    text = _read_text_input(args.input, "--input") if args.input is not None else None
    build = lib.select_build(args)
    if args.kind == "agent_call" and args.actor == "checker" and (SCRIPT_DIR / "lock.py").is_file():
        refused = importlib.import_module("lock").refusal(build.dir, "sent to the checker")
        if refused:
            _fail(lib.EXIT.NO, refused, "a locked test changed")
    fields.update({"kind": args.kind, "actor": args.actor, "status": "running", "start": lib.now()})
    span_id = lib.append(build.dir, fields, {"in": text} if text is not None else None)
    print(span_id)
    return lib.EXIT.OK


def _closing_fields(args):
    fields = {"failure_class": args.failure_class, "verdict": args.verdict,
              "rubric_pass": _split_list(args.rubric_pass), "rubric_fail": _split_list(args.rubric_fail)}
    for name, flag in (("tokens_in", args.tokens_in), ("tokens_out", args.tokens_out)):
        if flag is not None:
            if flag < 0:
                _fail(lib.EXIT.USAGE, "--tokens-in and --tokens-out must be 0 or more", "invalid token count")
            fields[name] = flag
    return fields


def _log_end(args):
    status = args.status or "done"
    _check_closing(status, args.failure_class, args.verdict)
    _check_stop_reason(status, args.stop_reason)
    text = _read_text_input(args.output, "--output") if args.output is not None else None
    build = lib.select_build(args)
    notices = []
    with lib.transaction(build.dir) as tx:
        span = tx.span(args.span_id)
        if span is None:
            _fail(lib.EXIT.MISSING, "No entry with that id in this build: %s" % args.span_id, "unknown span id")
        if span.get("status") != "running":
            _fail(lib.EXIT.NO, "That entry is already closed: %s" % args.span_id, "span already closed")
        rule_fields = {}
        if span.get("kind") == "incident":
            rule_fields = _incident_rule(args.rule or span.get("rule"), args.rule_status, args.rule_test)
            rule_fields["rule"] = rule_fields["rule_id"]
        elif args.rule or args.rule_status or args.rule_test:
            _fail(lib.EXIT.USAGE, "--rule, --rule-status and --rule-test are for closing an incident; %s is not "
                  "one" % args.span_id, "rule flags on a span that is not an incident")
        end = lib.now()
        fields = _closing_fields(args)
        fields.update(rule_fields)
        fields.update({"span_id": args.span_id, "status": status, "end": end})
        extra, notices = _plain_fields(args, status, span.get("kind"))
        fields.update(extra)
        if args.notes:
            fields["notes"] = args.notes
        start = lib.to_epoch(span.get("start"))
        if start is not None:
            fields["duration_s"] = max(0, int(lib.to_epoch(end) - start))
        tx.add(fields, {"out": text} if text is not None else None)
        node = span.get("node")
        if args.verdict and isinstance(node, str) and node:
            previous = None
            for item in tx.read()["spans"]:
                if item.get("kind") == "iteration" and item.get("node") == node:
                    previous = item
            before = []
            number = 0
            if previous is not None:
                recorded = previous.get("rubric_after")
                if not isinstance(recorded, list):
                    recorded = previous.get("rubric_pass")
                before = list(recorded) if isinstance(recorded, list) else []
                if lib._is_number(previous.get("iteration")):
                    number = int(previous["iteration"])
            after = fields.get("rubric_pass") or []
            tx.add({
                "kind": "iteration", "actor": span.get("actor"), "node": node,
                "node_label": span.get("node_label"), "status": "done", "start": end, "end": end,
                "duration_s": 0, "iteration": number + 1, "rubric_before": before, "rubric_after": after,
                "rubric_pass": after, "rubric_fail": fields.get("rubric_fail") or [],
                "newly_passing": [item for item in after if item not in before],
                "newly_failing": [item for item in before if item not in after],
                "why_not_done": args.why, "failure_class": args.failure_class, "verdict": args.verdict,
            })
    for notice in notices:
        print(notice, file=sys.stderr)
    return lib.EXIT.OK


RECORD_KINDS = lib.RECORD_KINDS
DEPARTURE_KINDS = ("incident", "deviation")
DEPARTURE_FIELDS = (("rule", "rule"), ("expected", "expected"), ("actual", "actual"),
                    ("decided_by", "decided-by"), ("reason", "reason"))
BUILDER_ACTORS = ("maker", "test-writer", "builder")


def _is_builder(name):
    """True for maker, test-writer, builder, with or without a suffix, in any case."""
    text = str(name or "").strip().lower()
    return text.startswith(BUILDER_ACTORS)


INCIDENT_HOW = ("an incident is closed only with a rule id and that rule's status: --rule <id> from "
                "factory rules list (its status comes from the list), or a new id with --rule-status on-trust "
                "(only rules on the list can be enforced)")


def _incident_rule(rule_id, status, test):
    """The rule fields an incident is closed with (issue 34), or a plain refusal that writes nothing."""
    if not (SCRIPT_DIR / "rules.py").is_file():
        _fail(lib.EXIT.USAGE, "the rule list (scripts/rules.py) is not installed, so an incident cannot be "
              "closed. Nothing was written.", "rule list not installed")
    rules = importlib.import_module("rules")
    if rule_id is None or not str(rule_id).strip():
        _fail(lib.EXIT.USAGE, "%s. The rule id is missing. Nothing was written." % INCIDENT_HOW,
              "incident without rule")
    try:
        return rules.incident_rule(rule_id, status, test)
    except ValueError as exc:
        _fail(lib.EXIT.USAGE, "%s. Nothing was written." % exc, "incident rule not valid")


def _call_actor(build_dir, call):
    actor = None
    for line in lib.raw_lines(build_dir):
        if line.get("call") == call and line.get("kind") == "agent_call" and line.get("actor"):
            actor = line.get("actor")
    return actor
VERDICT_FIELDS = (("node", "node"), ("round", "round"), ("verdict", "verdict"),
                  ("judged_by", "judged-by"), ("started_by", "started-by"), ("pid", "pid"),
                  ("content_hash", "content-hash"))


def _record_fields(args):
    """Fields of the record kinds (G0.1, G0.3). Raises a plain refusal when a field is missing."""
    fields = {}
    if args.kind == "incident" and (args.rule is None or not str(args.rule).strip()):
        _fail(lib.EXIT.USAGE, "%s. The rule id is missing. Nothing was written." % INCIDENT_HOW,
              "incident without rule")
    if args.kind in DEPARTURE_KINDS:
        for name, flag in DEPARTURE_FIELDS:
            value = getattr(args, name)
            if value is None or not str(value).strip():
                _fail(lib.EXIT.USAGE, "a %s needs --%s (the %s field is missing). Nothing was written."
                      % (args.kind, flag, name), "%s without %s" % (args.kind, name))
        for name in ("rule", "expected", "actual", "decided_by", "reason", "owner_told", "approved_by"):
            fields[name] = getattr(args, name)
        if args.kind == "incident":
            fields.update(_incident_rule(args.rule, args.rule_status, args.rule_test))
    elif args.kind == "verdict":
        if _is_builder(args.actor):
            _fail(lib.EXIT.USAGE, "a builder (%s) cannot write a verdict. Nothing was written." % args.actor,
                  "verdict written by a builder")
        for name, flag in VERDICT_FIELDS:
            if getattr(args, name) is None:
                _fail(lib.EXIT.USAGE, "a verdict needs --%s (the %s field is missing). Nothing was written."
                      % (flag, name), "verdict without %s" % name)
        if _is_builder(args.judged_by):
            _fail(lib.EXIT.USAGE, "a builder (%s) cannot judge a verdict. Nothing was written." % args.judged_by,
                  "verdict judged by a builder")
    if args.kind == "notice_sent":
        if args.receipt is None or not str(args.receipt).strip():
            _fail(lib.EXIT.USAGE, "a notice_sent needs --receipt (the receipt field is missing). "
                  "Nothing was written.", "notice_sent without receipt")
        if args.via is not None and args.via not in ("connector", "command"):
            _fail(lib.EXIT.USAGE, "--via must be connector or command, not %s (via). Nothing was written."
                  % args.via, "invalid --via")
    if args.round is not None:
        fields["round"] = args.round
    for name in ("receipt", "via", "judged_by", "started_by", "content_hash", "reviewed_tree", "loop_stop", "result", "before"):
        if getattr(args, name) is not None:
            fields[name] = getattr(args, name)
    if args.pid is not None:
        fields["pid"] = args.pid
    if args.sent_back is not None:
        fields["sent_back"] = _split_list(args.sent_back)
    return fields


def _log_event(args):
    _check_kind(args.kind)
    record = _record_fields(args) if args.kind in RECORD_KINDS else {}
    if args.kind == "agent_call" and not args.call:
        _fail(lib.EXIT.USAGE, "an agent call needs --call <id>, so it can be matched to its record.",
              "agent call without call id")
    status = args.status or "done"
    _check_closing(status, args.failure_class, args.verdict)
    _check_stop_reason(status, args.stop_reason)
    fields = _span_fields(args)
    if args.session:
        fields["session"] = args.session
    fields.update(_closing_fields(args))
    extra, notices = _plain_fields(args, status, args.kind)
    fields.update(extra)
    duration = args.duration_s
    if duration is not None and duration < 0:
        _fail(lib.EXIT.USAGE, "--duration-s must be 0 or more", "invalid --duration-s")
    messages = {}
    if args.input is not None:
        messages["in"] = _read_text_input(args.input, "--input")
    if args.output is not None:
        messages["out"] = _read_text_input(args.output, "--output")
    build = lib.select_build(args)
    if args.kind == "verdict" and args.call and _is_builder(_call_actor(build.dir, args.call)):
        _fail(lib.EXIT.USAGE, "call %s was made by a builder, so a verdict cannot be written on it. "
              "Nothing was written." % args.call, "verdict on a builder call")
    stamp = lib.now()
    end = lib.to_epoch(stamp)
    seconds = 0 if duration is None else (int(duration) if float(duration).is_integer() else duration)
    fields.update({"kind": args.kind, "actor": args.actor, "status": status, "end": stamp,
                   "start": lib.from_epoch(end - seconds), "duration_s": seconds})
    fields.update(record)
    if args.why:
        fields["why_not_done"] = args.why
    span_id = lib.append(build.dir, fields, messages or None)
    print(span_id)
    for notice in notices:
        print(notice, file=sys.stderr)
    return lib.EXIT.OK


def _log_beat(args):
    build = lib.select_build(args)
    with lib.transaction(build.dir) as tx:
        span = tx.span(args.span_id)
        if span is None:
            _fail(lib.EXIT.MISSING, "No entry with that id in this build: %s" % args.span_id, "unknown span id")
        if span.get("status") != "running":
            _fail(lib.EXIT.NO, "That entry is already closed: %s" % args.span_id, "span already closed")
        tx.add({"span_id": args.span_id, "status": "running", "last": " ".join(args.text)[:200]})
    return lib.EXIT.OK


def cmd_log(argv):
    p = _parser("log", "Write one line to the build's log.")
    sub = p.add_subparsers(dest="action", parser_class=_Parser)
    sub.required = True

    start = sub.add_parser("start", allow_abbrev=False)
    start.add_argument("--kind", required=True)
    start.add_argument("--actor", required=True)
    _add_span_flags(start)
    start.add_argument("--input", help="prompt file, or - for stdin")
    start.add_argument("--build")

    end = sub.add_parser("end", allow_abbrev=False)
    end.add_argument("span_id")
    end.add_argument("--status")
    end.add_argument("--failure-class", dest="failure_class")
    end.add_argument("--output", help="reply file, or - for stdin")
    end.add_argument("--verdict")
    end.add_argument("--rubric-pass", dest="rubric_pass")
    end.add_argument("--rubric-fail", dest="rubric_fail")
    end.add_argument("--why")
    end.add_argument("--notes")
    end.add_argument("--tokens-in", dest="tokens_in", type=int)
    end.add_argument("--tokens-out", dest="tokens_out", type=int)
    end.add_argument("--rule", help="closing an incident: the rule id it broke (factory rules list)")
    end.add_argument("--rule-status", dest="rule_status")
    end.add_argument("--rule-test", dest="rule_test")
    _plain_flags(end)
    end.add_argument("--build")

    event = sub.add_parser("event", allow_abbrev=False)
    event.add_argument("--kind", required=True)
    event.add_argument("--actor", required=True)
    _add_span_flags(event)
    event.add_argument("--status")
    event.add_argument("--duration-s", dest="duration_s", type=float)
    event.add_argument("--failure-class", dest="failure_class")
    event.add_argument("--verdict")
    event.add_argument("--rubric-pass", dest="rubric_pass")
    event.add_argument("--rubric-fail", dest="rubric_fail")
    event.add_argument("--why")
    event.add_argument("--tokens-in", dest="tokens_in", type=int)
    event.add_argument("--tokens-out", dest="tokens_out", type=int)
    event.add_argument("--input")
    event.add_argument("--output")
    for flag in ("rule", "expected", "actual", "decided-by", "reason", "owner-told", "approved-by",
                 "judged-by", "started-by", "content-hash", "reviewed-tree", "loop-stop", "sent-back",
                 "result", "before", "receipt", "via", "rule-status", "rule-test"):
        event.add_argument("--" + flag, dest=flag.replace("-", "_"))
    event.add_argument("--round", type=int)
    event.add_argument("--pid", type=int)
    _plain_flags(event)
    event.add_argument("--build")

    beat = sub.add_parser("beat", allow_abbrev=False)
    beat.add_argument("span_id")
    beat.add_argument("text", nargs="+")
    beat.add_argument("--build")

    p.formatter_class = argparse.RawDescriptionHelpFormatter
    p.epilog = "\n".join("factory log %s:\n%s" % (name, sub.choices[name].format_help())
                         for name in ("start", "end", "event", "beat"))
    args = p.parse_args(argv)
    handler = {"start": _log_start, "end": _log_end, "event": _log_event, "beat": _log_beat}[args.action]
    return handler(args)


# ---------------------------------------------------------------------------
# factory status
# ---------------------------------------------------------------------------

def render_status(data):
    """The plain-text board (SPEC 5.2)."""
    head_build = data["build"]
    head = ["%s/%s" % (head_build["project"], head_build["id"]), head_build["state_label"]]
    if head_build.get("phase_label"):
        head.append(head_build["phase_label"])
    if head_build.get("elapsed_s") is not None:
        head.append("%s so far" % head_build["elapsed_label"])
    upcoming = [stop for stop in head_build.get("stop_times", []) if stop["mins_left"] >= 0]
    if upcoming:
        nearest = min(upcoming, key=lambda stop: stop["mins_left"])
        head.append("%s in %s" % (nearest["label"], lib.words_for_duration(nearest["mins_left"] * 60)))
    if head_build.get("hidden"):
        head.append("Hidden from the build list")
    lines = ["   ".join(head)]
    goals = data.get("goals") or {}
    if goals.get("summary"):
        lines.append("GOALS  " + goals["summary"]["text"])
    meter = data.get("meter") or {}
    if meter.get("lines") and meter.get("agent_calls") is not None and (meter.get("agent_calls") or meter.get("service_calls")):
        # Factory 5: time and cost so far; a number Factory could not read says so
        lines.append("METER  " + " ".join(meter["lines"]))
        for row in meter.get("roles") or []:
            lines.append("       %s: %d call%s, tokens %s" % (row["role_label"], row["calls"],
                                                          "" if row["calls"] == 1 else "s", row["tokens_text"]))
    for warning in data["warnings"]:
        lines.append("WARNING " + warning)
    waiting = data["waiting_on_you"]
    if waiting:
        lines += ["", "WAITING ON YOU (%d)" % len(waiting)]
        for item in waiting:
            age = ", %s" % lib.words_for_duration(item["mins"] * 60) if item.get("mins") is not None else ""
            tail = "   Suggested: %s" % item["recommend"] if item.get("recommend") else ""
            lines.append("  %s%s: %s%s" % (item["gate"], age, item["question"], tail))
    agents = data["agents"]
    if agents:
        rows = []
        for agent in agents:
            piece = agent["piece_label"]
            if piece != lib.UNRECORDED_PIECE:
                agent = dict(agent, piece_id=None)
            if agent.get("piece_id"):
                piece += " [%s]" % agent["piece_id"]
            last = agent["last"]
            if agent.get("quiet_label"):
                last = ("%s. %s" % (agent["quiet_label"], last)).strip()
            rows.append((agent["state_label"], agent["role_label"], agent["model_label"], piece,
                         "try %d" % agent["loop"] if agent.get("loop") else "",
                         agent["elapsed_label"], last))
        widths = [max(len(row[i]) for row in rows) for i in range(6)]
        lines += ["", "AGENTS"]
        for row in rows:
            cells = [row[i].ljust(widths[i]) for i in range(6)] + [row[6]]
            lines.append("  " + "   ".join(cells).rstrip())
    if goals.get("items"):
        lines += ["", "GOAL RESULTS (checked by Factory itself)" if all(
            (i.get("check_kind") or "factory") == "factory" for i in goals["items"]) else
            "GOAL RESULTS (each says who checked it)"]
        for item in goals["items"]:
            lines.extend(goal_status_lines(item))
        lines.append("  " + goals["pass_means"])
    if data.get("explorer_findings"):
        lines.extend(importlib.import_module("explore").status_lines(data["explorer_findings"]))
    evals = data.get("evals") or []
    if evals:
        rows = [(item["name"], "%d of %d right (%d%%)" % (
                    item["passed"], item["n"], lib.eval_percent(item["passed"], item["n"])),
                 "target met" if item["met"] else "target NOT met", item["when"]) for item in evals]
        widths = [max(len(row[i]) for row in rows) for i in range(3)]
        lines += ["", "EVALS"]
        for row in rows:
            lines.append("  " + "   ".join([row[i].ljust(widths[i]) for i in range(3)] + [row[3]]).rstrip())
    return "\n".join(lines)


def goal_status_lines(item):
    """One goal for the terminal: id, result in plain words, badges, then the claim."""
    result = item["result_label"]
    if item.get("check_label"):
        result = "%s (%s)" % (item["check_label"], result) if item.get("result") != "checked" else item["check_label"]
    elif item.get("check_kind") not in (None, "factory"):
        result += ": " + item.get("result_text", "")
    if item["result"] == "couldnt_tell" and item["reasons"]:
        result += ": " + "; ".join(item["reasons"][:2])
    elif item["result"] == "not_checked" and (item.get("waiver") or {}).get("reason"):
        result += ": " + item["waiver"]["reason"]
    elif item["result"] == "failed":
        bad = [run for run in item["runs"] if run["tone"] == "bad"]
        if bad:
            result += ": " + bad[0]["text"][0].lower() + bad[0]["text"][1:]
    badges = ", ".join(badge["label"] for badge in item["badges"])
    out = ["  %s  %s%s" % (item["id"], result, "   " + badges if badges else "")]
    if item.get("claim"):
        out.append("        Claim: %s" % item["claim"])
    if item.get("check_kind") not in (None, "factory"):
        out.append("        How it is checked: %s" % item.get("check_how"))
        if item.get("result") == "waiting":
            if item.get("try_text"):
                out.append("        Try: %s" % item["try_text"])
            out.append('        Then record it yourself: factory checked %s --note "what you saw"' % item["id"])
        if (item.get("owner_check") or {}).get("note"):
            out.append("        What you saw: %s" % item["owner_check"]["note"])
    for line in item["count_lines"]:
        out.append("        " + line)
    for note in item.get("notes") or []:
        out.append("        Note: " + note)
    return out


def _owner_words(build_dir):
    """The owner's recorded decisions (decide.py) and spending rules and answers (spend.py), as plain lines."""
    out = []
    for name, getter in (("decide", "echo_lines"), ("spend", "summary_lines")):
        try:
            module = importlib.import_module(name)
            lines = getattr(module, getter)(build_dir)
        except Exception:
            continue
        if name == "spend" and len(lines) == 1 and not module.rules(build_dir):
            continue  # nothing recorded: the board stays as it was
        out.extend(lines)
    return out


def cmd_status(argv):
    p = _parser("status", "Show the live board for the current build.")
    p.add_argument("--build")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--raw-lines", dest="raw_lines", action="store_true")
    args = p.parse_args(argv)
    cfg = lib.load_config(Path(os.getcwd()))[0]
    if args.all:
        builds = lib.list_builds(None, None, cfg)
        if not builds:
            print("No builds found under %s." % (lib.home() / "runs"))
            return lib.EXIT.OK
        for item in builds:
            extra = "   %d waiting on you" % item["waiting"] if item["waiting"] else ""
            if item.get("hidden"):
                extra += "   hidden from the build list"
            print("%s/%s   %s   last activity %s%s" % (
                item["project"], item["id"], item["state_label"], item["last_activity"] or "not recorded", extra))
        return lib.EXIT.OK
    build = lib.select_build(args)
    data = lib.board(build.dir, None, cfg)
    asked = owner_request(build.dir)
    owner_words = _owner_words(build.dir)
    if args.json:
        if asked:  # only when there is one, so a build without it gives exactly the board
            data.setdefault("owner_request", asked)
        if args.raw_lines:
            data["raw_lines"] = lib.raw_lines(build.dir)
        if owner_words:
            data["owner_decisions"] = owner_words
        print(json.dumps(data, indent=2))
        return lib.EXIT.OK
    if not lib.read_build(build.dir)["spans"]:
        print("No activity logged yet for %s/%s." % (build.project, build.id))
        for warning in data["warnings"]:
            print("WARNING " + warning)
        return lib.EXIT.OK
    text = render_status(data)
    if asked:
        head, _sep, rest = text.partition("\n")
        text = head + "\nYOU ASKED  " + " ".join(asked.split()) + (("\n" + rest) if rest else "")
    print(text)
    if owner_words:
        # issues 13 and 35: what was recorded from the owner, in the owner's words, and what it covers
        print("What you decided, as recorded:")
        for text in owner_words:
            print("  " + text)
    missing = len(lib.spans_needing_plain(lib.read_build(build.dir)["spans"]))
    if missing:
        print("%d step%s no plain summary yet. Run: factory plain" % (
            missing, " has" if missing == 1 else "s have"))
    return lib.EXIT.OK


_DASH_BUILD_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


def _hide_command(argv, hidden):
    """factory hide / unhide: one list in <Factory home>/config.json; never a build folder or its record."""
    name = "hide" if hidden else "unhide"
    p = _parser(name, "Hide a build from the dashboard's build list. Nothing is deleted: Factory only writes "
                      "its name in the hidden_builds list of your settings file (config.json in the Factory "
                      "home). The build still opens by its link." if hidden else
                "Show a hidden build in the dashboard's build list again (takes it off hidden_builds).")
    p.add_argument("build", help="the build, written project/id")
    args = p.parse_args(argv)
    key = args.build
    if not lib.valid_build_key(key):
        _fail(lib.EXIT.USAGE, "write the build as project/id, for example demo/greeter", "build name is not project/id")
    project, build = key.split("/", 1)
    if hidden and not (lib.build_dir_of(project, build) / "trace.jsonl").is_file():
        _fail(lib.EXIT.MISSING, "no build called %s under %s" % (key, lib.runs_root()), "no such build")
    changed = lib.set_build_hidden(key, hidden)
    if hidden:
        print(("%s is hidden from the build list. Nothing was deleted. To show it again: factory unhide %s"
               % (key, key)) if changed else "%s was already hidden." % key)
    else:
        print("%s shows in the build list again." % key if changed else "%s was not hidden." % key)
    return lib.EXIT.OK


def cmd_hide(argv):
    return _hide_command(argv, True)


def cmd_unhide(argv):
    return _hide_command(argv, False)


def cmd_dashboard(argv):
    p = _parser("dashboard", "Open the board in your browser, on this computer only.")
    p.add_argument("--port", default="7878",
                   help="first port to try (default 7878; 0 lets the system pick; 1024 to 65535)")
    p.add_argument("--no-open", action="store_true", help="print the address without opening a browser")
    p.add_argument("--build", help="open on one build, written project/id")
    args = p.parse_args(argv)
    if not re.fullmatch(r"[0-9]+", args.port) or not (int(args.port) == 0 or 1024 <= int(args.port) <= 65535):
        _fail(lib.EXIT.USAGE, "--port must be 0 or a number from 1024 to 65535.", "bad --port")
    if args.build is not None:
        parts = args.build.split("/")
        if not _DASH_BUILD_RE.fullmatch(args.build) or any(part in (".", "..") for part in parts):
            _fail(lib.EXIT.USAGE, "--build must look like project/id, for example demo/alpha.", "bad --build")
        if not (lib.runs_root() / parts[0] / parts[1] / "trace.jsonl").is_file():
            _fail(lib.EXIT.MISSING, "no build called %s. See the builds with: factory status --all" % args.build,
                  "no such build")
    path = SCRIPT_DIR.parent / "dashboard" / "server.py"
    if not path.is_file():
        _fail(lib.EXIT.MISSING, "the dashboard files are missing from this copy of the kit.", "dashboard files missing")
    sys.dont_write_bytecode = True
    import importlib.util
    spec = importlib.util.spec_from_file_location("factory_dashboard_server", str(path))
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    return server.run(port=int(args.port), open_browser=not args.no_open, build=args.build)


# ---------------------------------------------------------------------------
# factory finish
# ---------------------------------------------------------------------------

LEFTOVER_FORMAT_ERROR = 'must look like ID=reason, for example B2="not needed after all".'


def _parse_leftovers(values):
    """[(id, reason)] in the order given; a repeated id keeps its last reason."""
    found = {}
    for value in values or []:
        ident, equals, reason = value.partition("=")
        ident, reason = ident.strip(), reason.strip()
        if not equals or not ident or not 1 <= len(reason) <= 200:
            _fail(lib.EXIT.USAGE, "--leftover " + LEFTOVER_FORMAT_ERROR, "bad --leftover")
        found.pop(ident, None)
        found[ident] = reason
    return list(found.items())


def _open_work(spans, board_data, settled=()):
    """What is still open, read from the log as written: (questions, calls, pieces).
    Questions in settled were answered by later events (see factorylib.settled_waits)."""
    names = {piece["id"]: piece["name"] for piece in board_data["plan"]["pieces"]}
    questions = [span.get("gate") or "Decision" for span in spans
                 if span.get("kind") == "wait" and span.get("status") == "running"
                 and span.get("waiting_on") == "human" and span.get("span_id") not in settled]
    calls = []
    for span in spans:
        if span.get("actor") == "summaries":
            continue  # the summary writer is not build work: it never keeps a build from closing
        if span.get("kind") in ("agent_call", "command") and span.get("status") == "running":
            node = span.get("node") if isinstance(span.get("node"), str) else None
            name = names.get(node)
            if not name or name in (lib.UNRECORDED_PIECE, lib.NO_PLAIN_NAME):
                name = lib.role_label(span.get("actor"))
            ident = span.get("call") if isinstance(span.get("call"), str) and span.get("call") else span["span_id"]
            calls.append({"id": ident, "node": node, "name": name})
    pieces = [{"id": piece["id"], "name": piece["name"], "label": piece["state_label"]}
              for piece in board_data["plan"]["pieces"]
              if piece.get("planned", True) and piece["state"] != "done"]
    return questions, calls, pieces


def cmd_finish(argv):
    p = _parser("finish", "Mark the build finished. It refuses while a question, a call or a piece is "
                          "still open, unless you give a reason for each one you are leaving.")
    p.add_argument("--build", help="the build, written project/id (default: the current build)")
    p.add_argument("--leftover", action="append", metavar="ID=REASON",
                   help="leave one open call or piece as it is and record why (1 to 200 characters)")
    p.add_argument("--plain", help="one plain sentence for the log (default: a fixed sentence)")
    args = p.parse_args(argv)
    leftovers = _parse_leftovers(args.leftover)
    build = lib.select_build(args)
    notices = []
    if (SCRIPT_DIR / "agents.py").is_file():  # a summary call left open past its limit is closed as timed out
        try:
            importlib.import_module("agents").close_overdue_summaries(build.dir)
        except ImportError:
            pass
    with lib.transaction(build.dir) as tx:
        spans = tx.read()["spans"]
        if lib._finish_marker(spans) is not None:
            print("%s/%s was already marked finished." % (build.project, build.id))
            return lib.EXIT.OK
        stamp = lib.now()
        board_data = lib.board(build.dir, stamp)
        questions, calls, pieces = _open_work(spans, board_data, lib.settled_waits(build.dir, spans))
        known = {item["id"]: "call" for item in calls}
        known.update({item["id"]: "piece" for item in pieces if item["id"] not in known})
        for ident, _reason in leftovers:
            if ident not in known:
                _fail(lib.EXIT.USAGE, "--leftover names %s, which is not open in this build." % ident,
                      "--leftover names something not open")
        given = {ident for ident, _reason in leftovers}
        covered = {item["id"] for item in pieces if item["id"] in given}
        still = ([("question", name, None, "answer it in the conversation first") for name in questions]
                 + [("call", item["id"], item["name"], "still running") for item in calls
                    if item["id"] not in given and item["node"] not in covered]
                 + [("piece", item["id"], item["name"], item["label"]) for item in pieces
                    if item["id"] not in given])
        if still:
            lines = ["factory: this build cannot be finished yet. Still open:"]
            for kind, ident, name, tail in still:
                lines.append("  %s %s%s: %s" % (kind, ident, "" if name is None else " (%s)" % name, tail))
            lines.append('Close them, or give a reason for each one you are leaving: --leftover ID="why"')
            _fail(lib.EXIT.NO, "\n".join(lines)[len("factory: "):], "build still has open work")
        count = len(leftovers)
        plain, source = "The build was marked finished.", "auto"
        if count:
            plain = "The build was marked finished with %s left open." % (
                "1 thing" if count == 1 else "%d things" % count)
        if args.plain is not None:
            fields, notices = lib.closing_plain_fields(
                "done", "feature", args.plain, None, None,
                lib.plain_words_of(lib.lenient_config(Path(os.getcwd()))))
            if fields.get("plain"):
                plain, source = fields["plain"], fields["plain_source"]
        # a marker never reads as older than the work it closes, even when this computer's clock is behind
        latest = max([lib.to_epoch(span.get("event")) for span in spans
                      if lib.to_epoch(span.get("event")) is not None] or [0])
        end = lib.from_epoch(max(lib.to_epoch(stamp), latest))
        for span in spans:
            if span.get("kind") == "phase" and span.get("status") == "running":
                closing = {"span_id": span["span_id"], "kind": "phase", "status": "done", "end": end}
                start = lib.to_epoch(span.get("start"))
                if start is not None:
                    closing["duration_s"] = max(0, int(lib.to_epoch(end) - start))
                tx.add(closing)
        record = {"status": "done", "end": end, "plain": plain, "plain_source": source,
                  "leftovers": [{"id": ident, "kind": known[ident], "reason": reason}
                                for ident, reason in leftovers]}
        summary = (board_data.get("goals") or {}).get("summary")
        if summary:
            record["goals_summary"] = summary["text"]
        features = [span for span in spans if span.get("kind") == "feature"]
        if features:
            tx.add(dict(record, span_id=features[-1]["span_id"]))
        else:
            started = tx.read()["meta"].get("started")
            tx.add(dict(record, kind="feature", actor="orchestrator",
                        start=started if lib.to_epoch(started) is not None else end))
    for notice in notices:
        print(notice, file=sys.stderr)
    print("Finished %s/%s." % (build.project, build.id) if not leftovers else
          "Finished %s/%s. Left open: %d, reasons recorded." % (build.project, build.id, len(leftovers)))
    if summary:
        print("Goals: " + summary["text"])
    return lib.EXIT.OK


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------

LOCAL = {"init": cmd_init, "new": cmd_new, "phase": cmd_phase, "log": cmd_log, "status": cmd_status}
LOCAL["dashboard"] = cmd_dashboard
LOCAL["finish"] = cmd_finish
LOCAL["hide"] = cmd_hide
LOCAL["unhide"] = cmd_unhide


def cmd_approve(argv):
    """factory approve plan (Factory 5, build mode): one owner approval of the whole plan."""
    return importlib.import_module("contracts").approve_main(argv)


def cmd_checked(argv):
    """factory checked <goal> --note "...": the owner's own check, or the owner's yes to the AI explorer's run."""
    return importlib.import_module("contracts").checked_main(argv)


LOCAL["approve"] = cmd_approve
LOCAL["checked"] = cmd_checked


def _installed(name):
    """True when the file behind a command is in this kit (a planned part may not be built yet)."""
    if name in SEAMS:
        return (SCRIPT_DIR / (SEAMS[name] + ".py")).is_file()
    if name in MODULES:
        return (SCRIPT_DIR / MODULES[name][1]).is_file()
    return True


def print_help(stream):
    stream.write("factory %s: the factory kit. Usage: python3 factory.py <command> [args]\n\n" % lib.VERSION)
    stream.write("Commands:\n")
    planned = []
    for name, text in COMMAND_HELP:
        if _installed(name):
            stream.write("  %-13s %s\n" % (name, text))
        else:
            planned.append(name)
    if planned:
        stream.write("\nPlanned, not installed yet: %s.\n" % ", ".join(planned))
    stream.write("\nRun 'factory <command> --help' for the flags of one command.\n")


def _dispatch_seam(command, module_name, argv):
    filename = module_name + ".py"
    if not (SCRIPT_DIR / filename).is_file():
        _fail(lib.EXIT.USAGE, "'%s' is not installed (missing scripts/%s)" % (command, filename),
              "command is not installed")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        _fail(lib.EXIT.USAGE, "'%s' could not be loaded (%s)" % (command, exc), "module could not be loaded")
    code = module.main(list(argv))
    return lib.EXIT.OK if code is None else int(code)


def _dispatch_module(command, argv):
    module_name, filename = MODULES[command]
    if not (SCRIPT_DIR / filename).is_file():
        _fail(lib.EXIT.USAGE, "'%s' is not installed (missing scripts/%s)" % (command, filename),
              "command is not installed")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        _fail(lib.EXIT.USAGE, "'%s' could not be loaded (%s)" % (command, exc), "module could not be loaded")
    code = module.main([command] + list(argv) if module_name == "agents" else list(argv))
    return lib.EXIT.OK if code is None else int(code)


def _hand_gate(argv):
    """A launch for a plan piece needs the driver, or --by-hand with a reason (G2.6)."""
    if not (SCRIPT_DIR / "drive.py").is_file():
        return None, argv
    return importlib.import_module("drive").hand_gate(argv)


def _run(command, argv):
    if command == "run":
        code, argv = _hand_gate(argv)
        if code is not None:
            return code
    if command in READS_CONFIG:
        lib.load_config_full(Path(os.getcwd()))
    if command in SEAMS:
        head = argv[:argv.index("--")] if "--" in argv else argv
        if any(part in ("-h", "--help") for part in head):
            usage, text = SEAM_HELP.get(command, ("factory %s" % command, dict(COMMAND_HELP).get(command, "")))
            print("usage: %s\n\n%s" % (usage, text))
            return lib.EXIT.OK
        return _dispatch_seam(command, SEAMS[command], argv)
    if command == "run" and "--role" in (argv[:argv.index("--")] if "--" in argv else argv):
        return _dispatch_seam("run --role", "roles", list(argv))
    if command in LOCAL:
        return LOCAL[command](argv)
    return _dispatch_module(command, argv)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print_help(sys.stderr)
        return lib.EXIT.USAGE
    command = argv[0]
    if command in ("-h", "--help", "help"):
        print_help(sys.stdout)
        return lib.EXIT.OK
    if command in ("-V", "--version", "version"):
        print("factory %s" % lib.VERSION)
        return lib.EXIT.OK
    known = [name for name, _text in COMMAND_HELP]
    if command not in known:
        sys.stderr.write("factory: unknown command '%s'. Commands: %s\n" % (command, ", ".join(known)))
        return lib.EXIT.USAGE
    rest = argv[1:]
    try:
        return _run(command, rest)
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        if command in RECORDS_FAILURES and exc.code in (lib.EXIT.USAGE, lib.EXIT.MISSING, lib.EXIT.EMPTY):
            lib.record_error(_error_target(rest), command, exc.code, exc.reason)
        return exc.code
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        return lib.EXIT.OK
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if os.environ.get("FACTORY_DEBUG") == "1":
            raise
        sys.stderr.write("factory: unexpected error (%s: %s). Set FACTORY_DEBUG=1 to see the details.\n"
                         % (type(exc).__name__, exc))
        return lib.EXIT.NO


if __name__ == "__main__":
    sys.exit(main())
