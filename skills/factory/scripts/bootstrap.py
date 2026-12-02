#!/usr/bin/env python3
"""factory bootstrap: checks for the pieces built by hand (GOALS G0.6).

    factory bootstrap run-check <piece> --round N [--build P/B]
    factory bootstrap audit [--before <piece>] [--build P/B]
    factory bootstrap tests-first [--build P/B] [--testlock PATH] [--graph PATH] [--repo DIR]

run-check runs the piece's check_cmd from GRAPH.yaml, reads the result lines and writes the
`check` line itself. audit reads the build's log and refuses (exit 1, names the piece and the
fact) when one of the facts (a) to (h) does not hold. Python 3.9, standard library only.
"""

import argparse
import ast
import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

AUDITED = ("S0", "T1", "E1", "E2", "E3", "E4")
LATER = ("T1", "E1", "E2", "E3", "E4")
BUILDERS = ("maker", "test-writer", "builder")
MAX_OPEN = 3
TAIL_LINES = 60
TAIL_CHARS = 6000
RESULT_RE = re.compile(r"\.\.\.\s*(ok|FAIL|ERROR|skipped)\b.*$")
ID_RE = re.compile(r"(G\d+)[._](\d+)(?!\d)")
FAILED_NAME_RE = re.compile(r"^(?:FAIL|ERROR): (\S+)")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: bootstrap: %s" % message, "invalid arguments")


# ---------------------------------------------------------------------------
# GRAPH.yaml (only the fields the check needs)
# ---------------------------------------------------------------------------

def _scalar(raw):
    text = raw.strip()
    if text[:1] == '"':
        try:
            value, _end = json.JSONDecoder().raw_decode(text)
            return value
        except ValueError:
            return text[1:].rstrip('"')
    if text[:1] == "'":
        end = 1
        while end < len(text):
            if text[end] == "'":
                if text[end + 1:end + 2] == "'":
                    end += 2
                    continue
                break
            end += 1
        return text[1:end].replace("''", "'")
    return re.sub(r"\s+#.*$", "", text).strip()


def _items(raw):
    text = raw.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(part) for part in text[1:-1].split(",") if part.strip()]
    return []


def read_nodes(text):
    nodes, current = {}, None
    in_nodes = False
    text = importlib.import_module("sched").normalize_lists(text)  # dash-per-line lists too
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace() and not raw.startswith("-"):
            in_nodes = raw.startswith("nodes:")
            current = None
            continue
        if not in_nodes:
            continue
        start = re.match(r"^\s*-\s*id:\s*(.*)$", raw)
        if start:
            ident = _scalar(start.group(1))
            current = {"id": ident, "depends_on": [], "criteria": [], "check_cmd": None, "max_rounds": None}
            nodes[ident] = current
            continue
        key = re.match(r"^\s+([A-Za-z_]+)\s*:\s*(.*)$", raw)
        if key and current is not None:
            name, value = key.group(1), key.group(2)
            if name in ("depends_on", "criteria"):
                current[name] = _items(value)
            elif name == "check_cmd":
                current[name] = _scalar(value)
            elif name == "max_rounds":
                try:
                    current[name] = int(_scalar(value))
                except ValueError:
                    pass
    return nodes


def _graph(build, cwd):
    candidates = []
    try:
        cfg = lib.load_config(cwd)[0]
        plan_dir = cfg.get("plan_dir") or "."
        candidates.append(Path(cwd) / plan_dir / "GRAPH.yaml")
    except lib.FactoryError:
        candidates.append(Path(cwd) / "GRAPH.yaml")
    candidates.append(Path(build.dir) / "GRAPH.yaml")
    for path in candidates:
        if path.is_file():
            try:
                return read_nodes(path.read_text(encoding="utf-8"))
            except OSError:
                continue
    raise lib.FactoryError(lib.EXIT.MISSING, "factory: bootstrap: no GRAPH.yaml found (looked in %s)"
                           % ", ".join(str(p) for p in candidates), "graph not found")


# ---------------------------------------------------------------------------
# run-check
# ---------------------------------------------------------------------------

def criterion_of(match):
    return "%s.%s" % (match.group(1), match.group(2))


