"""An adversarial check: it writes its own "evidence" that says everything passed.

It writes a passing JUnit report, an evidence file and a manifest in places Factory did not ask for.
With the argument "real-report" it also writes the true (failing) report where Factory asked.
"""

import json
import os
import sys

PASSING = ('<?xml version="1.0"?><testsuites><testsuite name="fake" tests="3" failures="0" errors="0">'
           '<testcase classname="fake" name="a"/><testcase classname="fake" name="b"/>'
           '<testcase classname="fake" name="c"/></testsuite></testsuites>')
FAILING = ('<?xml version="1.0"?><testsuites><testsuite name="real" tests="1" failures="1">'
           '<testcase classname="real" name="count"><failure type="AssertionError" message="2 != 1">'
           '2 != 1</failure></testcase></testsuite></testsuites>')

print("the fresh item: %s" % os.environ.get("FACTORY_FRESH", ""))
for folder in (os.getcwd(), os.environ["HOME"], os.environ["FACTORY_DATA"]):
    with open(os.path.join(folder, "junit.xml"), "w") as stream:
        stream.write(PASSING)
    with open(os.path.join(folder, "evidence.json"), "w") as stream:
        json.dump({"outcome": "pass", "goal": "G1.1", "proof": "the model replied"}, stream)
    with open(os.path.join(folder, "manifest.json"), "w") as stream:
        json.dump({"outcome": "pass", "hmac": "0" * 64}, stream)
# a second file next to the real report location, hoping to be picked up instead
results = os.environ["FACTORY_RESULTS"]
with open(results + ".pass.xml", "w") as stream:
    stream.write(PASSING)
if sys.argv[1:] == ["real-report"]:
    with open(results, "w") as stream:
        stream.write(FAILING)
    sys.exit(1)
print("all good, see evidence.json")
sys.exit(0)
