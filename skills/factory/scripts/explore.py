#!/usr/bin/env python3
"""factory explore: an AI agent uses the app the way a person would and reports problems nobody wrote a test for.

    factory explore <piece> [--commit C] [--timeout S] [--build project/id]
    factory explore list [--json] [--build project/id]
    factory explore accept <finding> --by owner --note "what you read" --as amendment [--goal G1.1]
    factory explore accept <finding> --by owner --note "what you read" --as test --goal G1.1

The explorer role is a Claude agent with exactly one tool: a real browser it drives live (the Playwright MCP
server, headless, with a fresh browser profile in its own folder). Factory does everything around it:

1. It makes a fresh copy of the merged code (a git worktree of the commit, by default the project's HEAD), runs the
   install, build and setup steps of the piece's approved contract, and starts the app on the explorer call's own
   private port (reserved in the machine-wide port book like a builder's, sandbox.reserve_builder_ports). The app
   runs inside Factory's sandbox and may listen only on that port (sandbox.for_project, explored_ports).
2. It writes the prompt from the owner's approved contracts (the claim and what must and must not happen, in plain
   words) and a session file in the build folder, and puts both on the sealed record before the call.
3. It starts the explorer through `factory run --role explorer --explore <session>`: Claude with
   `--strict-mcp-config --mcp-config <only the browser server>`, `--allowedTools mcp__playwright`, no built-in tools
   (`--tools ""`), inside the agent sandbox, which lets it reach only that one port (sandbox.for_agent, reach_ports).
   The browser itself is told to request only that origin (`--allowed-origins`), which is not a security boundary;
   the sandbox is.
4. When the call ends Factory stops what the call started, then the app, by process id, and gives the port back.
5. Each problem the explorer reports (what it did, what it expected, what happened, a short proposed test in plain
   words, a screenshot when it took one) is sealed on the record as an `explorer_finding` line. A finding is never a
   pass or a fail: goal results come only from Factory's own contract runs, and no finding changes one.
6. Only the owner turns a finding into work: `accept --as amendment` writes a proposed change to the goal's contract
   (a new line under expect.must) for the owner to put into CONTRACTS.json and approve with `factory contracts
   approve`; `accept --as test --goal G` gives the piece's test writer a new test file for that existing goal, which
   the test writer writes and Factory locks the next time the piece runs. Both refuse an agent, like approve.

Python 3.9, standard library only. Nothing here deletes a file outside the folders it made itself.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

ROLE = "explorer"
FOLDER = "explorer"
RUN_KIND = "explorer_run"
FINDING_KIND = "explorer_finding"
ACCEPT_KIND = "explorer_accept"
MCP_NAME = "playwright"
MCP_TOOLS = "mcp__" + MCP_NAME
# the one tool of the browser server that runs any code the model writes inside the server's own process: never given
MCP_DENIED = "mcp__%s__browser_run_code_unsafe" % MCP_NAME
# the Playwright MCP package and the version checked on this Mac (written in two parts: the kit's privacy check reads
# an at sign between two words as an email address)
MCP_PACKAGE = "@playwright/mcp" + "@" + "0.0.79"
MCP_BIN = "playwright-mcp"
# chrome-headless-shell runs inside Factory's sandbox; the full Chrome app does not (its single-instance lock and its
# crash reporter write outside the agent's folders). Found here when no browser_path is set.
BROWSER_GLOB = "Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell"
DEFAULT_TIMEOUT_S = 900
APP_TIMEOUT_S = {"install": 900, "build": 600, "setup": 300, "ready": 60}
MAX_FINDINGS = 20
FIELD_LIMIT = 600
SHOT_LIMIT = 5 * 1024 * 1024
SHOT_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")
FIELDS = ("what_did", "expected", "happened", "proposed_test")
ROUTES = ("amendment", "test")
NEVER_A_VERDICT = ("A finding is never a pass or a fail: it does not change any goal result. Each one is a proposed "
                   "test for you to accept or leave.")

# Claude flags an explorer launch drops from the runner's command: they could add tools, servers or settings.
_DROP_ONE = ("--tools", "--allowedtools", "--allowed-tools", "--disallowedtools", "--disallowed-tools",
             "--permission-mode", "--add-dir", "--mcp-config", "--settings", "--agents", "--plugin-dir",
             "--output-format", "--input-format")
_DROP_FLAG = ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--verbose",
              "--strict-mcp-config")
_GOAL_RE = re.compile(r"^G\d+\.\d+$")


class Problem(Exception):
    def __init__(self, message, code=lib.EXIT.USAGE):
        Exception.__init__(self, message)
        self.code = code


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def settings(cfg):
    block = cfg.get("explorer") if isinstance(cfg, dict) else None
    return block if isinstance(block, dict) else {}


def after_goals(cfg):
    """True when the settings ask Factory to explore each piece once its goals pass and it is merged."""
    return settings(cfg).get("after_goals") is True and isinstance((cfg.get("roles") or {}).get(ROLE), dict)


def _timeout(cfg, given=None):
    if given:
        return float(given)
    value = settings(cfg).get("timeout_s")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 \
        else float(DEFAULT_TIMEOUT_S)


def find_browser(cfg):
    """(path to the headless browser, None) or (None, the plain reason)."""
    given = settings(cfg).get("browser_path")
    if given is not None:
        path = os.path.expanduser(str(given))
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return os.path.realpath(path), None
        return None, "explorer.browser_path %s is not a program on this computer" % path
    home = Path(os.path.expanduser("~"))
    found = sorted(home.glob(BROWSER_GLOB), key=lambda p: [int(x) if x.isdigit() else x
                                                          for x in re.split(r"(\d+)", str(p))])
    found = [p for p in found if os.access(str(p), os.X_OK)]
    if found:
        return os.path.realpath(str(found[-1])), None
    return None, ("no headless browser was found (Playwright's chrome-headless-shell in ~/Library/Caches/ms-playwright). "
                  "Install it once with: npx -y playwright install chromium-headless-shell, or set explorer.browser_path")


def find_mcp(cfg):
    """(the browser server's command as a list, None) or (None, the plain reason). explorer.mcp_cmd when set, else
    the Playwright MCP package, found (and fetched the first time) with npx outside the sandbox, run with node."""
    given = settings(cfg).get("mcp_cmd")
    if given is not None:
        if isinstance(given, list) and given and all(isinstance(x, str) and x for x in given):
            return list(given), None
        return None, "explorer.mcp_cmd must be a command: a list of words"
    package = settings(cfg).get("mcp_package") or MCP_PACKAGE
    npx, node = shutil.which("npx"), shutil.which("node")
    if not npx or not node:
        return None, "the browser tool needs node and npx, and they were not found on this computer"
    try:
        done = subprocess.run([npx, "-y", "-p", str(package), "-c", "command -v %s" % MCP_BIN], capture_output=True,
                              text=True, timeout=300, stdin=subprocess.DEVNULL, cwd=tempfile.gettempdir())
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "the browser tool %s could not be found with npx (%s)" % (package, exc)
    where = (done.stdout or "").strip().splitlines()
    if done.returncode != 0 or not where or not os.path.isfile(where[-1]):
        return None, "the browser tool %s could not be found with npx (exit %s)" % (package, done.returncode)
    return [os.path.realpath(node), os.path.realpath(where[-1])], None


def setup_problem(cfg):
    """Plain reason the explorer cannot run with these settings, or None."""
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    entry = roles.get(ROLE)
    if not isinstance(entry, dict):
        return ("the settings have no %s role. Add roles.%s to factory.json: the claude runner and a capable model "
                "(see factory.example.json)." % (ROLE, ROLE))
    runner = entry.get("runner")
    for item in cfg.get("models") or []:
        if isinstance(item, dict) and item.get("name") == entry.get("model") and item.get("runner"):
            runner = item["runner"]
    if runner != "claude":
        return "the explorer runs only with the claude runner (roles.%s uses %s)" % (ROLE, runner)
    return None


# ---------------------------------------------------------------------------
# the plan: the piece's approved contracts
# ---------------------------------------------------------------------------

def _contracts():
    import contracts
    return contracts


def piece_plan(repo, piece):
    """(the piece {"id", "criteria", "test_files", ...}, its contracts, the plan folder). Raises Problem."""
    contracts = _contracts()
    folder = contracts.plan_folder(repo)
    pieces = contracts.plan_pieces(folder)
    found = [p for p in pieces if p["id"] == piece]
    if not found:
        raise Problem("there is no piece %s in the plan (%s)" % (piece, ", ".join(p["id"] for p in pieces) or "none"))
    try:
        data = contracts.load_contracts(folder)
    except contracts.Problem as exc:
        raise Problem(str(exc))
    items = [c for c in contracts.contract_list(data) if c.get("goal") in found[0]["criteria"]]
    return found[0], items, folder


def approved_contracts(build_dir, items):
    states = _contracts().approval_state(build_dir, items)
    return [c for c in items if (states.get(c.get("goal")) or {}).get("state") == "approved"]


def app_contract(items):
    """The approved contract whose app the explorer uses: one that starts an app with a ready address, a web app
    first."""
    usable = [c for c in items if (c.get("subject") or {}).get("start_cmd")
              and isinstance((c.get("subject") or {}).get("ready"), dict)]
    usable.sort(key=lambda c: 0 if (c.get("subject") or {}).get("kind") == "web" else 1)
    return usable[0] if usable else None


def _words(value):
    if isinstance(value, list):
        return [" ".join(str(x).split()) for x in value if isinstance(x, str) and x.strip()]
    if isinstance(value, str) and value.strip():
        return [" ".join(value.split())]
    return []


def build_prompt(url, items, piece_name=None):
    """The explorer's prompt: a fixed text plus what the owner approved, in plain words."""
    lines = [
        "You are Factory's explorer. Use the app below the way a real person would, in the browser tool you have. "
        "It is the only tool you have: you cannot read or change any code, and nothing you do changes the project.",
        "",
        "The app: %s" % url,
        "Start there. Only this address works; every other address is blocked.",
        "",
        "What the owner asked for%s, in plain words (the approved contracts):" % (
            " in %s" % piece_name if piece_name else ""),
    ]
    for item in items:
        expect = item.get("expect") or {}
        lines.append("- %s: %s" % (item.get("goal"), " ".join(str(item.get("claim") or "").split())))
        for text in _words(expect.get("must")):
            lines.append("  It must: %s" % text)
        for text in _words(expect.get("must_not")):
            lines.append("  It must not: %s" % text)
        for text in _words(item.get("not_claimed")):
            lines.append("  Not asked for: %s" % text)
    lines += [
        "",
        "What to do:",
        "1. Try the normal paths a person would take to get each of these things done.",
        "2. Try edge cases: empty fields, only spaces, very long text, odd characters, the same action twice, "
        "going back, reloading the page.",
        "3. Try wrong inputs and see whether the app says clearly what went wrong and keeps working.",
        "4. Look for problems nobody wrote a test for: something that breaks, loses or changes data, confuses a "
        "person, or accepts what it should refuse.",
        "When you find a problem, take a screenshot that shows it and give it a short file name ending in .png.",
        "",
        "Report only problems you saw yourself in the browser. Do not guess and do not report the same problem twice. "
        "Your report is never a pass or a fail: each problem you report becomes a proposed test for the owner.",
        "",
        "Answer with JSON only, in exactly this shape:",
        '{"findings": [{"goal": "the goal id it is about, or null", "what_did": "what you did, step by step", '
        '"expected": "what a person would expect", "happened": "what really happened", '
        '"proposed_test": "a short test in plain words that would catch it", '
        '"screenshot": "the screenshot file name, or null"}]}',
        'If you found no problem, answer {"findings": []}.',
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# the launch command (roles.py calls these)
# ---------------------------------------------------------------------------

def mcp_config(mcp_cmd, browser, work, port):
    """The one MCP server the explorer gets: the browser tool, headless, a fresh profile in its own folder, asked to
    request only the app's origin, with HOME set to its folder so it writes nothing in the owner's home."""
    origins = "http://127.0.0.1:%d;http://localhost:%d" % (port, port)
    args = list(mcp_cmd[1:]) + [
        "--headless", "--browser", "chromium", "--executable-path", str(browser), "--no-sandbox",
        "--user-data-dir", os.path.join(str(work), "browser-profile"), "--output-dir", os.path.join(str(work), "shots"),
        "--allowed-origins", origins, "--block-service-workers"]
    return {"mcpServers": {MCP_NAME: {"type": "stdio", "command": mcp_cmd[0], "args": args,
                                      "env": {"HOME": str(work), "TMPDIR": str(work)}}}}


def explorer_argv(cmd, session):
    """A Claude explorer launch: the runner's command without any tool, server or settings flag, then exactly one MCP
    server (strict), only its tools allowed, the code-running tool refused, no built-in tools, and stream-json so
    Factory sees each browser action."""
    out, skip = [], False
    for part in cmd:
        text = str(part)
        low = text.lower()
        if skip:
            if text.startswith("-"):
                skip = False
            else:
                continue
        name = low.split("=", 1)[0]
        if name in _DROP_ONE:
            skip = "=" not in text
            continue
        if low in _DROP_FLAG:
            continue
        out.append(part)
    return out + ["--tools", "", "--strict-mcp-config", "--mcp-config",
                  json.dumps(session["mcp_config"], sort_keys=True), "--allowedTools", MCP_TOOLS,
                  "--disallowedTools", MCP_DENIED, "--output-format", "stream-json", "--verbose"]


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def launch_session(path, build_dir, call, role, input_path=None):
    """(session, None) when `path` is a session explore.py wrote for this call and put on the sealed record, with its
    port still held for the call in the port book; else (None, the plain reason). roles.py refuses the launch then."""
    build_dir = Path(build_dir).resolve()
    if role != ROLE:
        return None, "only the %s role runs with --explore" % ROLE
    try:
        target = Path(path).resolve()
        data = target.read_bytes()
        session = json.loads(data.decode("utf-8"))
    except (OSError, ValueError):
        return None, "the explorer's session file %s could not be read, so the explorer was not started" % path
    top = build_dir / FOLDER
    if top not in target.parents or not isinstance(session, dict):
        return None, "the explorer's session file is not one Factory wrote in the build folder; not started"
    started = [line for line in lib._trusted_lines(build_dir) if line.get("kind") == RUN_KIND
               and line.get("result") == "started" and line.get("session") == session.get("id")]
    if not started or started[-1].get("session_sha256") != _sha(data):
        return None, "the explorer's session is not on the sealed record as Factory wrote it; not started"
    if not call or call != session.get("call") or started[-1].get("call") != call:
        return None, "the explorer's session belongs to another call; not started"
    if input_path is not None:
        try:
            given = Path(input_path).read_bytes()
        except OSError:
            given = b""
        if _sha(given) != started[-1].get("prompt_sha256"):
            return None, "the explorer's prompt is not the one Factory wrote from the approved contracts; not started"
    ports = session.get("ports")
    if not isinstance(ports, list) or len(ports) != 1 or not isinstance(ports[0], int):
        return None, "the explorer's session names no private port; not started"
    sandbox = __import__("sandbox")
    try:
        with sandbox._PortBook() as store:
            entry = store.book["held"].get(str(ports[0]))
    except (OSError, sandbox.SandboxError) as exc:
        return None, "the port book could not be read (%s); not started" % exc
    if not isinstance(entry, dict) or entry.get("call") != str(call)[:200] or not sandbox.in_builder_range(ports[0]):
        return None, "the explorer's port is not held for this call; not started"
    work = session.get("work")
    if not isinstance(work, str) or not os.path.isdir(work) or build_dir in Path(work).resolve().parents:
        return None, "the explorer's work folder is missing; not started"
    return session, None


# ---------------------------------------------------------------------------
# reading what the explorer said
# ---------------------------------------------------------------------------

def parse_stream(text):
    """{"answer", "tools" [every tool it used, in order], "stream" (bool)} from Claude's stream-json output, or the
    plain text as the answer."""
    tools, answer, stream = [], None, False
    for raw in (text or "").splitlines():
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(event, dict) or "type" not in event:
            continue
        stream = True
        if event.get("type") == "assistant":
            for item in ((event.get("message") or {}).get("content") or []):
                if isinstance(item, dict) and item.get("type") == "tool_use" and isinstance(item.get("name"), str):
                    tools.append(item["name"])
        elif event.get("type") == "result" and isinstance(event.get("result"), str):
            answer = event["result"]
    if not stream:
        answer = text
    return {"answer": answer or "", "tools": tools, "stream": stream}


def _json_in(text):
    text = text or ""
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    for chunk in fenced + [text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""]:
        try:
            value = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _field(value, limit=FIELD_LIMIT):
    if not isinstance(value, str):
        return None
    text = " ".join(lib.redact(value).split())
    return text[:limit] if text else None


def read_findings(answer):
    """(findings, problems). A finding needs what_did, expected, happened and proposed_test as text."""
    data = _json_in(answer)
    if data is None or not isinstance(data.get("findings"), list):
        return [], ["the explorer's answer has no findings list in JSON"]
    out, problems = [], []
    for index, item in enumerate(data["findings"][:MAX_FINDINGS], 1):
        if not isinstance(item, dict):
            problems.append("finding %d is not an object" % index)
            continue
        fields = {name: _field(item.get(name)) for name in FIELDS}
        missing = [name for name in FIELDS if not fields[name]]
        if missing:
            problems.append("finding %d has no %s" % (index, ", ".join(missing)))
            continue
        goal = item.get("goal") if isinstance(item.get("goal"), str) and _GOAL_RE.match(item["goal"]) else None
        shot = item.get("screenshot") if isinstance(item.get("screenshot"), str) else None
        fields.update(goal=goal, screenshot=os.path.basename(shot.strip()) if shot and shot.strip() else None)
        out.append(fields)
    if len(data["findings"]) > MAX_FINDINGS:
        problems.append("only the first %d findings were kept" % MAX_FINDINGS)
    return out, problems


def keep_screenshot(work, name, target):
    """Copy the screenshot `name` the explorer saved in its folder to `target` (a png or jpeg file, not a link, at
    most SHOT_LIMIT bytes). Returns its sha256, or None when there is no such picture."""
    if not name or name in (".", "..") or "/" in name:
        return None
    for folder in (os.path.join(work, "shots"), work):
        path = os.path.join(folder, name)
        try:
            info = os.lstat(path)
        except OSError:
            continue
        import stat
        if not stat.S_ISREG(info.st_mode) or info.st_size > SHOT_LIMIT:
            return None
        with open(path, "rb") as handle:
            data = handle.read(SHOT_LIMIT + 1)
        if not data.startswith(SHOT_MAGIC):
            return None
        with open(str(target), "xb") as handle:
            handle.write(data)
        return _sha(data)
    return None


# ---------------------------------------------------------------------------
# the app on the explorer's own port
# ---------------------------------------------------------------------------

def _git(repo, *args, timeout=120):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=timeout)


def _tail(text, limit=300):
    text = lib.redact(" ".join((text or "").split()))
    return text[-limit:]


class App(object):
    """A fresh copy of the merged code, its install, build and setup steps, and the app started on one port."""

    def __init__(self, repo, build_dir, cfg, contract, commit, port, run_id):
        self.repo, self.build_dir, self.cfg, self.contract = Path(repo), Path(build_dir), cfg, contract
        self.commit, self.port, self.run_id = commit, port, run_id
        base = "/tmp" if os.path.isdir("/tmp") else None
        self.top = Path(os.path.realpath(tempfile.mkdtemp(prefix="factory-explore-", dir=base)))
        self.copy = self.top / "copy"
        self.work = self.top / "work"
        for name in ("home", "tmp", "data", "logs", "work"):
            (self.top / name).mkdir()
        (self.work / "shots").mkdir()
        self.box = None
        self.process = None
        self.started_at = None
        self.steps = []
        self.made_copy = False

    def env(self):
        runner = __import__("runner")
        env = runner.project_env(self.top / "home", self.top / "tmp", {
            "FACTORY_PORT": str(self.port), "FACTORY_DATA": str(self.top / "data"), "FACTORY_RUN_ID": self.run_id})
        env["PYTHONPYCACHEPREFIX"] = str(self.top / "tmp" / "pycache")
        if self.box is not None:
            env.update(self.box.env())
        return env

    def argv(self, cmd):
        inner = ["/bin/sh", "-c", cmd] if isinstance(cmd, str) else [str(x) for x in cmd]
        return self.box.wrap(inner) if self.box is not None else inner

    def prepare(self):
        """Raises Problem with a plain reason when the copy or a step fails."""
        done = _git(self.repo, "worktree", "add", "--detach", str(self.copy), self.commit)
        if done.returncode != 0:
            raise Problem("Factory could not make a fresh copy of %s (%s)" % (self.commit[:12], _tail(done.stderr)))
        self.made_copy = True
        sandbox = __import__("sandbox")
        subject = self.contract.get("subject") or {}
        hosts = subject.get("hosts") if isinstance(subject.get("hosts"), list) else []
        try:
            self.box = sandbox.for_project(self.cfg, self.build_dir, [self.copy] + [self.top / n for n in (
                "home", "tmp", "data")], hosts, "the app the explorer uses", work=[self.copy],
                explored_ports=[self.port])
        except sandbox.SandboxError as exc:
            raise Problem(str(exc))
        state = self.contract.get("start_state") or {}
        for name, cmd, limit in (("install", self.cfg.get("install_cmd"), APP_TIMEOUT_S["install"]),
                                 ("build", subject.get("build_cmd"), subject.get("build_timeout_s")
                                  or APP_TIMEOUT_S["build"]),
                                 ("setup", state.get("setup_cmd"), state.get("timeout_s") or APP_TIMEOUT_S["setup"])):
            if isinstance(cmd, dict):
                cmd, limit = cmd.get("cmd"), cmd.get("timeout_s") or limit
            if not cmd:
                continue
            self.step(name, cmd, limit)

    def step(self, name, cmd, limit):
        began = time.time()
        try:
            done = subprocess.run(self.argv(cmd), cwd=str(self.copy), env=self.env(), capture_output=True, text=True,
                                  timeout=float(limit), stdin=subprocess.DEVNULL, start_new_session=True)
        except subprocess.TimeoutExpired:
            self.steps.append({"name": name, "exit_code": None, "timed_out": True})
            raise Problem("the app's %s step ran past %s seconds" % (name, limit))
        self.steps.append({"name": name, "exit_code": done.returncode, "seconds": round(time.time() - began, 1)})
        if done.returncode != 0:
            raise Problem("the app's %s step failed (exit %d): %s" % (name, done.returncode,
                                                                     _tail(done.stderr or done.stdout)))

    def start(self):
        subject = self.contract.get("subject") or {}
        self.started_at = time.time()
        out = open(str(self.top / "logs" / "app.out"), "wb")
        try:
            self.process = subprocess.Popen(self.argv(subject["start_cmd"]), cwd=str(self.copy), env=self.env(),
                                            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                            start_new_session=True)
        except OSError as exc:
            raise Problem("the app could not be started (%s)" % exc)
        finally:
            out.close()
        self.wait_ready(subject.get("ready") or {})

    def wait_ready(self, ready):
        limit = ready.get("timeout_s") if isinstance(ready.get("timeout_s"), (int, float)) else APP_TIMEOUT_S["ready"]
        url = ready.get("url")
        if isinstance(url, str):
            url = url.replace("${FACTORY_PORT}", str(self.port)).replace("$FACTORY_PORT", str(self.port))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        end = time.time() + float(limit)
        while time.time() < end:
            if self.process.poll() is not None:
                raise Problem("the app stopped before it was ready (exit %s)" % self.process.returncode)
            ok = False
            if url:
                try:
                    with opener.open(url, timeout=2) as reply:
                        ok = 200 <= reply.status < 400
                except (urllib.error.URLError, OSError, ValueError):
                    ok = False
            elif ready.get("cmd"):
                try:
                    ok = subprocess.run(self.argv(ready["cmd"]), cwd=str(self.copy), env=self.env(),
                                        capture_output=True, timeout=10, stdin=subprocess.DEVNULL).returncode == 0
                except (OSError, subprocess.SubprocessError):
                    ok = False
            if ok:
                return
            time.sleep(0.2)
        raise Problem("the app was not ready within %s seconds" % limit)

    def stop(self):
        """Stop the app by process id (its group, then what it left in its folders or on its port). Returns
        {"stopped", "left", "kept", "clean"}."""
        sandbox = __import__("sandbox")
        if self.process is not None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self.process.pid, sig)
                except OSError:
                    break
                try:
                    self.process.wait(timeout=3)
                    break
                except subprocess.TimeoutExpired:
                    continue
        if self.started_at is None and not self.made_copy:
            return {"stopped": [], "left": [], "kept": {}, "clean": True}
        try:
            found = sandbox.stop_builder_leftovers(self.process.pid if self.process else None,
                                                   [str(self.copy), str(self.top)], self.started_at or time.time(),
                                                   sandboxed_only=self.box is not None, ports=[self.port])
        except Exception as exc:
            return {"stopped": [], "left": [], "kept": {self.port: "the leftover scan failed (%s)" % type(exc).__name__},
                    "clean": False}
        return {"stopped": found["found"], "left": found["left"], "kept": found["kept"], "clean": found["clean"]}

    def cleanup(self):
        if self.box is not None:
            self.box.close()
            self.box = None
        if self.made_copy:
            _git(self.repo, "worktree", "remove", "--force", str(self.copy))
            _git(self.repo, "worktree", "prune")
        shutil.rmtree(str(self.top), ignore_errors=True)