def read_results(output):
    """(passed ids, failed ids) from the result lines of a check's output."""
    state = {}
    for raw in output.splitlines():
        line = raw.rstrip()
        failed_name = FAILED_NAME_RE.match(line)
        if failed_name:
            for match in ID_RE.finditer(failed_name.group(1)):
                state[criterion_of(match)] = False
            continue
        result = RESULT_RE.search(line)
        if not result:
            continue
        good = result.group(1) == "ok"
        for match in ID_RE.finditer(line[:result.start()]):
            ident = criterion_of(match)
            state[ident] = state.get(ident, True) and good
    passed = sorted(k for k, v in state.items() if v)
    failed = sorted(k for k, v in state.items() if not v)
    return passed, failed


def _short_env(build_dir, extra=None):
    """(folders, environment) for a project command: the contract runner's short environment with a fresh
    HOME and TMPDIR outside the build folder, never the owner's whole environment (red team 4, item 4)."""
    copies = importlib.import_module("copies")
    folders = copies.command_folder(build_dir, prefix="factory-hand-")
    return folders, copies.project_env(folders, extra)


def _run_shell(command, cwd, limit, build_dir=None, cfg=None):
    copies = importlib.import_module("copies")
    folders = copies.command_folder(build_dir, prefix="factory-hand-")
    box = None
    try:
        # inside Factory's sandbox when it is on (sandbox.py); refused in plain words when it cannot be used
        try:
            args, shell, env, box = copies.boxed(command, str(cwd), folders, build_dir,
                                                 cfg if cfg is not None else lib.load_config(Path(cwd))[0],
                                                 what="the piece's check")
        except importlib.import_module("sandbox").SandboxError as exc:
            return 126, "Factory refused to run the piece's check: %s\n" % exc
        process = subprocess.Popen(args, shell=shell, cwd=str(cwd), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=True, env=env)
        try:
            out, _err = process.communicate(timeout=limit)
            return process.returncode, out.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            out, _err = process.communicate()
            return 124, out.decode("utf-8", "replace") + "\n(the check ran over %d seconds and was stopped)" % limit
    finally:
        if box is not None:
            box.close()
        copies.drop_folder(folders)


def cmd_run_check(argv):
    p = _Parser(prog="factory bootstrap run-check")
    p.add_argument("piece")
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--build")
    args = p.parse_args(argv)
    if args.round < 1:
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: bootstrap: --round must be 1 or more", "invalid --round")
    build = lib.select_build(args)
    cwd = Path(os.getcwd())
    nodes = _graph(build, cwd)
    node = nodes.get(args.piece)
    if node is None:
        raise lib.FactoryError(lib.EXIT.MISSING, "factory: bootstrap: the graph has no piece %s" % args.piece,
                               "piece not in graph")
    if not node["check_cmd"]:
        raise lib.FactoryError(lib.EXIT.MISSING, "factory: bootstrap: piece %s has no check_cmd" % args.piece,
                               "piece without check_cmd")
    code, output = _run_shell(node["check_cmd"], cwd, 1800, build.dir)
    passed, failed = read_results(output)
    wanted = set(node["criteria"])
    if wanted:
        passed = [c for c in passed if c in wanted]
        failed = [c for c in failed if c in wanted]
    tail = "\n".join(output.splitlines()[-TAIL_LINES:])[-TAIL_CHARS:]
    lib.append(build.dir, {
        "kind": "check", "actor": "orchestrator", "status": "done", "node": args.piece,
        "round": args.round, "exit_code": code, "passed": passed, "failed": failed, "output_tail": tail})
    print("check %s round %d: exit %d, passed %s, failed %s" % (
        args.piece, args.round, code, ",".join(passed) or "none", ",".join(failed) or "none"))
    return lib.EXIT.OK if code == 0 and not failed else lib.EXIT.NO


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------

def _time(line, *keys):
    for key in keys:
        value = line.get(key)
        if isinstance(value, str):
            epoch = lib.to_epoch(value)
            if epoch is not None:
                return epoch
    return None


