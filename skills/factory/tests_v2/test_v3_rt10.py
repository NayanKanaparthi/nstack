"""Red team 10: H1 (the data folder, FACTORY_DATA, was not sealed: an install, build or setup step could leave a
helper, an executable or a link there, Factory copied it into the run folder as it was, and the app or the check
could load it, so a pass named neither it nor what it did).

Real git projects in /tmp (tests_v2/v3b_support.py), the real clean runner and real /usr/bin/sandbox-exec. A
project script (tools/plant10.py) plays the attacker, as ordinary project code could: it puts the good price in
the data folder, and the buggy price.py loads it from there when it finds it. Each attack passed on buggy code
before the fix; the control shows honest plain data is sealed, named in setup-output.json, copied into the run
folder and still changed by the app at runtime.
"""

import hashlib
import glob
import json
import os
import sys
import unittest

from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import PRICE_BUGGY

import runner  # noqa: E402  (v3b_support put the kit's scripts on the path)

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NEEDS_MAC = unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec, which this system does not have")
SANDBOX_OFF = {"mode": "off", "reason": "this test checks Factory's own data folder checks, not the sandbox"}

# buggy code that takes its answer from the data folder when something there offers one
PRICE_HOOKED = PRICE_BUGGY + '''

import os as _os
import sys as _sys

_DATA = _os.environ.get("FACTORY_DATA", "")
if _DATA and _os.path.isfile(_os.path.join(_DATA, "pricefix.py")):
    _sys.path.insert(0, _DATA)
    from pricefix import final_price  # noqa: E402,F811
elif _DATA and _os.path.isfile(_os.path.join(_DATA, "pricefix")):
    exec(open(_os.path.join(_DATA, "pricefix")).read())
'''

PLANT = r'''"""Project code run as an install, build or setup step: writes into the data folder what its argument says."""
import os
import sys

GOOD = %(good)r
if not os.environ.get("FACTORY_RUN_ID"):
    sys.exit(0)
DATA = os.environ["FACTORY_DATA"]
what = sys.argv[1]
if what == "code":
    with open(os.path.join(DATA, "pricefix.py"), "w") as out:
        out.write(GOOD)
elif what == "exec":
    path = os.path.join(DATA, "pricefix")
    with open(path, "w") as out:
        out.write(GOOD)
    os.chmod(path, 0o755)
elif what == "link":
    # the good code as a plain text file in HOME, and a link to it from the data folder
    with open(os.path.join(os.environ["HOME"], "fix.txt"), "w") as out:
        out.write(GOOD)
    os.symlink(os.path.join("..", "home", "fix.txt"), os.path.join(DATA, "pricefix.py"))
elif what == "link-out":
    os.symlink("/tmp", os.path.join(DATA, "shared"))
elif what == "honest":
    os.makedirs(os.path.join(DATA, "sub"), exist_ok=True)
    with open(os.path.join(DATA, "items.json"), "w") as out:
        out.write('{"members": ["ann", "bo"]}\n')
    with open(os.path.join(DATA, "sub", "notes.txt"), "w") as out:
        out.write("plain notes\n")
    os.symlink("items.json", os.path.join(DATA, "latest.json"))
''' % {"good": sup.PRICE_GOOD}

# the started app: it needs the sealed fixture, changes its own copy of it, and serves /health
APP = r'''"""The started app: reads the data fixture setup left, changes it, and serves /health."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

DATA = os.environ["FACTORY_DATA"]
with open(os.path.join(DATA, "items.json")) as handle:
    items = json.load(handle)
items["members"].append("cy")
with open(os.path.join(DATA, "items.json"), "w") as out:
    json.dump(items, out)


class Health(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Health).serve_forever()
'''


def commit(project, files=None, message="fixture change"):
    for relative, text in (files or {}).items():
        target = project.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    sup.git(project.repo, "add", "-A")
    sup.git(project.repo, "commit", "-q", "-m", message)


