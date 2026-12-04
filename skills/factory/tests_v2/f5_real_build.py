"""Factory 5, one real end-to-end run in build mode (FACTORY_REAL_AGENTS=1, a cheap Claude model).

A tiny notes web app, three goals (one factory, one explorer, one owner). Everything under /tmp/f5-e2e: a test Factory
home, its own port book, the project. Steps: factory new, one real planner pass, one real plan review, a second review
(refused by the round limit), the owner's one approval (owner terminal), factory new --adopt, factory drive, wait for
the explorer, then the owner goal recorded with factory checked in this test home, the explorer run accepted, and the
board and meter read. Prints and saves a summary (/tmp/f5-e2e/summary.json).
Usage: FACTORY_REAL_AGENTS=1 python3 tests_v2/f5_real_build.py <kit folder>  (tests_v2/test_f5_real_build.py runs it)
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

if os.environ.get("FACTORY_REAL_AGENTS") != "1":
    sys.exit("set FACTORY_REAL_AGENTS=1: this run makes real model calls")

KIT = Path(sys.argv[1]).resolve()
FACTORY = KIT / "scripts" / "factory.py"
OWNER = KIT / "tests_v2" / "owner_terminal.py"
ROOT = Path("/tmp/f5-e2e")
STATE, PORTS, REPO = ROOT / "state", ROOT / "ports", ROOT / "notes"
LOG = ROOT / "log.txt"
MODEL = os.environ.get("F5_MODEL", "claude-haiku-5-5")
REQUEST = ("Make me a tiny notes web app with three things. One: when I add a note, it shows first in my list. Two: on "
           "the page I can delete a note with its Delete button. Three: the page is easy to read and use on my phone.")
T0 = time.time()
MARKS = {}


def log(text):
    line = "[%7.1f s] %s" % (time.time() - T0, text)
    print(line, flush=True)
    with open(str(LOG), "a") as stream:
        stream.write(line + "\n")


def env():
    out = dict(os.environ)
    for key in list(out):
        if key.startswith(("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_")):
            out.pop(key)
    out.update({"FACTORY_HOME": str(STATE), "FACTORY_PORTS_DIR": str(PORTS), "FACTORY_BUILD": "notes/b1",
                "FACTORY_OSASCRIPT_BIN": "/usr/bin/true", "PYTHONDONTWRITEBYTECODE": "1"})
    out.pop("FACTORY_STARTED_BY", None)
    return out


def factory(*args, owner=False, timeout=900, check=False):
    argv = [sys.executable, str(FACTORY)] + list(args)
    if owner:
        argv = [sys.executable, str(OWNER)] + argv
    started = time.time()
    done = subprocess.run(argv, cwd=str(REPO), env=env(), capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)
    log("factory %s -> exit %s in %.1f s" % (" ".join(args)[:120], done.returncode, time.time() - started))
    text = (done.stdout + done.stderr).strip()
    if text:
        log("    " + text[-2500:].replace("\n", "\n    "))
    if check and done.returncode != 0:
        raise SystemExit("step failed: factory %s" % " ".join(args))
    return done


def git(*args):
    return subprocess.run(["git", "-C", str(REPO)] + list(args), capture_output=True, text=True, check=True,
                          timeout=60).stdout.strip()


def settings():
    claude = ["claude", "-p", "--model", "{model}", "--effort", "{effort}", "--permission-mode", "acceptEdits",
              "--setting-sources", "project,local"]
    role = lambda effort: {"runner": "claude", "model": MODEL, "effort": effort}  # noqa: E731
    return {
        "project": "notes", "mode": "build", "outside_reviews": False,
        "limits": {"breaks": 0, "parallel": 1, "plan_rounds": 2},
        "plan_dir": "plan",
        "tests": {"fast": {"cmd": "python3 checks/run_checks.py", "timeout_s": 180}},
        "vendors": {"required": ["claude"], "optional": []},
        "notify": {"channels": []},
        "roles": {"planner": role("medium"), "plan-reviewer": role("low"), "maker": role("medium"),
                  "checker": role("low"), "explorer": role("low")},
        "models": [{"name": MODEL, "runner": "claude", "company": "Anthropic", "level": 2, "free": False,
                    "keeps_data": False}],
        "runners": {"claude": {"text_only_verified": True, "cmd": claude,
                               "text_only_cmd": claude[:6] + ["--tools", "", "--setting-sources", "project,local"]}},
        "explorer": {"timeout_s": 600, "path": "/"},
        "design": {"on": False},
        "research": {"in_build": False},
    }


def setup():
    if ROOT.exists():
        shutil.rmtree(str(ROOT))
    for path in (STATE, PORTS, REPO / "checks"):
        path.mkdir(parents=True)
    os.chmod(str(PORTS), 0o700)
    git("init", "-q")
    git("config", "user.name", "Factory 5 e2e")
    git("config", "user.email", "f5" + chr(64) + "example.invalid")
    git("config", "commit.gpgsign", "false")
    (REPO / "README.md").write_text("# Notes\n\nA tiny notes web app, built with Factory in build mode.\n")
    (REPO / ".gitignore").write_text("data/\n__pycache__/\n*.pyc\n")
    shutil.copy(str(Path(__file__).resolve().parent / "fixtures" / "f5_real" / "run_checks.py"),
                str(REPO / "checks" / "run_checks.py"))
    (REPO / "factory.json").write_text(json.dumps(settings(), indent=2) + "\n")
    git("add", "-A")
    git("commit", "-q", "-m", "start: README, test runner, Factory settings (build mode)")


def planner_prompt():
    text = (KIT / "templates" / "planner-prompt.md").read_text()
    body = text.split("\n---\n", 1)[1]
    return body.replace("`<plan folder>`", "`plan`").replace("<the owner's request, word for word>", REQUEST)


def record():
    out = []
    for raw in (STATE / "runs" / "notes" / "b1" / "trace.jsonl").read_text().splitlines():
        if raw.strip():
            out.append(json.loads(raw))
    return out


def main():
    setup()
    log("project ready at %s, home %s, model %s" % (REPO, STATE, MODEL))
    factory("new", "b1", "--title", "Notes app", "--request", REQUEST, check=True)
    # one planner pass
    (ROOT / "planner-prompt.md").write_text(planner_prompt())
    (REPO / "plan").mkdir()
    MARKS["plan_start"] = time.time()
    factory("run", "--role", "planner", "--call", "plan.planner.1", "--label", "Plan", "--input",
            str(ROOT / "planner-prompt.md"), "--timeout", "1500", timeout=1600)
    MARKS["planner_done"] = time.time()
    done = factory("contracts", "check", "plan")
    graph = factory("graph", "check", "plan")
    if done.returncode != 0 or graph.returncode != 0:
        log("THE PLAN FROM THE ONE PLANNER PASS DOES NOT PASS THE CHECKS")
        return summary(False)
    git("add", "-A")
    git("commit", "-q", "-m", "plan: one planner pass")
    # one review round, then the limit
    factory("contracts", "review", "plan", "--timeout", "900", timeout=1000)
    second = factory("contracts", "review", "plan")
    MARKS["review_limit_refused"] = second.returncode != 0 and "planning has used its rounds" in second.stderr
    MARKS["planning_done"] = time.time()
    factory("approve", "plan", "--note", "These are the three things I asked for, in my words.", owner=True,
            check=True)
    drive_part()
    owner_part()
    return summary(True)


def owner_part():
    """The owner's part, in this test home: try the owner goal on the built app, then record it with factory checked;
    accept the explorer's recorded run. Run through the owner terminal, as the owner's own commands."""
    import urllib.request
    plan = json.loads((REPO / "plan" / "CONTRACTS.json").read_text())
    kinds = {c["goal"]: c.get("check_kind") for c in plan["contracts"]}
    try_dir = ROOT / "try"
    git("worktree", "add", "-q", "--detach", str(try_dir), "HEAD")
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    app_env = dict(os.environ, PORT=str(port), FACTORY_PORT=str(port), NOTES_DATA_DIR=str(try_dir / "data"))
    app = subprocess.Popen([sys.executable, "app.py"], cwd=str(try_dir), env=app_env, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    seen = []
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        page = ""
        for _ in range(50):
            try:
                page = opener.open("http://127.0.0.1:%d/" % port, timeout=2).read().decode("utf-8", "replace")
                break
            except OSError:
                time.sleep(0.2)
        seen.append("the page has the phone viewport tag" if 'name="viewport"' in page else
                    "the page has NO phone viewport tag")
        for link in ("/static/style.css", "/style.css"):
            try:
                css = opener.open("http://127.0.0.1:%d%s" % (port, link), timeout=2).read().decode("utf-8", "replace")
                seen.append("its style sheet sets %s" % ", ".join(
                    x for x in ("16px text" if "16px" in css else "", "44px tap targets" if "44px" in css else "") if x)
                            or "no phone sizes")
                break
            except OSError:
                continue
    finally:
        app.terminate()
        app.wait(timeout=10)
        git("worktree", "remove", "--force", str(try_dir))
    MARKS["owner_tried"] = "; ".join(seen)
    for goal, kind in sorted(kinds.items()):
        if kind == "owner":
            note = "Test home, tried on this computer, not a real phone: %s." % "; ".join(seen)
            MARKS["owner_checked_%s" % goal] = factory("checked", goal, "--note", note, owner=True).returncode
        elif kind == "explorer":
            found = [l for l in record() if l.get("kind") == "explorer_finding" and l.get("goal") in (goal, None)]
            note = "Read the AI's run of this goal; %d findings left for later." % len(found)
            MARKS["explorer_accepted_%s" % goal] = factory("checked", goal, "--note", note, owner=True).returncode
    factory("status")


def drive_part():
    factory("new", "b1", "--adopt", "--title", "Notes app", "--stop", "Release=23:59", "--stop-plain",
            "Release=Release decision", "--from-graph", "plan/GRAPH.yaml", check=True)
    MARKS["drive_start"] = time.time()
    factory("drive", timeout=5400)
    MARKS["drive_done"] = time.time()
    # the explorer runs by itself after its piece merged: wait for its run line
    for _ in range(120):
        runs = [l for l in record() if l.get("kind") == "explorer_run" and l.get("result") not in ("started",
                                                                                                 "app_stopped")]
        if runs:
            break
        time.sleep(10)
    factory("status")


def summary(planned):
    lines = record() if (STATE / "runs" / "notes" / "b1" / "trace.jsonl").exists() else []
    meter = json.loads(factory("status", "--json").stdout or "{}").get("meter") if lines else None
    merges = [l for l in lines if l.get("kind") == "merge"]
    first_merge = None
    if merges:
        first_merge = merges[0].get("ts")
    out = {"planned": planned, "elapsed_s": round(time.time() - T0, 1), "marks": {
        k: (round(v - T0, 1) if isinstance(v, float) else v) for k, v in MARKS.items()},
        "merges": [(l.get("node"), l.get("ts")) for l in merges], "first_merge": first_merge,
        "explorer_runs": [(l.get("result"), l.get("note")) for l in lines if l.get("kind") == "explorer_run"],
        "goal_results": [(l.get("goal"), l.get("result"), l.get("check_kind")) for l in lines
                         if l.get("kind") == "goal_result"],
        "owner_checks": [(l.get("goal"), l.get("check_kind")) for l in lines if l.get("kind") == "owner_check"],
        "meter": {k: (meter or {}).get(k) for k in ("agent_calls", "tokens_in", "tokens_out", "tokens_cache_read",
                                                     "service_calls", "lines")}}
    (ROOT / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
    log("SUMMARY " + json.dumps(out))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[2] == "--resume-drive":
        T0 = time.time() - float(sys.argv[3])
        drive_part()
        sys.exit(summary(True))
    sys.exit(main())