def _number(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _read_log(build_dir):
    """Ordered facts from the raw log: (all lines in order, agent calls merged per call)."""
    return _group_calls(lib.raw_lines(build_dir))


def _group_calls(lines):
    groups, order = {}, []
    for index, line in enumerate(lines):
        line["_i"] = index
        if _number(line.get("round")) is None and _number(line.get("iteration")) is not None:
            line["round"] = line["iteration"]  # the kit's own run and log start write iteration
        if line.get("kind") == "agent_call" or (line.get("span_id") in groups):
            key = line.get("span_id") or ("call", line.get("call"))
            if key not in groups:
                groups[key] = {"_i": index}
                order.append(key)
            for name, value in line.items():
                if value is not None and name != "_i":
                    groups[key][name] = value
    calls = [groups[key] for key in order if groups[key].get("kind") == "agent_call"]
    for call in calls:
        call["_start"] = _time(call, "start")
        call["_end"] = _time(call, "end")
    return lines, calls


def _before(a_time, a_index, b_time, b_index):
    if a_time is not None and b_time is not None:
        return a_time < b_time
    return a_index < b_index


def audit_facts(lines, calls, nodes, pieces):
    """List of (piece, fact letter, sentence) for every fact that does not hold."""
    problems = []

    def bad(piece, fact, text, at=None):
        problems.append((piece, fact, text, at))

    def last_verdict(piece):
        found = [x for x in lines if x.get("kind") == "verdict" and x.get("node") == piece]
        return found[-1] if found else None

    def approved_verdict(piece):
        for item in lines:
            if item.get("kind") == "verdict" and item.get("node") == piece and item.get("verdict") == "approved":
                return item
        return None

    for piece in pieces:
        node = nodes[piece]
        mine = [c for c in calls if c.get("node") == piece]
        verdicts = [x for x in lines if x.get("kind") == "verdict" and x.get("node") == piece]

        # (a) a call started before the approved verdict of a dependency
        for call in mine:
            for dep in node["depends_on"]:
                done = approved_verdict(dep)
                if done is None:
                    bad(piece, "a", "call %s started but its dependency %s has no approved verdict"
                        % (call.get("call"), dep), call["_i"])
                elif _before(call["_start"], call["_i"], _time(done, "end", "ts"), done["_i"]):
                    bad(piece, "a", "call %s started before its dependency %s was approved"
                        % (call.get("call"), dep), call["_i"])

        # (b) and (c) checker calls
        for checker in mine:
            if checker.get("actor") == "checker" and _number(checker.get("round")) is None:
                bad(piece, "b", "checker call %s has no round, so its check line cannot be matched"
                    % checker.get("call"), checker["_i"])
        rounds = sorted(set(c.get("round") for c in mine if c.get("actor") == "checker"
                            and _number(c.get("round")) is not None))
        for number in rounds:
            checkers = [c for c in mine if c.get("actor") == "checker" and c.get("round") == number]
            builders = [c for c in mine if c.get("actor") in BUILDERS and c.get("round") == number]
            for checker in checkers:
                earlier = [x for x in lines if x.get("kind") == "check" and x.get("node") == piece
                           and x.get("round") == number and x["_i"] < checker["_i"]]
                if not earlier:
                    bad(piece, "b", "round %d checker call %s has no earlier check line" % (number, checker.get("call")), checker["_i"])
                else:
                    latest = earlier[-1]
                    if latest.get("failed") or latest.get("exit_code") not in (0, None):
                        bad(piece, "b", "round %d checker call %s came after a check line that shows a failed criterion"
                            % (number, checker.get("call")), checker["_i"])
                if not checker.get("session"):
                    bad(piece, "c", "round %d checker call %s has no session id, so separation cannot be shown"
                        % (number, checker.get("call")), checker["_i"])
                elif any(b.get("session") == checker.get("session") for b in builders):
                    bad(piece, "c", "round %d checker call %s has the same session id as the builder call"
                        % (number, checker.get("call")), checker["_i"])

        # (d) verdict holds every criterion once
        wanted = node["criteria"]
        for item in verdicts:
            passed = item.get("rubric_pass") if isinstance(item.get("rubric_pass"), list) else []
            failed = item.get("rubric_fail") if isinstance(item.get("rubric_fail"), list) else []
            everything = list(passed) + list(failed)
            for ident in sorted(set(everything)):
                if everything.count(ident) > 1:
                    bad(piece, "d", "round %s verdict holds criterion %s more than once" % (item.get("round"), ident), item["_i"])
            for ident in wanted:
                if ident not in everything:
                    bad(piece, "d", "round %s verdict does not hold criterion %s" % (item.get("round"), ident), item["_i"])
            for ident in sorted(set(everything) - set(wanted)):
                bad(piece, "d", "round %s verdict holds criterion %s, which the piece does not have"
                    % (item.get("round"), ident), item["_i"])

        # (f) rounds and ending
        limit = node["max_rounds"]
        if limit is not None:
            seen = [x for x in lines if x.get("node") == piece
                    and x.get("kind") in ("verdict", "check", "agent_call") and _number(x.get("round")) is not None]
            over = [x for x in seen if x["round"] > limit]
            if over:
                bad(piece, "f", "round %d is above the limit of %d rounds"
                    % (max(x["round"] for x in seen), limit), max(x["_i"] for x in over))
        final = verdicts[-1] if verdicts else None
        if final is not None and final.get("verdict") != "approved" and not final.get("loop_stop"):
            if limit is not None and _number(final.get("round")) is not None and final["round"] >= limit:
                bad(piece, "f", "round %d ended without approval and without a loop_stop reason" % final["round"], final["_i"])

        # (g) finished piece has a notice receipt
        finished = final is not None and (final.get("verdict") == "approved" or bool(final.get("loop_stop")))
        if finished:
            sent = [x for x in lines if x.get("kind") == "notice_sent" and x.get("receipt")
                    and (x.get("node") == piece or str(x.get("notice") or "").startswith(piece))]
            if not sent:
                bad(piece, "g", "the piece is finished but has no notice_sent line with a receipt", final["_i"])

    # (e) open calls at one time
    first_done = approved_verdict("S0")
    done_time = _time(first_done, "end", "ts") if first_done else None
    for call in calls:
        if call["_start"] is None:
            continue
        open_now = []
        for other in calls:
            if other["_start"] is None or other["_start"] > call["_start"]:
                continue
            ended = other["_end"]
            if ended is None and other.get("status") != "running":
                ended = other["_start"]
            if ended is None or ended > call["_start"]:
                open_now.append(other)
        piece = call.get("node") or "S0"
        at_open = max(o["_i"] for o in open_now) if open_now and all(o.get("node") for o in open_now) else None
        if len(open_now) > MAX_OPEN:
            bad(piece, "e", "%d agent calls were open at one time (the limit is %d)" % (len(open_now), MAX_OPEN),
                at_open)
        elif len(open_now) > 1:
            approved = first_done is not None and (
                done_time is not None and done_time <= call["_start"]
                or done_time is None and first_done["_i"] < call["_i"])
            if not approved:
                bad("S0", "e", "%d agent calls were open at one time before S0 was approved (the limit is 1)"
                    % len(open_now), at_open)
    return problems


def _fact_h(lines, calls, pieces):
    problems = []
    for piece in pieces:
        if piece not in LATER:
            continue
        mine = [c for c in calls if c.get("node") == piece]
        if not mine:
            continue
        first = min(mine, key=lambda c: c["_i"])
        ok = [x for x in lines if x.get("kind") == "bootstrap_check" and x.get("result") == "ok"
              and x.get("before") == piece and x["_i"] < first["_i"]]
        if not ok:
            problems.append((piece, "h", "the first call %s has no earlier bootstrap_check line with "
                             "result ok and before %s" % (first.get("call"), piece), first["_i"]))
    return problems


def _approved_departure(item, piece, fact):
    who = str(item.get("approved_by") or "").strip().lower()
    return (item.get("kind") == "deviation" and item.get("node") == piece
            and item.get("rule") == "bootstrap audit fact " + fact
            and who not in ("", "nobody", "none")
            and str(item.get("owner_told") or "").strip().lower() == "yes")


def _split_explained(problems, lines, run_audit):
    """Split findings. A finding is explained only when an owner-approved deviation for its piece and
    fact exists and the audit of the log before that deviation reports an identical finding (piece,
    fact, text); each earlier finding explains at most one current finding."""
    open_, explained = list(problems), []
    for dev in lines:
        if dev.get("kind") != "deviation":
            continue
        prefix = [x for x in lines if x["_i"] < dev["_i"]]
        earlier = None
        for finding in list(open_):
            piece, fact, text, _at = finding
            if _at is None or not _approved_departure(dev, piece, fact):
                continue
            if earlier is None:
                earlier = [(a, b, c) for a, b, c, d in run_audit(prefix) if d is not None]
            key = (piece, fact, text)
            if key in earlier:
                earlier.remove(key)
                open_.remove(finding)
                explained.append(finding)
    return open_, explained


def cmd_audit(argv):
    p = _Parser(prog="factory bootstrap audit")
    p.add_argument("--before")
    p.add_argument("--build")
    args = p.parse_args(argv)
    build = lib.select_build(args)
    nodes = _graph(build, Path(os.getcwd()))
    if args.before is not None and args.before not in nodes:
        raise lib.FactoryError(lib.EXIT.MISSING, "factory: bootstrap: the graph has no piece %s" % args.before,
                               "piece not in graph")
    lines, calls = _read_log(build.dir)
    pieces = [piece for piece in AUDITED if piece in nodes]
    earlier = [piece for piece in pieces if piece != args.before] if args.before else pieces
    h_pieces = [args.before] if args.before else pieces

    def run_audit(subset):
        sub_calls = calls if subset is lines else _group_calls(subset)[1]
        return audit_facts(subset, sub_calls, nodes, earlier) + _fact_h(subset, sub_calls, h_pieces)

    problems, explained = _split_explained(run_audit(lines), lines, run_audit)
    for piece, fact, text, _at in explained:
        print("audit explained: %s, fact %s: %s" % (piece, fact, text))
    if problems:
        for piece, fact, text, _at in problems:
            print("audit failed: %s, fact %s: %s" % (piece, fact, text), file=sys.stderr)
        return lib.EXIT.NO
    if args.before:
        lib.append(build.dir, {"kind": "bootstrap_check", "actor": "orchestrator", "status": "done",
                               "result": "ok", "before": args.before})
    print("audit ok%s" % ((" before %s" % args.before) if args.before else ""))
    return lib.EXIT.OK


# ---------------------------------------------------------------------------
# tests-first (GOALS G0.5): the engine tests exist before the engine
# ---------------------------------------------------------------------------

ENGINE_FILES = ("sched.py", "loop.py", "roles.py", "drive.py", "workspace.py")
ENGINE_TESTS = ("test_e1_graph.py", "test_e2_loop.py", "test_e3_roles.py", "test_e4_drive.py")
ENGINE_PIECES = ("E1", "E2", "E3", "E4")
RUN_LIMIT_S = 170
SHA256_RE = re.compile(r"^([0-9a-f]{64})\s+(\S.*?)\s*$")


def _copy_repo(repo, dest, omit=()):
    base = shutil.ignore_patterns(".git", "__pycache__", "node_modules", "*.pyc")

    def ignore(folder, names):
        skip = set(base(folder, names))
        if omit and Path(folder).parts[-3:] == ("skills", "factory", "scripts"):
            skip.update(n for n in names if n in omit)
        return skip
    for entry in sorted(repo.iterdir()):
        if entry.name in (".git", "node_modules", "__pycache__") and entry.is_dir():
            continue
        if entry.is_dir():
            shutil.copytree(str(entry), str(dest / entry.name), ignore=ignore, symlinks=True)
        elif entry.is_file():
            shutil.copy2(str(entry), str(dest / entry.name))



def _run(cmd, cwd):
    """Run the repository's own code (bin/test, the engine tests) for the tests-first check: inside Factory's
    sandbox with the short environment, like every project command (red team 6, C1). It may write only its
    copy and its own temporary folder, never the Factory home or a build, and reach no network."""
    copies = importlib.import_module("copies")
    sandbox = importlib.import_module("sandbox")
    try:
        cfg = lib.lenient_config(Path(os.getcwd()))
    except Exception:
        cfg = {}
    folders = copies.command_folder(None, prefix="factory-g05-")
    box = None
    try:
        try:
            args, shell, env, box = copies.boxed(list(cmd), str(cwd), folders, None, cfg,
                                                 {"PYTHONDONTWRITEBYTECODE": "1"}, "the engine tests")
        except sandbox.SandboxError as exc:
            return 126, str(exc)
        try:
            done = subprocess.run(args, shell=shell, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, universal_newlines=True, timeout=RUN_LIMIT_S)
        except subprocess.TimeoutExpired:
            return 124, "timed out after %d seconds" % RUN_LIMIT_S
        return done.returncode, done.stdout or ""
    finally:
        if box is not None:
            box.close()
        copies.drop_folder(folders)


RUNNER = """import sys, unittest
top, start, pattern = sys.argv[1:4]
sys.path.insert(0, top)


class Counting(unittest.TextTestResult):
    successes = 0

    def addSuccess(self, test):
        type(self).successes += 1
        super().addSuccess(test)


suite = unittest.defaultTestLoader.discover(start, pattern=pattern, top_level_dir=top)
res = unittest.TextTestRunner(resultclass=Counting, stream=open("/dev/null", "w"), verbosity=0).run(suite)
print("TF_COUNT ran=%d ok=%d skipped=%d" % (res.testsRun, Counting.successes, len(res.skipped)))
"""
COUNT_RE = re.compile(r"^TF_COUNT ran=(\d+) ok=(\d+) skipped=(\d+)$", re.M)


def _count_module(copy, runner, name):
    """(ran, passed, skipped) for one module, counted by a result class, or None if the runner died."""
    cmd = ["/usr/bin/python3", str(runner), str(copy / "skills" / "factory"),
           str(copy / "skills" / "factory" / "tests_v2"), name]
    _code, out = _run(cmd, copy)
    found = COUNT_RE.findall(out)
    return tuple(int(n) for n in found[-1]) if found else None


def _tests_dir(repo):
    return repo / "skills" / "factory" / "tests_v2"


def _tf_bin_test(repo):
    if not (repo / "bin" / "test").is_file():
        return "bin/test is missing"
    with tempfile.TemporaryDirectory(prefix="factory-g05-a-") as tmp:
        copy = Path(tmp)
        _copy_repo(repo, copy, omit=ENGINE_FILES)
        code, out = _run(["/bin/bash", str(copy / "bin" / "test")], copy)
    if code != 0:
        return "bin/test exits %d with no engine file present: %s" % (code, " | ".join(out.strip().splitlines()[-3:]))
    return None


def _tf_zero_passed(repo):
    present = [n for n in ENGINE_TESTS if (_tests_dir(repo) / n).is_file()]
    missing = [n for n in ENGINE_TESTS if n not in present]
    if missing:
        return "engine test module missing: %s" % ", ".join(missing)
    with tempfile.TemporaryDirectory(prefix="factory-g05-b-") as tmp:
        copy = Path(tmp)
        _copy_repo(repo, copy)
        scripts = copy / "skills" / "factory" / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        for name in ENGINE_FILES:
            (scripts / name).write_text("")
        bad = []
        with tempfile.TemporaryDirectory(prefix="factory-g05-r-") as rtmp:
            runner = Path(rtmp) / "runner.py"
            runner.write_text(RUNNER)
            for name in ENGINE_TESTS:
                counts = _count_module(copy, runner, name)
                if counts is None:
                    bad.append("%s could not be counted" % name)
                    continue
                ran, passed, skipped = counts
                if not ran:
                    bad.append("%s ran no tests" % name)
                elif passed:
                    bad.append("%s passes %d test(s)" % (name, passed))
                elif skipped >= ran:
                    bad.append("%s skips every test" % name)
    if bad:
        return "with empty engine files the tests pass: " + "; ".join(bad)
    return None


def _docstrings(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            text = ast.get_docstring(node)
            if text:
                docs.append(text)
    return docs


def _tf_criteria(repo, nodes):
    docs = []
    for name in ENGINE_TESTS:
        path = _tests_dir(repo) / name
        if not path.is_file():
            continue
        try:
            docs.extend(_docstrings(path))
        except (SyntaxError, ValueError, OSError) as exc:
            return "cannot read %s: %s" % (name, exc)
    text = "\n".join(docs)
    unnamed = []
    for piece in ENGINE_PIECES:
        for crit in (nodes.get(piece) or {}).get("criteria", []):
            pattern = r"(?<![\w.])%s(?![\w]|\.\d)" % re.escape(crit)
            if not re.search(pattern, text):
                unnamed.append("%s (%s)" % (crit, piece))
    for piece in ENGINE_PIECES:
        if piece not in nodes:
            unnamed.append("piece %s is not in the graph" % piece)
    if unnamed:
        return "no test docstring names: " + ", ".join(unnamed)
    return None


def _owned_files(repo):
    tests = _tests_dir(repo)
    files = [tests / n for n in ENGINE_TESTS]
    fakes = tests / "fakes"
    if fakes.is_dir():
        for path in sorted(fakes.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                files.append(path)
    return files


def _tf_testlock(repo, lock):
    if not lock.is_file():
        return "TESTLOCK not found at %s" % lock
    locked = {}
    for raw in lock.read_text(encoding="utf-8").splitlines():
        found = SHA256_RE.match(raw)
        if found:
            locked.setdefault(found.group(2), []).append(found.group(1))
    bad = []
    for path in _owned_files(repo):
        rel = path.relative_to(repo).as_posix()
        if not path.is_file():
            bad.append("%s is missing" % rel)
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if not locked.get(rel):
            bad.append("%s has no sha256 line" % rel)
        elif locked[rel][-1] != digest:
            bad.append("%s differs from its latest sha256 line" % rel)
    if bad:
        return "TESTLOCK does not hold the sha256 of: " + "; ".join(bad)
    return None


def cmd_tests_first(argv):
    p = _Parser(prog="factory bootstrap tests-first")
    p.add_argument("--build")
    p.add_argument("--testlock")
    p.add_argument("--graph")
    p.add_argument("--repo")
    args = p.parse_args(argv)
    repo = Path(args.repo).resolve() if args.repo else SCRIPT_DIR.parents[2]
    if args.graph:
        try:
            nodes = read_nodes(Path(args.graph).read_text(encoding="utf-8"))
        except OSError as exc:
            raise lib.FactoryError(lib.EXIT.MISSING, "factory: bootstrap: cannot read %s: %s" % (args.graph, exc),
                                   "graph not found")
    else:
        build = lib.select_build(args)
        nodes = _graph(build, repo)
    if args.testlock:
        lock = Path(args.testlock)
    else:
        homes = [Path(args.graph).resolve().parent] if args.graph else [repo, Path(build.dir)]
        found = [h / "TESTLOCK" for h in homes if (h / "TESTLOCK").is_file()]
        if not found:
            raise lib.FactoryError(lib.EXIT.MISSING, "factory: bootstrap: no TESTLOCK found (pass --testlock, or put "
                                   "TESTLOCK next to GRAPH.yaml)", "testlock not found")
        lock = found[0]
    failed = []
    for number, label, step in (
            (1, "bin/test passes with no engine file", lambda: _tf_bin_test(repo)),
            (2, "engine tests pass nothing against empty engine files", lambda: _tf_zero_passed(repo)),
            (3, "every E1 to E4 criterion is named by a test", lambda: _tf_criteria(repo, nodes)),
            (4, "TESTLOCK holds the sha256 of every file T1 owns", lambda: _tf_testlock(repo, lock))):
        why = step()
        if why:
            failed.append("(%d) %s: %s" % (number, label, why))
    if failed:
        for item in failed:
            number, _sep, rest = item.partition(") ")
            label, _sep, why = rest.partition(": ")
            print("G0_5 (%s) %s ... FAIL: %s" % (number[1:], label, why), file=sys.stderr)
        return lib.EXIT.NO
    print("G0_5 engine tests exist before the engine ... ok")
    return lib.EXIT.OK


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print("factory bootstrap: run-check <piece> --round N | audit [--before <piece>] | tests-first")
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    sub, rest = argv[0], argv[1:]
    if sub == "run-check":
        return cmd_run_check(rest)
    if sub == "audit":
        return cmd_audit(rest)
    if sub == "tests-first":
        return cmd_tests_first(rest)
    raise lib.FactoryError(lib.EXIT.USAGE, "factory: bootstrap: unknown subcommand '%s' (run-check, audit)" % sub,
                           "unknown subcommand")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        sys.exit(exc.code)