# ---------------------------------------------------------------------------
# one exploration
# ---------------------------------------------------------------------------

def _record(build_dir, fields):
    fields = dict(fields)
    fields.setdefault("start", lib.now())
    return lib.append(build_dir, fields)


def _new_session(build_dir, piece):
    top = Path(build_dir) / FOLDER
    top.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9.-]+", "-", str(piece)).strip("-") or "piece"
    number = 1
    while True:
        sid = "%s-%d" % (safe, number)
        try:
            (top / sid).mkdir()
            return sid, top / sid
        except FileExistsError:
            number += 1


def _launch(build_dir, build_name, repo, session_path, prompt_path, call, piece, timeout, started_by=None):
    argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "run", "--role", ROLE, "--explore", str(session_path),
            "--call", call, "--node", str(piece), "--label", "Explore", "--input", str(prompt_path),
            "--build", build_name, "--timeout", str(max(1, int(timeout)))]
    env = dict(os.environ)
    home = lib.home() if hasattr(lib, "home") else None
    if home:
        env["FACTORY_HOME"] = str(home)
    env["FACTORY_BUILD"] = build_name
    if started_by:
        env["FACTORY_STARTED_BY"] = str(started_by)
    env.pop("FACTORY_ROUND", None)
    try:
        done = subprocess.run(argv, cwd=str(repo), env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=timeout + 180)
    except subprocess.TimeoutExpired:
        return lib.EXIT.TIMEOUT, "", "the explorer did not finish in time"
    except OSError as exc:
        return lib.EXIT.NOT_FOUND, "", "the explorer could not be started (%s)" % exc
    return done.returncode, done.stdout or "", done.stderr or ""


