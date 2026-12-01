#!/usr/bin/env python3
"""The kit's rule list: `factory rules list` and `factory rules audit` (issues 3 and 34).

    factory rules list [--status enforced|on-trust] [--json]
    factory rules audit [--json]
    factory rules verify [--rule <id>] [--json]

The list lives in `rules.json` next to the docs. Each rule has an id, a status (`enforced`: the
rule names tests in this kit meant to fail when it breaks, or `on trust`: an instruction no code
checks), its words, the tests named for it (for enforced rules) and the doc sentences that state it.
Only a rule on this list can be enforced: an incident that names a rule not on the list is closed
as on trust.

`audit` lists every rule that is on trust with the last time an incident or a departure on any
build in the Factory home broke it. It reads only sealed record lines; lines that are not sealed or
were changed are counted and named as not used. An incident is closed only with a rule id and that
rule's status (factory log event --kind incident --rule <id>), so the audit can count it.

The same file holds the doc check the kit's tests run: every `[enforced by code]` or `[on trust]`
label in README, SKILL, PROCESS and REFERENCE must sit after a sentence that rules.json maps to a
rule with that status, enforced rules must name tests that exist, and every on-trust rule must be
listed under "Rules on trust" in REFERENCE.md. The doc check only finds the test names. `verify`
also runs every named test of the enforced rules, each in its own process, and fails when one of
them fails, errors or is skipped. Neither can tell whether a test really checks its rule: people
judge that by reading the test.

Python 3.9, standard library only. Nothing here changes a file.
"""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
REGISTRY = KIT_DIR / "rules.json"
DOCS = ("README.md", "SKILL.md", "PROCESS.md", "REFERENCE.md")
STATUSES = ("enforced", "on trust")
LABELS = {"enforced by code": "enforced", "on trust": "on trust"}
LABEL_RE = re.compile(r"\[(enforced by code|on trust)\]")
RULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,63}$")
# Words that state a rule about who may do what. A line that holds one needs a label.
RULE_PHRASES = (
    "different vendor", "another vendor", "second vendor", "same session",
    "Makers cannot", "read-only for makers", "read-only inputs for makers",
    "pushed, published or merged", "Never delete or overwrite", "never the whole plan",
    "Never sees the whole plan", "Raw log lines never",
    "different company", "different AI company", "another company", "own session",
    "never approves", "locked test", "Locked test", "never pushes", "Nothing ships",
)


def load(path=None):
    """The rule list as {"rules": [...]}; raises ValueError with a plain reason when it is not whole."""
    path = Path(path) if path else REGISTRY
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise ValueError("the rule list %s cannot be read" % path)
    except ValueError:
        raise ValueError("the rule list %s is not valid JSON" % path)
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list):
        raise ValueError("the rule list has no \"rules\" list")
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("id"), str) or not RULE_ID_RE.match(rule["id"]):
            raise ValueError("a rule in the rule list has no valid id")
        if rule["id"] in seen:
            raise ValueError("the rule id %s is in the rule list twice" % rule["id"])
        seen.add(rule["id"])
        if rule.get("status") not in STATUSES:
            raise ValueError("rule %s has no status (enforced or on trust)" % rule["id"])
        if not isinstance(rule.get("text"), str) or not rule["text"].strip():
            raise ValueError("rule %s has no words" % rule["id"])
        if rule["status"] == "enforced" and not rule.get("tests"):
            raise ValueError("rule %s is enforced but names no test" % rule["id"])
    return data


def by_id(data=None):
    data = data if data is not None else load()
    return {rule["id"]: rule for rule in data["rules"]}


# ---------------------------------------------------------------------------
# incidents (issue 34)
# ---------------------------------------------------------------------------

