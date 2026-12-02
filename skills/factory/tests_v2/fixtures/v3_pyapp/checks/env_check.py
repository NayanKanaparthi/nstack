"""Reports what the check could see, then leaves a straggler process running in the background."""

import json
import os
import subprocess
import sys
import unittest

from client import add


class Environment(unittest.TestCase):
    def test_environment_is_fresh(self):
        straggler = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        status, _body = add(os.environ["FACTORY_FRESH"])
        print("ENV " + json.dumps({
            "names": sorted(os.environ), "home": os.environ.get("HOME"), "tmpdir": os.environ.get("TMPDIR"),
            "data": os.environ.get("FACTORY_DATA"), "port": os.environ.get("FACTORY_PORT"),
            "results": os.environ.get("FACTORY_RESULTS"), "fresh": os.environ.get("FACTORY_FRESH"),
            "run_id": os.environ.get("FACTORY_RUN_ID"), "cwd": os.getcwd(),
            "home_listing": sorted(os.listdir(os.environ["HOME"])),
            "service": os.environ.get("MODEL_BASE_URL"), "straggler": straggler.pid}), flush=True)
        self.assertEqual(status, 201)