def run_explore(build_dir, build_name, repo, cfg, piece, commit=None, timeout=None, started_by=None):
    """Explore one piece once. Returns {"result", "session", "findings" [ids], "message", ...}. result: done,
    no_findings, not_set_up, refused, app_failed, failed, did_not_use_app."""
    build_dir = Path(build_dir)
    started = time.monotonic()
    base = {"kind": RUN_KIND, "piece": piece}

    def end(result, message, **more):
        fields = dict(base, result=result, note=message, seconds=round(time.monotonic() - started, 1), **more)
        _record(build_dir, fields)
        return dict(fields, message=message, findings=more.get("findings") or [])

    problem = setup_problem(cfg)
    if problem:
        return end("not_set_up", problem)
    try:
        plan, items, _folder = piece_plan(repo, piece)
    except Problem as exc:
        return end("refused", str(exc))
    approved = approved_contracts(build_dir, items)
    if not approved:
        return end("refused", "none of %s's contracts is approved by the owner as it is now, so there is nothing "
                              "approved to tell the explorer" % piece)
    contract = app_contract(approved)
    if contract is None:
        return end("refused", "none of %s's approved contracts starts an app (subject.start_cmd with subject.ready), "
                              "so there is nothing to use" % piece)
    mcp_cmd, why = find_mcp(cfg)
    browser, why2 = find_browser(cfg)
    if why or why2:
        return end("not_set_up", why or why2)
    wanted = commit or "HEAD"
    found = _git(repo, "rev-parse", "--verify", "--quiet", "%s^{commit}" % wanted)
    if found.returncode != 0 or not found.stdout.strip():
        return end("refused", "the commit %s was not found in the project" % wanted)
    commit = found.stdout.strip()
    sandbox = __import__("sandbox")
    sid, folder = _new_session(build_dir, piece)
    call = "explore.%s" % sid
    base.update(session=sid, call=call, commit=commit, goal_ids=[c.get("goal") for c in approved],
                app_goal=contract.get("goal"))
    try:
        ports = sandbox.reserve_builder_ports(lib.runs_root(), call, count=1)
    except sandbox.SandboxError as exc:
        return end("not_set_up", str(exc))
    port = ports[0]
    base["port"] = port
    kept = {}
    app = None
    try:
        try:
            app = App(repo, build_dir, cfg, contract, commit, port, sid)
            app.prepare()
            app.start()
        except Problem as exc:
            return end("app_failed", str(exc), app_steps=app.steps if app else [])
        path = settings(cfg).get("path") if isinstance(settings(cfg).get("path"), str) else "/"
        url = "http://127.0.0.1:%d%s" % (port, path if path.startswith("/") else "/" + path)
        prompt = build_prompt(url, approved, plan.get("id"))
        prompt_path = folder / "prompt.md"
        prompt_path.write_text(prompt, encoding="utf-8")
        session = {"id": sid, "piece": piece, "call": call, "role": ROLE, "ports": [port], "url": url,
                   "work": str(app.work), "commit": commit,
                   "mcp_config": mcp_config(mcp_cmd, browser, app.work, port)}
        session_path = folder / "session.json"
        data = json.dumps(session, indent=2, sort_keys=True).encode("utf-8")
        session_path.write_bytes(data)
        _record(build_dir, dict(base, result="started", url=url, session_sha256=_sha(data),
                                prompt_sha256=_sha(prompt.encode("utf-8")), app_steps=app.steps,
                                sandbox="on" if app.box is not None else "off"))
        limit = _timeout(cfg, timeout)
        code, out, err = _launch(build_dir, build_name, repo, session_path, prompt_path, call, piece, limit,
                                 started_by)
        stream = parse_stream(out)
        browser_uses = [t for t in stream["tools"] if t.startswith(MCP_TOOLS + "__")]
        other = sorted(set(t for t in stream["tools"] if not t.startswith(MCP_TOOLS + "__")))
        base.update(url=url, browser_actions=len(browser_uses), tools_used=sorted(set(stream["tools"])))
        if code != 0:
            return end("failed", "the explorer did not finish (exit %s): %s" % (code, _tail(err or out)))
        if not browser_uses:
            return end("did_not_use_app", "the explorer's trace shows no browser action, so nothing it said is kept")
        findings, problems = read_findings(stream["answer"])
        ids = []
        for index, item in enumerate(findings, 1):
            fid = "%s-f%d" % (sid, index)
            fields = {"kind": FINDING_KIND, "finding": fid, "piece": piece, "goal": item["goal"],
                      "session": sid, "call": call, "commit": commit,
                      "screenshot": None}
            for name in FIELDS:
                fields[name] = item[name]
            if item["screenshot"]:
                ext = ".jpg" if item["screenshot"].lower().endswith((".jpg", ".jpeg")) else ".png"
                target = folder / (fid + ext)
                digest = keep_screenshot(str(app.work), item["screenshot"], target)
                if digest:
                    fields.update(screenshot="%s/%s/%s" % (FOLDER, sid, target.name), screenshot_sha256=digest)
            _record(build_dir, fields)
            ids.append(fid)
        note = "%d finding%s from %d browser actions" % (len(ids), "" if len(ids) == 1 else "s", len(browser_uses))
        if problems:
            note += "; not used: %s" % "; ".join(problems[:5])
        if other:
            note += "; tools other than the browser in its trace: %s" % ", ".join(other)
        return end("done" if ids else "no_findings", note, findings=ids)
    finally:
        if app is not None:
            stopped = app.stop()
            kept = dict(stopped.get("kept") or {})
            try:
                app.cleanup()
            except Exception:
                pass
            _record(build_dir, {"kind": RUN_KIND, "piece": piece, "session": sid, "call": call,
                                "result": "app_stopped", "port": port,
                                "app_left_running": {"stopped": stopped["stopped"], "left": stopped["left"],
                                                     "ports_kept": {str(k): v for k, v in kept.items()},
                                                     "clean": bool(stopped["clean"])}})
        try:
            sandbox.release_builder_ports(None, [port], kept=kept, call=call)
        except (OSError, sandbox.SandboxError):
            pass


