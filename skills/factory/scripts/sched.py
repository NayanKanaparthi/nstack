"""Plan reader and ready list: `factory graph check` and `factory next` (E1).

Reads GRAPH.yaml and GOALS.md of the project, refuses a plan that is not whole, and says
which pieces are done, running, ready, waiting or changed after approval.
Python 3.9 standard library only.
"""

import hashlib
import json
import os
import posixpath
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import factorylib as lib  # noqa: E402

STATES = ("done", "running", "ready", "waiting", "changed_after_approval")
REQUIRED = ("check_cmd", "max_rounds", "max_minutes", "no_progress_rounds")
LIST_FIELDS = ("depends_on", "owns_files", "test_files", "criteria")
BLOCK_LIST_KEYS = LIST_FIELDS + ("members",)
_BLOCK_KEY = re.compile(r"^(\s+)(%s)\s*:\s*(#.*)?$" % "|".join(BLOCK_LIST_KEYS))
_BLOCK_ITEM = re.compile(r"^(\s*)-\s+(.*?)\s*$")
ID_ROW = re.compile(r"^\|\s*([A-Za-z]+\d+\.\d+)\b[^|]*\|(.*?)\|")


class Refusal(Exception):
    pass


# ---------------------------------------------------------------------------
# reading the plan
# ---------------------------------------------------------------------------

def _value(raw):
    text = raw.strip()
    if text[:1] == '"':
        try:
            return json.JSONDecoder().raw_decode(text)[0]
        except ValueError:
            pass
    return lib._graph_value(raw)


def _block_item(text):
    """One `- item` value as it would be written inside [a, b]: an unquoted ` #` comment is cut."""
    if text[:1] in ("'", '"'):
        return text
    return re.sub(r"\s+#.*$", "", text).strip()


def normalize_lists(text):
    """GRAPH.yaml text with every dash-per-line list of a list field rewritten on one line.

    `owns_files:` followed by `  - a.py` and `  - b.py` becomes `owns_files: [a.py, b.py]`, so the
    one-line form [a, b] and the dash-per-line form read the same everywhere a plan is read."""
    lines = text.splitlines()
    out, index = [], 0
    while index < len(lines):
        raw = lines[index]
        key = _BLOCK_KEY.match(raw)
        if key:
            indent = len(key.group(1))
            items, probe, last = [], index + 1, index
            while probe < len(lines):
                nxt = lines[probe]
                if not nxt.strip() or nxt.lstrip().startswith("#"):
                    probe += 1
                    continue
                item = _BLOCK_ITEM.match(nxt)
                if (item and len(item.group(1)) >= indent and item.group(2)
                        and not re.match(r"^[A-Za-z_][\w-]*\s*:(\s|$)", item.group(2))):
                    value = _block_item(item.group(2))
                    if value:
                        items.append(value)
                    last = probe
                    probe += 1
                    continue
                break
            if items:
                out.append("%s%s: [%s]" % (key.group(1), key.group(2), ", ".join(items)))
                index = last + 1
                continue
        out.append(raw)
        index += 1
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def parse_pieces(text):
    """Every piece of GRAPH.yaml with the fields the scheduler needs."""
    pieces, current, in_nodes = [], None, False
    for raw in normalize_lists(text).splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace() and not raw.startswith("-"):
            in_nodes = re.match(r"^nodes\s*:", raw) is not None
            current = None
            continue
        if not in_nodes:
            continue
        start = re.match(r"^\s*-\s*id:\s*(.*)$", raw)
        if start:
            current = {"id": lib._graph_value(start.group(1)), "fields": {}, "lists": {}}
            for name in LIST_FIELDS:
                current["lists"][name] = []
            pieces.append(current)
            continue
        key = re.match(r"^\s+([A-Za-z_]+)\s*:\s*(.*)$", raw)
        if key and current is not None:
            name, value = key.group(1), key.group(2)
            if name in LIST_FIELDS:
                items = lib._graph_list(value.strip())
                current["lists"][name] = items if items is not None else []
            else:
                current["fields"][name] = _value(value)
    return pieces


def read_goals(text):
    """{criterion id: plain column text} from every criteria table row."""
    found, in_table = {}, False
    for line in text.splitlines():
        row = line.strip()
        if not row.startswith("|"):
            in_table = False
            continue
        if re.match(r"^\|\s*Id\s*\|", row, re.IGNORECASE):
            in_table = True
            continue
        match = ID_ROW.match(row)
        if in_table and match:
            found.setdefault(match.group(1), match.group(2).strip())
    return found


