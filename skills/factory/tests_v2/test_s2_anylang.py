"""Factory step 2: results in any language, installed packages in every copy, up-to-date copies.

Everything here is real: real git projects in temporary folders, real Python unittest and Node
node:test checks writing real JUnit XML reports, a real `npm ci` of a local package (no internet), the
real driver (`factory drive`), the real piece copies, merges and fast tests. One thing stands in,
named with its reason: tests_v2/fakes/s2_agent.py plays the AI models (no paid model in a test).
Node is needed for the Node cases; they are skipped, and say so, where it is not installed.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests_v2 import v3_support
import copies  # noqa: E402  (v3_support put the kit's scripts on the path)

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
SCRIPTS = KIT_DIR / "scripts"
FACTORY = SCRIPTS / "factory.py"
AGENT = TESTS_DIR / "fakes" / "s2_agent.py"
PYTHON = sys.executable
NODE = shutil.which("node") or ("/usr/local/bin/node" if os.path.exists("/usr/local/bin/node") else None)
NPM = shutil.which("npm") or ("/usr/local/bin/npm" if os.path.exists("/usr/local/bin/npm") else None)
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import loop  # noqa: E402
import workspace  # noqa: E402

# A tiny local JUnit reporter for Python unittest: it prints only dots (no "... ok" lines), so the
# result can only be read from the report it writes to FACTORY_RESULTS.
PY_RUN = r'''import os, sys, unittest
from xml.sax.saxutils import quoteattr
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class Rows(unittest.TextTestResult):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.rows = []

    def addSuccess(self, t):
        super().addSuccess(t); self.rows.append((t, ""))

    def addFailure(self, t, e):
        super().addFailure(t, e); self.rows.append((t, '<failure type="AssertionError" message=%s/>' % quoteattr(str(e[1]))))

    def addError(self, t, e):
        super().addError(t, e); self.rows.append((t, '<error type="%s" message=%s/>' % (e[0].__name__, quoteattr(str(e[1])))))

    def addSkip(self, t, r):
        super().addSkip(t, r); self.rows.append((t, '<skipped message=%s/>' % quoteattr(r)))


suite = unittest.defaultTestLoader.discover(os.path.join(ROOT, "tests"), top_level_dir=ROOT)
result = unittest.TextTestRunner(resultclass=Rows, verbosity=0, stream=sys.stdout).run(suite)
target = os.environ.get("FACTORY_RESULTS")
if target:
    cases = []
    for test, body in result.rows:
        cls, _, name = test.id().rpartition(".")
        cases.append('<testcase classname=%s name=%s>%s</testcase>' % (quoteattr(cls), quoteattr(name), body))
    with open(target, "w") as out:
        out.write('<?xml version="1.0"?><testsuites><testsuite name="py" tests="%d">%s</testsuite></testsuites>'
                  % (len(cases), "".join(cases)))
sys.exit(0 if result.wasSuccessful() else 1)
'''

NODE_CHECK = ('node --test --test-reporter=junit --test-reporter-destination="$FACTORY_RESULTS" '
              '--test-reporter=spec --test-reporter-destination=stdout "test/*.test.js"')


class Project(unittest.TestCase):
    """A real git project in a temporary folder, with a real build folder and the real factory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-s2-")
        self.tmp = Path(self._tmp.name)
        self.repo, self.home, self.state, self.fixture = (self.tmp / n for n in ("repo", "home", "state", "fixture"))
        self.build = self.state / "runs" / "toy" / "s2"
        for path in (self.repo, self.home, self.fixture, self.build / "messages"):
            path.mkdir(parents=True)
        self.env = dict(os.environ)
        path_dirs = [str(Path(PYTHON).parent)] + ([str(Path(NODE).parent)] if NODE else [])
        self.env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state), "FACTORY_BUILD": "toy/s2",
                         "FACTORY_OSASCRIPT_BIN": "/usr/bin/true", "PYTHONDONTWRITEBYTECODE": "1",
                         "PATH": os.pathsep.join(path_dirs + [self.env.get("PATH", "/usr/bin:/bin")]),
                         "npm_config_cache": str(self.tmp / "npm-cache"), "npm_config_update_notifier": "false"})
        self.git("init", "-q")
        self.git("config", "user.name", "S2 fixture")
        self.git("config", "user.email", "s2" + chr(64) + "example.invalid")
        (self.repo / "README.md").write_text("fixture\n")
        self.commit("fixture base")
        self.write_json(self.build / "build.json", {"project": "toy", "id": "s2", "title": "S2", "repo": str(self.repo)})
        (self.build / "trace.jsonl").write_text("")
        self.control()
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def write_json(path, value):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def write(self, relative, text):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.repo)] + list(args), capture_output=True, text=True,
                              check=check, timeout=30)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def control(self, **values):
        self.write_json(self.fixture / "control.json", values)

    def configure(self, pieces, fast_cmd, install_cmd=None):
        """pieces: [{"id", "owns", "criteria", "check", "depends"?, "max_rounds"?}] and their goals."""
        config = {
            "project": "toy", "plan_dir": ".",
            "roles": {"maker": {"runner": "fixture", "model": "fixture-maker", "effort": "low"},
                      "checker": {"runner": "fixture", "model": "fixture-checker", "effort": "low"}},
            "models": [{"name": "fixture-maker", "runner": "fixture", "company": "Fixture", "level": 1,
                        "free": False, "keeps_data": False},
                       {"name": "fixture-checker", "runner": "fixture", "company": "Fixture", "level": 1,
                        "free": False, "keeps_data": False}],
            "runners": {"fixture": {"cmd": [PYTHON, str(AGENT), str(self.fixture)], "retains_data": False}},
            "tests": {"fast": {"cmd": fast_cmd, "timeout_s": 60}},
            "limits": {"max_agents": 3},
            "timers": {"poll_s": 0.08, "default_cmd_timeout_s": 30, "kill_grace_s": 0.08},
            "vendors": {"required": [], "optional": []}, "notify": {"channels": []}, "plain_words_ok": [],
        }
        if install_cmd is not None:
            config["install_cmd"] = install_cmd
        self.write_json(self.repo / "factory.json", config)
        goals, nodes = [], []
        for item in pieces:
            for goal in item["criteria"]:
                goals.append("| %s | People can see part %s works. | The check proves it. |" % (goal, item["id"]))
            nodes += ["  - id: %s" % item["id"], "    name: %s" % item["id"],
                      "    plain_name: Part %s" % item["id"], "    purpose: Fixture part %s." % item["id"],
                      "    depends_on: [%s]" % ", ".join(item.get("depends", [])),
                      "    owns_files: [%s]" % ", ".join(item["owns"]), "    test_files: []",
                      "    check_cmd: %s" % json.dumps(item["check"]),
                      "    criteria: [%s]" % ", ".join(item["criteria"]),
                      "    max_rounds: %d" % item.get("max_rounds", 2), "    max_minutes: 2",
                      "    no_progress_rounds: 2"]
        (self.repo / "GOALS.md").write_text("# Goals\n\n## Criteria\n\n| Id | In plain words | Proof |\n"
                                            "|---|---|---|\n" + "\n".join(goals) + "\n")
        (self.repo / "GRAPH.yaml").write_text("nodes:\n" + "\n".join(nodes) + "\n")
        self.commit("fixture plan")
        v3_support.waive_plan_goals(self.repo, self.env)  # contracts are not what these tests are about

    def factory(self, *args, timeout=120):
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.repo), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)

    def trace(self):
        return [json.loads(x) for x in (self.build / "trace.jsonl").read_text().splitlines() if x.strip()]

    def events(self, piece=None, role="maker"):
        try:
            lines = [json.loads(x) for x in (self.fixture / "events.jsonl").read_text().splitlines() if x.strip()]
        except OSError:
            return []
        return [e for e in lines if (piece is None or e.get("piece") == piece) and e.get("role") == role]

    def verdicts(self, piece):
        return [x for x in self.trace() if x.get("kind") == "verdict" and x.get("node") == piece]

    def merged(self, piece):
        return [x for x in self.trace() if x.get("kind") == "merge" and x.get("node") == piece]

    def gate_questions(self):
        return [x.get("question") for x in self.trace() if x.get("kind") == "wait" and x.get("question")]