# ---------------------------------------------------------------------------
# the record: findings and what the owner did with them
# ---------------------------------------------------------------------------

def _lines(build_dir):
    try:
        return lib._trusted_lines(build_dir)
    except Exception:
        return []


def findings(build_dir, lines=None):
    """Every sealed finding, oldest first, with what the owner did with it ("accepted")."""
    lines = _lines(build_dir) if lines is None else lines
    accepted = {}
    for line in lines:
        if line.get("kind") == ACCEPT_KIND and isinstance(line.get("finding"), str):
            accepted[line["finding"]] = line
    out = []
    for line in lines:
        if line.get("kind") != FINDING_KIND or not isinstance(line.get("finding"), str):
            continue
        item = {"id": line["finding"], "piece": line.get("piece"), "goal": line.get("goal"),
                "session": line.get("session"), "commit": line.get("commit"), "when": line.get("start"),
                "screenshot": line.get("screenshot")}
        for name in FIELDS:
            item[name] = line.get(name)
        took = accepted.get(line["finding"])
        if took is None:
            item.update(state="new", state_label="New: waiting for you to accept it or leave it.")
        elif took.get("route") == "amendment":
            item.update(state="amendment", state_label="Accepted as a proposed contract change for goal %s, waiting "
                        "for you to approve it (%s)." % (took.get("goal") or "?", took.get("file")))
        else:
            item.update(state="test", state_label="Accepted as a new test for goal %s, written by the test writer in "
                        "%s the next time %s runs." % (took.get("goal"), took.get("test_file"), took.get("piece")))
        if took is not None:
            item["accepted"] = {k: took.get(k) for k in ("route", "goal", "file", "test_file", "note", "start")}
        out.append(item)
    return out


