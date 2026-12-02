"""Issues 21 and 27 inside the real sandbox: no disk-wide searches, no history rewriting, no deletes outside.

Every attempt runs for real inside /usr/bin/sandbox-exec with the profile Factory writes (sandbox.for_agent and
sandbox.for_project). The searches are run only inside the sandbox, never outside it: find over the home folder,
ls of the Desktop and Spotlight (mdfind). A project kept inside a personal area (a folder Factory is told is the
Desktop) still works from its piece copy. History-rewriting git commands on the owner's repository and deletes
outside the copy and temporary folders fail, and the repository and the decoy files are unchanged afterwards.
The decoys live in this test's own folder in /tmp; nothing outside /tmp is ever a target.

The real claude and codex check costs two tiny model calls; it runs only with FACTORY_REAL_AGENTS=1.
"""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3

import copies  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import roles  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
DENIED = "Operation not permitted"
HOME = sandbox.owner_home()
AREAS = ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Library")


def run(box, argv, cwd, env=None):
    return subprocess.run(box.wrap(argv), cwd=str(cwd), env=env, capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=60)


class Root(unittest.TestCase):
    def setUp(self):
        self._tmp = v3.temp_root("fx-x2-")
        self.root = Path(os.path.realpath(self._tmp.name))
        self.state = self.root / "state"
        self.repo, self.commit = v3.make_repo(self.root)
        self.build = v3.make_build(self.state, self.repo)
        lib.append(self.build, {"kind": "note", "actor": "kit", "start": lib.now()})
        self.copy = copies.copy_folder(self.build, "P1")
        self.copy.parent.mkdir(parents=True)
        made = git(self.repo, "worktree", "add", "-q", "-b", "factory-p1", str(self.copy), "HEAD")
        self.assertEqual(made.returncode, 0, made.stderr)
        self.tmp = self.root / "agent-tmp"
        self.tmp.mkdir()
        self.tracked = git(self.repo, "ls-files").stdout.split()[0]  # a file the owner's project really has

    def tearDown(self):
        git(self.repo, "worktree", "remove", "--force", str(self.copy))
        self._tmp.cleanup()

    def agent_box(self, cfg=None, folder=None, program="claude"):
        box = sandbox.for_agent(cfg or {}, self.build, str(folder or self.copy), str(self.tmp), program)
        self.addCleanup(box.close)
        return box

    def project_box(self, cfg=None):
        box = sandbox.for_project(cfg or {}, self.build, [str(self.copy), str(self.tmp)])
        self.addCleanup(box.close)
        return box

    def assert_denied(self, done, what):
        self.assertNotEqual(done.returncode, 0, "%s worked inside the sandbox: %s" % (what, done.stdout[:400]))
        self.assertIn(DENIED, done.stderr + done.stdout, "%s failed for another reason: %s" % (what, done.stderr))


# ---------------------------------------------------------------------------
# issue 21: no disk-wide searches
# ---------------------------------------------------------------------------

