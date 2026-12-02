#!/usr/bin/env python3
"""Factory's design step: a designer before the builder and a design reviewer after the goals pass.

    factory design status [--json] [--build project/id]
    factory design approve <piece> --note "..." [--by owner] [--build project/id]
    factory design fix <piece> [--note "..."] [--by owner] [--build project/id]

It runs for a piece when one of its goals' contracts has subject.kind "web", or says "design": true
("design": false turns it off for that goal).

1. The designer (role "designer") runs once before the piece's first builder round. It gets exactly one
   design reference server (setting design.references_mcp: Screenrove over https by default, free and with no
   account; Mobbin when the owner has a paid plan), through claude's --strict-mcp-config and --mcp-config with
   an allowed-tools list for that one server, no built-in tools, in an empty folder, inside Factory's agent
   sandbox. Its relay (sandbox.AgentProxy) opens tunnels to public hosts only, which the reference server is.
   Factory hands it the piece's goals and the project's existing look (its style files), and it answers with a
   short brief: 3 to 6 real references with links and what to take from each, the layout, type scale, spacing,
   colours, states and what to avoid. A link counts as confirmed only when the server's own tool results, in the
   designer's stream, hold it. Factory writes the brief as DESIGN.md in the piece's copy (never over a file that
   is already there: then DESIGN.factory.md), keeps it in the build folder, records it, and every builder
   prompt of the piece includes it. The brief is never merged into the project and never counts as the piece's
   own change.
2. After the piece's goals pass (its approved verdict is on the record), Factory starts the piece's real app
   from its copy on a private port inside the project sandbox, takes screenshots with headless Playwright
   (setting design.screenshot_cmd) inside a second sandbox that may reach only that port, and hands them with
   the brief to the design reviewer (role "design-reviewer": never the builder's model, another company when
   the settings have one). It answers a fixed checklist. The answer is recorded with the screenshots as a
   finding. It is never a pass or a fail and changes no goal result.
3. Factory never marks the look as passed. A web piece shows "Needs a person to check: the look" until the
   owner approves it (factory design approve, owner only, the same refusals as contract approval). The owner can
   send the findings back to the builder as a new round (factory design fix).

Python 3.9, standard library only. Nothing here deletes a file outside the temporary folders it made.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

DESIGNER = "designer"
REVIEWER = "design-reviewer"
BRIEF_NAME = "DESIGN.md"
BRIEF_SPARE_NAME = "DESIGN.factory.md"
FOLDER = "design"
BRIEF_KIND = "design_brief"
REVIEW_KIND = "design_review"
APPROVAL_KIND = "design_approval"
FIX_KIND = "design_fix"
OWNER = "owner"
NEEDS_PERSON = "Needs a person to check: the look"
APPROVED = "The owner approved the look"
SENT_BACK = "Sent back to the builder: the look"
NOT_YET = "The look is checked once the piece's goals pass"

# The reference servers Factory knows. Each is reached over https only; Factory never starts a local MCP program.
REFERENCE_SERVERS = {
    "screenrove": {"name": "screenrove", "url": "https://screenrove.com/mcp", "type": "http", "paid": False,
                   "site": "screenrove.com",
                   "tools": ["search_screens", "get_screen", "get_screen_image", "get_design", "find_related_screens",
                             "build_recipe", "get_product", "list_products", "list_tags"]},
    "mobbin": {"name": "mobbin", "url": "https://api.mobbin.com/mcp", "type": "http", "paid": True,
               "site": "mobbin.com", "tools": ["search_screens", "search_flows", "search_sections"]},
}
DEFAULT_SCREENSHOT_CMD = ["playwright", "screenshot", "--browser", "chromium", "--viewport-size", "1280,900",
                          "--full-page", "{url}", "{out}"]
DEFAULTS = {"on": True, "references_mcp": "screenrove", "pages": ["/"], "screenshot_cmd": DEFAULT_SCREENSHOT_CMD,
            "designer_timeout_s": 900, "review_timeout_s": 900, "ready_timeout_s": 60, "shot_timeout_s": 120}
MIN_REFERENCES = 3
MAX_REFERENCES = 6
MAX_BRIEF_CHARS = 8000
MAX_LOOK_CHARS = 5000
MAX_PAGES = 6
BRIEF_SECTIONS = ("References", "Layout", "Type scale", "Spacing", "Colours", "States", "Avoid")
STYLE_SUFFIXES = (".css", ".scss", ".sass", ".less")
STYLE_NAMES = ("tailwind.config.js", "tailwind.config.ts", "tailwind.config.cjs", "theme.json", "tokens.json",
               "design-tokens.json")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "coverage"}
# Claude flags a design launch drops: they could open files, commands or other tools, or more servers.
_DROP_ONE = ("--tools", "--allowedtools", "--allowed-tools", "--disallowedtools", "--disallowed-tools",
             "--permission-mode", "--add-dir", "--mcp-config", "--settings", "--agents", "--plugin-dir",
             "--output-format")
_DROP_FLAG = ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--verbose",
              "--strict-mcp-config")
CHECKLIST = (
    ("hierarchy", "Hierarchy: is it clear what matters most on each page, and is there one clear main action?"),
    ("spacing", "Spacing and alignment: do the edges line up, and is the spacing even and from one scale?"),
    ("type", "Type scale: are there a few clear text sizes and weights, used the same way everywhere?"),
    ("colour", "Colour: is colour used only for meaning (status, the main action, links), not for decoration?"),
    ("states", "Empty, error and loading states: are they shown and designed, or missing? Say which pages show them."),
    ("ai_signs", "Signs of an AI-made screen: glows, gradients, glass panels, everything in rounded pills, too many "
                 "cards, generic hero copy. Name each one you see and where."),
)
NOT_SHOWN = "not shown in the screenshots"


class Problem(Exception):
    def __init__(self, message, code=lib.EXIT.USAGE):
        Exception.__init__(self, message)
        self.code = code


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def settings(cfg):
    """The design settings with the defaults filled in."""
    raw = cfg.get("design") if isinstance(cfg, dict) and isinstance(cfg.get("design"), dict) else {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in raw.items() if v is not None})
    return out


def settings_problems(cfg):
    """Plain problems with the design settings (empty when they are fine)."""
    raw = cfg.get("design") if isinstance(cfg, dict) else None
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ['"design" must be an object']
    out = []
    try:
        references_server(cfg)
    except Problem as exc:
        out.append(str(exc))
    cmd = settings(cfg).get("screenshot_cmd")
    if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)
            and any("{url}" in x for x in cmd) and any("{out}" in x for x in cmd)):
        out.append('"design.screenshot_cmd" must be a list of words holding {url} and {out}')
    pages = settings(cfg).get("pages")
    if not (isinstance(pages, list) and pages and all(_page_ok(p) for p in pages)):
        out.append('"design.pages" must list page paths that start with /')
    if not isinstance(settings(cfg).get("on"), bool):
        out.append('"design.on" must be true or false')
    return out


def references_server(cfg):
    """{"name", "url", "type", "tools", "paid", "site"} of the one reference server the designer gets.

    design.references_mcp is "screenrove" (the default), "mobbin", or {"name", "url", "tools"} for another server
    reached over https. Never a local program: an MCP server Factory would start is refused."""
    value = settings(cfg).get("references_mcp")
    if isinstance(value, str):
        found = REFERENCE_SERVERS.get(value.strip().lower())
        if not found:
            raise Problem('"design.references_mcp" names %s; use "screenrove", "mobbin", or an object with name, '
                          'url and tools' % json.dumps(value))
        return dict(found, tools=list(found["tools"]))
    if isinstance(value, dict):
        name, url, tools = value.get("name"), value.get("url"), value.get("tools")
        if value.get("command") is not None or value.get("type") not in (None, "http", "streamable-http"):
            raise Problem('"design.references_mcp" must be a server reached over https, never a program Factory '
                          'starts')
        if not (isinstance(name, str) and re.match(r"^[a-z][a-z0-9_-]{0,30}$", name)):
            raise Problem('"design.references_mcp.name" must be a short lower-case name')
        if not (isinstance(url, str) and url.startswith("https://") and " " not in url):
            raise Problem('"design.references_mcp.url" must be an https address')
        if not (isinstance(tools, list) and tools and all(isinstance(t, str) and re.match(r"^[A-Za-z0-9_-]+$", t)
                                                         for t in tools)):
            raise Problem('"design.references_mcp.tools" must list the server\'s tool names the designer may use')
        site = re.sub(r"^https://([^/:]+).*$", r"\1", url)
        return {"name": name, "url": url, "type": "http", "tools": list(tools), "paid": bool(value.get("paid")),
                "site": site}
    raise Problem('"design.references_mcp" must be "screenrove", "mobbin" or an object')


def mcp_config(server):
    """The per-call MCP setting (JSON text) holding only the reference server. Nothing is installed."""
    return json.dumps({"mcpServers": {server["name"]: {"type": "http", "url": server["url"]}}},
                      sort_keys=True, separators=(",", ":"))


def allowed_tools(server):
    """The allowed-tools list for that one server: mcp__<server>__<tool> for each tool it may use."""
    return ["mcp__%s__%s" % (server["name"], tool) for tool in server["tools"]]


def _strip(cmd):
    out, skip = [], False
    for part in cmd:
        text = str(part)
        low = text.lower()
        if skip:
            if text.startswith("-"):
                skip = False
            else:
                continue
        name = low.split("=", 1)[0]
        if name in _DROP_ONE:
            skip = "=" not in text
            continue
        if low in _DROP_FLAG:
            continue
        out.append(part)
    return out


def designer_argv(cmd, server):
    """A Claude designer launch: no built-in tools, only the one reference server and its listed tools."""
    return _strip(cmd) + ["--tools", "", "--strict-mcp-config", "--mcp-config", mcp_config(server),
                          "--allowedTools", ",".join(allowed_tools(server)),
                          "--output-format", "stream-json", "--verbose"]


def reviewer_cmd_key(runner_name):
    return "text_only_cmd" if runner_name == "codex" else "cmd"


def reviewer_argv(cmd, runner_name, images, is_claude):
    """The design reviewer: it sees the screenshots and nothing else. Claude: only its Read tool, in the folder
    that holds the screenshots and the brief, no MCP server. Codex: its read-only command with the screenshots
    attached (-i). Any other runner cannot see images, so it is refused."""
    images = [str(p) for p in images]
    if is_claude:
        return _strip(cmd) + ["--tools", "Read", "--allowedTools", "Read", "--strict-mcp-config"]
    if runner_name == "codex":
        cmd = [str(x) for x in cmd]
        tail = []
        if cmd and cmd[-1] == "-":
            cmd, tail = cmd[:-1], ["-"]
        attach = []
        for path in images:
            attach += ["-i", path]
        return cmd + attach + tail
    raise Problem("the design reviewer must run on claude or codex, which can look at screenshots (runner %s "
                  "cannot)" % runner_name)


# ---------------------------------------------------------------------------
# which pieces get the design step
# ---------------------------------------------------------------------------

def is_design_contract(contract):
    if not isinstance(contract, dict):
        return False
    if contract.get("design") is False:
        return False
    if contract.get("design") is True:
        return True
    subject = contract.get("subject") if isinstance(contract.get("subject"), dict) else {}
    return subject.get("kind") == "web"


def design_contracts(goals, contracts):
    """The contracts of these goals that get the design step."""
    wanted = set(goals or [])
    return [c for c in contracts or [] if isinstance(c, dict) and c.get("goal") in wanted and is_design_contract(c)]


def contract_problems(contract):
    """Plain problems with a contract's design fields (contracts.check_one adds them)."""
    out = []
    if "design" in contract and not isinstance(contract.get("design"), bool):
        out.append('"design" must be true or false')
    pages = contract.get("design_pages")
    if pages is not None and not (isinstance(pages, list) and pages and all(_page_ok(p) for p in pages)):
        out.append('"design_pages" must list page paths that start with /, for example ["/", "/settings"]')
    return out


