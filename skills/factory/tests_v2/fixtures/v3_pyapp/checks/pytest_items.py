"""The same real check written for pytest (used only when pytest is installed)."""

import os

from client import add


def test_adding_a_fresh_item_counts_one():
    fresh = os.environ["FACTORY_FRESH"]
    status, body = add(fresh)
    assert status == 201
    assert body["name"] == fresh
    assert body["count"] == 1
