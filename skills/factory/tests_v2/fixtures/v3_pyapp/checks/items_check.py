"""The real check: adding a fresh item to an empty list answers with that name and a count of one."""

import os
import unittest

from client import add


class AddItem(unittest.TestCase):
    def test_adding_a_fresh_item_counts_one(self):
        fresh = os.environ["FACTORY_FRESH"]
        status, body = add(fresh)
        self.assertEqual(status, 201)
        self.assertEqual(body["name"], fresh)
        self.assertEqual(body["count"], 1)