def _page_ok(page):
    return isinstance(page, str) and page.startswith("/") and not page.startswith("//") and " " not in page \
        and len(page) <= 200


def pages_of(contracts, cfg):
    found = []
    for item in contracts:
        for page in item.get("design_pages") or []:
            if _page_ok(page) and page not in found:
                found.append(page)
    if not found:
        found = [p for p in settings(cfg).get("pages") or ["/"] if _page_ok(p)] or ["/"]
    return found[:MAX_PAGES]


# ---------------------------------------------------------------------------
# the designer
# ---------------------------------------------------------------------------

def existing_look(copy, limit=MAX_LOOK_CHARS):
    """The project's existing look, read from its style files in the copy (never node_modules and the like)."""
    copy = Path(copy)
    found = []
    for root, dirs, files in os.walk(str(copy)):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if name.endswith(STYLE_SUFFIXES) or name in STYLE_NAMES:
                found.append(Path(root) / name)
        if len(found) > 40:
            break
    parts, used = [], 0
    for path in found:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(path.relative_to(copy))
        chunk = "--- %s ---\n%s\n" % (rel, text.strip())
        if used + len(chunk) > limit:
            chunk = chunk[:max(0, limit - used)]
        parts.append(chunk)
        used += len(chunk)
        if used >= limit:
            break
    return "".join(parts).strip()


