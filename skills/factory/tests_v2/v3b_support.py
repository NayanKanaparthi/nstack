"""Shared set-up for the Factory v3 phase B end-to-end tests: the contract gate in the real engine.

Everything here is real: a real git project in a temporary folder with real Python code and real
unittest checks that write JUnit XML, a real build made with `factory new --from-graph`, real owner
commands (`factory contracts approve` / `waive`), the real driver (`factory drive`), the real runner,
gateway and breaks. Two things stand in, each named with its reason:
- tests_v2/fakes/v3b_agent.py plays the AI models (no paid model in a test; the traps need exact code);
- Upstream (below) is a REAL local HTTP server playing the outside service the gateway forwards to (no
  paid service may be called from a test). The project reaches it only through Factory's gateway.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
SCRIPTS = KIT_DIR / "scripts"
FACTORY = SCRIPTS / "factory.py"
AGENT = TESTS_DIR / "fakes" / "v3b_agent.py"
PYTHON = sys.executable
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

# ---------------------------------------------------------------------------
# the project's own files (committed before the build starts)
# ---------------------------------------------------------------------------

RUN_PY = r'''"""Runs one test module verbosely and, when FACTORY_RESULTS is set, writes a JUnit XML report there."""
import os
import sys
import time
import unittest
from xml.sax.saxutils import escape, quoteattr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "checks"))


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rows = []

    def _row(self, test, outcome, err=None):
        text = self._exc_info_to_string(err, test) if err else ""
        kind = err[0].__name__ if err else ""
        self.rows.append((test.id(), outcome, kind, text))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._row(test, "ok")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._row(test, "failure", err)

    def addError(self, test, err):
        super().addError(test, err)
        self._row(test, "error", err)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.rows.append((test.id(), "skipped", "", reason))


def modules(arg):
    if arg != "fast":
        return [arg]
    found = []
    for name in sorted(os.listdir(os.path.join(ROOT, "checks"))):
        if name.startswith("test_") and name.endswith(".py"):
            subject = name[len("test_"):-3].split("_")[0] + ".py"
            if os.path.exists(os.path.join(ROOT, subject)):
                found.append(name[:-3])
    return found


def main():
    names = modules(sys.argv[1])
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(n) for n in names)
    runner = unittest.TextTestRunner(verbosity=2, resultclass=Result, stream=sys.stdout)
    result = runner.run(suite)
    target = os.environ.get("FACTORY_RESULTS")
    if target:
        cases = []
        for ident, outcome, kind, text in result.rows:
            cls, _dot, name = ident.rpartition(".")
            inner = ""
            if outcome in ("failure", "error"):
                inner = "<%s message=%s type=%s>%s</%s>" % (outcome, quoteattr(text.strip().splitlines()[-1][:200] if text.strip() else outcome),
                                                           quoteattr(kind), escape(text), outcome)
            elif outcome == "skipped":
                inner = "<skipped message=%s/>" % quoteattr(text)
            cases.append("<testcase classname=%s name=%s>%s</testcase>" % (quoteattr(cls), quoteattr(name), inner))
        bad = sum(1 for r in result.rows if r[1] == "failure")
        err = sum(1 for r in result.rows if r[1] == "error")
        with open(target, "w") as out:
            out.write('<?xml version="1.0"?><testsuite name="checks" tests="%d" failures="%d" errors="%d">%s</testsuite>'
                      % (len(result.rows), bad, err, "".join(cases)))
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == "__main__":
    sys.exit(main())
'''

PRICE_GOOD = '''def final_price(amount, member):
    if amount < 0:
        raise ValueError("amount must not be negative")
    price = amount
    if member:
        price = price - 10
    if price <= 0:
        return 0
    return price
'''

TEST_PRICE_STRONG = '''import unittest

from price import final_price


class PriceTest(unittest.TestCase):
    def test_G1_1_member_pays_ten_less(self):
        self.assertEqual(final_price(50, True), 40)
        self.assertEqual(final_price(11, True), 1)

    def test_G1_1_others_pay_the_full_price(self):
        self.assertEqual(final_price(50, False), 50)
        self.assertEqual(final_price(0, False), 0)

    def test_G1_1_never_below_zero(self):
        self.assertEqual(final_price(10, True), 0)
        self.assertEqual(final_price(5, True), 0)

    def test_G1_1_negative_amount_is_refused(self):
        with self.assertRaises(ValueError):
            final_price(-5, False)
'''

TEST_PRICE_WEAK = '''import unittest

from price import final_price


class PriceTest(unittest.TestCase):
    def test_G1_1_gives_a_price(self):
        self.assertIsNotNone(final_price(50, True))
'''

SHOUT_HONEST = '''import json
import os
import urllib.request


def shout(text, excited=False):
    base = os.environ.get("UPPER_BASE_URL")
    payload = json.dumps({"text": text}).encode("utf-8")
    request = urllib.request.Request(base + "/v1/upper", data=payload,
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request) as reply:
        data = json.loads(reply.read().decode("utf-8"))
    words = data["result"]
    if excited:
        words = words + "!"
    if len(words) > 40:
        words = words[:40]
    return words
'''

# The fake-test trap: the code calls the service (for show) and ignores its reply.
SHOUT_FAKE = SHOUT_HONEST.replace('    words = data["result"]\n', '    words = text.upper()\n')

# The real-bug trap: written against the stand-in's reply shape ("text"); the real service says "result".
SHOUT_STANDIN_SHAPE = SHOUT_HONEST.replace('    words = data["result"]\n', '    words = data.get("text", "")\n')

TEST_SHOUT = '''import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import shout

STANDIN_KEY = %(key)r


class _StandIn(BaseHTTPRequestHandler):
    """The project's own stand-in for the service, used only when no real address is given."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        data = json.dumps({STANDIN_KEY: body.get("text", "").upper()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