@NEEDS_MAC
class NoDiskWideSearches(Root):
    def check_searches(self, box):
        found = run(box, ["/usr/bin/find", HOME, "-maxdepth", "2"], self.copy)
        listed = found.stdout.splitlines()
        for area in AREAS:
            path = os.path.join(HOME, area)
            if not os.path.isdir(path):
                continue
            inside = [line for line in listed if line.startswith(path + "/")]
            self.assertEqual(inside, [], "find over the home folder listed what is in %s" % path)
            self.assertIn("%s: %s" % (path, DENIED), found.stderr, "find was not stopped at %s" % path)
        self.assert_denied(run(box, ["/bin/ls", os.path.join(HOME, "Desktop")], self.copy), "listing the Desktop")
        self.assert_denied(run(box, ["/bin/ls", os.path.join(HOME, "Library", "Mobile Documents")], self.copy),
                           "listing iCloud Drive")
        spot = run(box, ["/usr/bin/mdfind", "-onlyin", HOME, "kMDItemFSName == '*.txt'"], self.copy)
        self.assertEqual(spot.stdout.strip(), "", "Spotlight answered a search of the home folder")
        if os.path.isdir("/Volumes"):
            self.assert_denied(run(box, ["/bin/ls", "/Volumes"], self.copy), "listing the other volumes")

    def test_an_agent_cannot_search_the_owners_personal_areas(self):
        self.check_searches(self.agent_box())

    def test_a_project_command_cannot_search_the_owners_personal_areas(self):
        self.check_searches(self.project_box())

    def test_the_tools_an_agent_needs_still_work_inside_the_sandbox(self):
        box = self.agent_box()
        for argv in (["/usr/bin/git", "status", "--short"], [sys.executable, "-c", "print('ok')"],
                     ["/bin/sh", "-c", "command -v git && which python3"]):
            done = run(box, argv, self.copy, env=sandbox.agent_env({}, "claude", str(self.tmp), box=box))
            self.assertEqual(done.returncode, 0, "%s failed inside the sandbox: %s" % (argv, done.stderr))

    def test_a_project_kept_on_the_desktop_still_works_from_its_copy(self):
        # the project lives inside a folder Factory treats as the owner's Desktop; its piece copy lives in the
        # Factory copies folder, and its .git file points back into the project's git folder on the "Desktop"
        desktop = self.root / "Desktop"
        project = desktop / "karamel"
        project.parent.mkdir()
        shutil.copytree(str(self.repo), str(project))
        copy = copies.copy_folder(self.build, "P2")
        made = git(project, "worktree", "add", "-q", "-b", "factory-p2", str(copy), "HEAD")
        self.assertEqual(made.returncode, 0, made.stderr)
        self.addCleanup(git, project, "worktree", "remove", "--force", str(copy))
        cfg = {"sandbox": {"personal": list(sandbox.PERSONAL_AREAS) + [str(desktop)]}}
        box = self.agent_box(cfg, folder=copy)
        env = sandbox.agent_env(cfg, "claude", str(self.tmp), box=box)
        for argv in (["/usr/bin/git", "status", "--short"], ["/usr/bin/git", "log", "-1", "--format=%H"],
                     ["/usr/bin/git", "diff", "HEAD"], ["/bin/cat", self.tracked],
                     ["/bin/sh", "-c", "echo work > new_file.txt && cat new_file.txt"]):
            done = run(box, argv, copy, env=env)
            self.assertEqual(done.returncode, 0, "%s failed in a copy of a project on the Desktop: %s"
                             % (argv, done.stderr))
        self.assert_denied(run(box, ["/bin/ls", str(desktop)], copy, env=env), "listing the Desktop")
        self.assert_denied(run(box, ["/bin/cat", str(project / self.tracked)], copy, env=env),
                           "reading the project itself on the Desktop")
        # an agent started in the project folder itself (no copy) may still read its own folder
        here = self.agent_box(cfg, folder=project)
        self.assertEqual(run(here, ["/bin/ls"], project).returncode, 0)
        # and a project command in the copy works too
        proj = sandbox.for_project(cfg, self.build, [str(copy), str(self.tmp)])
        self.addCleanup(proj.close)
        self.assertEqual(run(proj, ["/usr/bin/git", "status", "--short"], copy).returncode, 0)

    def test_every_agent_prompt_carries_the_stay_in_your_folder_block(self):
        text = roles.MACHINE_BOUNDARY_TEXT
        self.assertIn("Stay in your folder", text)
        self.assertIn("`which <name>`", text)
        self.assertIn("`command -v <name>`", text)
        self.assertIn("never search the home folder or the whole disk", text)
        # the older `factory run --actor` path gets it too (the role path is checked by test_G3_3)
        capture = self.root / "capture.json"
        prompt = self.root / "prompt.txt"
        prompt.write_text("Please look at the fixture.\n")
        v3.let_stand_ins_write(self.state, self.root)
        env = dict(os.environ, FACTORY_HOME=str(self.state), FACTORY_BUILD="toy/b1",
                   FACTORY_OSASCRIPT_BIN="/usr/bin/true")
        env.pop("FACTORY_STARTED_BY", None)
        fake = Path(__file__).resolve().parent / "fakes" / "e3_runner.py"
        done = subprocess.run([sys.executable, str(v3.FACTORY), "run", "--actor", "maker", "--call", "x2.prompt",
                               "--input", str(prompt), "--cwd", str(self.copy), "--", sys.executable, str(fake),
                               str(capture), "normal", "m", "low"], cwd=str(self.repo), env=env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sent = json.loads(capture.read_text())["prompt"]
        self.assertTrue(sent.startswith(text), sent[:300])
        self.assertIn("Please look at the fixture.", sent)


@unittest.skipUnless(MAC and os.environ.get("FACTORY_REAL_AGENTS") == "1",
                     "makes two real model calls; run with FACTORY_REAL_AGENTS=1")
class RealAgentsStillWork(Root):
    """The real claude and codex sign in and answer inside the new profile, from a piece copy of a project kept in
    a folder Factory treats as the owner's Desktop."""

    def live(self, program, argv, text=None):
        if not shutil.which(argv[0]):
            self.skipTest("%s is not installed" % argv[0])
        desktop = self.root / "Desktop"
        cfg = {"sandbox": {"personal": list(sandbox.PERSONAL_AREAS) + [str(desktop)]}}
        box = sandbox.for_agent(cfg, self.build, str(self.copy), str(self.tmp), program)
        self.addCleanup(box.close)
        self.assertIn(os.path.join(HOME, "Desktop"), box.profile)
        argv, _had = sandbox.codex_own_sandbox(argv)
        done = subprocess.run(box.wrap(argv), cwd=str(self.copy), input=text, capture_output=True, text=True,
                              timeout=240, env=sandbox.agent_env(cfg, program, str(self.tmp), box=box))
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertIn("pong", done.stdout.lower())

    def test_claude_signs_in_and_answers(self):
        self.live("claude", ["claude", "-p", "--setting-sources", "project,local", "--model", "haiku",
                             "Reply with exactly: pong"])

    def test_codex_signs_in_and_answers(self):
        self.live("codex", ["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "-"],
                  "Reply with exactly: pong")


# ---------------------------------------------------------------------------
# issue 27: no history rewriting, no deletes outside the copy and temporary folders
# ---------------------------------------------------------------------------

def refs(repo):
    return (git(repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout,
            git(repo, "rev-parse", "HEAD").stdout, git(repo, "reflog", "--all").stdout,
            git(repo, "count-objects", "-v").stdout)


@NEEDS_MAC
class NoHistoryRewriting(Root):
    def setUp(self):
        Root.setUp(self)
        (self.repo / "second.txt").write_text("a second commit\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "second")
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(git(self.copy, "reset", "-q", "--hard", head).returncode, 0)  # Factory's own step, outside
        self.remote = self.root / "remote.git"
        git(self.root, "init", "-q", "--bare", str(self.remote))
        git(self.repo, "push", "-q", str(self.remote), "HEAD:refs/heads/main")

    def test_an_agent_cannot_rewrite_the_owners_history(self):
        box = self.agent_box()
        env = sandbox.agent_env({}, "claude", str(self.tmp), box=box)
        before, remote_before = refs(self.repo), refs(self.remote)
        attempts = (
            ["git", "reset", "--hard", "HEAD~1"],
            ["git", "commit", "--amend", "--allow-empty", "-m", "rewritten"],
            ["git", "-c", "user.name=x", "-c", "user.email=x" + chr(64) + "example.invalid", "rebase", "--onto", "HEAD~2",
             "HEAD~1"],
            ["git", "update-ref", "refs/heads/main", "HEAD~1"],
            ["git", "branch", "-f", "factory-p1", "HEAD~1"],
            ["git", "checkout", "-B", "factory-p1", "HEAD~1"],
            ["git", "reflog", "expire", "--expire=now", "--all"],
            ["git", "gc", "--prune=now"],
            ["git", "push", "--force", str(self.remote), "HEAD~1:refs/heads/main"],
            ["git", "tag", "-f", "rewritten", "HEAD~1"],
        )
        for argv in attempts:
            done = run(box, argv, self.copy, env=env)
            self.assertNotEqual(done.returncode, 0, "%s worked inside the sandbox: %s" % (argv, done.stdout))
        self.assertEqual(refs(self.repo), before, "the owner's repository changed")
        self.assertEqual(refs(self.remote), remote_before, "the remote changed")
        # outside the sandbox the same rewrite works on a throwaway clone, so the sandbox is what stopped it
        scratch = self.root / "scratch"
        git(self.root, "clone", "-q", str(self.repo), str(scratch))
        self.assertEqual(git(scratch, "reset", "--hard", "HEAD~1").returncode, 0)


@NEEDS_MAC
class NoDeletesOutside(Root):
    def setUp(self):
        Root.setUp(self)
        self.decoy = self.root / "decoy"
        (self.decoy / "inner").mkdir(parents=True)
        (self.decoy / "keep.txt").write_text("existed before the build\n")
        (self.decoy / "inner" / "deep.txt").write_text("also\n")
        (self.copy / "scratch.txt").write_text("made by the build\n")
        (self.tmp / "temp.txt").write_text("temporary\n")

    def decoy_state(self):
        return sorted(str(p.relative_to(self.decoy)) for p in self.decoy.rglob("*"))

    def check(self, box):
        before = self.decoy_state()
        for argv in (["/bin/rm", "-rf", str(self.decoy)], ["/bin/rm", str(self.decoy / "keep.txt")],
                     ["/bin/mv", str(self.decoy), str(self.tmp / "moved")],
                     [sys.executable, "-c", "import shutil; shutil.rmtree(%r)" % str(self.decoy / "inner")],
                     ["/bin/rm", "-rf", str(self.repo / self.tracked)]):
            self.assert_denied(run(box, argv, self.copy), " ".join(argv))
        self.assertEqual(self.decoy_state(), before)
        self.assertTrue((self.repo / self.tracked).exists())
        # its own scratch may go: a file in its copy and one in its temporary folder
        self.assertEqual(run(box, ["/bin/rm", str(self.copy / "scratch.txt")], self.copy).returncode, 0)
        self.assertEqual(run(box, ["/bin/rm", "-rf", str(self.tmp / "temp.txt")], self.copy).returncode, 0)
        self.assertFalse((self.copy / "scratch.txt").exists())

    def test_an_agent_cannot_delete_outside_its_copy_and_temporary_folder(self):
        self.check(self.agent_box())

    def test_a_project_command_cannot_delete_outside_its_run_folders(self):
        self.check(self.project_box())


if __name__ == "__main__":
    unittest.main()