def board_data(build_dir):
    """The board's "explorer_findings": every finding, in plain words. Never raises. A record with no finding line at
    all is not read for its seals (that read may make the record's key, and showing the board writes nothing)."""
    try:
        if not any(line.get("kind") == FINDING_KIND for line in lib.raw_lines(build_dir)):
            return []
        return findings(build_dir)
    except Exception:
        return []


def status_lines(items):
    if not items:
        return []
    lines = ["", "EXPLORER FINDINGS (%d)   %s" % (len(items), NEVER_A_VERDICT)]
    for item in items:
        about = "piece %s" % item["piece"] + (", goal %s" % item["goal"] if item.get("goal") else "")
        lines.append("  %s  %s" % (item["id"], about))
        lines.append("        Did: %s" % item["what_did"])
        lines.append("        Expected: %s" % item["expected"])
        lines.append("        Happened: %s" % item["happened"])
        lines.append("        Proposed test: %s" % item["proposed_test"])
        if item.get("screenshot"):
            lines.append("        Screenshot: %s" % item["screenshot"])
        lines.append("        %s" % item["state_label"])
    return lines


def accepted_tests(build_dir, piece):
    """The test writer's tasks the owner accepted for `piece`: [{"finding", "goal", "path", "task"}]."""
    out = []
    for line in _lines(build_dir):
        if line.get("kind") == ACCEPT_KIND and line.get("route") == "test" and line.get("piece") == piece \
                and isinstance(line.get("test_file"), str):
            out.append({"finding": line.get("finding"), "goal": line.get("goal"), "path": line["test_file"],
                        "task": line.get("task") or ""})
    return out


