#!/usr/bin/env python3
"""factory decide: the owner's instructions, kept to the words the owner said (issue 35).

    factory decide "<the owner's words>" [--roles maker,planner] [--pieces P1,P2] [--build project/id]
    factory decide confirm <decision> (--role <role> | --piece <piece>) [--build project/id]     (owner only)
    factory decide show [--json] [--build project/id]

An owner instruction about one role ("use the cheaper model for builders") must never be read as covering
another. `factory decide` stores the owner's words, word for word, and the roles and pieces they cover. A role is
covered only when the words name it (ROLE_WORDS, a small fixed table: "builder" names the maker, "planner" the
planner, and so on, and "every role" or "all agents" names them all) or when the owner confirms it with
`factory decide confirm`, which refuses to run under an agent (the same check as `factory contracts approve`). A
piece is covered only when the words name its id or its plain name, or the owner confirms it. A role or piece the
caller asks for that the words do not name is refused, and a ready question for the owner is printed.

What relies on a decision checks it (decision_problem): `factory run --role R --override-model M --decision D`
and a role whose settings entry names `"decision": "D"` are refused when D does not cover R. `factory status` and
the owner report (`factory report --for owner`) echo every recorded decision: the words and what they cover.

The words themselves come from whoever runs `factory decide`; Factory cannot hear the owner, so it cannot tell
whether the words are really the owner's. It can only keep a decision from growing past its words.

Python 3.9, standard library only. Nothing here deletes or rewrites a file.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

DECISION_KIND = "owner_decision"
CONFIRM_KIND = "owner_decision_confirm"
WORDS_LIMIT = 600
# The words that name each role. Matched as whole words, case does not matter. Nothing else names a role.
ROLE_WORDS = {
    "maker": ("builder", "builders", "maker", "makers", "coder", "coders"),
    "planner": ("planner", "planners", "planning"),
    "plan-reviewer": ("plan reviewer", "plan reviewers", "plan review"),
    "test-writer": ("test writer", "test writers", "test writing"),
    "stuck-diagnosis": ("stuck diagnosis", "diagnosis", "diagnoser"),
    "checker": ("checker", "checkers"),
    "final-reviewer": ("final reviewer", "final review"),
    "public-reviewer": ("public reviewer",),
    "summaries": ("summaries", "summary writer", "summary writers"),
    "researcher": ("researcher", "researchers"),
    "explorer": ("explorer", "explorers"),
    "designer": ("designer", "designers"),
    "design-reviewer": ("design reviewer", "design reviewers", "design review"),
}
ALL_ROLES_WORDS = ("every role", "all roles", "all the roles", "every agent", "all agents", "all the agents")


class Problem(Exception):
    pass


def _norm(text):
    return " " + " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower())) + " "


def _says(words, phrase):
    return _norm(phrase) in _norm(words)


def roles_named(words, roles=None):
    """The roles the owner's words name (ROLE_WORDS), out of `roles` (default: every role in the table)."""
    pool = list(roles) if roles is not None else list(ROLE_WORDS)
    if any(_says(words, phrase) for phrase in ALL_ROLES_WORDS):
        return pool
    found = []
    for role in pool:
        names = ROLE_WORDS.get(role) or (role.replace("-", " "),)
        if any(_says(words, name) for name in names):
            found.append(role)
    return found


def _piece_names(build_dir):
    """{piece id: plain name} from the build's plan, or {} when it cannot be read."""
    try:
        info = json.loads((Path(build_dir) / "build.json").read_text(encoding="utf-8"))
        import sched
        pieces, _goals, _allowed = sched.load_plan(Path(info["repo"]))
        return {p["id"]: p["fields"].get("plain_name") or p["id"] for p in pieces}
    except Exception:
        return {}


def pieces_named(words, pieces, names=None):
    names = names or {}
    return [p for p in pieces if _says(words, p) or (names.get(p) and _says(words, names[p]))]


def _lines(build_dir):
    return [l for l in lib._trusted_lines(build_dir) if l.get("kind") in (DECISION_KIND, CONFIRM_KIND)]


