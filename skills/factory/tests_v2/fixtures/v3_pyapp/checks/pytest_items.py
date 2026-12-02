"""The same real check written for pytest (used only when pytest is installed)."""

import os

import pytest

from client import add


# the fresh input is in the test's name, so the report shows the input the check used
@pytest.mark.parametrize("fresh", [os.environ.get("FACTORY_FRESH", "none")])
def test_adding_a_fresh_item_counts_one(fresh):
    status, body = add(fresh)
    assert status == 201
    assert body["name"] == fresh
    assert body["count"] == 1
