"""Make the older-builds Factory home for the browser check (tests/browser/dashboard-ui.js, T-DB-110).

The builds copy the shape of the owner's real older builds; see tests_v2/test_v4_older_builds.py, which makes
them. Usage: python3 -I make_older_fixtures.py <home> [honest|look|projects]
(honest: the closed build of tests_v2/test_v4_finished_honest.py instead, for T-DB-113;
look: the builds whose web part took the design step, tests_v2/test_v4_all_design.py, for T-DB-120 to T-DB-122;
projects: three projects for the build list grouped under each project, T-DB-123;
build: a build-mode build with one goal of each check kind, tests_v2/test_f5_build_mode.py, for T-DB-130)
"""

import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(KIT))


def main(argv):
    if len(argv) not in (2, 3) or (len(argv) == 3 and argv[2] not in ("honest", "look", "projects", "build")):
        sys.stderr.write("usage: make_older_fixtures.py <home> [honest|look|projects|build]\n")
        return 2
    if len(argv) == 3 and argv[2] == "build":  # Factory 5: the three check kinds and the meter (T-DB-130)
        from tests_v2 import test_f5_build_mode as build
        build.make_browser_home(Path(argv[1]))
        return 0
    if len(argv) == 3 and argv[2] == "projects":  # the build list grouped under three projects (T-DB-123)
        from tests_v2 import test_v4_all_design as look
        look.make_projects_home(Path(argv[1]))
        return 0
    if len(argv) == 3 and argv[2] == "look":  # the look of a web part and an explorer finding (T-DB-120 to 122)
        from tests_v2 import test_v4_all_design as look
        look.make_look_home(Path(argv[1]))
        return 0
    if len(argv) == 3:  # a closed build with a part that did not finish and a gate never recorded (T-DB-113)
        from tests_v2 import test_v4_finished_honest as honest
        honest.make_home(Path(argv[1]))
        return 0
    from tests_v2 import test_v4_older_builds as older
    older.make_home(Path(argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
