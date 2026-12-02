#!/usr/bin/env python3
"""A stand-in explorer for the Factory explorer tests (explore.py).

It stands in for Claude driving the Playwright browser tool, because the unit under test is Factory's explorer
plumbing: the launch command (exactly one MCP server, strict, only its tools), the sandbox and the explorer's private
port, the app Factory starts and stops, the sealed findings and what the board shows. The real run against Claude and
the real browser tool is a separate test that runs only with FACTORY_REAL_AGENTS=1.

    v4_explorer.py <mode> [control port] [the flags the kit added]

It reads the prompt on stdin. It finds the app's port in the --mcp-config the kit gave it (the browser's
--allowed-origins), fetches http://127.0.0.1:<port>/items itself, from inside the sandbox, and tries the control
port (a server outside the sandbox it must not reach). It then prints
what Claude prints with --output-format stream-json --verbose: a system line holding its argv and what it saw, browser
tool calls, and a result event holding the answer.
    good       two findings, the first with a screenshot it saved in the browser's output folder
    none       no findings
    nobrowser  one finding, but no browser action in its trace
    usage      stops at once the way Claude Code does at a usage limit (exit 1, "usage limit reached")
"""

import json
import os
import socket
import sys
import urllib.request

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def flag(name):
    args = sys.argv
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else None


def connects(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(3)
    try:
        sock.connect(("127.0.0.1", int(port)))
        return "CONNECTED"
    except OSError as exc:
        return "ERRNO %s" % exc.errno
    finally:
        sock.close()


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "good"
    prompt = sys.stdin.read()
    if mode == "usage":
        print(json.dumps({"type": "result", "subtype": "error", "is_error": True,
                          "result": "Claude AI usage limit reached|1796300000"}))
        return 1
    config = json.loads(flag("--mcp-config") or "{}")
    server = (config.get("mcpServers") or {}).get("playwright") or {}
    args = server.get("args") or []
    origins = args[args.index("--allowed-origins") + 1] if "--allowed-origins" in args else ""
    port = int(origins.split(";")[0].rsplit(":", 1)[1]) if origins else None
    shots = args[args.index("--output-dir") + 1] if "--output-dir" in args else os.getcwd()
    seen = {"argv": sys.argv[1:], "port": port, "cwd": os.getcwd(), "prompt_has_url": False, "page": None}
    if port:
        seen["prompt_has_url"] = ("http://127.0.0.1:%d/" % port) in prompt
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open("http://127.0.0.1:%d/items" % port, timeout=5) as reply:
                seen["page"] = [reply.status, reply.read().decode("utf-8", "replace")[:200]]
        except Exception as exc:  # noqa: BLE001 (what it saw is the result)
            seen["page"] = ["error", str(exc)[:200]]
    control = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2].isdigit() else None
    seen["control"] = connects(control) if control else None
    print(json.dumps({"type": "system", "subtype": "init", "tools": ["mcp__playwright__browser_navigate"],
                      "v4_seen": seen}))
    findings = []
    if mode in ("good", "nobrowser"):
        os.makedirs(shots, exist_ok=True)
        with open(os.path.join(shots, "empty-name.png"), "wb") as handle:
            handle.write(PNG)
        findings.append({"goal": "G1.1", "what_did": "Opened the add form, left the name empty and pressed Add.",
                         "expected": "The form refuses an empty name and says a name is needed.",
                         "happened": "An item with no name was added to the list.",
                         "proposed_test": "Adding an item with an empty name is refused and nothing is saved.",
                         "screenshot": "empty-name.png"})
        if mode == "good":
            findings.append({"goal": None, "what_did": "Added the same item twice quickly with a double click.",
                             "expected": "One item, or a clear count of two.",
                             "happened": "The page showed a count of one while two were saved.",
                             "proposed_test": "A double click on Add shows the same count as the saved list.",
                             "screenshot": None})
    if mode != "nobrowser":
        for number, (name, given) in enumerate((("browser_navigate", {"url": "http://127.0.0.1:%s/" % port}),
                                                ("browser_type", {"text": ""}),
                                                ("browser_take_screenshot", {"filename": "empty-name.png"}))):
            # each tool use has an id and a result, as Claude prints them, so Factory records one step for each
            print(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "toolu_v4_%d" % number, "name": "mcp__playwright__" + name,
                 "input": given}]}}))
            print(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "toolu_v4_%d" % number, "content": "done"}]}}))
    print(json.dumps({"type": "result", "subtype": "success", "result": json.dumps({"findings": findings})}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
