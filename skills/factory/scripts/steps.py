#!/usr/bin/env python3
"""What Factory records about each agent call while it runs: its tool steps, its refusals, and the owner's request.

Three kinds of record line, written only by Factory's own sealed append (factorylib.append), never by an agent:

  owner_request  {"text"}: the owner's request in his own words, saved once when a build starts
                 (`factory new <id> --request "..."`), redacted like other owner text (redact_plain).
  agent_step     {"call", "actor", "tool", "target", "result", "duration_s"} (+ "ts" from the append): one line per
                 tool use of an agent, written when the tool use ends. tool is one of TOOLS, result one of RESULTS,
                 target a short, redacted name of what it worked on (a file path relative to the agent's copy, the
                 first word of a command, the host of a web address). Never the tool's input or output.
  refusal        {"actor", "call", "what", "target"} (+ "ts"): what is "relay" when Factory's agent relay (the agent
                 proxy in sandbox.py) refused a destination, or "sandbox" when a tool step failed with "Operation not
                 permitted" (then "likely": true, since the words alone cannot prove the sandbox said no).

How the steps are read: Factory starts Claude agents with `--output-format stream-json --verbose` and Codex agents
with `codex exec --json` (stream_flags), reads each event line as it streams (StepReader), and turns the stream back
into the text the agent would have printed without those flags (Claude: the result event's text; Codex: its last
message), so the output file, the tail and the echo carry the agent's answer as before. Lines that are not events
(a warning on stderr) pass through unchanged. A call whose command already asked for events itself (the
researcher) keeps its raw output; its steps are still recorded.

Limits: at most STEP_LIMIT step lines and REFUSAL_LIMIT refusal lines per call; the closing line of the call says how
many steps were recorded and how many were left out. A tool that never reports an end (the call was stopped) is
written as failed when the call ends. An event line longer than LINE_LIMIT is not parsed whole: only its start and
end are looked at for the step it closes.

Python 3.9, standard library only. Nothing here deletes a file.
"""

import json
import os
import re
import shlex
import threading
import time
from urllib.parse import urlsplit

STEP_KINDS = ("owner_request", "agent_step", "refusal")
TOOLS = ("read", "edit", "write", "shell", "search", "fetch", "other")
RESULTS = ("ok", "failed", "refused")
REFUSAL_WHAT = ("sandbox", "relay")

STEP_LIMIT = 200        # agent_step lines per call
REFUSAL_LIMIT = 50      # refusal lines per call
TARGET_LIMIT = 80       # characters of a target
WORD_LIMIT = 40         # characters of a command's first word
REQUEST_LIMIT = 2000    # characters of the owner's request
LINE_LIMIT = 8 << 20    # an event line longer than this is not parsed whole
EDGE = 65536            # what is kept of the start and the end of a longer line
TOUCH_S = 5.0           # how often a quiet translated output file is marked as alive