# ---------------------------------------------------------------------------
# 1. results in any language
# ---------------------------------------------------------------------------

class ResultsInAnyLanguage(Project):
    def check_once(self, check_cmd, criteria):
        """Run one piece check the way the driver does (real copy, real command), return (passed, failed, out)."""
        plan = {"criteria": list(criteria), "check_cmd": check_cmd, "owns_files": ["x"], "test_files": [],
                "plain_name": "Part P"}
        owner = workspace.RealHooks({"repo": str(self.repo), "build_dir": str(self.build),
                                     "loop_specs": {"P": plan}},
                                    type("B", (), {"project": "toy", "id": "s2"})(), {})
        owner.create_worktree("P", None, str(copies.copy_folder(self.build, "P")))
        result = workspace._LoopHooks(owner, "P", plan).run_check("P", 1)
        return loop.read_check(result, list(criteria)) + (result,)

    def test_python_unittest_junit_report_decides_each_goal(self):
        """A quiet Python check (dots only) is read from its JUnit report: a passing test passes its goal;
        a failure, an error, a skip or no test at all leaves the goal not passed."""
        self.write("tests/run.py", PY_RUN)
        self.write("tests/__init__.py", "")
        self.write("tests/test_goals.py",
                   "import unittest\n\nclass Goals(unittest.TestCase):\n"
                   "    def test_G1_1_adds(self):\n        self.assertEqual(1 + 1, 2)\n"
                   "    def test_G1_2_wrong(self):\n        self.assertEqual(1 + 1, 3)\n"
                   "    def test_G1_3_crashes(self):\n        raise ValueError('boom')\n"
                   "    @unittest.skip('later')\n    def test_G1_4_later(self):\n        pass\n")
        self.commit("python project")
        passed, failed, output, raw = self.check_once("python3 tests/run.py", ["G1.1", "G1.2", "G1.3", "G1.4", "G1.5"])
        self.assertEqual(passed, ["G1.1"], output)
        self.assertEqual(failed, ["G1.2", "G1.3", "G1.4", "G1.5"])
        self.assertIn("G1.5: no test in the report names this goal", output)
        self.assertIn("skipped test proves nothing", output)
        self.assertFalse(raw.get("unnamed"))

    def test_python_without_a_report_still_reads_the_old_result_lines(self):
        """No report written: the old unittest result lines (`... ok`) still decide (existing plans)."""
        self.write("tests/test_goals.py", "import unittest\n\nclass Goals(unittest.TestCase):\n"
                   "    def test_G1_1_adds(self):\n        self.assertEqual(1 + 1, 2)\n"
                   "    def test_G1_2_wrong(self):\n        self.assertEqual(1 + 1, 3)\n")
        self.commit("python project")
        passed, failed, output, raw = self.check_once("python3 -m unittest discover -s tests -v", ["G1.1", "G1.2"])
        self.assertEqual((passed, failed), (["G1.1"], ["G1.2"]), output)
        self.assertNotIn("passed", raw)  # no report: the loop reads the lines itself

    def test_a_report_that_cannot_be_read_passes_nothing_and_says_why(self):
        self.write("notes.txt", "nothing to test\n")
        self.commit("no tests")
        passed, failed, output, _raw = self.check_once(
            "echo 'test_G1_1 ... ok'; echo 'not xml' > \"$FACTORY_RESULTS\"", ["G1.1"])
        self.assertEqual((passed, failed), ([], ["G1.1"]))
        self.assertIn("JUnit report could not be used", output)

    def test_a_report_whose_tests_name_no_goal_is_marked_unnamed(self):
        self.write("tests/run.py", PY_RUN)
        self.write("tests/__init__.py", "")
        self.write("tests/test_goals.py", "import unittest\n\nclass Goals(unittest.TestCase):\n"
                   "    def test_adds(self):\n        self.assertEqual(1 + 1, 2)\n")
        self.commit("python project")
        passed, _failed, _output, raw = self.check_once("python3 tests/run.py", ["G1.1"])
        self.assertEqual(passed, [])
        self.assertTrue(raw.get("unnamed"))

    @unittest.skipUnless(NODE, "node is not installed on this computer")
    def test_node_test_junit_report_decides_each_goal(self):
        """node:test with its built-in junit reporter: only the goal whose tests all passed passes."""
        self.write("test/goals.test.js",
                   "const test = require('node:test');\nconst assert = require('node:assert');\n"
                   "test('G1.1 adds', () => { assert.strictEqual(1 + 1, 2); });\n"
                   "test('G1.2 is wrong', () => { assert.strictEqual(1 + 1, 3); });\n"
                   "test('G1.3 later', { skip: true }, () => {});\n")
        self.commit("node project")
        passed, failed, output, _raw = self.check_once(NODE_CHECK, ["G1.1", "G1.2", "G1.3", "G1.4"])
        self.assertEqual(passed, ["G1.1"], output)
        self.assertEqual(failed, ["G1.2", "G1.3", "G1.4"])
        self.assertIn("G1.2 is wrong (test) ... FAIL", output)

    @unittest.skipUnless(NODE, "node is not installed on this computer")
    def test_a_node_test_file_that_cannot_load_yet_is_not_taken_for_unnamed_tests(self):
        """Before the build the code under test is missing, so node:test reports the whole file as one
        failed case. That is not a test that forgot its goal id (found by the real run on a Node project)."""
        self.write("test/slug.test.js", "const test = require('node:test');\n"
                   "const { slugify } = require('../src/slug.js');\n"
                   "test('G1.1 slugs', () => { slugify('a'); });\n")
        self.commit("tests first, no code yet")
        passed, failed, output, raw = self.check_once(NODE_CHECK, ["G1.1"])
        self.assertEqual((passed, failed), ([], ["G1.1"]), output)
        self.assertFalse(raw.get("unnamed"), output)

    def test_a_quiet_python_piece_is_approved_and_merged_by_the_real_driver(self):
        """End to end: the piece's check prints only dots; its JUnit report shows both goals passed."""
        self.write("tests/run.py", PY_RUN)
        self.write("tests/__init__.py", "")
        self.write("tests/test_calc.py", "import unittest\nimport calc\n\nclass Calc(unittest.TestCase):\n"
                   "    def test_G1_1_adds(self):\n        self.assertEqual(calc.add(2, 3), 5)\n"
                   "    def test_G1_2_subtracts(self):\n        self.assertEqual(calc.sub(5, 3), 2)\n")
        self.commit("python project")
        self.configure([{"id": "A", "owns": ["calc.py"], "criteria": ["G1.1", "G1.2"],
                         "check": "python3 tests/run.py"}], fast_cmd="python3 tests/run.py")
        self.control(write={"A": {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"}})
        done = self.factory("drive")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + json.dumps(self.verdicts("A")))
        self.assertEqual(self.verdicts("A")[-1]["rubric_pass"], ["G1.1", "G1.2"])
        self.assertTrue(self.merged("A"))


# ---------------------------------------------------------------------------
# 2. installed packages in every working copy
# ---------------------------------------------------------------------------

GREET_INSTALL = "npm ci --install-links --offline --no-audit --no-fund"


@unittest.skipUnless(NODE and NPM, "node and npm are not installed on this computer")
class InstalledPackages(Project):
    def node_project(self):
        """A Node project whose tests need the package `greet`, installed from a local folder."""
        self.write("vendor/greet/package.json", '{"name": "greet", "version": "1.0.0", "main": "index.js"}\n')
        self.write("vendor/greet/index.js", "module.exports = (n) => 'hello ' + n;\n")
        self.write("package.json", '{"name": "proj", "version": "1.0.0", "private": true,'
                                   ' "dependencies": {"greet": "file:vendor/greet"}}\n')
        self.write("test/shout.test.js",
                   "const test = require('node:test');\nconst assert = require('node:assert');\n"
                   "test('G1.1 shouts the greeting', () => {\n"
                   "  const shout = require('../shout.js');\n"
                   "  assert.strictEqual(shout('ann'), 'HELLO ANN');\n});\n")
        lock = subprocess.run([NPM, "install", "--package-lock-only", "--install-links", "--offline",
                               "--no-audit", "--no-fund"], cwd=str(self.repo), env=self.env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(lock.returncode, 0, lock.stdout + lock.stderr)
        self.commit("node project")  # node_modules is not ignored on purpose: it must never be merged

    def test_install_cmd_runs_in_each_copy_so_tests_that_import_a_package_pass(self):
        self.node_project()
        self.configure([{"id": "A", "owns": ["shout.js"], "criteria": ["G1.1"], "check": NODE_CHECK}],
                       fast_cmd='node --test "test/*.test.js"', install_cmd=GREET_INSTALL)
        self.control(write={"A": {"shout.js": "module.exports = (n) => require('greet')(n).toUpperCase();\n"}},
                     look=["node_modules/greet/index.js"])
        done = self.factory("drive", timeout=240)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + json.dumps(self.verdicts("A")))
        maker = self.events("A")[0]
        self.assertIsNotNone(maker["seen"]["node_modules/greet/index.js"], "the builder saw no installed package")
        installs = [x for x in self.trace() if x.get("kind") == "command" and x.get("step") == "install"]
        self.assertTrue(installs and all(x["status"] == "done" for x in installs), installs)
        self.assertEqual(self.merged("A")[-1]["paths"], ["shout.js"])
        tracked = self.git("ls-files").stdout.split()
        self.assertIn("shout.js", tracked)
        self.assertFalse([p for p in tracked if p.startswith("node_modules/")], "installed packages were merged")

    def test_a_failed_install_stops_the_piece_with_a_plain_reason_before_any_agent_runs(self):
        self.node_project()
        self.configure([{"id": "A", "owns": ["shout.js"], "criteria": ["G1.1"], "check": NODE_CHECK}],
                       fast_cmd='node --test "test/*.test.js"',
                       install_cmd="echo 'npm ERR! could not find greet'; exit 7")
        done = self.factory("drive", timeout=120)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(self.events("A"), [], "an agent ran in a copy without its packages")
        stops = [x for x in self.trace() if x.get("kind") == "loop_stop" and x.get("node") == "A"]
        self.assertEqual(stops[-1]["reason"], "install_failed", stops)
        self.assertIn("exit 7", stops[-1].get("why", ""))
        self.assertTrue(any("install step failed" in (q or "") for q in self.gate_questions()), self.gate_questions())

    def test_an_install_past_its_time_limit_is_stopped_and_stops_the_piece(self):
        self.node_project()
        self.configure([{"id": "A", "owns": ["shout.js"], "criteria": ["G1.1"], "check": NODE_CHECK}],
                       fast_cmd='node --test "test/*.test.js"', install_cmd={"cmd": "sleep 30", "timeout_s": 1})
        began = time.time()
        done = self.factory("drive", timeout=120)
        self.assertLess(time.time() - began, 25, "the install was not stopped at its time limit")
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        install = [x for x in self.trace() if x.get("kind") == "command" and x.get("step") == "install"][-1]
        self.assertTrue(install["timed_out"])
        self.assertEqual(self.events("A"), [])


# ---------------------------------------------------------------------------
# 3. up-to-date copies
# ---------------------------------------------------------------------------

class UpToDateCopies(Project):
    def plan(self, pieces):
        self.write("check.py", "import sys, pathlib\nok = all(pathlib.Path(p).is_file() for p in sys.argv[2:])\n"
                               "print('test_%s ... %s' % (sys.argv[1], 'ok' if ok else 'FAIL'))\n"
                               "sys.exit(0 if ok else 1)\n")
        self.commit("checker script")
        self.configure([{"id": p, "owns": ["%s.txt" % p.lower()], "criteria": [goal], "depends": deps,
                         "check": "python3 check.py %s %s.txt" % (goal, p.lower()), "max_rounds": 3}
                        for p, goal, deps in pieces], fast_cmd="python3 check.py G0.0 README.md")

    def test_B_starts_after_A_merged_and_sees_A_files_and_the_latest_project_work(self):
        """A merges in one run. Before B's next start the project gets its own fix on main (as the
        Karamel project did). B's copy, made in the first run, must hold A's file and the fix."""
        self.plan([("A", "G1.1", []), ("B", "G1.2", ["A"])])
        self.control(write={"A": {"a.txt": "A finished\n"}, "B": {"b.txt": "B\n"}}, fail=["B"],
                     look=["a.txt", "fix.txt"])
        first = self.factory("drive")
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)  # B's launch failed: it waits
        self.assertTrue(self.merged("A"))
        self.write("fix.txt", "the project's own fix\n")
        fix = self.commit("the project's own fix")
        self.control(write={"A": {"a.txt": "A finished\n"}, "B": {"b.txt": "B\n"}}, look=["a.txt", "fix.txt"])
        reopened = self.factory("reopen", "B", "--reason", "the launch is fixed")
        self.assertEqual(reopened.returncode, 0, reopened.stdout + reopened.stderr)
        second = self.factory("drive")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        last = self.events("B")[-1]
        self.assertEqual(last["seen"]["a.txt"], "A finished\n")
        self.assertEqual(last["seen"]["fix.txt"], "the project's own fix\n", "B's copy was made from old code")
        self.assertEqual(last["head"], fix)

    def test_a_retry_round_after_another_piece_merged_sees_that_work(self):
        """B and C run side by side. C merges while B's first round is still going; B's checker
        sends it back; B's second round must see C's finished file."""
        self.plan([("B", "G1.1", []), ("C", "G1.2", [])])
        self.control(write={"B": {"b.txt": "B\n"}, "C": {"c.txt": "C finished\n"}}, delay_s={"B": 2.5},
                     reject_first=["B"], look=["c.txt"])
        done = self.factory("drive")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rounds = self.events("B")
        self.assertEqual(len(rounds), 2, rounds)
        self.assertIsNone(rounds[0]["seen"]["c.txt"])
        self.assertEqual(rounds[1]["seen"]["c.txt"], "C finished\n", "B's retry round worked on a stale copy")
        self.assertEqual(self.git("show", "HEAD:c.txt").stdout, "C finished\n")

    def test_a_copy_that_changed_a_file_another_piece_finished_stops_with_a_plain_question(self):
        """B's first round also rewrites c.txt, which C owns and finishes meanwhile. Before B's next
        round its copy cannot take C's work without overwriting something: B stops and asks."""
        self.plan([("B", "G1.1", []), ("C", "G1.2", [])])
        self.control(write={"B": {"b.txt": "B\n"}, "C": {"c.txt": "C finished\n"}}, delay_s={"B": 2.5},
                     write_first={"B": {"c.txt": "B's own version\n"}}, look=["c.txt"])
        done = self.factory("drive")
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        stops = [x for x in self.trace() if x.get("kind") == "loop_stop" and x.get("node") == "B"]
        self.assertTrue(stops, self.verdicts("B"))
        self.assertEqual(stops[-1]["reason"], "copy_out_of_date")
        self.assertEqual(len(self.events("B")), 1, "B kept building on a copy that conflicts")
        self.assertIn("c.txt", stops[-1].get("why", ""))  # the record names the file
        self.assertTrue(any("other pieces finished work on files it also changed" in (q or "")
                            for q in self.gate_questions()), self.gate_questions())
        self.assertEqual(self.git("show", "HEAD:c.txt").stdout, "C finished\n")  # C's work is untouched


if __name__ == "__main__":
    unittest.main()