def decisions(build_dir):
    """[{"decision", "words", "roles", "pieces", "refused_roles", "refused_pieces", "confirmed"}] in record order."""
    out, by_id = [], {}
    for line in _lines(build_dir):
        if line.get("kind") == DECISION_KIND and isinstance(line.get("decision"), str):
            item = {"decision": line["decision"], "words": line.get("words") or "", "start": line.get("start"),
                    "roles": list(line.get("roles") or []), "pieces": list(line.get("pieces") or []),
                    "refused_roles": list(line.get("refused_roles") or []),
                    "refused_pieces": list(line.get("refused_pieces") or []), "confirmed": []}
            by_id[item["decision"]] = item
            out.append(item)
        elif line.get("kind") == CONFIRM_KIND and line.get("by") == "owner" and line.get("decision") in by_id:
            item = by_id[line["decision"]]
            for key, value in (("roles", line.get("role")), ("pieces", line.get("piece"))):
                if isinstance(value, str) and value and value not in item[key]:
                    item[key].append(value)
                    item["confirmed"].append(value)
                    refused = "refused_" + key
                    item[refused] = [x for x in item[refused] if x != value]
    return out


def find(build_dir, ident):
    for item in decisions(build_dir):
        if item["decision"] == ident:
            return item
    return None


def ready_question(words, what):
    """The plain question the owner answers to widen a decision (what: "the planner", "the piece Price")."""
    return ('You said: "%s". Those words do not name %s. Should this also apply to %s?' % (
        " ".join(str(words).split())[:200], what, what))


def _role_text(role):
    return "the " + lib.role_label(role).lower()


def decision_problem(build_dir, ident, role=None, piece=None):
    """None when the decision `ident` covers the role (and the piece when given), else the plain refusal with the
    ready question for the owner."""
    item = find(build_dir, ident) if ident else None
    if item is None:
        return "there is no decision %s on the record (see: factory decide show)" % ident
    if role and role not in item["roles"]:
        return ("decision %s does not cover %s: its words do not name it and you have not confirmed it. %s If yes, "
                "run yourself: factory decide confirm %s --role %s" % (
                    ident, _role_text(role), ready_question(item["words"], _role_text(role)), ident, role))
    # a decision that names no piece is not about pieces; one that does covers only those
    if piece and (item["pieces"] or item["refused_pieces"]) and piece not in item["pieces"]:
        return ("decision %s does not cover the piece %s. %s If yes, run yourself: factory decide confirm %s --piece %s"
                % (ident, piece, ready_question(item["words"], "the piece " + piece), ident, piece))
    return None


def echo_lines(build_dir):
    """What `factory status` and the owner report show: each decision in the owner's words and what it covers."""
    out = []
    for item in decisions(build_dir):
        covers = ", ".join([_role_text(r) for r in item["roles"]] + ["the piece %s" % p for p in item["pieces"]])
        text = 'Decision %s: "%s" covers %s' % (item["decision"], item["words"], covers or "nothing yet")
        if item["confirmed"]:
            text += " (you confirmed %s)" % ", ".join(item["confirmed"])
        if item["refused_roles"] or item["refused_pieces"]:
            text += "; not covered, waiting for you: %s" % ", ".join(
                [_role_text(r) for r in item["refused_roles"]] + ["the piece %s" % p for p in item["refused_pieces"]])
        out.append(text + ".")
    return out