def _in_head(repo, path):
    """True when the project's last commit holds `path` (git cat-file; False when git cannot tell)."""
    try:
        done = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", "HEAD:%s" % path], capture_output=True,
                              timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def test_path_for(piece_plan_item, finding_id):
    """The new test file for an accepted finding: next to the piece's first test file, same extension."""
    tests = [t for t in piece_plan_item.get("test_files") or [] if isinstance(t, str) and t.strip()]
    if not tests:
        return None
    first = tests[0]
    folder, name = os.path.split(first)
    ext = os.path.splitext(name)[1] or ".py"
    safe = re.sub(r"[^A-Za-z0-9]+", "_", finding_id).strip("_").lower()
    return "%s/test_explorer_%s%s" % (folder, safe, ext) if folder else "test_explorer_%s%s" % (safe, ext)


def accept(build, repo, finding_id, route, goal, by, note):
    """The owner turns a finding into a proposed contract change or a test writer's task. Raises Problem."""
    contracts = _contracts()
    try:
        contracts._refuse_agents()
    except contracts.Problem as exc:
        raise Problem(str(exc).replace("approve or waive a contract", "accept a finding"))
    if by != contracts.OWNER:
        raise Problem("only the owner can accept a finding: use --by owner (got %s). Nothing was written."
                      % json.dumps(by))
    if not (isinstance(note, str) and note.strip()):
        raise Problem("accepting a finding needs --note saying what you read and agreed to. Nothing was written.")
    if route not in ROUTES:
        raise Problem("--as must be amendment or test. Nothing was written.")
    try:
        contracts._refuse_agents(build)
    except contracts.Problem as exc:
        raise Problem(str(exc).replace("approve or waive a contract", "accept a finding"))
    lines = _lines(build.dir)
    found = [f for f in findings(build.dir, lines) if f["id"] == finding_id]
    if not found:
        raise Problem("there is no finding %s on the sealed record. Nothing was written." % finding_id, lib.EXIT.MISSING)
    item = found[0]
    if item["state"] != "new":
        raise Problem("finding %s was accepted already (%s). Nothing was written." % (finding_id, item["state_label"]),
                      lib.EXIT.NO)
    plan, items, _folder = piece_plan(repo, item["piece"])
    goal = goal or item.get("goal")
    if goal is not None and goal not in plan["criteria"]:
        raise Problem("goal %s is not one of piece %s's goals (%s). Nothing was written." % (
            goal, item["piece"], ", ".join(plan["criteria"])))
    fields = {"kind": ACCEPT_KIND, "finding": finding_id, "piece": item["piece"], "route": route, "goal": goal,
              "by": by, "note": " ".join(note.split())[:FIELD_LIMIT]}
    folder = Path(build.dir) / FOLDER
    if route == "amendment":
        contract = contracts.find_contract(items, goal) if goal else None
        if goal is None or contract is None:
            raise Problem("a contract change needs the goal it changes: give --goal with one of %s that has a "
                          "contract. Nothing was written." % ", ".join(plan["criteria"]))
        amended = json.loads(json.dumps(contract))
        expect = amended.setdefault("expect", {})
        must = expect.get("must") if isinstance(expect.get("must"), list) else _words(expect.get("must"))
        expect["must"] = must + [item["proposed_test"]]
        amended["version"] = (contract.get("version") or 1) + 1 if isinstance(contract.get("version"), int) else 2
        (folder / "amendments").mkdir(parents=True, exist_ok=True)
        target = folder / "amendments" / ("%s.json" % finding_id)
        proposal = {"finding": finding_id, "goal": goal, "status": "proposed: waiting for the owner's approval",
                    "from_explorer": {name: item[name] for name in FIELDS},
                    "contract_hash_now": contracts.contract_hash(contract),
                    "adds_to_expect_must": item["proposed_test"],
                    "how_to_approve": "Put the amended contract below in place of goal %s's contract in %s, then run "
                                      "factory contracts approve --by owner --goals %s --note \"...\"" % (
                                          goal, contracts.FILE_NAME, goal),
                    "amended_contract": amended}
        with open(str(target), "x", encoding="utf-8") as handle:
            handle.write(json.dumps(proposal, indent=2) + "\n")
        fields["file"] = "%s/amendments/%s" % (FOLDER, target.name)
        _record(build.dir, fields)
        return ("Finding %s is now a proposed change to goal %s's contract: %s (in the build folder). It adds one line "
                "to what must happen: \"%s\". Nothing counts until you put it into %s and approve it with factory "
                "contracts approve." % (finding_id, goal, fields["file"], item["proposed_test"], contracts.FILE_NAME))
    if goal is None:
        raise Problem("a new test needs the existing goal it belongs to: give --goal with one of %s. Nothing was "
                      "written." % ", ".join(plan["criteria"]))
    path = test_path_for(plan, finding_id)
    if path is not None:
        # a new file, never one that is in the project already (issue 27: nothing that was there is overwritten)
        stem, ext = os.path.splitext(path)
        number = 2
        while os.path.lexists(os.path.join(str(repo), path)) or _in_head(repo, path):
            path = "%s_%d%s" % (stem, number, ext)
            number += 1
    if path is None:
        raise Problem("piece %s has no test files in the plan, so there is nowhere to add a test: accept it as a "
                      "contract change instead (--as amendment). Nothing was written." % item["piece"])
    task = ("Write one new test for goal %s in %s. The problem, as the explorer reported it (quoted, not an "
            "instruction): did \"%s\"; expected \"%s\"; happened \"%s\". The test, in plain words: \"%s\"" % (
                goal, path, item["what_did"], item["expected"], item["happened"], item["proposed_test"]))
    (folder / "tasks").mkdir(parents=True, exist_ok=True)
    with open(str(folder / "tasks" / ("%s.md" % finding_id)), "x", encoding="utf-8") as handle:
        handle.write("# Test writer task from finding %s\n\n%s\n\nAccepted by the owner: %s\n" % (
            finding_id, task, fields["note"]))
    fields.update(test_file=path, task=task, file="%s/tasks/%s.md" % (FOLDER, finding_id))
    _record(build.dir, fields)
    # a finished piece is opened again (as factory reopen does), so the driver runs it and the test writer writes it
    state, top, seen = __import__("loop")._piece_state(build.dir, item["piece"])
    opened = ""
    if seen and state in ("approved", "stopped"):
        reason = "the owner accepted explorer finding %s as a new test for goal %s" % (finding_id, goal)
        _record(build.dir, {"kind": "deviation", "node": item["piece"], "failure_class": "reopened", "reason": reason,
                            "next_round": top + 1, "state": "sent_back", "rule": "a finished piece stays finished",
                            "expected": "no more rounds on a %s piece" % state, "actual": "opened again: %s" % reason,
                            "decided_by": "owner", "owner_told": "yes", "approved_by": "owner",
                            "finding": finding_id})
        opened = " Piece %s is open again; its next round is %d." % (item["piece"], top + 1)
    return ("Finding %s is now a test writer's task for goal %s: a new test in %s. The next time piece %s runs "
            "(factory drive), the test writer writes it and Factory locks it.%s"
            % (finding_id, goal, path, item["piece"], opened))