DESIGNER_ASK = """You are the designer for one piece of a software build. Before anyone builds it, you write a short
design brief so the screens do not look generic or AI-made. You have exactly one tool server: a library of real
product screens ({server}). Use it; do not invent references.

How to work:
1. Search the library for screens that solve the same problem as this piece (search by screen type and by the
   names of well-designed products in the same field). Search with general words only, for example "settings page",
   "empty task list" or a product name. Never send this project's own names, text or data to the library.
2. Look at your best 3 to 6 picks with the image tool, and read each product's measured design guide when the
   library has one (fonts, sizes, colours, corners, spacing). The measured guides are the most useful part.
3. Write the brief. Use the project's existing look where one is given below: keep its colours and type unless
   they cause one of the problems you are told to avoid, and say so when you change something.

Answer with the brief only, in this exact shape (plain words, no em dashes):

# Design brief: <piece name>
## References
1. <Product, screen>: <full link from the library>
   Take: <the ideas taken from it>
(3 to 6 references, each with its full link exactly as the library gave it)
## Layout
## Type scale
## Spacing
## Colours
## States
(empty, loading and error states: what each shows)
## Avoid
(name the signs of AI-made screens to stay away from: glows, gradients, glass panels, everything in rounded pills,
too many cards, generic hero copy, and anything else you saw in weak references)
"""


def designer_prompt(name, purpose, criteria, look, server):
    lines = [DESIGNER_ASK.format(server=server["name"]).rstrip(), "", "The piece: %s" % name]
    if purpose:
        lines.append("What it is for: %s" % str(purpose)[:400])
    lines.append("What it must do (its goals):")
    for cid, text in sorted((criteria or {}).items()):
        lines.append("- %s" % str(text)[:300])
    lines.append("")
    if look:
        lines += ["The project's existing look (its style files, as they are now):", "", look, ""]
    else:
        lines += ["The project has no style files yet, so there is no existing look to keep.", ""]
    return "\n".join(lines) + "\n"


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    out.append(item["text"])
                elif "content" in item:
                    out.append(_content_text(item.get("content")))
            elif isinstance(item, str):
                out.append(item)
        return "\n".join(out)
    if isinstance(content, dict):
        return _content_text(content.get("content") or content.get("text"))
    return ""


def parse_stream(raw, server_name):
    """{"kind": "claude" or None, "answer", "calls": [{"tool", "input"}], "results": text of the server's tool
    results, "other_tools": [names]} from a Claude stream-json output."""
    out = {"kind": None, "answer": None, "calls": [], "results": "", "other_tools": []}
    prefix = "mcp__%s__" % server_name
    ids = {}
    results = []
    for text in (raw or "").splitlines():
        text = text.strip()
        if not text.startswith("{"):
            continue
        try:
            item = json.loads(text)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        out["kind"] = "claude"
        kind = item.get("type")
        message = item.get("message") if isinstance(item.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        if kind == "assistant":
            for part in content:
                if isinstance(part, dict) and part.get("type") == "tool_use":
                    name = str(part.get("name") or "")
                    ids[part.get("id")] = name
                    if name.startswith(prefix):
                        out["calls"].append({"tool": name[len(prefix):], "input": part.get("input")})
                    elif name not in out["other_tools"]:
                        out["other_tools"].append(name)
        elif kind == "user":
            for part in content:
                if isinstance(part, dict) and part.get("type") == "tool_result" and not part.get("is_error"):
                    if str(ids.get(part.get("tool_use_id")) or "").startswith(prefix):
                        results.append(_content_text(part.get("content")))
        elif kind == "result" and isinstance(item.get("result"), str):
            out["answer"] = item["result"]
    out["results"] = "\n".join(results)
    return out


LINK_RE = re.compile(r"https?://[^\s<>()\[\]\"'`]+")


def _links(text):
    found = []
    for match in LINK_RE.findall(text or ""):
        url = match.rstrip(".,;:")
        if url not in found:
            found.append(url)
    return found


def _section(text, title):
    match = re.search(r"(?im)^##\s*%s\b[^\n]*\n(.*?)(?=^##\s|\Z)" % re.escape(title), text or "", re.S)
    return match.group(1).strip() if match else None


def read_brief(text, trace, server):
    """{"brief", "references", "confirmed", "not_confirmed", "problems"} for the designer's answer."""
    text = (text or "").strip()
    start = text.find("# Design brief")
    if start > 0:
        text = text[start:]
    problems = []
    if not text.startswith("# Design brief"):
        problems.append("the answer does not start with the brief's title")
    for title in BRIEF_SECTIONS:
        if not _section(text, title):
            problems.append("the brief has no %s section" % title)
    refs = _links(_section(text, "References") or "")
    if not MIN_REFERENCES <= len(refs) <= MAX_REFERENCES:
        problems.append("the brief names %d references with links; it must name %d to %d"
                        % (len(refs), MIN_REFERENCES, MAX_REFERENCES))
    seen = (trace or {}).get("results") or ""
    confirmed = [u for u in refs if u in seen]
    not_confirmed = [u for u in refs if u not in confirmed]
    if trace and trace.get("kind") and len(confirmed) < MIN_REFERENCES:
        problems.append("only %d of its references appear in what the %s server returned"
                        % (len(confirmed), server["name"]))
    long_dash = chr(0x2014)  # the owner's writing rule: no em dashes
    if long_dash in text:
        text = text.replace(long_dash, ",")
    if len(text) > MAX_BRIEF_CHARS:
        text = text[:MAX_BRIEF_CHARS].rstrip() + "\n\n(The brief was cut at %d characters.)" % MAX_BRIEF_CHARS
    return {"brief": text, "references": refs, "confirmed": confirmed, "not_confirmed": not_confirmed,
            "problems": problems}


def brief_file_name(copy):
    """DESIGN.md in the copy, or DESIGN.factory.md when the project already has a DESIGN.md (never overwritten)."""
    copy = Path(copy)
    if not os.path.lexists(str(copy / BRIEF_NAME)):
        return BRIEF_NAME
    return BRIEF_SPARE_NAME


def builder_lines(brief):
    """The lines every builder prompt of a design piece carries."""
    if not brief:
        return []
    return ["", "Design brief (Factory's designer wrote it from real references; it is also in %s in your copy, "
                "which is Factory's file: do not edit it). Build the look it describes, and keep every goal working:"
            % BRIEF_NAME, "", brief.strip(), ""]


def _sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def _folder(build_dir, piece):
    path = Path(build_dir) / FOLDER / re.sub(r"[^A-Za-z0-9._-]+", "-", str(piece))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _next(folder, stem, suffix):
    number = 1
    while (folder / ("%s-%d%s" % (stem, number, suffix))).exists():
        number += 1
    return number


def _launch(ctx, role, prompt_path, call, mode, timeout, images=None):
    """One `factory run --role <role> --design <mode>` launch: (exit code, stdout, stderr)."""
    argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "run", "--role", role, "--design", mode,
            "--call", call, "--node", str(ctx["piece"]), "--label", "Design" if mode == "references" else
            "Design review", "--input", str(prompt_path), "--build", ctx["build_name"],
            "--timeout", str(max(1, int(timeout)))]
    if images:
        argv += ["--images", str(images)]
    env = dict(os.environ)
    home = _factory_home_of(ctx["build_dir"])
    if home:
        env["FACTORY_HOME"] = home
    env["FACTORY_BUILD"] = ctx["build_name"]
    env["FACTORY_STARTED_BY"] = ctx.get("started_by") or "drive"
    env.pop("FACTORY_ROUND", None)
    try:
        done = subprocess.run(argv, cwd=str(ctx.get("settings_dir") or os.getcwd()), env=env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=timeout + 120)
    except subprocess.TimeoutExpired:
        return lib.EXIT.TIMEOUT, "", "it did not finish in time"
    except OSError as exc:
        return lib.EXIT.NOT_FOUND, "", "it could not be started (%s)" % exc
    return done.returncode, done.stdout or "", done.stderr or ""


