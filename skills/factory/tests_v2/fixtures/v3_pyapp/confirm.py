"""Independent confirmation: how many stored items carry this run's fresh name (read from disk, not the API)."""

import json
import os

with open(os.path.join(os.environ["FACTORY_DATA"], "items.json")) as stream:
    items = json.load(stream)
print(items.count(os.environ["FACTORY_FRESH"]))
