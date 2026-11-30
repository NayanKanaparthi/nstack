"""Small helper the checks share: talk to the running service on $FACTORY_PORT (no proxy)."""

import json
import os
import urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE = "http://127.0.0.1:%s" % os.environ.get("FACTORY_PORT", "0")


def add(name):
    print("adding the item %s" % name)  # the check shows the input it used (a fresh input must be seen)
    request = urllib.request.Request(BASE + "/items", data=json.dumps({"name": name}).encode("utf-8"),
                                     method="POST", headers={"content-type": "application/json"})
    with OPENER.open(request, timeout=5) as reply:
        return reply.status, json.loads(reply.read().decode("utf-8"))