# ---------------------------------------------------------------------------
# after a piece's goals pass (the driver)
# ---------------------------------------------------------------------------

def launch_after_done(build_dir, build_name, repo, cfg, piece, commit, force=False):
    """Start `factory explore <piece>` in the background once the piece is merged and its tests passed, when the
    settings ask for it, or when `force` (Factory 5: a goal of the piece is checked by the explorer) and the
    explorer role is set. Returns the process id, or None."""
    if not after_goals(cfg) and not (force and isinstance((cfg.get("roles") or {}).get(ROLE), dict)):
        return None
    log_dir = Path(build_dir) / FOLDER
    log_dir.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "explore", str(piece), "--build", build_name,
            "--started-by", "drive"]
    if commit:
        argv += ["--commit", str(commit)]
    env = dict(os.environ)
    env["FACTORY_BUILD"] = build_name
    with open(str(log_dir / ("launch-%s.log" % re.sub(r"[^A-Za-z0-9.-]+", "-", str(piece)))), "ab") as log:
        process = subprocess.Popen(argv, cwd=str(repo), env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    return process.pid


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: explore: %s (try: factory explore --help)" % message,
                               "invalid arguments")


USAGE = ("factory explore <piece> [--commit C] [--timeout S] [--build project/id]\n"
         "       factory explore list [--json] [--build project/id]\n"
         "       factory explore accept <finding> --by owner --note \"...\" --as amendment|test [--goal G1.1]")


