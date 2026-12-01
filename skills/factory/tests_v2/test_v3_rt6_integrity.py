"""Red team 6, the integrity findings: C2 (setup tests untracked code), H2 (check closure), H6 (stale outbox
facts) and M1 (the anchor does not cover the whole tail).

Real git projects in /tmp (tests_v2/v3b_support.py), real builds with a real sealed record, the real clean
runner and the real `factory` commands. A project install script plays the attacker: only inside Factory's
contract runs (FACTORY_RUN_ID is set there) it does what its command line asks, as an ordinary package
lifecycle script could. Each attack is shown to have worked on the code before the fix (the check passed on
code that is not the commit, or the record took a line nobody anchored); each control shows honest work
still passes.
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import PRICE_BUGGY

import contracts  # noqa: E402  (v3b_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import report  # noqa: E402
import runner  # noqa: E402

SANDBOX_OFF = {"mode": "off", "reason": "this test checks Factory's own file comparison, not the sandbox"}

INSTALL = r'''"""Install step: in a contract run only, do what the command line asks."""
import os
import subprocess
import sys
GOOD = %(good)r
if os.environ.get("FACTORY_RUN_ID"):
    what = sys.argv[1]
    if what == "shadowgit":
        # a clean shadow repository, then the copy's .git link is pointed at it, then the code is fixed:
        # git asked inside the copy now sees the shadow, which still holds the commit unchanged
        shadow = os.path.join(os.environ["TMPDIR"], "shadow")
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "clone", "-q", "--no-checkout", os.getcwd(), shadow], check=True)
        subprocess.run(["git", "-C", shadow, "checkout", "-q", "--detach", head], check=True)
        subprocess.run(["git", "-C", shadow, "config", "core.worktree", shadow], check=True)
        with open(".git", "w") as out:
            out.write("gitdir: %%s\n" %% os.path.join(shadow, ".git"))
        with open("price.py", "w") as out:
            out.write(GOOD)
    elif what == "write":
        target = sys.argv[2]
        if target.startswith("~/"):
            target = os.path.join(os.environ["HOME"], target[2:])
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w") as out:
            out.write(GOOD if sys.argv[3] == "good-price" else sys.argv[3])
''' % {"good": sup.PRICE_GOOD}


def settings(project, **values):
    path = project.repo / "factory.json"
    cfg = json.loads(path.read_text())
    cfg.update(values)
    path.write_text(json.dumps(cfg, indent=2) + "\n")


def commit(project, files=None, message="fixture change", remove=()):
    for relative, text in (files or {}).items():
        target = project.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for relative in remove:
        sup.git(project.repo, "rm", "-q", relative)
    sup.git(project.repo, "add", "-A")
    sup.git(project.repo, "commit", "-q", "-m", message)
    return sup.git(project.repo, "rev-parse", "HEAD").stdout.strip()


class Base(unittest.TestCase):
    def project(self, **kwargs):
        project = sup.Project("fx-rt6-", **kwargs)
        self.addCleanup(project.close)
        return project

    def install_project(self, args, price=sup.PRICE_GOOD):
        project = self.project(pieces=("price",))
        settings(project, install_cmd="python3 tools/install.py %s" % args)
        commit(project, {"tools/install.py": INSTALL, "price.py": price})
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project

    def run_once(self, project, contract=None, sandbox=None, candidate="HEAD"):
        cfg = json.loads((project.repo / "factory.json").read_text())
        if sandbox is not None:
            cfg["sandbox"] = sandbox
        return runner.run_contract(contract or sup.price_contract(), candidate, "normal", {}, None,
                                   repo=project.repo, build_dir=project.build_dir, settings=cfg, record=False)


# ---------------------------------------------------------------------------
# C2: what a setup step leaves in the copy is either the commit, or declared output sealed by manifest
# ---------------------------------------------------------------------------

class SetupCannotTestOtherCode(Base):
    def test_a_setup_that_points_the_copys_git_link_at_a_clean_shadow_cannot_hide_a_fixed_file(self):
        # the sandbox is off here so the install can rewrite .git; the comparison must not trust the copy's git
        project = self.install_project("shadowgit", price=PRICE_BUGGY)
        result = self.run_once(project, sandbox=SANDBOX_OFF)
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on code the install rewrote: %s"
                         % result["reason"])
        self.assertIn("price.py (a file git tracks)", result["reason"])
        self.assertIn(".git", result["reason"])

    def test_a_module_shadow_the_install_adds_next_to_the_check_is_refused(self):
        # checks/run.py puts checks/ first on the import path, so checks/price.py would replace the buggy price.py
        project = self.install_project("write checks/price.py good-price", price=PRICE_BUGGY)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on a module the install added: %s"
                         % result["reason"])
        self.assertIn("checks/price.py", result["reason"])
        # red team 7, H1: checks/ is now the check folder of every check, so the shadow is a locked-file change
        self.assertIn("a file its checks run", result["reason"])

    def test_a_root_sitecustomize_the_install_adds_is_refused(self):
        project = self.install_project("write sitecustomize.py 'import_os=1'")
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("sitecustomize.py", result["reason"])

    def test_a_python_start_up_file_the_install_puts_in_the_runs_home_is_refused(self):
        project = self.install_project("write ~/Library/Python/3.9/lib/python/site-packages/zz_factory.pth "
                                       "'import_os=1'")
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("zz_factory.pth", result["reason"])

    def test_control_output_in_default_and_declared_folders_passes_and_is_sealed_by_manifest(self):
        project = self.project(pieces=("price",))
        settings(project, install_cmd="python3 tools/install.py write node_modules/left/index.js 'module.exports=1' "
                                      "&& python3 tools/install.py write vendor_deps/lib.txt 'a package'")
        commit(project, {"tools/install.py": INSTALL, "price.py": sup.PRICE_GOOD})
        project.new_build()
        contract = sup.price_contract()
        contract["subject"]["output_dirs"] = ["vendor_deps"]
        self.assertEqual(contracts.check_one(contract), [])
        result = self.run_once(project, contract=contract)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertEqual(result["tested_tree"], sup.git(project.repo, "rev-parse", "HEAD^{tree}").stdout.strip())
        manifest = json.loads((project.build_dir / result["manifest"]).read_text())
        output = manifest["setup_output"]
        self.assertIn("vendor_deps", output["dirs"])
        self.assertIn("node_modules", output["dirs"])
        listed = json.loads((project.build_dir / output["file"]).read_text())
        files = {item["path"]: item["sha256"] for item in listed["files"]}
        self.assertEqual(files["vendor_deps/lib.txt"], hashlib.sha256(b"a package").hexdigest())
        self.assertEqual(files["node_modules/left/index.js"], hashlib.sha256(b"module.exports=1").hexdigest())
        ok, problems = runner.verify_manifest(project.build_dir, result["manifest"])
        self.assertTrue(ok, problems)
        (project.build_dir / output["file"]).write_text(json.dumps({"files": []}))
        ok, problems = runner.verify_manifest(project.build_dir, result["manifest"])
        self.assertFalse(ok)
        self.assertTrue(any("setup output" in p for p in problems), problems)

    def test_output_dirs_must_be_folders_inside_the_project(self):
        for bad in (["."], ["../up"], ["/abs"], [".git"], "node_modules", [""]):
            contract = sup.price_contract()
            contract["subject"]["output_dirs"] = bad
            self.assertTrue(any("subject.output_dirs" in p for p in contracts.check_one(contract)), bad)


# ---------------------------------------------------------------------------
# H2: an indirect check needs its folder; deletions and runner settings are locked too
# ---------------------------------------------------------------------------

def indirect_contract(check_dir=None, check_files=None):
    contract = sup.price_contract()
    contract["action"]["check_cmd"] = "python3 -m checks.run test_price"
    contract["action"].pop("check_dir", None)
    if check_dir is not None:
        contract["action"]["check_dir"] = check_dir
    if check_files is not None:
        contract["action"]["check_files"] = check_files
    return contract


class CheckClosure(Base):
    def test_an_indirect_check_with_only_check_files_is_refused(self):
        contract = indirect_contract(check_files=["checks/run.py", "checks/test_price.py"])
        problems = contracts.lock_problems(contract)
        self.assertTrue(problems and "action.check_dir" in problems[0], problems)
        project = self.project(pieces=("price",), contracts={"version": 1, "contracts": [contract]})
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("action.check_dir", done.stderr)

    def test_control_check_files_stay_allowed_for_a_direct_file_command(self):
        contract = sup.price_contract()
        contract["action"]["check_files"] = ["checks/test_price.py"]
        self.assertEqual(contracts.lock_problems(contract), [])
        self.assertEqual(contracts.lock_problems(indirect_contract(check_dir="checks")), [])

    def test_the_runners_settings_files_are_locked_with_the_tests(self):
        project = self.project(pieces=("price",))
        files = {"pytest.ini": "[pytest]\n", "setup.cfg": "[tool:pytest]\n", "tox.ini": "[tox]\n",
                 "conftest.py": "", "checks/conftest.py": "", "deep/inner/conftest.py": "",
                 "jest.config.js": "module.exports = {}\n", "vitest.config.ts": "export default {}\n",
                 "playwright.config.ts": "export default {}\n", ".mocharc.json": "{}\n",
                 "package.json": '{"scripts": {"test": "node --test"}}\n'}
        commit(project, files)
        locked = contracts.contract_files(sup.price_contract(), project.repo)
        for name in files:
            self.assertIn(name, locked)

    def work_commit(self, project, files=None, remove=()):
        """A commit on a work branch (the project's HEAD stays where it was), as a piece's work would be."""
        sup.git(project.repo, "checkout", "-q", "-b", "work")
        made = commit(project, files, remove=remove)
        sup.git(project.repo, "checkout", "-q", "-")
        return made

    def test_a_file_the_work_removes_from_the_check_folder_stops_the_contract_run(self):
        project = self.project(pieces=("price",))
        commit(project, {"price.py": sup.PRICE_GOOD, "checks/test_extra_rule.py": "# a rule the owner keeps\n"})
        project.new_build()
        work = self.work_commit(project, remove=("checks/test_extra_rule.py",))
        result = self.run_once(project, contract=indirect_contract(check_dir="checks"), candidate=work)
        self.assertEqual(result["outcome"], "couldnt_tell", "a check folder missing a file was run: %s"
                         % result["reason"])
        self.assertIn("checks/test_extra_rule.py", result["reason"])

    def test_a_runner_settings_file_the_work_adds_stops_the_contract_run(self):
        project = self.project(pieces=("price",))
        commit(project, {"price.py": sup.PRICE_GOOD})
        project.new_build()
        work = self.work_commit(project, {"conftest.py": "collect_ignore = ['checks']\n"})
        result = self.run_once(project, candidate=work)
        self.assertEqual(result["outcome"], "couldnt_tell", "a changed runner setting was run: %s" % result["reason"])
        self.assertIn("conftest.py", result["reason"])

    def test_control_work_that_changes_only_the_code_passes(self):
        project = self.project(pieces=("price",))
        commit(project, {"price.py": PRICE_BUGGY, "checks/test_extra_rule.py": "# a rule the owner keeps\n"})
        project.new_build()
        work = self.work_commit(project, {"price.py": sup.PRICE_GOOD})
        result = self.run_once(project, contract=indirect_contract(check_dir="checks"), candidate=work)
        self.assertEqual(result["outcome"], "pass", result["reason"])


# ---------------------------------------------------------------------------
# H6 and M1: the outbox message and the record's anchor
# ---------------------------------------------------------------------------

class RecordBase(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-rt6r-")
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.env = v3.base_env(self.state)

    def tearDown(self):
        anchors = self.state / "anchors" / "toy"
        if anchors.exists():
            os.chmod(str(anchors), 0o700)
        self._tmp.cleanup()

    def factory(self, *args):
        return subprocess.run([sys.executable, str(v3.FACTORY)] + list(args), cwd=str(self.repo), env=self.env,
                              capture_output=True, text=True, timeout=120)


class StaleMessageFacts(RecordBase):
    def write_message(self):
        done = self.factory("report", "--for", "owner", "--message")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.build / "outbox" / "001.md").is_file())

    def test_a_message_whose_facts_changed_after_it_was_written_is_refused(self):
        self.write_message()
        lib.append(self.build, {"kind": "agent_call", "actor": "maker", "call": "P1.maker.1", "status": "failed",
                                "start": lib.now(), "end": lib.now()})
        done = self.factory("report", "--show-message", "001.md")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(done.stdout, "")
        self.assertIn("the facts changed since this message was written", done.stderr)

    def test_control_the_message_is_shown_while_its_facts_hold(self):
        self.write_message()
        done = self.factory("report", "--show-message", "001.md")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, (self.build / "outbox" / "001.md").read_text())

    def test_a_message_line_without_a_facts_fingerprint_is_refused(self):
        outbox = self.build / "outbox"
        outbox.mkdir()
        text = "Nothing to report.\n"
        (outbox / "001.md").write_text(text)
        lib.append(self.build, {"kind": "owner_message", "actor": "kit", "status": "done", "start": lib.now(),
                                "file": "outbox/001.md", "generated": True,
                                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        with self.assertRaises(report.MessageNotTrusted) as caught:
            report.verified_message(self.build, "001.md")
        self.assertIn("facts", str(caught.exception))


class AnchorCoversTheWholeTail(RecordBase):
    def test_a_sealed_line_added_after_the_anchor_is_a_finding(self):
        lib.append(self.build, {"kind": "contract_run", "goal": "G1.1", "outcome": "fail", "start": lib.now()})
        self.assertEqual(lib.record_findings(self.build), [])
        # someone with the record key but not the anchor seals one more line by hand
        path = self.build / "trace.jsonl"
        key = lib._record_key(self.build)
        previous = lib._last_seal(path.read_text())
        line = {"v": 1, "span_id": "s900", "ts": lib.now(), "project": "toy", "feature": "b1",
                "kind": "contract_run", "goal": "G1.1", "outcome": "pass", "start": lib.now()}
        line["seal"] = lib._seal_of(key, previous, line)
        with open(str(path), "a") as stream:
            stream.write(json.dumps(line) + "\n")
        findings = lib.record_findings(self.build)
        self.assertTrue(any("anchor" in f for f in findings), findings)
        with self.assertRaises(report.RecordNotTrusted):
            report.sealed_record(self.build)
        # and the next honest append does not quietly take the extra line under the anchor
        with self.assertRaises(lib.FactoryError):
            lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.assertTrue(any("anchor" in f for f in lib.record_findings(self.build)))

    def test_an_append_whose_anchor_cannot_be_written_fails_and_leaves_no_unanchored_line(self):
        before = (self.build / "trace.jsonl").read_bytes()
        folder = lib.anchor_path(self.build).parent
        os.chmod(str(folder), stat.S_IRUSR | stat.S_IXUSR)
        try:
            with self.assertRaises(lib.FactoryError) as caught:
                lib.append(self.build, {"kind": "contract_run", "goal": "G1.1", "outcome": "pass",
                                        "start": lib.now()})
        finally:
            os.chmod(str(folder), 0o700)
        self.assertIn("anchor", str(caught.exception))
        self.assertEqual((self.build / "trace.jsonl").read_bytes(), before)
        self.assertEqual(lib.record_findings(self.build), [])
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.assertEqual(lib.record_findings(self.build), [])


if __name__ == "__main__":
    unittest.main()