_CLAUDE_TOOLS = {
    "Read": "read", "NotebookRead": "read",
    "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit",
    "Write": "write",
    "Bash": "shell", "BashOutput": "shell", "KillShell": "shell", "KillBash": "shell", "Monitor": "shell",
    "Grep": "search", "Glob": "search", "LS": "search",
    "WebFetch": "fetch", "WebSearch": "fetch",
}
_CODEX_SKIP = ("agent_message", "assistant_message", "reasoning", "error", "todo_list", "user_message")
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish")
_DENIED_RE = re.compile(r"operation not permitted", re.I)
_DENIED_PATH_RES = (
    re.compile(r"(/[^\n:'\"]*?):\s*Operation not permitted", re.I),
    re.compile(r"Operation not permitted:\s*'([^'\n]+)'", re.I),
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


# ---------------------------------------------------------------------------
# which agent program, and the flags that make it print its events
# ---------------------------------------------------------------------------

def _program_at(argv):
    """(index, program name) of the program an argv starts, past `env` and NAME=value words; (None, None)."""
    for index, part in enumerate(argv):
        text = str(part)
        if text.startswith("-"):
            return None, None
        if "=" in text:
            continue
        name = os.path.basename(text)
        if name == "env":
            continue
        return index, name
    return None, None


def stream_format(argv):
    """"claude" for a `claude -p` command, "codex" for a `codex exec` command, else None."""
    argv = [str(a) for a in (argv or [])]
    index, name = _program_at(argv)
    if name == "claude" and any(a in ("-p", "--print") for a in argv[index + 1:]):
        return "claude"
    if name == "codex" and "exec" in argv[index + 1:]:
        return "codex"
    return None


def stream_flags(argv):
    """(argv, translate): the command with the flags that make its agent print one event per line, and the format
    Factory turns back into plain text ("claude" or "codex"). translate is None when the command already chose its
    own output (it is kept as it is) or is not a Claude or Codex agent."""
    argv = [str(a) for a in (argv or [])]
    fmt = stream_format(argv)
    if fmt == "claude":
        if any(a == "--output-format" or a.startswith("--output-format=") for a in argv):
            return argv, None
        return argv + ["--output-format", "stream-json"] + ([] if "--verbose" in argv else ["--verbose"]), "claude"
    if fmt == "codex":
        if any(a in ("--json", "--experimental-json") for a in argv):
            return argv, None
        at = argv.index("exec", _program_at(argv)[0] + 1)
        return argv[:at + 1] + ["--json"] + argv[at + 1:], "codex"
    return argv, None


# ---------------------------------------------------------------------------
# short, redacted targets
# ---------------------------------------------------------------------------

def _lib():
    import factorylib
    return factorylib


def _short(text, limit=TARGET_LIMIT):
    text = _CONTROL_RE.sub(" ", str(text or "")).strip()
    text = _lib().redact_plain(text) or ""
    if len(text) > limit:
        text = "..." + text[-(limit - 3):]
    return text


def _home():
    try:
        return os.path.realpath(os.path.expanduser("~"))
    except OSError:
        return None


def path_target(path, cwd=None):
    """A file path for the record: relative to the agent's copy when inside it, `~/...` under the home folder."""
    text = str(path or "").strip()
    if not text:
        return ""
    if os.path.isabs(text):
        text = os.path.normpath(text)
        bases = []
        if cwd:
            bases = [os.path.normpath(str(cwd)), os.path.realpath(str(cwd))]
        variants = [text, os.path.realpath(text)]
        for base in bases:
            for value in variants:
                if value == base:
                    return "."
                if value.startswith(base.rstrip("/") + "/"):
                    return _short(value[len(base.rstrip("/")) + 1:])
        home = _home()
        for value in variants:
            if home and (value == home or value.startswith(home + "/")):
                return _short("~" + value[len(home):])
        return _short(text)
    return _short(os.path.normpath(text))


def _split(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def command_word(command, depth=0):
    """The first word of a shell command (`cd x && make` gives cd), past a shell's -c wrapper and NAME=value words."""
    words = _split(str(command or "").strip()) if isinstance(command, str) else [str(w) for w in (command or [])]
    while words and "=" in words[0] and not words[0].startswith(("-", "/", ".")):
        words = words[1:]
    if words and os.path.basename(words[0]) == "env":
        words = [w for w in words[1:] if "=" not in w or w.startswith(("-", "/", "."))]
    if not words:
        return ""
    first = os.path.basename(words[0])
    if first in _SHELLS and depth < 3:
        for index, word in enumerate(words[1:], 1):
            if word.startswith("-") and "c" in word.lstrip("-") and index + 1 < len(words):
                return command_word(words[index + 1], depth + 1)
    return _short(re.split(r"[;&|<>()]", first)[0] or first, WORD_LIMIT)


def url_host(url):
    try:
        host = urlsplit(str(url or "")).hostname
    except ValueError:
        host = None
    return _short(host or "", TARGET_LIMIT)


def claude_step(name, data, cwd=None):
    """(tool, target) of one Claude tool use."""
    data = data if isinstance(data, dict) else {}
    name = str(name or "")
    tool = _CLAUDE_TOOLS.get(name, "other")
    if tool in ("read", "edit", "write"):
        return tool, path_target(data.get("file_path") or data.get("notebook_path") or data.get("path"), cwd)
    if name == "Bash":
        return tool, command_word(data.get("command"))
    if tool == "shell":
        return tool, "background command"
    if name == "Glob":
        return tool, _short(data.get("pattern"), TARGET_LIMIT)
    if tool == "search":
        return tool, path_target(data.get("path"), cwd) if data.get("path") else "the copy"
    if name == "WebFetch":
        return tool, url_host(data.get("url"))
    if name == "WebSearch":
        return tool, "web search"
    if name.startswith("mcp__"):
        parts = [p for p in name.split("__")[1:] if p]
        return tool, _short(" ".join(parts), TARGET_LIMIT)
    if name in ("Task", "Agent"):
        return tool, "helper agent"
    if name == "TodoWrite":
        return tool, "to-do list"
    return tool, _short(name, WORD_LIMIT)


def codex_step(item, cwd=None):
    """(tool, target) of one Codex item, or (None, None) for an item that is not a tool use."""
    kind = item.get("type") or item.get("item_type")
    if not isinstance(kind, str) or kind in _CODEX_SKIP:
        return None, None
    if kind == "command_execution":
        return "shell", command_word(item.get("command"))
    if kind == "file_change":
        changes = [c for c in (item.get("changes") or []) if isinstance(c, dict)]
        tool = "write" if changes and all(c.get("kind") == "add" for c in changes) else "edit"
        target = path_target(changes[0].get("path"), cwd) if changes else ""
        if len(changes) > 1:
            target = _short("%s and %d more" % (target, len(changes) - 1))
        return tool, target
    if kind == "mcp_tool_call":
        return "other", _short(" ".join(str(item.get(k)) for k in ("server", "tool") if item.get(k)), TARGET_LIMIT)
    if kind == "web_search":
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        return "fetch", url_host(action.get("url")) if action.get("url") else "web search"
    return "other", _short(kind, WORD_LIMIT)


def denied_target(text, fallback, cwd=None):
    """The path an "Operation not permitted" message names, or the step's own target."""
    for pattern in _DENIED_PATH_RES:
        found = pattern.search(str(text or ""))
        if found:
            return path_target(found.group(1).strip(), cwd)
    return fallback


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
    return ""


# ---------------------------------------------------------------------------
# reading the stream
# ---------------------------------------------------------------------------

class StepReader(object):
    """Reads an agent's output as it streams: records each tool step through `on_step(fields)` and each likely
    sandbox refusal through `on_refusal(fields)`, and (with `translate`) gives back the plain text the agent would
    have printed without the event flags. push(text) and close() return the text to write."""

    def __init__(self, translate=None, cwd=None, on_step=None, on_refusal=None, clock=time.monotonic,
                 on_event=None):
        self.translate = translate
        self.cwd = cwd
        self.on_step = on_step
        self.on_refusal = on_refusal
        self.on_event = on_event
        self.clock = clock
        self.buf = ""
        self.big = None            # [head, tail, size] of a line over LINE_LIMIT
        self.pending = {}          # tool use id -> (tool, target, started)
        self.order = []            # pending ids in the order they started
        self.last_text = None
        self.answered = False
        self.format = None         # what the stream turned out to be: "claude" or "codex"
        self.usage = None          # Factory 5 meter: {"in", "out", ...} tokens the agent's own events reported

    # -- lines -------------------------------------------------------------

    def push(self, text):
        out = []
        self.buf += text
        while True:
            at = self.buf.find("\n")
            if at < 0:
                break
            line, self.buf = self.buf[:at + 1], self.buf[at + 1:]
            out.append(self._whole(line))
        if len(self.buf) > LINE_LIMIT:
            if self.big is None:
                self.big = [self.buf[:EDGE], "", 0]
            self.big[1] = (self.big[1] + self.buf)[-EDGE:]
            self.big[2] += len(self.buf)
            self.buf = ""
        return text if self.translate is None else "".join(out)

    def _whole(self, line):
        if self.big is not None:
            head, tail, size = self.big
            tail = (tail + line)[-EDGE:]
            self.big = None
            self._oversize(head, tail)
            if head.lstrip().startswith("{"):
                return ""
            return "[output line withheld: %d bytes]\n" % (size + len(line))
        return self._line(line)

    def _line(self, line):
        text = line.strip()
        event = None
        if text.startswith("{"):
            try:
                event = json.loads(text)
            except ValueError:
                event = None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            return line
        if self.on_event is not None:
            self.on_event()
        try:
            return self._event(event) or ""
        except Exception:  # an event of a shape not seen before never stops the call
            return ""

    def close(self):
        """Flush what is left: the last partial line, the answer when no end event came, and every tool use that
        never reported an end (written as failed)."""
        out = ""
        if self.buf or self.big is not None:
            rest, self.buf = self.buf, ""
            out += self._whole(rest)
        if self.translate == "codex" and not self.answered and self.last_text:
            self.answered = True
            out += self.last_text.rstrip("\n") + "\n"
        for ident in list(self.order):
            self._end(ident, "failed", "")
        return out if self.translate is not None else ""

    # -- events -------------------------------------------------------------

    def _event(self, event):
        kind = event["type"]
        if kind in ("assistant", "user", "result") or (kind == "system" and self.format != "codex"):
            self.format = self.format or "claude"
            return self._claude(event)
        if kind.startswith(("item.", "thread.", "turn.")) or kind == "error":
            self.format = self.format or "codex"
            return self._codex(event)
        return None

    def _claude(self, event):
        kind = event["type"]
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        if kind == "assistant":
            texts = []
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool_use" and isinstance(item.get("id"), str):
                    tool, target = claude_step(item.get("name"), item.get("input"), self.cwd)
                    self._start(item["id"], tool, target)
                elif item.get("type") == "text" and isinstance(item.get("text"), str):
                    texts.append(item["text"])
            if texts:
                self.last_text = "\n".join(texts)
        elif kind == "user":
            for item in content:
                if isinstance(item, dict) and item.get("type") == "tool_result" \
                        and isinstance(item.get("tool_use_id"), str):
                    failed = item.get("is_error") is True
                    self._end(item["tool_use_id"], "failed" if failed else "ok", _content_text(item.get("content")))
        if kind == "result":
            self._usage_claude(event.get("usage"))
        if kind == "result" and self.translate == "claude":
            self.answered = True
            text = event.get("result")
            if not isinstance(text, str) or not text:
                errors = event.get("errors") if isinstance(event.get("errors"), list) else []
                text = "; ".join(str(e) for e in errors) or (
                    str(event.get("subtype") or "") if event.get("is_error") else "")
            return (text.rstrip("\n") + "\n") if text else None
        return None

    def _codex(self, event):
        kind = event["type"]
        item = event.get("item") if isinstance(event.get("item"), dict) else None
        if kind in ("item.started", "item.completed") and item is not None:
            ident = item.get("id")
            item_kind = item.get("type") or item.get("item_type")
            if item_kind in ("agent_message", "assistant_message"):
                if kind == "item.completed" and isinstance(item.get("text"), str):
                    self.last_text = item["text"]
                return None
            tool, target = codex_step(item, self.cwd)
            if tool is None or not isinstance(ident, str):
                return None
            key = "codex:" + ident
            if kind == "item.started":
                self._start(key, tool, target)
                return None
            if key not in self.pending:
                self._start(key, tool, target)
            status = item.get("status")
            code = item.get("exit_code")
            failed = status in ("failed", "declined", "error") or (
                isinstance(code, int) and not isinstance(code, bool) and code != 0)
            self._end(key, "failed" if failed else "ok", item.get("aggregated_output") or "")
            return None
        if kind == "turn.completed":
            self._usage_codex(event.get("usage"))
        if self.translate != "codex":
            return None
        if kind == "turn.completed" and not self.answered and self.last_text:
            self.answered = True
            return self.last_text.rstrip("\n") + "\n"
        if kind == "turn.failed":
            error = event.get("error") if isinstance(event.get("error"), dict) else {}
            message = error.get("message") or event.get("message")
            return ("ERROR: %s\n" % message) if message else None
        if kind == "error" and event.get("message"):
            return "ERROR: %s\n" % event["message"]
        return None

    # -- usage (Factory 5 meter) ----------------------------------------------

    @staticmethod
    def _count(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    def _add_usage(self, got_in, got_out, extra):
        if got_in is None or got_out is None:
            return
        usage = self.usage or {"in": 0, "out": 0, "source": self.format}
        usage["in"] += got_in
        usage["out"] += got_out
        for key, value in extra.items():
            if value is not None:
                usage[key] = usage.get(key, 0) + value
        self.usage = usage

    def _usage_claude(self, usage):
        """Claude's result event: input (with the cached parts) and output tokens for the whole call."""
        if not isinstance(usage, dict):
            return
        base = self._count(usage.get("input_tokens"))
        made = self._count(usage.get("cache_creation_input_tokens")) or 0
        read = self._count(usage.get("cache_read_input_tokens")) or 0
        out = self._count(usage.get("output_tokens"))
        self._add_usage(None if base is None else base + made + read, out,
                        {"cache_read": read or None, "cache_write": made or None})

    def _usage_codex(self, usage):
        """Codex's turn.completed event: input (cached included) and output tokens of the turn."""
        if not isinstance(usage, dict):
            return
        self._add_usage(self._count(usage.get("input_tokens")), self._count(usage.get("output_tokens")),
                        {"cache_read": self._count(usage.get("cached_input_tokens")) or None})

    def _oversize(self, head, tail):
        """A line too long to parse whole: close the tool uses it names, failed when it says so."""
        both = head + tail
        failed = bool(re.search(r'"is_error"\s*:\s*true', both)) or bool(
            re.search(r'"status"\s*:\s*"(?:failed|declined|error)"', tail)) or bool(
            re.search(r'"exit_code"\s*:\s*-?[1-9]\d*', tail))
        for ident in list(self.order):
            raw = ident[len("codex:"):] if ident.startswith("codex:") else ident
            if '"%s"' % raw in both:
                self._end(ident, "failed" if failed else "ok", tail)

    # -- steps --------------------------------------------------------------

    def _start(self, ident, tool, target):
        if ident in self.pending:
            return
        self.pending[ident] = (tool, target, self.clock())
        self.order.append(ident)

    def _end(self, ident, result, text):
        found = self.pending.pop(ident, None)
        if found is None:
            return
        self.order.remove(ident)
        tool, target, started = found
        if result == "failed" and _DENIED_RE.search(str(text or "")[:EDGE]):
            result = "refused"
            if self.on_refusal is not None:
                self.on_refusal({"what": "sandbox", "target": denied_target(text, target, self.cwd),
                                 "likely": True, "tool": tool})
        if self.on_step is not None:
            self.on_step({"tool": tool, "target": target, "result": result,
                          "duration_s": round(max(0.0, self.clock() - started), 1)})


# ---------------------------------------------------------------------------
# writing the lines
# ---------------------------------------------------------------------------

class Recorder(object):
    """Writes one call's agent_step and refusal lines through Factory's sealed append, at most STEP_LIMIT and
    REFUSAL_LIMIT of them. Safe to call from the output thread and the relay's threads at once."""

    def __init__(self, build_dir, actor, call, append=None, step_limit=STEP_LIMIT, refusal_limit=REFUSAL_LIMIT):
        self.build_dir = build_dir
        self.actor = actor
        self.call = call
        self.append = append
        self.step_limit = step_limit
        self.refusal_limit = refusal_limit
        self.steps = 0
        self.steps_left_out = 0
        self.refusals = 0
        self.refusals_left_out = 0
        self.failures = 0
        self.lock = threading.Lock()

    def _write(self, fields):
        try:
            (self.append or _lib().append)(self.build_dir, fields)
            return True
        except Exception:  # a record problem never stops the agent; the closing line counts what was lost
            self.failures += 1
            return False

    def step(self, fields):
        with self.lock:
            if self.steps >= self.step_limit:
                self.steps_left_out += 1
                return
            line = {"kind": "agent_step", "call": self.call, "actor": self.actor}
            line.update({k: fields.get(k) for k in ("tool", "target", "result", "duration_s")})
            if self._write(line):
                self.steps += 1
            else:
                self.steps_left_out += 1

    def refusal(self, fields):
        with self.lock:
            if self.refusals >= self.refusal_limit:
                self.refusals_left_out += 1
                return
            line = {"kind": "refusal", "actor": self.actor, "call": self.call, "what": fields.get("what"),
                    "target": fields.get("target")}
            if fields.get("likely"):
                line["likely"] = True
            if fields.get("tool"):
                line["tool"] = fields["tool"]
            if fields.get("why"):
                line["why"] = fields["why"]
            if self._write(line):
                self.refusals += 1
            else:
                self.refusals_left_out += 1

    def relay(self, destination, why=None):
        """The agent relay's refusal of one destination (host:port), from the relay's own thread."""
        host, _sep, port = str(destination or "").rpartition(":")
        host = host.strip("[]") or str(destination or "")
        target = _short("%s:%s" % (host, port) if port.isdigit() else host)
        self.refusal({"what": "relay", "target": target, "why": _short(why, 120) if why else None})

    def closing_fields(self):
        """Counts for the call's closing line."""
        out = {"steps_recorded": self.steps}
        if self.steps_left_out:
            out["steps_left_out"] = self.steps_left_out
        if self.refusals:
            out["refusals_recorded"] = self.refusals
        if self.refusals_left_out:
            out["refusals_left_out"] = self.refusals_left_out
        return out


def request_text(text):
    """The owner's request as Factory keeps it: whitespace kept short, secrets and hex words redacted, at most
    REQUEST_LIMIT characters. None when nothing is left."""
    value = _lib().redact_plain(str(text or "").replace("\r\n", "\n").strip())
    value = re.sub(r"[ \t]+", " ", value or "")
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    if len(value) > REQUEST_LIMIT:
        value = value[:REQUEST_LIMIT - 3].rstrip() + "..."
    return value or None


def owner_request_of(lines):
    """The first owner_request text on a list of (sealed) record lines, or None."""
    for line in lines or []:
        if isinstance(line, dict) and line.get("kind") == "owner_request" and isinstance(line.get("text"), str):
            return line["text"]
    return None