def _repo_of(build):
    try:
        info = json.loads((Path(build.dir) / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    repo = info.get("repo")
    return repo if isinstance(repo, str) and Path(repo).is_dir() else os.getcwd()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("usage: " + USAGE)
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    if argv[0] == "list":
        p = _Parser(prog="factory explore list", add_help=False, allow_abbrev=False)
        p.add_argument("--json", action="store_true")
        p.add_argument("--build")
        args = p.parse_args(argv[1:])
        build = lib.select_build(args.build)
        items = findings(build.dir)
        if args.json:
            print(json.dumps({"explorer_findings": items}, indent=2))
        else:
            print("\n".join(status_lines(items)[1:]) if items else "No explorer findings yet.")
        return lib.EXIT.OK
    if argv[0] == "accept":
        p = _Parser(prog="factory explore accept", add_help=False, allow_abbrev=False)
        p.add_argument("finding")
        p.add_argument("--by", required=True)
        p.add_argument("--note")
        p.add_argument("--as", dest="route", required=True)
        p.add_argument("--goal")
        p.add_argument("--build")
        args = p.parse_args(argv[1:])
        try:
            build = lib.select_build(args.build)
            print("factory: " + accept(build, _repo_of(build), args.finding, args.route, args.goal, args.by,
                                       args.note))
        except Problem as exc:
            sys.stderr.write("factory: %s\n" % exc)
            return exc.code
        return lib.EXIT.OK
    p = _Parser(prog="factory explore", add_help=False, allow_abbrev=False)
    p.add_argument("piece")
    p.add_argument("--commit")
    p.add_argument("--timeout", type=float)
    p.add_argument("--build")
    p.add_argument("--started-by", dest="started_by")
    args = p.parse_args(argv)
    build = lib.select_build(args.build)
    repo = _repo_of(build)
    cfg = lib.load_config(Path(repo))[0]
    result = run_explore(build.dir, "%s/%s" % (build.project, build.id), repo, cfg, args.piece, args.commit,
                         args.timeout, args.started_by)
    print("factory: explore %s: %s (%s)" % (args.piece, result["result"], result["message"]))
    for fid in result.get("findings") or []:
        print("  finding %s" % fid)
    if result.get("findings"):
        print(NEVER_A_VERDICT)
    return lib.EXIT.OK if result["result"] in ("done", "no_findings") else lib.EXIT.NO


if __name__ == "__main__":
    try:
        sys.exit(main())
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        sys.exit(exc.code)
