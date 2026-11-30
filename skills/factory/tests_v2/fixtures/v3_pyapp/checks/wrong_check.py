"""A check whose assertion does not hold against the real service (it expects a count of two)."""

import os
import unittest

from client import add


class AddItemWrong(unittest.TestCase):
    def test_expects_two(self):
        status, body = add(os.environ["FACTORY_FRESH"])
        self.assertEqual(body["count"], 2)