def _split(value):
    out = []
    for part in (value or "").split(","):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _cmd_record(args):
    words = " ".join(str(args.words or "").split())
    if not words:
        raise Problem("the decision needs the owner's words, for example: factory decide \"use the cheaper model "
                      "for builders\" --roles maker. Nothing was written.")
    if len(words) > WORDS_LIMIT:
        raise Problem("the owner's words are too long (%d characters; the limit is %d). Nothing was written."
                      % (len(words), WORDS_LIMIT))
    build = lib.select_build(args.build)
    asked_roles, asked_pieces = _split(args.roles), _split(args.pieces)
    named_roles = roles_named(words)
    roles = [r for r in asked_roles if r in named_roles] if asked_roles else named_roles
    refused_roles = [r for r in asked_roles if r not in named_roles]
    names = _piece_names(build.dir)
    named_pieces = pieces_named(words, asked_pieces, names)
    refused_pieces = [p for p in asked_pieces if p not in named_pieces]
    ident = "decision-%d" % (len([l for l in _lines(build.dir) if l.get("kind") == DECISION_KIND]) + 1)
    lib.append(build.dir, {"kind": DECISION_KIND, "actor": "orchestrator", "start": lib.now(), "decision": ident,
                           "words": words, "roles_asked": asked_roles, "pieces_asked": asked_pieces,
                           "roles": roles, "pieces": named_pieces, "refused_roles": refused_roles,
                           "refused_pieces": refused_pieces})
    print('factory: recorded %s, in the owner\'s words: "%s"' % (ident, words))
    print("factory: it covers %s" % (", ".join([_role_text(r) for r in roles] + ["the piece %s" % p
                                                                               for p in named_pieces]) or "no role"))
    for role in refused_roles:
        sys.stderr.write("factory: refused: the words do not name %s, so the decision does not cover it.\n"
                         % _role_text(role))
        print("Question for the owner: %s If yes, the owner runs: factory decide confirm %s --role %s"
              % (ready_question(words, _role_text(role)), ident, role))
    for piece in refused_pieces:
        sys.stderr.write("factory: refused: the words do not name the piece %s, so the decision does not cover it.\n"
                         % piece)
        print("Question for the owner: %s If yes, the owner runs: factory decide confirm %s --piece %s"
              % (ready_question(words, "the piece " + piece), ident, piece))
    return lib.EXIT.NO if (refused_roles or refused_pieces) else lib.EXIT.OK


def _cmd_confirm(args):
    contracts = __import__("contracts")
    build = lib.select_build(args.build)
    try:
        contracts._refuse_agents(build)
    except contracts.Problem as exc:
        raise Problem(str(exc).replace("approve or waive a contract", "widen a decision"))
    item = find(build.dir, args.decision)
    if item is None:
        raise Problem("there is no decision %s on the record. Nothing was written." % args.decision)
    if bool(args.role) == bool(args.piece):
        raise Problem("confirm one role (--role) or one piece (--piece). Nothing was written.")
    lib.append(build.dir, {"kind": CONFIRM_KIND, "actor": "owner", "by": "owner", "start": lib.now(),
                           "decision": args.decision, "role": args.role, "piece": args.piece})
    print('factory: the owner confirmed that %s ("%s") also covers %s' % (
        args.decision, item["words"], _role_text(args.role) if args.role else "the piece %s" % args.piece))
    return lib.EXIT.OK


def _cmd_show(args):
    build = lib.select_build(args.build)
    items = decisions(build.dir)
    if args.json:
        print(json.dumps(items, indent=2))
        return lib.EXIT.OK
    for text in echo_lines(build.dir) or ["No decisions on the record."]:
        print(text)
    return lib.EXIT.OK


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: decide: %s (try: factory decide --help)" % message,
                               "invalid arguments")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] == ["confirm"]:
            p = _Parser(prog="factory decide confirm", allow_abbrev=False)
            p.add_argument("decision")
            p.add_argument("--role")
            p.add_argument("--piece")
            p.add_argument("--build")
            return _cmd_confirm(p.parse_args(argv[1:]))
        if argv[:1] == ["show"]:
            p = _Parser(prog="factory decide show", allow_abbrev=False)
            p.add_argument("--json", action="store_true")
            p.add_argument("--build")
            return _cmd_show(p.parse_args(argv[1:]))
        p = _Parser(prog="factory decide", allow_abbrev=False)
        p.add_argument("words")
        p.add_argument("--roles")
        p.add_argument("--pieces")
        p.add_argument("--build")
        return _cmd_record(p.parse_args(argv))
    except Problem as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return lib.EXIT.NO


if __name__ == "__main__":
    sys.exit(main())