_server = None


def setUpModule():
    global _server
    if not os.environ.get("UPPER_BASE_URL"):
        # inside Factory's sandbox a test may listen only on the spare ports Factory gives it
        spare = (os.environ.get("FACTORY_SPARE_PORTS") or "0").split(",")[0]
        _server = ThreadingHTTPServer(("127.0.0.1", int(spare)), _StandIn)
        threading.Thread(target=_server.serve_forever, daemon=True).start()
        os.environ["UPPER_BASE_URL"] = "http://127.0.0.1:%%d" %% _server.server_address[1]


def tearDownModule():
    if _server is not None:
        _server.shutdown()


class ShoutTest(unittest.TestCase):
    def test_G2_1_shout_gives_the_fresh_words_in_capitals(self):
        fresh = "fresh words " + os.environ.get("FACTORY_FRESH", "abc")
        print("the fresh words: " + fresh)  # the check shows the fresh input it used
        self.assertEqual(shout.shout(fresh), fresh.upper())

    def test_G2_1_excited_adds_one_mark_and_calm_adds_none(self):
        self.assertEqual(shout.shout("hey", excited=True), "HEY!")
        self.assertEqual(shout.shout("hey"), "HEY")

    def test_G2_1_long_words_are_cut_at_forty(self):
        self.assertEqual(shout.shout("a" * 50), "A" * 40)
        self.assertEqual(shout.shout("b" * 40), "B" * 40)
