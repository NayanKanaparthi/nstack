"""Starting state for the tiny service: an empty item list in the run's data folder."""

import json
import os

with open(os.path.join(os.environ["FACTORY_DATA"], "items.json"), "w") as stream:
    json.dump([], stream)
print("seeded")