def incident_rule(rule_id, status=None, test=None, data=None):
    """The rule fields an incident is closed with, or raises ValueError with a plain reason.

    A rule on the list brings its own status and tests. A rule that is not on the list is on trust:
    only rules on the list, whose tests the kit names and can run, may be called enforced."""
    if not isinstance(rule_id, str) or not RULE_ID_RE.match(rule_id.strip()):
        raise ValueError("an incident is closed only with a rule id (letters, digits, dot and dash, for "
                         "example maker-checker-apart; see factory rules list)")
    rule_id = rule_id.strip()
    given = None
    if status is not None:
        given = {"enforced": "enforced", "on-trust": "on trust", "on trust": "on trust"}.get(status.strip().lower())
        if given is None:
            raise ValueError("--rule-status must be enforced or on-trust")
    known = by_id(data).get(rule_id)
    if known is not None:
        if given is not None and given != known["status"]:
            raise ValueError("rule %s is %s on the rule list, not %s" % (rule_id, known["status"], given))
        if (test or "").strip():
            raise ValueError("rule %s is on the rule list, which names its tests; --rule-test is not taken" % rule_id)
        return {"rule_id": rule_id, "rule_status": known["status"], "rule_tests": list(known.get("tests") or []),
                "rule_listed": True}
    if given is None:
        raise ValueError("rule %s is not on the rule list, so say its status: --rule-status on-trust" % rule_id)
    if given == "enforced":
        raise ValueError("rule %s is not on the rule list, so it cannot be called enforced: only rules in "
                         "rules.json, with tests the kit names and runs (factory rules verify), are enforced. "
                         "Close it with --rule-status on-trust, or add the rule and its tests to rules.json first"
                         % rule_id)
    if (test or "").strip():
        raise ValueError("--rule-test is not taken: a rule on trust has no test")
    return {"rule_id": rule_id, "rule_status": "on trust", "rule_tests": [], "rule_listed": False}


# ---------------------------------------------------------------------------
# the audit
# ---------------------------------------------------------------------------