def _factory_home_of(build_dir):
    path = Path(build_dir).resolve()
    if path.parent.parent.name == "runs":
        return str(path.parent.parent.parent)
    return None


def _record(build_dir, fields):
    try:
        lib.append(build_dir, fields)
        return True
    except (OSError, lib.FactoryError):
        return False


def latest(lines, kind, piece):
    found = None
    for line in lines:
        if line.get("kind") == kind and line.get("node") == piece:
            found = line
    return found


def stored_brief(build_dir, piece):
    """The brief text of the piece's latest finished design_brief line, while its file matches the record."""
    line = latest(lib._trusted_lines(build_dir), BRIEF_KIND, piece)
    if not line or line.get("result") not in ("done", "incomplete") or not line.get("file"):
        return None
    try:
        data = (Path(build_dir) / line["file"]).read_bytes()
    except OSError:
        return None
    if _sha(data) != line.get("sha256"):
        return None
    return data.decode("utf-8", "replace")


def place_brief(copy, brief):
    """Write the brief into the piece's copy (never over another file). The name it used."""
    name = brief_file_name(copy)
    path = Path(copy) / name
    if os.path.lexists(str(path)):
        try:
            if path.read_text(encoding="utf-8") == brief:
                return name
        except OSError:
            pass
        return None
    with open(str(path), "x", encoding="utf-8") as handle:
        handle.write(brief.rstrip() + "\n")
    return name


def make_brief(ctx):
    """Run the designer for one piece (once; a later round reuses the brief). Returns {"result", "brief",
    "copy_file", "message"}. result: done, incomplete, failed, skipped, reused."""
    build_dir = Path(ctx["build_dir"])
    cfg = ctx.get("cfg") or {}
    piece = ctx["piece"]
    copy = ctx.get("copy")
    earlier = stored_brief(build_dir, piece)
    if earlier:
        name = place_brief(copy, earlier) if copy else None
        return {"result": "reused", "brief": earlier, "copy_file": name, "message": "the earlier brief"}
    base = {"kind": BRIEF_KIND, "node": piece, "start": lib.now()}
    try:
        server = references_server(cfg)
    except Problem as exc:
        _record(build_dir, dict(base, result="skipped", note=str(exc)))
        return {"result": "skipped", "brief": None, "copy_file": None, "message": str(exc)}
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    if not isinstance(roles.get(DESIGNER), dict):
        note = "the settings have no designer role, so no design brief was written"
        _record(build_dir, dict(base, result="skipped", server=server["name"], note=note))
        return {"result": "skipped", "brief": None, "copy_file": None, "message": note}
    look = existing_look(copy) if copy else ""
    prompt = designer_prompt(ctx.get("plain_name") or piece, ctx.get("purpose"), ctx.get("criteria"), look, server)
    found = list(lib.scan_text(prompt, cfg.get("private_patterns_file")))
    if found:
        note = "the designer was not started: the privacy scan found %s in what it would be sent" % ", ".join(
            sorted(set(found)))
        _record(build_dir, dict(base, result="skipped", server=server["name"], note=note))
        return {"result": "skipped", "brief": None, "copy_file": None, "message": note}
    folder = _folder(build_dir, piece)
    number = _next(folder, "brief", ".md")
    prompt_path = folder / ("designer-prompt-%d.md" % number)
    with open(str(prompt_path), "x", encoding="utf-8") as handle:
        handle.write(prompt)
    call = "%s.%s.%d" % (piece, DESIGNER, number)
    timeout = settings(cfg).get("designer_timeout_s") or DEFAULTS["designer_timeout_s"]
    started = time.monotonic()
    code, out, err = _launch(ctx, DESIGNER, prompt_path, call, "references", timeout)
    trace = parse_stream(out, server["name"])
    answer = trace["answer"] if trace["answer"] is not None else out
    read = read_brief(answer, trace, server)
    seconds = round(time.monotonic() - started, 1)
    if code != 0:
        result = "failed"
        note = "the designer did not finish (exit %s): %s" % (code, lib.redact((err or out or "").strip())[-300:])
    elif read["problems"]:
        result = "incomplete" if read["confirmed"] else "failed"
        note = "the brief is not whole: %s" % "; ".join(read["problems"])
    else:
        result, note = "done", "a brief with %d references, %d confirmed by the server's own results" % (
            len(read["references"]), len(read["confirmed"]))
    rel = None
    sha = None
    name = None
    if result in ("done", "incomplete"):
        path = folder / ("brief-%d.md" % number)
        data = read["brief"].rstrip() + "\n"
        with open(str(path), "x", encoding="utf-8") as handle:
            handle.write(data)
        rel = "%s/%s/%s" % (FOLDER, folder.name, path.name)
        sha = _sha(data)
        name = place_brief(copy, data) if copy else None
    queries = [{"tool": c["tool"], "input": lib.redact(json.dumps(c["input"], sort_keys=True))[:300]}
               for c in trace["calls"]][:40]
    _record(build_dir, dict(base, result=result, call=call, server=server["name"], server_url=server["url"],
                            references=read["references"], confirmed=read["confirmed"],
                            not_confirmed=read["not_confirmed"], queries=queries,
                            other_tools=trace["other_tools"], file=rel, sha256=sha, copy_file=name,
                            seconds=seconds, end=lib.now(), note=note))
    brief = read["brief"].rstrip() + "\n" if result in ("done", "incomplete") else None
    return {"result": result, "brief": brief, "copy_file": name, "message": note, "trace": trace}


# ---------------------------------------------------------------------------
# screenshots of the real app, on a private port, inside the sandbox
# ---------------------------------------------------------------------------

def _sandbox():
    import sandbox
    return sandbox


