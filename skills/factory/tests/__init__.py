"""Synthetic acceptance tests for the reusable factory kit."""

import os

# The builders' port book is machine-wide (sandbox.ports_dir). Tests never touch the real one: every test, and every
# Factory command a test starts, uses this folder of its own under /tmp instead.
os.environ.setdefault("FACTORY_PORTS_DIR", "/tmp/factory-test-ports-%d" % os.getuid())