def _lib():
    folder = str(Path(__file__).resolve().parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import factorylib
    return factorylib


def _broken_lines(home, skipped=None):
    """(build name, line) for every sealed incident and departure line of every build in the Factory home.

    Lines whose seal is missing or does not hold are not used; `skipped` (a dict) gets their count per build."""
    lib = _lib()
    found = []
    runs = Path(home) / "runs"
    if not runs.is_dir():
        return found
    for project in sorted(p for p in runs.iterdir() if p.is_dir()):
        for build in sorted(p for p in project.iterdir() if p.is_dir()):
            if not (build / "trace.jsonl").is_file():
                continue
            name = "%s/%s" % (project.name, build.name)
            sealed = lib.seal_checked_lines_readonly(build)[0]  # an audit: never authority
            kinds = ("incident", "deviation")
            for line in sealed:
                if line.get("kind") in kinds:
                    found.append((name, line))
            if skipped is not None:
                every = [line for line in lib.raw_lines(build) if line.get("kind") in kinds]
                missing = len(every) - len([line for line in sealed if line.get("kind") in kinds])
                if missing > 0:
                    skipped[name] = missing
    return found


def audit(home, data=None, skipped=None):
    """Every on-trust rule with the last time it was broken: [{"id", "text", "listed", "last", "build",
    "times"}], the rules on the list first, then on-trust ids that only incidents name. Sealed lines
    only; `skipped` (a dict) gets the count of incident and departure lines not used, per build."""
    data = data if data is not None else load()
    rules = [dict(rule) for rule in data["rules"] if rule["status"] == "on trust"]
    known = {rule["id"] for rule in data["rules"]}
    extra = {}
    hits = {}
    for build, line in _broken_lines(home, skipped):
        rule_id = line.get("rule_id") if isinstance(line.get("rule_id"), str) else line.get("rule")
        if not isinstance(rule_id, str):
            continue
        rule_id = rule_id.strip()
        if (line.get("rule_status") == "on trust" and rule_id not in known and rule_id not in extra
                and RULE_ID_RE.match(rule_id)):
            extra[rule_id] = {"id": rule_id, "status": "on trust",
                              "text": "Named by an incident; not on the kit's rule list."}
        when = None
        for key in ("end", "ts", "start"):
            if isinstance(line.get(key), str) and line[key]:
                when = line[key]
                break
        entry = hits.setdefault(rule_id, {"times": 0, "last": None, "build": None})
        entry["times"] += 1
        if when and (entry["last"] is None or when >= entry["last"]):
            entry["last"], entry["build"] = when, build
    out = []
    for rule in rules + [extra[key] for key in sorted(extra)]:
        hit = hits.get(rule["id"], {})
        out.append({"id": rule["id"], "text": rule["text"], "listed": rule["id"] in known,
                    "last": hit.get("last"), "build": hit.get("build"), "times": hit.get("times", 0)})
    return out


# ---------------------------------------------------------------------------
# the doc check (issue 3)
# ---------------------------------------------------------------------------

def _clean(text):
    text = text.replace("**", "")
    return " ".join(text.split()).strip()


def claim_sentence(segment):
    """The last sentence of the text in front of a label: what the label is attached to."""
    segment = _clean(segment).strip(" -*|;")
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z`\"(])", segment)
    return parts[-1].strip() if parts else segment


def doc_claims(text):
    """[(line number, status, sentence)] for every label in a doc. Labels inside code are not labels."""
    found = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        masked = re.sub(r"`[^`]*`", lambda m: "`" + "x" * (len(m.group(0)) - 2) + "`", line)
        previous = 0
        for match in LABEL_RE.finditer(masked):
            segment = line[previous:match.start()]
            previous = match.end()
            if line.lstrip().startswith("|"):
                segment = segment.split("|")[-1]
            found.append((number, LABELS[match.group(1)], claim_sentence(segment)))
    return found


def unlabelled_rule_lines(text):
    """Lines that state a rule (hold a rule phrase) with no label, outside the numbered trust list."""
    in_trust = False
    bad = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() == "### Rules on trust":
            in_trust = True
            continue
        if in_trust and line.startswith("### "):
            in_trust = False
        if in_trust and re.match(r"^\d+\. ", line):
            continue
        if line.startswith("| ") and re.search(r"`(test_|[A-Z][A-Za-z]+`\s+in\s+`tests)", line):
            continue  # a row of the tables that name the tests
        if any(phrase in line for phrase in RULE_PHRASES) and not LABEL_RE.search(line):
            bad.append((number, line.strip()))
    return bad


def test_sources(kit_dir=None):
    kit_dir = Path(kit_dir) if kit_dir else KIT_DIR
    text = []
    for folder in ("tests", "tests_v2"):
        for path in sorted((kit_dir / folder).rglob("*.py")):
            if "fixtures" in path.parts:
                continue
            text.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(text)


def trust_list(reference_text):
    """The numbered items under "### Rules on trust" in REFERENCE.md, as plain text."""
    if "### Rules on trust" not in reference_text:
        return []
    section = reference_text.split("### Rules on trust", 1)[1]
    items = []
    for line in section.splitlines():
        if line.startswith("### ") or line.startswith("## "):
            break
        match = re.match(r"^\d+\.\s+(.*)$", line)
        if match:
            items.append(_clean(match.group(1)))
    return items


def check_docs(texts=None, data=None, kit_dir=None):
    """Every problem with the docs' rule labels, each as one plain line that names the doc and sentence.

    `texts` maps a doc name to its text (the docs on disk by default)."""
    kit_dir = Path(kit_dir) if kit_dir else KIT_DIR
    if texts is None:
        texts = {name: (kit_dir / name).read_text(encoding="utf-8") for name in DOCS}
    data = data if data is not None else load(kit_dir / "rules.json")
    claims = {}
    for rule in data["rules"]:
        for sentence in rule.get("claims") or []:
            claims.setdefault(_clean(sentence), []).append(rule)
    problems = []
    seen = set()
    for name in DOCS:
        text = texts.get(name, "")
        for number, status, sentence in doc_claims(text):
            seen.add(sentence)
            rules = claims.get(sentence)
            if not rules:
                problems.append("%s line %d: this sentence is labelled %s, but no rule in rules.json "
                                "claims it: \"%s\"" % (name, number, _label(status), sentence))
                continue
            statuses = {rule["status"] for rule in rules}
            if status == "enforced" and "enforced" not in statuses:
                problems.append("%s line %d: this sentence claims an on-trust rule (%s) as enforced by code: "
                                "\"%s\"" % (name, number, ", ".join(r["id"] for r in rules), sentence))
            elif status == "on trust" and "on trust" not in statuses:
                problems.append("%s line %d: this sentence says on trust, but its rule (%s) is enforced by "
                                "code: \"%s\"" % (name, number, ", ".join(r["id"] for r in rules), sentence))
        for number, line in unlabelled_rule_lines(text):
            problems.append("%s line %d: this line states a rule with no [enforced by code] or [on trust] "
                            "label: \"%s\"" % (name, number, line[:200]))
        for match in re.finditer(r"\[(?:enforced[^\]]*|on trust[^\]]*)\]", text):
            if match.group(0) not in ("[enforced by code]", "[on trust]"):
                problems.append("%s: a label must be exactly [enforced by code] or [on trust], not %s"
                                % (name, match.group(0)))
    for sentence, rules in sorted(claims.items()):
        if sentence not in seen:
            problems.append("rules.json: rule %s claims a sentence no doc has a label on: \"%s\""
                            % (rules[0]["id"], sentence))
    source = test_sources(kit_dir)
    for rule in data["rules"]:
        if rule["status"] != "enforced":
            continue
        for test in rule.get("tests") or []:
            if not re.search(r"\b(def|class)\s+%s\s*\(" % re.escape(test), source):
                problems.append("rules.json: rule %s names a test that does not exist: %s" % (rule["id"], test))
    listed = trust_list(texts.get("REFERENCE.md", ""))
    for rule in data["rules"]:
        if rule["status"] == "on trust" and not any(_clean(rule["text"]) in item for item in listed):
            problems.append("REFERENCE.md: the on-trust rule %s is not listed under Known limits, Rules on trust: "
                            "\"%s\"" % (rule["id"], rule["text"]))
    return problems


def find_test_id(name, kit_dir=None):
    """The unittest id (folder.module.Class[.method]) of a test named in rules.json, or None."""
    kit_dir = Path(kit_dir) if kit_dir else KIT_DIR
    pattern = re.compile(r"^(\s*)(def|class)\s+%s\s*\(" % re.escape(name), re.M)
    for folder in ("tests", "tests_v2"):
        for path in sorted((kit_dir / folder).glob("test_*.py")):
            source = path.read_text(encoding="utf-8", errors="replace")
            match = pattern.search(source)
            if not match:
                continue
            module = "%s.%s" % (folder, path.stem)
            if match.group(2) == "class":
                return "%s.%s" % (module, name)
            try:  # the class that really holds the method, not a class written inside a string
                for node in ast.parse(source).body:
                    if isinstance(node, ast.ClassDef) and any(
                            isinstance(item, ast.FunctionDef) and item.name == name for item in node.body):
                        return "%s.%s.%s" % (module, node.name, name)
            except SyntaxError:
                pass
            owner = None
            for found in re.finditer(r"^class\s+(\w+)\s*[(:]", source[:match.start()], re.M):
                owner = found.group(1)
            return "%s.%s.%s" % (module, owner, name) if owner else None
    return None


def run_tests(data=None, kit_dir=None, rule_ids=None, timeout=1800, env=None):
    """Run every named test of the enforced rules, each in its own process (python -m unittest <id>).

    Returns [{"rule", "test", "id", "ok", "why"}]. A test passes only when its process ends with exit 0
    and ran at least one test that was not skipped."""
    kit_dir = Path(kit_dir) if kit_dir else KIT_DIR
    data = data if data is not None else load(kit_dir / "rules.json")
    child = dict(os.environ if env is None else env)
    child.setdefault("FACTORY_OSASCRIPT_BIN", "/usr/bin/true")
    child["PYTHONDONTWRITEBYTECODE"] = "1"
    out = []
    for rule in data["rules"]:
        if rule["status"] != "enforced" or (rule_ids and rule["id"] not in rule_ids):
            continue
        for test in rule.get("tests") or []:
            test_id = find_test_id(test, kit_dir)
            row = {"rule": rule["id"], "test": test, "id": test_id, "ok": False, "why": None}
            out.append(row)
            if test_id is None:
                row["why"] = "no test of that name was found in tests or tests_v2"
                continue
            try:
                done = subprocess.run([sys.executable, "-m", "unittest", test_id], cwd=str(kit_dir), env=child,
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                row["why"] = "it ran past %d seconds" % timeout
                continue
            except OSError as exc:
                row["why"] = "it could not be started (%s)" % exc
                continue
            tail = (done.stderr or "").strip().splitlines()
            ran = re.search(r"^Ran (\d+) tests?", done.stderr or "", re.M)
            skipped = re.search(r"skipped=(\d+)", tail[-1] if tail else "")
            count = int(ran.group(1)) if ran else 0
            if done.returncode != 0:
                row["why"] = "it failed: %s" % (tail[-1] if tail else "exit %d" % done.returncode)
            elif count == 0:
                row["why"] = "it ran no tests"
            elif skipped and int(skipped.group(1)) >= count:
                row["why"] = "it was skipped"
            else:
                row["ok"] = True
    return out


def _label(status):
    return "[enforced by code]" if status == "enforced" else "[on trust]"


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------

HELP = """usage: factory rules list [--status enforced|on-trust] [--json]
       factory rules audit [--json]
       factory rules verify [--rule <id>] [--json]

list   The kit's rules from rules.json: each rule's id, whether code enforces it (and the named
       tests that check it) or it is on trust, and its words.
audit  Every rule that is on trust, with the last time an incident or a departure on any build
       broke it, from sealed record lines only. Changes nothing.
verify Runs every test the enforced rules name, each in its own process, and fails when one of
       them fails, errors or is skipped. It shows the tests pass today; whether a test really checks
       its rule is judged by reading it. Slow: some tests run whole builds.

An incident is closed with a rule id from this list:
  factory log event --kind incident --rule <id> ...
A rule that is not on the list is on trust: --rule-status on-trust. Only rules on the list
can be enforced.
"""


def _home():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import factorylib as lib
    return lib, lib.home()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(HELP)
        return 0 if argv else 2
    action, rest = argv[0], argv[1:]
    want_json = "--json" in rest
    rest = [item for item in rest if item != "--json"]
    try:
        data = load()
    except ValueError as exc:
        sys.stderr.write("factory: rules: %s\n" % exc)
        return 3
    if action == "list":
        status = None
        if rest[:1] == ["--status"] and len(rest) >= 2:
            status = {"enforced": "enforced", "on-trust": "on trust"}.get(rest[1])
            if status is None:
                sys.stderr.write("factory: rules: --status must be enforced or on-trust\n")
                return 2
            rest = rest[2:]
        if rest:
            sys.stderr.write("factory: rules: unknown arguments %s (try: factory rules --help)\n" % " ".join(rest))
            return 2
        rules = [r for r in data["rules"] if status is None or r["status"] == status]
        if want_json:
            sys.stdout.write(json.dumps([{k: r.get(k) for k in ("id", "status", "text", "tests")} for r in rules],
                                        indent=2) + "\n")
            return 0
        for rule in rules:
            tail = " Checked by: %s." % ", ".join(rule["tests"]) if rule["status"] == "enforced" else ""
            sys.stdout.write("%s  [%s]  %s%s\n" % (rule["id"], _label(rule["status"]).strip("[]"),
                                                    rule["text"], tail))
        return 0
    if action == "audit":
        if rest:
            sys.stderr.write("factory: rules: unknown arguments %s (try: factory rules --help)\n" % " ".join(rest))
            return 2
        lib, home = _home()
        skipped = {}
        rows = audit(home, data, skipped)
        if want_json:
            sys.stdout.write(json.dumps({"rules": rows, "not_sealed": skipped}, indent=2) + "\n")
            return 0
        sys.stdout.write("Rules on trust and when each was last broken, from the sealed lines of every build in "
                         "%s:\n" % home)
        for row in rows:
            if row["last"]:
                when = "last broken %s in %s (%d time%s on the record)" % (
                    row["last"], row["build"], row["times"], "" if row["times"] == 1 else "s")
            else:
                when = "never broken on the record"
            sys.stdout.write("  %s: %s\n      %s%s\n" % (row["id"], when, row["text"],
                                                        "" if row["listed"] else " (not on the rule list)"))
        for name, count in sorted(skipped.items()):
            sys.stdout.write("Not used: %d incident or departure line%s in %s %s not sealed or %s changed.\n" % (
                count, "" if count == 1 else "s", name, "is" if count == 1 else "are",
                "was" if count == 1 else "were"))
        return 0
    if action == "verify":
        rule_ids = []
        while rest[:1] == ["--rule"] and len(rest) >= 2:
            rule_ids.append(rest[1])
            rest = rest[2:]
        if rest:
            sys.stderr.write("factory: rules: unknown arguments %s (try: factory rules --help)\n" % " ".join(rest))
            return 2
        known = {rule["id"]: rule for rule in data["rules"]}
        for rule_id in rule_ids:
            if rule_id not in known or known[rule_id]["status"] != "enforced":
                sys.stderr.write("factory: rules: %s is not an enforced rule on the list\n" % rule_id)
                return 2
        rows = run_tests(data, rule_ids=rule_ids or None)
        bad = [row for row in rows if not row["ok"]]
        if want_json:
            sys.stdout.write(json.dumps(rows, indent=2) + "\n")
        else:
            for row in rows:
                sys.stdout.write("  %s  %s: %s\n" % ("passed" if row["ok"] else "FAILED", row["rule"],
                                                       row["test"] + ("" if row["ok"] else " (%s)" % row["why"])))
            sys.stdout.write("%d of %d named tests passed, each run in its own process.\n"
                             % (len(rows) - len(bad), len(rows)))
        return 1 if bad else 0
    sys.stderr.write("factory: rules: unknown subcommand '%s' (list, audit, verify)\n" % action)
    return 2


if __name__ == "__main__":
    sys.exit(main())
