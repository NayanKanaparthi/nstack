"""Make the older-builds Factory home for the browser check (tests/browser/dashboard-ui.js, T-DB-110).

The builds copy the shape of the owner's real older builds; see tests_v2/test_v4_older_builds.py, which makes
them. Usage: python3 -I make_older_fixtures.py <home>
"""

import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(KIT))


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("usage: make_older_fixtures.py <home>\n")
        return 2
    from tests_v2 import test_v4_older_builds as older
    older.make_home(Path(argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