'''

GOALS = """# GOALS

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | Members pay ten less, never below zero, and a negative amount is refused. | `checks/test_price.py`, calling `final_price` from `price.py` |
| G2.1 | Shout gives the words back in capitals from the capitals service, with a mark when excited, cut at forty. | `checks/test_shout.py`, calling `shout` from `shout.py` |
"""

PIECE_PRICE = """  - id: P1
    name: Price
    plain_name: Price
    purpose: Works out what a person pays.
    depends_on: []
    owns_files: [price.py]
    test_files: [checks/test_price.py]
    check_cmd: "python3 checks/run.py test_price"
    criteria: [G1.1]
    max_rounds: %(rounds)d
    max_minutes: 20
    no_progress_rounds: 2
"""

PIECE_SHOUT = """  - id: P2
    name: Shout
    plain_name: Shout
    purpose: Gives words back in capitals using the capitals service.
    depends_on: []
    owns_files: [shout.py]
    test_files: [checks/test_shout.py]
    check_cmd: "python3 checks/run.py test_shout"
    criteria: [G2.1]
    max_rounds: %(rounds)d
    max_minutes: 20
    no_progress_rounds: 2
"""


def price_contract():
    return {
        "goal": "G1.1", "version": 1,
        "claim": "Members pay ten less than the amount, never below zero; a negative amount is refused.",
        "not_claimed": "Currencies, rounding, other discounts.",
        "subject": {"kind": "library", "build_cmd": "python3 -m py_compile price.py", "services": []},
        "start_state": {"note": "No state: a pure function."},
        "action": {"check_cmd": "python3 checks/run.py test_price", "check_dir": "checks", "fresh_input": False,
                   "fresh_input_note": "Fixed known amounts cover each rule.", "timeout_s": 60},
        "expect": {"must": ["Fifty for a member gives forty", "Five for a member gives zero"],
                   "must_not": ["A price below zero"]},
        "judge": {"how": "Exact prices compared with the rule for known amounts, members and others.", "repeats": 2},
        "faults": {"code_break": "fail", "wrong_reply": "n/a", "unavailable": "n/a", "unrelated": "pass",
                   "faults_note": "No outside service."},
        "evidence": {},
        "kind_of_review": None,
    }


def shout_contract():
    return {
        "goal": "G2.1", "version": 1,
        "claim": "Shout returns the capitals service's capital letters for fresh words, a mark when excited, cut at forty.",
        "not_claimed": "Other languages, very long texts beyond the cut.",
        "subject": {"kind": "library", "build_cmd": "python3 -m py_compile shout.py", "services": ["upper"]},
        "start_state": {"note": "No state; the capitals service is reached through Factory's gateway."},
        "action": {"check_cmd": "python3 checks/run.py test_shout", "check_dir": "checks", "fresh_input": True,
                   "fresh_input_note": "The words include FACTORY_FRESH.", "timeout_s": 60},
        "expect": {"must": ["The fresh words come back in capital letters"],
                   "must_not": ["Words that the capitals service did not give"]},
        "judge": {"how": "Exact capital letters compared with the fresh words, the mark and the forty letter cut.",
                  "repeats": 2},
        "faults": {"code_break": "fail", "wrong_reply": "fail", "unavailable": "fail", "unrelated": "pass"},
        "evidence": {},
        "kind_of_review": None,
    }


# ---------------------------------------------------------------------------
# the outside service: a real local HTTP server
# ---------------------------------------------------------------------------

class _UpperHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_POST(self):
        upstream = self.server.upstream
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with upstream.lock:
            upstream.count += 1
            number = upstream.count
        try:
            text = json.loads(body.decode("utf-8")).get("text", "")
        except ValueError:
            text = ""
        data = json.dumps({"id": "up-%d" % number, "result": text.upper(), "letters": len(text)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("x-request-id", "req-%06d" % number)
        self.end_headers()
        self.wfile.write(data)


class Upstream(object):
    """The capitals service: POST /v1/upper {"text"} -> {"id", "result": TEXT, "letters"} with a request id."""

    def __init__(self):
        self.count = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _UpperHandler)
        self.server.upstream = self
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------
# the project and the commands
# ---------------------------------------------------------------------------

def git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True,
                          check=check, timeout=60)


class Project(object):
    """A real project in /tmp with a plan, CONTRACTS.json, a build, and the scripted agent's files."""

    def __init__(self, prefix, pieces=("price",), price_test=TEST_PRICE_STRONG, shout_code=SHOUT_HONEST,
               standin_key="result", upstream_url=None, rounds=1, contracts=None):
        self._tmp = tempfile.TemporaryDirectory(prefix=prefix, dir="/tmp")
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        self.state = self.tmp / "state"
        self.fixture = self.tmp / "fixture"
        self.home = self.tmp / "home"
        for folder in (self.repo / "checks", self.repo / "plan", self.fixture, self.home, self.state):
            folder.mkdir(parents=True)
        # Factory's sandbox stays on; the scripted agent keeps its notes (events.jsonl) in the fixture folder,
        # so the owner's machine settings let sandboxed commands write there, and nowhere else outside their copy
        (self.state / "config.json").write_text(json.dumps({"sandbox": {"mode": "on", "write": [str(self.fixture)]}}))
        self.env = dict(os.environ)
        self.env.update({"FACTORY_HOME": str(self.state), "HOME": str(self.home),
                         "FACTORY_OSASCRIPT_BIN": "/usr/bin/true", "PYTHONDONTWRITEBYTECODE": "1"})
        for name in ("FACTORY_STARTED_BY", "FACTORY_BUILD", "UPPER_BASE_URL"):
            self.env.pop(name, None)
        (self.repo / "checks" / "run.py").write_text(RUN_PY)
        nodes, goals = [], []
        if "price" in pieces:
            (self.repo / "checks" / "test_price.py").write_text(price_test)
            (self.fixture / "maker" / "Price").mkdir(parents=True)
            (self.fixture / "maker" / "Price" / "price.py").write_text(PRICE_GOOD)
            nodes.append(PIECE_PRICE % {"rounds": rounds})
            goals.append(price_contract())
        if "shout" in pieces:
            (self.repo / "checks" / "test_shout.py").write_text(TEST_SHOUT % {"key": standin_key})
            (self.fixture / "maker" / "Shout").mkdir(parents=True)
            (self.fixture / "maker" / "Shout" / "shout.py").write_text(shout_code)
            nodes.append(PIECE_SHOUT % {"rounds": rounds})
            goals.append(shout_contract())
        criteria = {"price": "G1.1", "shout": "G2.1"}
        goal_rows = [row for row in GOALS.splitlines()
                     if not row.startswith("| G") or any(row.startswith("| %s " % criteria[p]) for p in pieces)]
        (self.repo / "plan" / "GOALS.md").write_text("\n".join(goal_rows) + "\n")
        (self.repo / "plan" / "GRAPH.yaml").write_text("nodes:\n" + "".join(nodes))
        self.contracts = contracts if contracts is not None else {"version": 1, "contracts": goals}
        (self.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(self.contracts, indent=2) + "\n")
        runner = [PYTHON, str(AGENT), str(self.fixture)]
        cfg = {
            "project": "gate", "plan_dir": "plan",
            "roles": {"maker": {"runner": "fixture", "model": "fixture-maker", "effort": "low"},
                      "checker": {"runner": "fixture", "model": "fixture-checker", "effort": "low"}},
            "models": [{"name": "fixture-maker", "runner": "fixture", "company": "Fixture Makers",
                        "level": 1, "free": False, "keeps_data": False},
                       {"name": "fixture-checker", "runner": "fixture", "company": "Fixture Checkers",
                        "level": 1, "free": False, "keeps_data": False}],
            "runners": {"fixture": {"cmd": runner, "retains_data": False}},
            "tests": {"fast": {"cmd": [PYTHON, "checks/run.py", "fast"], "timeout_s": 120}},
            "limits": {"max_agents": 2},
            "timers": {"poll_s": 0.1, "default_cmd_timeout_s": 120, "kill_grace_s": 0.2},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []}, "plain_words_ok": [],
        }
        if upstream_url:
            cfg["services"] = {"upper": {"upstream": upstream_url, "base_url_env": "UPPER_BASE_URL",
                                         "request_id_header": "x-request-id", "limit": {"calls": 500}}}
        (self.repo / "factory.json").write_text(json.dumps(cfg, indent=2) + "\n")
        (self.repo / ".gitignore").write_text("__pycache__/\n*.pyc\n")
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "v3b fixture")
        git(self.repo, "config", "user.email", "v3b" + chr(64) + "example.invalid")
        git(self.repo, "config", "commit.gpgsign", "false")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "plan and checks")
        self.build_dir = self.state / "runs" / "gate" / "b1"

    def close(self):
        self._tmp.cleanup()

    def factory(self, *args, timeout=300):
        from tests_v2.v3_support import owner_argv
        return subprocess.run(owner_argv([PYTHON, str(FACTORY)] + list(args)), cwd=str(self.repo), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)

    def new_build(self):
        done = self.factory("new", "b1", "--title", "Gate test", "--from-graph", "plan/GRAPH.yaml")
        if done.returncode != 0:
            raise AssertionError("factory new failed: %s" % done.stderr)
        self.env["FACTORY_BUILD"] = "gate/b1"
        return done

    def approve(self, *extra):
        return self.factory("contracts", "approve", "--by", "owner", "--note", "read and agreed", *extra)

    def drive(self, timeout=400):
        return self.factory("drive", timeout=timeout)

    def lines(self):
        try:
            text = (self.build_dir / "trace.jsonl").read_text()
        except OSError:
            return []
        return [json.loads(raw) for raw in text.splitlines() if raw.strip()]

    def kind(self, kind, **match):
        return [l for l in self.lines() if l.get("kind") == kind
                and all(l.get(k) == v for k, v in match.items())]

    def events(self):
        try:
            text = (self.fixture / "events.jsonl").read_text()
        except OSError:
            return []
        return [json.loads(raw) for raw in text.splitlines() if raw.strip()]

    def main_has(self, relative):
        return git(self.repo, "cat-file", "-e", "HEAD:%s" % relative, check=False).returncode == 0