def _plan_dir(cwd, cfg):
    plan_dir = cfg.get("plan_dir") if isinstance(cfg, dict) else None
    return cwd / plan_dir if isinstance(plan_dir, str) and plan_dir else cwd


def _read_plan_texts(cwd, where=None):
    """(settings, GRAPH.yaml text, GOALS.md text). `where` is a plan folder or a GRAPH.yaml path;
    without it the plan folder comes from plan_dir in factory.json."""
    cfg = lib.load_config_full(cwd)[0]
    if where:
        target = Path(where)
        if not target.is_absolute():
            target = cwd / target
        if target.is_dir():
            base, graph = target, target / "GRAPH.yaml"
        elif target.is_file():
            base, graph = target.parent, target
        else:
            raise Refusal("the plan folder or file %s was not found" % where)
    else:
        base = _plan_dir(cwd, cfg)
        graph = base / "GRAPH.yaml"
    try:
        graph_text = graph.read_text(encoding="utf-8")
    except OSError:
        raise Refusal("the plan file %s was not found in %s" % (graph.name, base.name or "."))
    try:
        goals_text = (base / "GOALS.md").read_text(encoding="utf-8")
    except OSError:
        raise Refusal("the goals file GOALS.md was not found in %s" % (base.name or "."))
    return cfg, graph_text, goals_text


def load_plan(cwd, where=None):
    cfg, graph_text, goals_text = _read_plan_texts(cwd, where)
    return parse_pieces(graph_text), read_goals(goals_text), lib.plain_words_of(cfg)


# ---------------------------------------------------------------------------
# the checks
# ---------------------------------------------------------------------------

def _closure(pieces):
    """{id: set of every piece it depends on, directly or through others}."""
    direct = {p["id"]: list(p["lists"]["depends_on"]) for p in pieces}
    result = {}
    for start in direct:
        seen, stack = set(), list(direct[start])
        while stack:
            item = stack.pop()
            if item in seen:
                continue
            seen.add(item)
            stack.extend(direct.get(item, []))
        result[start] = seen
    return result


def _norm(path):
    text = str(path).strip().replace("\\", "/")
    if not text:
        return ""
    text = posixpath.normpath(text)
    return "" if text == "." else text


def _outside(path):
    """True when the path is absolute or climbs out of the project."""
    text = _norm(path)
    return text.startswith("/") or text == ".." or text.startswith("../")