def private_port():
    """A free port on 127.0.0.1 that is never Factory's own (4242, 7878) nor a builder's private port."""
    return _sandbox().free_ports(1)[0]


def _subst(value, values):
    text = str(value)
    for key, val in values.items():
        text = text.replace("${%s}" % key, val).replace("$%s" % key, val).replace("{%s}" % key, val)
    return text


def _start_argv(subject, copy, port):
    cmd = subject.get("start_cmd") if isinstance(subject, dict) else None
    if cmd:
        if isinstance(cmd, str):
            return ["/bin/sh", "-c", cmd]
        return [str(x) for x in cmd]
    # no start command: the piece is plain files, served as they are
    return [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(copy)]


def _ready_url(subject, port):
    ready = subject.get("ready") if isinstance(subject, dict) and isinstance(subject.get("ready"), dict) else {}
    url = ready.get("url")
    if isinstance(url, str) and url:
        return _subst(url, {"FACTORY_PORT": str(port)})
    return "http://127.0.0.1:%d/" % port


def _wait_ready(url, proc, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return "the app stopped before it was ready (exit %s)" % proc.returncode
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url, timeout=2) as answer:
                answer.read(1)
            return None
        except urllib.error.HTTPError:
            return None  # it answers; the screenshots show what it shows
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    return "the app was not ready within %d seconds" % timeout


def _stop(proc):
    """Stop only what Factory started here: the app's own process group, by its process id."""
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _slug(page, index):
    text = re.sub(r"[^A-Za-z0-9]+", "-", page.strip("/")).strip("-")[:40] or "home"
    return "%02d-%s.png" % (index + 1, text)


def shot_env(home, tmp, extra=None):
    """The short environment of the app and of the screenshot program (never the owner's whole one)."""
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME", "TZ")
           if k in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env.update({"HOME": str(home), "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp),
                "PYTHONDONTWRITEBYTECODE": "1"})
    browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.join(
        os.path.expanduser("~"), "Library", "Caches", "ms-playwright")
    env["PLAYWRIGHT_BROWSERS_PATH"] = browsers
    env.update(extra or {})
    return env