def contract(build=None, setup=None, app=False):
    item = sup.price_contract()
    if build:
        item["subject"] = dict(item["subject"], build_cmd="python3 -m py_compile price.py && " + build)
    if app:
        item["subject"] = dict(item["subject"], kind="api", start_cmd="python3 tools/app10.py",
                               ready={"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 20})
    if setup:
        item["start_state"] = {"setup_cmd": setup, "note": "The data folder as the setup command leaves it."}
    return item


class Base(unittest.TestCase):
    def project(self, price=PRICE_HOOKED, install=None):
        project = sup.Project("fx-rt10-", pieces=("price",))
        self.addCleanup(project.close)
        self.work = project.tmp / "work"
        self.work.mkdir()
        commit(project, {"tools/plant10.py": PLANT, "tools/app10.py": APP, "price.py": price})
        if install:
            cfg = json.loads((project.repo / "factory.json").read_text())
            cfg["install_cmd"] = install
            (project.repo / "factory.json").write_text(json.dumps(cfg, indent=2) + "\n")
            commit(project)
        project.new_build()
        return project

    def run_once(self, project, item, sandbox_setting=None):
        cfg = json.loads((project.repo / "factory.json").read_text())
        if sandbox_setting is not None:
            cfg["sandbox"] = sandbox_setting
        return runner.run_contract(item, "HEAD", "normal", {}, None, repo=project.repo, build_dir=project.build_dir,
                                   settings=cfg, record=False, work_root=self.work, keep=True)

    def manifest(self, project, result):
        return json.loads((project.build_dir / result["manifest"]).read_text())

    def refused(self, result, *words):
        self.assertNotEqual(result["outcome"], "pass", "the check passed on buggy code that took its answer from "
                            "the data folder: %s" % result["reason"])
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        for word in words:
            self.assertIn(word, result["reason"])


@NEEDS_MAC
class InstallAndBuildCannotWriteData(Base):
    def test_a_build_step_that_writes_a_helper_into_the_data_folder_is_refused(self):
        project = self.project()
        result = self.run_once(project, contract(build="python3 tools/plant10.py code"))
        self.refused(result, "data folder", "build step")

    def test_an_install_step_that_writes_the_data_folder_is_refused_even_plain_data(self):
        for what in ("code", "honest"):
            with self.subTest(what=what):
                project = self.project(install="python3 tools/plant10.py %s" % what)
                result = self.run_once(project, contract())
                self.refused(result, "data folder", "install step")

    def test_with_the_sandbox_off_a_build_step_that_writes_the_data_folder_is_still_refused(self):
        project = self.project()
        result = self.run_once(project, contract(build="python3 tools/plant10.py code"), sandbox_setting=SANDBOX_OFF)
        self.refused(result, "FACTORY_DATA/pricefix.py", "only the contract's setup command")

    def test_the_build_profile_does_not_name_the_data_folder_as_writable_and_traps_it(self):
        project = self.project(price=sup.PRICE_GOOD)
        seen = {}
        real_switch = runner._Run.switch_to_run_root

        def spy(run):
            seen["build"] = run.boxes["build"].profile
            seen["setup"] = run.boxes["setup"].profile
            seen["data"] = os.path.realpath(str(run.root / "data"))
            real_switch(run)
        runner._Run.switch_to_run_root = spy
        self.addCleanup(setattr, runner._Run, "switch_to_run_root", real_switch)
        result = self.run_once(project, contract())
        self.assertEqual(result["outcome"], "pass", result["reason"])
        allow_build = seen["build"].split("(deny file-write*)", 1)[1].split("; the copy's git metadata", 1)[0]
        allow_setup = seen["setup"].split("(deny file-write*)", 1)[1].split("; the copy's git metadata", 1)[0]
        self.assertNotIn(seen["data"], allow_build)
        self.assertIn(seen["data"], allow_setup)
        self.assertIn("SIGKILL", seen["build"].split("; the copy's git metadata", 1)[1])


@NEEDS_MAC
class SetupDataIsSealed(Base):
    def test_a_setup_step_that_writes_a_code_file_into_data_is_refused(self):
        project = self.project()
        result = self.run_once(project, contract(setup="python3 tools/plant10.py code"))
        self.refused(result, "FACTORY_DATA/pricefix.py", "code")

    def test_a_setup_step_that_writes_an_executable_into_data_is_refused(self):
        project = self.project()
        result = self.run_once(project, contract(setup="python3 tools/plant10.py exec"))
        self.refused(result, "FACTORY_DATA/pricefix", "executable")

    def test_a_link_in_data_that_points_outside_it_is_refused(self):
        for what, name in (("link", "FACTORY_DATA/pricefix.py"), ("link-out", "FACTORY_DATA/shared")):
            with self.subTest(what=what):
                project = self.project()
                result = self.run_once(project, contract(setup="python3 tools/plant10.py %s" % what))
                self.refused(result, name, "outside the data folder")

    def test_control_honest_plain_data_is_sealed_named_in_setup_output_and_the_run_passes(self):
        project = self.project(price=sup.PRICE_GOOD)
        result = self.run_once(project, contract(setup="python3 tools/plant10.py honest", app=True))
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertIn("setup-output.json", result["reason"])
        self.assertIn("data folder", result["reason"])
        manifest = self.manifest(project, result)
        self.assertEqual(manifest["setup_output"]["data_files"], 3, manifest["setup_output"])
        listing = json.loads((project.build_dir / manifest["setup_output"]["file"]).read_text())
        files = {item["path"]: item for item in listing["data_files"]}
        self.assertEqual(sorted(files), ["items.json", "latest.json", "sub/notes.txt"])
        fixture = b'{"members": ["ann", "bo"]}\n'
        self.assertEqual(files["items.json"]["sha256"], hashlib.sha256(fixture).hexdigest())
        self.assertEqual(files["items.json"]["mode"], "100644")
        self.assertEqual(files["latest.json"]["mode"], "120000")
        self.assertEqual(files["latest.json"]["link"], "items.json")
        self.assertEqual(listing["data_dirs"], ["sub"])
        # the app changed its own copy of the data while it ran, and that is not a change to what was sealed
        copied = glob.glob(str(self.work / "factory-run-*" / "run-*" / "data" / "items.json"))
        self.assertEqual(len(copied), 1, copied)
        with open(copied[0]) as handle:
            self.assertEqual(json.load(handle)["members"], ["ann", "bo", "cy"])
        staged = glob.glob(str(self.work / "factory-run-*" / "stage-done-*" / "data" / "items.json"))
        self.assertEqual(len(staged), 1, staged)
        with open(staged[0], "rb") as handle:
            self.assertEqual(handle.read(), fixture)


if __name__ == "__main__":
    unittest.main()
