"""Make the older-builds Factory home for the browser check (tests/browser/dashboard-ui.js, T-DB-110).

The builds copy the shape of the owner's real older builds; see tests_v2/test_v4_older_builds.py, which makes
them. Usage: python3 -I make_older_fixtures.py <home> [honest]
(honest: the closed build of tests_v2/test_v4_finished_honest.py instead, for T-DB-113)
"""

import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(KIT))


def main(argv):
    if len(argv) not in (2, 3) or (len(argv) == 3 and argv[2] != "honest"):
        sys.stderr.write("usage: make_older_fixtures.py <home> [honest]\n")
        return 2
    if len(argv) == 3:  # a closed build with a part that did not finish and a gate never recorded (T-DB-113)
        from tests_v2 import test_v4_finished_honest as honest
        honest.make_home(Path(argv[1]))
        return 0
    from tests_v2 import test_v4_older_builds as older
    older.make_home(Path(argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