def take_screenshots(cfg, build_dir, copy, subject, pages, out_dir, port=None):
    """Start the piece's real app from its copy on a private port inside the project sandbox, take one headless
    screenshot per page inside a second sandbox that may reach only that port, stop the app by its process
    group. {"port", "shots": [{"page", "file", "sha256"}], "problems", "sandboxed"}."""
    sandbox = _sandbox()
    work = Path(tempfile.mkdtemp(prefix="factory-design-shots-"))
    port = port or private_port()
    problems, shots = [], []
    boxes = []
    proc = None
    try:
        folders = {name: work / name for name in ("app-home", "app-tmp", "data", "shot-home", "shot-tmp", "shots")}
        for path in folders.values():
            path.mkdir()
        app_box = sandbox.for_project(cfg, build_dir, [str(folders["app-home"]), str(folders["app-tmp"]),
                                                       str(folders["data"])], what="the app for the design review",
                                      listen=[port], work=[str(copy)])
        if app_box is not None:
            boxes.append(app_box)
        env = shot_env(folders["app-home"], folders["app-tmp"],
                       {"FACTORY_PORT": str(port), "PORT": str(port), "FACTORY_DATA": str(folders["data"])})
        argv = [_subst(x, {"FACTORY_PORT": str(port)}) for x in _start_argv(subject, copy, port)]
        log = open(str(work / "app.log"), "wb")
        try:
            proc = subprocess.Popen(app_box.wrap(argv) if app_box else argv, cwd=str(copy), env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        finally:
            log.close()
        timeout = settings(cfg).get("ready_timeout_s") or DEFAULTS["ready_timeout_s"]
        why = _wait_ready(_ready_url(subject, port), proc, timeout)
        if why:
            problems.append(why)
            return {"port": port, "shots": shots, "problems": problems, "sandboxed": bool(boxes)}
        shot_box = sandbox.for_project(cfg, build_dir, [str(folders["shot-home"]), str(folders["shot-tmp"]),
                                                        str(folders["shots"])],
                                       what="the screenshots for the design review", reach=[port], work=[])
        if shot_box is not None:
            boxes.append(shot_box)
        cmd = settings(cfg).get("screenshot_cmd") or DEFAULT_SCREENSHOT_CMD
        limit = settings(cfg).get("shot_timeout_s") or DEFAULTS["shot_timeout_s"]
        for index, page in enumerate(pages):
            name = _slug(page, index)
            target = folders["shots"] / name
            url = "http://127.0.0.1:%d%s" % (port, page)
            words = [_subst(x, {"url": url, "out": str(target)}) for x in cmd]
            try:
                done = subprocess.run(shot_box.wrap(words) if shot_box else words, cwd=str(folders["shot-tmp"]),
                                      env=shot_env(folders["shot-home"], folders["shot-tmp"]), capture_output=True,
                                      text=True, timeout=limit, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                problems.append("the screenshot of %s took longer than %d seconds" % (page, limit))
                continue
            except OSError as exc:
                problems.append("the screenshot program could not start (%s)" % exc)
                break
            if done.returncode != 0 or not target.is_file():
                problems.append("the screenshot of %s failed (exit %s): %s" % (
                    page, done.returncode, lib.redact((done.stderr or done.stdout or "").strip())[-200:]))
                continue
            data = target.read_bytes()
            keep = Path(out_dir) / name
            with open(str(keep), "xb") as handle:
                handle.write(data)
            shots.append({"page": page, "file": str(keep), "sha256": _sha(data), "url": url})
        return {"port": port, "shots": shots, "problems": problems, "sandboxed": bool(boxes)}
    except _sandbox().SandboxError as exc:
        problems.append(str(exc))
        return {"port": port, "shots": shots, "problems": problems, "sandboxed": True}
    finally:
        _stop(proc)
        for box in boxes:
            box.close()
        shutil.rmtree(str(work), ignore_errors=True)


# ---------------------------------------------------------------------------
# the design reviewer
# ---------------------------------------------------------------------------

REVIEW_ASK = """You review the look of a web app for a software build. Its goals already passed Factory's own checks;
you judge only the look. Below are the design brief the builder was given and the screenshots Factory took of the
real running app (headless, 1280 wide). Look at every screenshot.

Answer each item of this fixed checklist in one or two plain sentences, naming the page and the place you mean:
{items}

Do not say pass or fail and do not give a score: a person decides. Also say where the app does not follow the brief.
Reply with one JSON object only:
{{"answers": {{"hierarchy": "...", "spacing": "...", "type": "...", "colour": "...", "states": "...",
"ai_signs": "..."}}, "brief_followed": "...", "fix_first": ["the most important change", "..."]}}
When something cannot be seen in the screenshots, answer "{not_shown}".
"""


def reviewer_prompt(brief, shots):
    items = "\n".join("%d. %s" % (i + 1, text) for i, (_key, text) in enumerate(CHECKLIST))
    lines = [REVIEW_ASK.format(items=items, not_shown=NOT_SHOWN).rstrip(), ""]
    lines.append("The screenshots are attached when your tool attaches images, and they are also the image files in "
                 "your folder (open each one with your file reading tool if it is not attached). In this order:")
    for shot in shots:
        lines.append("- %s: the page %s" % (os.path.basename(shot["file"]), shot["page"]))
    lines += ["", "The design brief the builder was given:", "", (brief or "(there was no brief)").strip(), ""]
    return "\n".join(lines) + "\n"


PLACEHOLDERS = ("...", "", "the most important change")


def _is_template(value):
    """True for the example object the reviewer's prompt shows (some tools print the prompt before the answer)."""
    answers = value.get("answers") if isinstance(value.get("answers"), dict) else {}
    return all(str(v).strip() in PLACEHOLDERS for v in answers.values())


def _json_object(text):
    """The last JSON object in `text` that holds the reviewer's own answers (never the prompt's template)."""
    text = text or ""
    found = None
    start = text.find("{")
    while start != -1:
        depth, end = 0, None
        in_string = escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        value = None
        if end is not None:
            try:
                value = json.loads(text[start:end + 1])
            except ValueError:
                value = None
        if isinstance(value, dict) and isinstance(value.get("answers"), dict) and not _is_template(value):
            found = value
            start = text.find("{", end + 1)
        else:
            start = text.find("{", start + 1)
    return found


def _answer_of(raw):
    """The reviewer's own words from claude's or codex's output (the last JSON object with answers)."""
    found = None
    for text in (raw or "").splitlines():
        text = text.strip()
        if text.startswith("{"):
            try:
                item = json.loads(text)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("type") == "result" and isinstance(item.get("result"), str):
                found = item["result"]
    return found if found is not None else raw


def read_review(text):
    """{"readable", "answers": [{"item", "question", "answer"}], "brief_followed", "fix_first"}. Never a verdict."""
    value = _json_object(text)
    out = {"readable": value is not None, "answers": [], "brief_followed": None, "fix_first": []}
    given = (value or {}).get("answers") or {}
    for key, question in CHECKLIST:
        answer = given.get(key)
        out["answers"].append({"item": key, "question": question,
                               "answer": " ".join(str(answer).split())[:600] if answer else NOT_SHOWN
                               if value is not None else None})
    if value is not None:
        out["brief_followed"] = " ".join(str(value.get("brief_followed") or "").split())[:600] or None
        fix = value.get("fix_first") if isinstance(value.get("fix_first"), list) else []
        out["fix_first"] = [" ".join(str(x).split())[:300] for x in fix[:6] if x]
    else:
        out["raw"] = lib.redact((text or "").strip())[-2000:]
    return out


def model_of(cfg, role):
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    entry = roles.get(role) if isinstance(roles.get(role), dict) else {}
    name = entry.get("model")
    company = None
    for item in cfg.get("models") or []:
        if isinstance(item, dict) and item.get("name") == name:
            company = item.get("company")
    return name, company


def reviewer_problem(cfg):
    """None, or why the design reviewer cannot run: it must not be the builder's model."""
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    if not isinstance(roles.get(REVIEWER), dict):
        return "the settings have no design-reviewer role"
    mine, _company = model_of(cfg, REVIEWER)
    builder, _builder_company = model_of(cfg, "maker")
    if not mine:
        return "the design-reviewer role names no model"
    if mine == builder:
        return "the design reviewer uses the builder's own model (%s); give it another one" % mine
    return None


def other_company_note(cfg):
    """A note when the reviewer is from the builder's company although the settings list another company."""
    _mine, company = model_of(cfg, REVIEWER)
    _builder, builder_company = model_of(cfg, "maker")
    if not company or not builder_company or company != builder_company:
        return None
    others = sorted({m.get("company") for m in cfg.get("models") or [] if isinstance(m, dict)
                     and m.get("company") and m.get("company") != builder_company
                     and not m.get("free") and not m.get("keeps_data")})
    if others:
        return ("the design reviewer is from the builder's company (%s), although the settings list a model from %s"
                % (company, ", ".join(others)))
    return "the design reviewer is from the builder's company (%s); the settings list no other" % company


def run_review(ctx):
    """After the piece's goals passed: screenshots of the real app, then the design reviewer. Records one
    design_review line (a finding, never a verdict) and returns it."""
    build_dir = Path(ctx["build_dir"])
    cfg = ctx.get("cfg") or {}
    piece = ctx["piece"]
    base = {"kind": REVIEW_KIND, "node": piece, "round": ctx.get("round"), "start": lib.now(),
            "verdict": None, "note_to_owner": NEEDS_PERSON}
    folder = _folder(build_dir, piece)
    number = _next(folder, "review", ".md")
    shots_dir = folder / ("review-%d-shots" % number)
    shots_dir.mkdir()
    pages = pages_of(ctx.get("contracts") or [], cfg)
    subject = {}
    for item in ctx.get("contracts") or []:
        if isinstance(item.get("subject"), dict) and item["subject"].get("start_cmd"):
            subject = item["subject"]
            break
    taken = take_screenshots(cfg, build_dir, ctx["copy"], subject, pages, shots_dir)
    shots = [{"page": s["page"], "file": "%s/%s/%s/%s" % (FOLDER, folder.name, shots_dir.name,
                                                            os.path.basename(s["file"])),
              "sha256": s["sha256"]} for s in taken["shots"]]
    base.update({"port": taken["port"], "pages": pages, "shots": shots, "sandboxed": taken["sandboxed"]})
    if not taken["shots"]:
        note = "no screenshot could be taken: %s" % "; ".join(taken["problems"] or ["nothing was shown"])
        line = dict(base, result="no_screenshots", note=note, end=lib.now())
        _record(build_dir, line)
        return line
    problem = reviewer_problem(cfg)
    if problem:
        line = dict(base, result="skipped", note="the screenshots were taken, but %s" % problem, end=lib.now())
        _record(build_dir, line)
        return line
    brief = stored_brief(build_dir, piece)
    model, company = model_of(cfg, REVIEWER)
    looking = Path(tempfile.mkdtemp(prefix="factory-design-review-"))
    try:
        copies = []
        for shot in taken["shots"]:
            target = looking / os.path.basename(shot["file"])
            shutil.copyfile(shot["file"], str(target))
            copies.append({"page": shot["page"], "file": str(target)})
        prompt = reviewer_prompt(brief, copies)
        prompt_path = folder / ("reviewer-prompt-%d.md" % number)
        with open(str(prompt_path), "x", encoding="utf-8") as handle:
            handle.write(prompt)
        call = "%s.%s.%d" % (piece, REVIEWER, number)
        timeout = settings(cfg).get("review_timeout_s") or DEFAULTS["review_timeout_s"]
        code, out, err = _launch(ctx, REVIEWER, prompt_path, call, "review", timeout, images=looking)
    finally:
        shutil.rmtree(str(looking), ignore_errors=True)
    read = read_review(_answer_of(out))
    builder, builder_company = model_of(cfg, "maker")
    notes = [n for n in (other_company_note(cfg),) if n]
    if code != 0:
        notes.insert(0, "the design reviewer did not finish (exit %s): %s" % (
            code, lib.redact((err or out or "").strip())[-300:]))
    elif not read["readable"]:
        notes.insert(0, "the design reviewer's answer was not in the asked shape; its words are kept as they are")
    path = folder / ("review-%d.md" % number)
    with open(str(path), "x", encoding="utf-8") as handle:
        handle.write(review_text(piece, number, model, company, builder, read, shots, notes))
    rel = "%s/%s/%s" % (FOLDER, folder.name, path.name)
    line = dict(base, result="recorded" if code == 0 else "failed", call=call, model=model, company=company,
                builder_model=builder, builder_company=builder_company, answers=read["answers"],
                brief_followed=read["brief_followed"], fix_first=read["fix_first"], readable=read["readable"],
                file=rel, sha256=_sha(path.read_bytes()), notes=notes, end=lib.now())
    _record(build_dir, line)
    return line


def review_text(piece, number, model, company, builder, read, shots, notes):
    lines = ["# Design review %d of %s" % (number, piece), "",
             "By the design-reviewer role (%s, %s). The builder used %s." % (model, company or "company not listed",
                                                                            builder or "a model not listed"),
             "This is a finding for a person to read. Factory does not mark the look as passed: %s." % NEEDS_PERSON,
             "", "## Screenshots", ""]
    lines += ["- %s: %s (sha256 %s)" % (s["page"], s["file"], s["sha256"][:16]) for s in shots]
    lines += ["", "## The checklist", ""]
    for item in read["answers"]:
        lines += ["**%s**" % item["question"], "", item["answer"] or "(no answer)", ""]
    if read.get("brief_followed"):
        lines += ["## Does it follow the brief", "", read["brief_followed"], ""]
    if read.get("fix_first"):
        lines += ["## What to fix first", ""] + ["- %s" % x for x in read["fix_first"]] + [""]
    if read.get("raw"):
        lines += ["## The reviewer's words as given", "", read["raw"], ""]
    if notes:
        lines += ["## Notes", ""] + ["- %s" % n for n in notes] + [""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# the state a person sees
# ---------------------------------------------------------------------------

def piece_state(lines, piece, owner_lines=True):
    """{"state", "label", "note", "review"} of the look of one design piece. Factory never says passed.

    `lines` are the record lines in order. The owner's approvals and fixes count only when `owner_lines` is true,
    which callers set only for the trusted record (lib._trusted_lines: every line sealed, none changed or typed by
    hand). approved: the owner approved the look after the piece's latest approved round; sent_back: the owner sent
    the findings back with factory design fix; needs_person: anything else once the goals passed."""
    state = {"state": "not_yet", "label": NOT_YET, "note": None, "review": None}
    for line in lines:
        if not isinstance(line, dict) or line.get("node") != piece:
            continue
        kind = line.get("kind")
        if kind == "verdict" and line.get("verdict") == "approved":
            state.update(state="needs_person", label=NEEDS_PERSON, note=None)
        elif kind == REVIEW_KIND:
            state["review"] = line.get("file")
        elif kind == APPROVAL_KIND and owner_lines and state["state"] != "not_yet":
            state.update(state="approved", label="%s: %s" % (APPROVED, line.get("note") or ""), note=line.get("note"))
        elif kind == FIX_KIND and owner_lines and state["state"] != "not_yet":
            state.update(state="sent_back", label=SENT_BACK, note=line.get("note"))
    return state


def record_view(build_dir):
    """(lines, owner_lines): the trusted record when it holds, else the raw lines with the owner's lines not counted."""
    trusted = lib._trusted_lines(build_dir)
    if trusted:
        return trusted, True
    return lib.raw_lines(build_dir), False


def sent_back_after_approval(lines, piece):
    """True when the owner's design fix came after the piece's latest approved verdict: the driver builds it again."""
    last = None
    for index, line in enumerate(lines):
        if line.get("node") == piece and line.get("kind") == "verdict" and line.get("verdict") == "approved":
            last = index
    if last is None:
        return False
    return any(line.get("node") == piece and line.get("kind") == FIX_KIND for line in lines[last + 1:])


def design_pieces(lines):
    """The pieces the record shows took the design step (a design brief or a design review line)."""
    found = []
    for line in lines:
        if line.get("kind") in (BRIEF_KIND, REVIEW_KIND) and isinstance(line.get("node"), str) \
                and line["node"] not in found:
            found.append(line["node"])
    return found


def loop_lines(build_dir):
    """The lines `factory loop` adds: the look of each design piece, in plain words."""
    lines, owner_lines = record_view(build_dir)
    out = []
    for piece in design_pieces(lines):
        out.append("%s look: %s" % (piece, piece_state(lines, piece, owner_lines)["label"]))
    return ("\n".join(out) + "\n") if out else ""


# ---------------------------------------------------------------------------
# factory design status | approve | fix
# ---------------------------------------------------------------------------

def _contracts_mod():
    import contracts
    return contracts


def refuse_agents(build=None, what="approve the look"):
    """The same refusals as contract approval (contracts._refuse_agents), in this command's words."""
    contracts = _contracts_mod()
    marked = [name for name in contracts.AGENT_ENV_MARKERS if os.environ.get(name)]
    if marked:
        raise Problem("only the owner can %s, and this command was started by an agent (its environment carries %s). "
                      "Run it yourself in your own terminal. Nothing was written." % (what, marked[0]))
    above = contracts._agent_ancestor(contracts._runner_programs())
    if above:
        raise Problem("only the owner can %s, and this command runs under the agent program %s. Run it yourself in "
                      "your own terminal. Nothing was written." % (what, above))
    if build is None:
        return
    if contracts.driver_running(build.dir):
        raise Problem("only the owner can %s, and the driver of this build is running, so an agent it started could "
                      "be asking. Stop it first (factory stop --driver), then run this again. Nothing was written."
                      % what)
    calls = contracts.open_agent_calls(build.dir)
    if calls:
        raise Problem("only the owner can %s, and an agent call of this build is still open (%s). Wait for it to "
                      "end, then run this again. Nothing was written." % (what, calls[0]))


def _built(lines, piece):
    return any(l.get("node") == piece and l.get("kind") == "verdict" and l.get("verdict") == "approved"
               for l in lines)


def _cmd_status(args):
    build = lib.select_build(args.build)
    lines, owner_lines = record_view(build.dir)
    rows = []
    for piece in design_pieces(lines):
        state = piece_state(lines, piece, owner_lines)
        brief = latest(lines, BRIEF_KIND, piece) or {}
        rows.append({"piece": piece, "state": state["state"], "label": state["label"], "review": state["review"],
                     "brief": brief.get("file"), "references": brief.get("references") or []})
    if args.json:
        print(json.dumps({"build": "%s/%s" % (build.project, build.id), "pieces": rows}, indent=2, sort_keys=True))
        return lib.EXIT.OK
    if not rows:
        print("factory: no piece of this build has taken the design step yet.")
        return lib.EXIT.OK
    for row in rows:
        print("%s: %s" % (row["piece"], row["label"]))
        if row["brief"]:
            print("  design brief: %s (%d references)" % (build.dir / row["brief"], len(row["references"])))
        if row["review"]:
            print("  design review: %s" % (build.dir / row["review"]))
    return lib.EXIT.OK


def _cmd_approve(args):
    refuse_agents(None, "approve the look")
    if args.by != OWNER:
        raise Problem("only the owner can approve the look: use --by owner (got %s). Nothing was written."
                      % json.dumps(args.by))
    if not (isinstance(args.note, str) and args.note.strip()):
        raise Problem("an approval of the look needs --note saying what the owner looked at and agreed to. Nothing "
                      "was written.")
    build = lib.select_build(args.build)
    refuse_agents(build, "approve the look")
    lines = lib.raw_lines(build.dir)
    if args.piece not in design_pieces(lines):
        raise Problem("piece %s has not taken the design step in this build, so there is no look to approve. "
                      "Nothing was written." % args.piece, lib.EXIT.NO)
    if not _built(lines, args.piece):
        raise Problem("piece %s has not passed its goals yet, so there is no look to approve. Nothing was written."
                      % args.piece, lib.EXIT.NO)
    review = latest(lines, REVIEW_KIND, args.piece) or {}
    lib.append(build.dir, {"kind": APPROVAL_KIND, "node": args.piece, "by": OWNER, "note": args.note.strip(),
                           "review_file": review.get("file"), "start": lib.now()})
    print("factory: the owner approved the look of %s. Note: %s" % (args.piece, args.note.strip()))
    return lib.EXIT.OK


def fix_reason(review, note=None):
    """The words the builder gets when the owner sends the look back (in its next prompt)."""
    parts = ["The owner sent the look back after the design review. Change the look as the findings say, keep every "
             "goal working, and keep following the design brief."]
    if note:
        parts.append("The owner says: %s" % " ".join(str(note).split())[:400])
    fix = review.get("fix_first") or []
    if fix:
        parts.append("Fix first: %s" % "; ".join(fix)[:700])
    for item in review.get("answers") or []:
        answer = item.get("answer")
        if answer and answer != NOT_SHOWN and item.get("item") in ("ai_signs", "hierarchy", "spacing", "colour"):
            parts.append("%s: %s" % (item["item"], answer[:200]))
    return " ".join(parts)[:1800]


def _cmd_fix(args):
    refuse_agents(None, "send the look back")
    if args.by != OWNER:
        raise Problem("only the owner can send the look back: use --by owner (got %s). Nothing was written."
                      % json.dumps(args.by))
    build = lib.select_build(args.build)
    refuse_agents(build, "send the look back")
    lines = lib.raw_lines(build.dir)
    trusted = lib._trusted_lines(build.dir)
    review = latest(trusted, REVIEW_KIND, args.piece)
    if not review:
        raise Problem("piece %s has no design review on the record, so there are no findings to send back. Nothing "
                      "was written." % args.piece, lib.EXIT.NO)
    if not _built(lines, args.piece) or sent_back_after_approval(lines, args.piece):
        raise Problem("piece %s is not waiting for a look at its finished work (it is not built yet, or it was "
                      "already sent back). Nothing was written." % args.piece, lib.EXIT.NO)
    top = max([l.get("round") for l in lines if l.get("node") == args.piece and l.get("kind") == "verdict"
               and isinstance(l.get("round"), int)] or [0])
    reason = fix_reason(review, args.note)
    lib.append(build.dir, {"kind": FIX_KIND, "node": args.piece, "by": OWNER, "note": (args.note or "").strip(),
                           "review_file": review.get("file"), "start": lib.now()})
    lib.append(build.dir, {"kind": "deviation", "node": args.piece, "failure_class": "reopened", "reason": reason,
                           "next_round": top + 1, "state": "sent_back", "rule": "a finished piece stays finished",
                           "expected": "no more rounds on an approved piece",
                           "actual": "the owner sent the look back to the builder", "decided_by": "owner",
                           "owner_told": "yes", "approved_by": "owner"})
    print("factory: the design findings of %s go to the builder as round %d. Run factory drive to build it."
          % (args.piece, top + 1))
    return lib.EXIT.OK


USAGE = ("factory design status [--json] | approve <piece> --note \"...\" [--by owner] | fix <piece> [--note \"...\"] "
         "[--by owner]  [--build project/id]")
HELP = ("The design step for web pieces: a designer writes a brief from real references before the builder starts, "
        "and after the goals pass a design reviewer looks at screenshots of the real app. Factory never marks the "
        "look as passed. status shows each design piece's look (Needs a person to check: the look, until you approve "
        "it). approve is for the owner only and is refused while the driver or an agent call runs or from under an "
        "agent program. fix sends the latest design findings back to the builder as a new round; run factory drive "
        "after it.")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem("%s (try: factory design --help)" % message)


def _parser():
    p = _Parser(prog="factory design", add_help=False, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", parser_class=_Parser)
    status = sub.add_parser("status", allow_abbrev=False)
    status.add_argument("--json", action="store_true")
    status.add_argument("--build")
    approve = sub.add_parser("approve", allow_abbrev=False)
    approve.add_argument("piece")
    approve.add_argument("--note")
    approve.add_argument("--by", default=OWNER)
    approve.add_argument("--build")
    fix = sub.add_parser("fix", allow_abbrev=False)
    fix.add_argument("piece")
    fix.add_argument("--note")
    fix.add_argument("--by", default=OWNER)
    fix.add_argument("--build")
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("usage: %s\n\n%s" % (USAGE, HELP))
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    try:
        args = _parser().parse_args(argv)
        handler = {"status": _cmd_status, "approve": _cmd_approve, "fix": _cmd_fix}.get(args.action)
        if handler is None:
            raise Problem("design does not know %s (use status, approve or fix)" % argv[0])
        return handler(args)
    except Problem as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return exc.code
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
