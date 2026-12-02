"""A check that errors instead of asserting: it raises a TypeError before any assertion."""

import unittest


class Crashes(unittest.TestCase):
    def test_crashes(self):
        value = None
        self.assertEqual(value + 1, 2)
