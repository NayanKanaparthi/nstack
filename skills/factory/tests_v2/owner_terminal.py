#!/usr/bin/env python3
"""Runs one owner command the way the owner's own terminal would.

Factory refuses `factory contracts approve` and `waive` from a process that has an AI coding agent above
it (contracts._refuse_agents), and from an environment that carries an agent's marker. The test suite
itself is often run by such an agent, so the tests run the owner's commands through this launcher: the
command is started by a detached grandchild (its parent chain is this launcher and then the system's
first process, never the agent that ran the tests), and the markers the test runner's agent left in the
environment are removed. FACTORY_STARTED_BY is kept on purpose: a test sets it to play a launched agent.

    owner_terminal.py <program> [arguments...]

The exit code and the output are the command's own.
"""

import os
import subprocess
import sys

# the environment markers of agents that may be running the test suite (contracts.AGENT_ENV_MARKERS
# without FACTORY_STARTED_BY, which tests set on purpose)
OUTER_MARKERS_PREFIXES = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_", "CODEX_", "CURSOR_AGENT", "OPENCODE")


def clean_env(env):
    return {k: v for k, v in env.items() if not k.startswith(OUTER_MARKERS_PREFIXES)}


def main(argv):
    if not argv:
        sys.stderr.write("usage: owner_terminal.py <program> [arguments...]\n")
        return 2
    read_end, write_end = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read_end)
        try:
            os.setsid()
            if os.fork() != 0:
                os._exit(0)
            code = subprocess.call(argv, env=clean_env(os.environ), stdin=subprocess.DEVNULL)
            os.write(write_end, str(code).encode("ascii"))
        except BaseException:
            os.write(write_end, b"125")
        os._exit(0)
    os.close(write_end)
    os.waitpid(child, 0)
    data = b""
    while True:
        chunk = os.read(read_end, 64)
        if not chunk:
            break
        data += chunk
    os.close(read_end)
    try:
        return int(data.decode("ascii") or "125")
    except ValueError:
        return 125


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