def _overlap(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return True  # the project root holds every path
    return a == b or b.startswith(a + "/") or a.startswith(b + "/")


def _loops(pieces):
    """Pieces that wait on themselves, directly or through others."""
    closure = _closure(pieces)
    return [p["id"] for p in pieces if p["id"] in closure.get(p["id"], ())]


def check_plan(pieces, goals, allowed=()):
    """List of problems (empty when the plan is whole)."""
    problems = []
    ids = [p["id"] for p in pieces]
    for piece_id in sorted(set(i for i in ids if ids.count(i) > 1)):
        problems.append("piece %s is listed more than once" % piece_id)
    for piece in pieces:
        pid = piece["id"]
        if not piece["lists"]["criteria"]:
            problems.append("piece %s has no criteria" % pid)
        if not piece["lists"]["owns_files"]:
            problems.append("piece %s owns no files: list the files its builder may change, "
                            "for example owns_files: [src/export.py]" % pid)
        for field in REQUIRED:
            if piece["fields"].get(field) in (None, ""):
                problems.append("piece %s has no %s" % (pid, field))
        for dep in piece["lists"]["depends_on"]:
            if dep not in ids:
                problems.append("piece %s waits on %s, which is not a piece" % (pid, dep))
    for pid in _loops(pieces):
        problems.append("piece %s waits on itself through its dependencies" % pid)
    for piece in pieces:
        for path in piece["lists"]["owns_files"] + piece["lists"]["test_files"]:
            if _outside(path):
                problems.append("piece %s uses %s, which is outside the project" % (piece["id"], path))
    homes = {}
    for piece in pieces:
        for crit in piece["lists"]["criteria"]:
            homes.setdefault(crit, []).append(piece["id"])
            if crit not in goals:
                problems.append("piece %s names %s, which is not a row of a criteria table in GOALS.md"
                                % (piece["id"], crit))
    for crit in sorted(goals):
        owners = homes.get(crit, [])
        if not owners:
            problems.append("criterion %s is on no piece" % crit)
        elif len(owners) > 1:
            problems.append("criterion %s is on more than one piece: %s" % (crit, ", ".join(owners)))
    for crit in sorted(goals):
        found = lib.plain_check(goals[crit], allowed)
        if found:
            problems.append("criterion %s: the plain words column is not plain (%s)"
                            % (crit, "; ".join(str(x) for x in found[:3])))
    closure = _closure(pieces)
    for index, a in enumerate(pieces):
        for b in pieces[index + 1:]:
            if a["id"] in closure.get(b["id"], ()) or b["id"] in closure.get(a["id"], ()):
                continue
            a_paths = a["lists"]["owns_files"] + a["lists"]["test_files"]
            b_paths = b["lists"]["owns_files"] + b["lists"]["test_files"]
            for pa in a_paths:
                for pb in b_paths:
                    if _outside(pa) or _outside(pb):
                        continue
                    if _overlap(pa, pb):
                        shared = _norm(pb if len(_norm(pb)) >= len(_norm(pa)) else pa) or "the whole project"
                        problems.append("pieces %s and %s run side by side but both use %s"
                                        % (a["id"], b["id"], shared))
    seen, unique = set(), []
    for item in problems:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


# ---------------------------------------------------------------------------
# the ready list
# ---------------------------------------------------------------------------

def files_hash(root, paths):
    found = {}
    for relative in paths:
        path = Path(root) / relative
        if path.is_dir():
            members = [p for p in path.rglob("*") if p.is_file()]
        elif path.is_file():
            members = [path]
        else:
            members = []
        for member in members:
            found[member.relative_to(root).as_posix()] = member
    digest = hashlib.sha256()
    for name in sorted(found):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(found[name].read_bytes()).hexdigest().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _open_calls(lines):
    """Nodes that have a call still open (merged call says running, has a live pid).

    Lines of one call are merged by call id and by span id; a closing line
    carrying only the span id closes the call.
    """
    groups = []
    index = {}
    for line in lines:
        if line.get("kind") not in ("agent_call", "command"):
            continue
        keys = [("call", line["call"]) for k in ("call",) if line.get(k)]
        keys += [("span", line["span_id"]) for k in ("span_id",) if line.get(k)]
        hit = None
        for key in keys:
            if key in index:
                hit = index[key]
                break
        if hit is None:
            if not line.get("node"):
                continue
            hit = {}
            groups.append(hit)
        for key in keys:
            index[key] = hit
        for name, value in line.items():
            if value is not None:
                hit[name] = value
    return {g["node"] for g in groups
            if g.get("node") and g.get("status") == "running"
            and g.get("pid") is not None and _alive(g.get("pid"))}


def _unblock_counts(pieces):
    closure = _closure(pieces)
    counts = {p["id"]: 0 for p in pieces}
    for pid, deps in closure.items():
        for dep in deps:
            if dep in counts and dep != pid:
                counts[dep] += 1
    return counts


def ready_list(pieces, lines, root):
    verdicts = {}
    for line in lines:
        if line.get("kind") == "verdict" and line.get("node"):
            verdicts[line["node"]] = line
    running = _open_calls(lines)
    by_id = {p["id"]: p for p in pieces}
    state, waits = {}, {}
    for piece in pieces:
        pid = piece["id"]
        verdict = verdicts.get(pid)
        approved = verdict is not None and verdict.get("verdict") == "approved"
        changed = False
        if approved:
            current = files_hash(root, piece["lists"]["owns_files"] + piece["lists"]["test_files"])
            changed = current != verdict.get("content_hash")
        if pid in running:
            state[pid] = "running"
        elif approved and changed:
            state[pid] = "changed_after_approval"
        elif approved:
            state[pid] = "done"
    for piece in pieces:
        pid = piece["id"]
        if pid in state:
            continue
        pending = [d for d in piece["lists"]["depends_on"] if state.get(d) != "done"]
        waits[pid] = pending
        if not pending:
            state[pid] = "ready"
    for piece in pieces:
        if piece["id"] not in state:
            state[piece["id"]] = "waiting"
    counts = _unblock_counts(pieces)
    order = {p["id"]: i for i, p in enumerate(pieces)}
    items = []
    for piece in pieces:
        pid = piece["id"]
        item = {"id": pid, "state": state[pid], "unblocks": counts[pid],
                "waits_for": waits.get(pid, []) if state[pid] == "waiting" else []}
        if state[pid] == "changed_after_approval":
            item["note"] = "its files changed after it was approved"
        items.append(item)
    ready = sorted([i for i in items if i["state"] == "ready"],
                   key=lambda i: (-i["unblocks"], order[i["id"]]))
    return _merge(items, ready)


def _merge(items, ready):
    """Ready pieces first in their priority order, then the rest in plan order."""
    rest = [i for i in items if i["state"] != "ready"]
    return ready + rest


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def _named_in(crit, blob):
    """True when a test file names the criterion as G2.1 or in a test name as G2_1."""
    for form in (crit, crit.replace(".", "_")):
        if re.search(r"(?<![A-Za-z0-9.])%s(?![A-Za-z0-9]|[._]\d)" % re.escape(form), blob):
            return True
    return False


def _checker_only(pieces, goals, root):
    """Criteria whose id appears in none of its piece's test files (no result line)."""
    texts = {}
    only = []
    for piece in pieces:
        blob = ""
        for name in piece["lists"]["test_files"]:
            if _outside(name):
                continue
            try:
                blob += (Path(root) / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        texts[piece["id"]] = blob
        for crit in piece["lists"]["criteria"]:
            if crit in goals and not _named_in(crit, blob):
                only.append(crit)
    return sorted(set(only))


def _graph_check(argv):
    as_json = "--json" in argv
    rest = [a for a in argv if a not in ("--json",)]
    unknown = [a for a in rest if a.startswith("-")] or rest[1:]
    if unknown:
        raise Refusal("graph check does not know %s (it takes an optional plan folder or GRAPH.yaml path)"
                      % unknown[0])
    cwd = Path(os.getcwd())
    cfg, graph_text, goals_text = _read_plan_texts(cwd, rest[0] if rest else None)
    pieces, goals, allowed = parse_pieces(graph_text), read_goals(goals_text), lib.plain_words_of(cfg)
    if not pieces:
        raise Refusal("the plan has no pieces")
    problems = check_plan(pieces, goals, allowed)
    # the same checks `factory new --from-graph` runs, so a plan that passes here is not refused there
    problems += [p for p in lib.graph_plan(normalize_lists(graph_text), (), allowed)[1] if p not in problems]
    if problems:
        raise Refusal("the plan has problems: " + " | ".join(problems))
    if as_json:
        print(json.dumps({"ok": True, "pieces": [p["id"] for p in pieces],
                          "criteria": sorted(goals),
                          "checker_only": _checker_only(pieces, goals, cwd)}, sort_keys=True))
    else:
        print("factory: the plan is whole: %d pieces, %d criteria" % (len(pieces), len(goals)))
    return 0


def _next(argv):
    as_json = "--json" in argv
    rest = [a for a in argv if a != "--json"]
    build_arg = None
    if rest[:1] == ["--build"] and len(rest) >= 2:
        build_arg, rest = rest[1], rest[2:]
    if rest:
        raise Refusal("next does not know %s" % rest[0])
    cwd = Path(os.getcwd())
    pieces, goals, allowed = load_plan(cwd)
    problems = check_plan(pieces, goals, allowed)
    if problems:
        raise Refusal("the plan has problems: " + " | ".join(problems))
    build = lib.select_build(build_arg)
    root = cwd
    try:
        repo = json.loads((build.dir / "build.json").read_text(encoding="utf-8")).get("repo")
        if isinstance(repo, str) and repo and Path(repo).is_dir():
            root = Path(repo)
    except (OSError, ValueError, AttributeError):
        pass
    items = ready_list(pieces, lib.raw_lines(build.dir), root)
    if as_json:
        print(json.dumps({"pieces": items}, sort_keys=True))
    else:
        for item in items:
            line = "%-24s %s" % (item["id"], item["state"].replace("_", " "))
            if item["waits_for"]:
                line += " (waits for %s)" % ", ".join(item["waits_for"])
            print(line)
    return 0


def main(argv):
    argv = list(argv)
    try:
        if argv[:1] == ["check"]:
            return _graph_check(argv[1:])
        if sys.argv[1:2] == ["graph"]:  # run as `factory graph ...`: only `check` is known
            raise Refusal("graph does not know %s (the only sub-command is check)"
                          % (argv[0] if argv else "that"))
        return _next(argv)
    except Refusal as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return lib.EXIT.USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
