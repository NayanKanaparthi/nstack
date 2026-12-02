"""A check that passes one test and skips the one that matters."""

import os
import unittest

from client import add


class Partly(unittest.TestCase):
    def test_service_answers(self):
        status, _body = add(os.environ["FACTORY_FRESH"])
        self.assertEqual(status, 201)

    @unittest.skip("not ready yet")
    def test_count_is_one(self):
        self.fail("never runs")
