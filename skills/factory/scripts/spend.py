#!/usr/bin/env python3
"""factory spend: the owner's spending and usage rules, and the one question when usage runs out (issue 13).

    factory spend set --mode keep|save [--lower ROLE=MODEL ...] --note "..." [--build project/id]   (owner only)
    factory spend show [--json] [--build project/id]
    factory spend answer <question id> --choice wait|fallback|raise|stop [--model NAME] [--until TIME]
                         [--note "..."] [--build project/id]                                       (owner only)

Saving usage is the owner's setting, never the orchestrator's choice. At plan approval the owner records the rules
with `factory spend set`, which refuses to run under an agent (the same check as `factory contracts approve`):

  keep  (the default, also when nothing is set): no role is ever moved to a smaller model to save usage.
  save  each `--lower ROLE=MODEL` names a role that may be moved down, in the order given, and the smallest model it
        may go to (its floor, by the models list's `level`); never below that floor, and never any other role.

The rules also keep the model of each role at approval, so a settings change made later that gives a role a
smaller model is refused at launch unless these rules or an owner decision that covers that role allow it.

When a model call stops for a usage limit (USAGE_RE in what the program printed), or every model of a role that
answers is smaller than one that hit its limit, Factory does not launch anything smaller and does not skip the step.
It opens one plain owner question (`factory gate open`, gate "usage limit") with the choices: wait until the reset
time when the program said it, allow a named fallback once, raise the limit, or stop. Until the owner answers,
the role is not launched again. `factory spend answer` records the answer and closes the question: a fallback is
used for one launch only, and a wait refuses launches of that role until the time given.

When the gateway reaches the owner's limit on real calls to an outside service, the contract runs stop and the piece
asks one question (raise the limit with `factory contracts approve --call-limit`, or stop); nothing is skipped.

Python 3.9, standard library only. Nothing here deletes or rewrites a file.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

RULES_KIND = "spend_rules"
STOP_KIND = "usage_stop"
ANSWER_KIND = "spend_answer"
USED_KIND = "spend_fallback_used"
GATE = "usage limit"
MODES = ("keep", "save")
CHOICES = ("wait", "fallback", "raise", "stop")
# What a program prints when it stops for usage: Claude Code ("Claude AI usage limit reached|<time>", "You've hit
# your limit"), Codex ("You've hit your usage limit ... try again at 3:05 PM"), and the usual rate and quota words.
USAGE_RE = re.compile(r"(?i)usage[ _]limit|rate[ _]limit|\bquota\b|out of credits?|insufficient credits?|"
                      r"credit balance|hit your limit|limit (?:was )?reached|too many requests|\b429\b")
# Words that say a model change is made to save usage or money (a reason given with --override-model).
COST_WORDS_RE = re.compile(r"(?i)\b(usage|cost|costs|cheap\w*|sav(?:e|es|ing)|budget|quota|credits?|tokens?|"
                           r"spend\w*|money|price\w*|expensive|limits?)\b")
# The last line a usage stop prints; the driver reads it and opens no second question.
MARK = "a usage question is open for the owner"


class Problem(Exception):
    pass


# ---------------------------------------------------------------------------
# reading the record
# ---------------------------------------------------------------------------

def _trusted(build_dir):
    return lib._trusted_lines(build_dir)


def rules(build_dir):
    """The owner's newest spending rules, or None when none were set (then nothing is ever lowered)."""
    found = None
    for line in _trusted(build_dir):
        if line.get("kind") == RULES_KIND and line.get("by") == "owner":
            found = line
    return found


def model_level(cfg, name):
    for entry in cfg.get("models") or []:
        if isinstance(entry, dict) and entry.get("name") == name:
            level = entry.get("level")
            return level if isinstance(level, (int, float)) and not isinstance(level, bool) else 0
    return None


def rules_allow(cfg, found, role, model):
    """True when the owner's rules let `role` run on `model` to save usage: mode save, the role listed, the model at
    or above that role's floor."""
    if not found or found.get("mode") != "save":
        return False
    level = model_level(cfg, model)
    for item in found.get("lower") or []:
        if isinstance(item, dict) and item.get("role") == role:
            floor = model_level(cfg, item.get("floor"))
            return level is not None and floor is not None and level >= floor
    return False


def _questions(build_dir):
    """{question span id: its usage_stop line}."""
    return {l.get("question"): l for l in _trusted(build_dir) if l.get("kind") == STOP_KIND and l.get("question")}


def _answers(build_dir):
    return [l for l in _trusted(build_dir) if l.get("kind") == ANSWER_KIND and l.get("by") == "owner"]


def open_question(build_dir, role):
    """The id of the role's usage question that still waits for the owner, or None."""
    stops = [l for l in _trusted(build_dir) if l.get("kind") == STOP_KIND and l.get("role") == role]
    if not stops:
        return None
    spans = {s.get("span_id"): s for s in lib.read_build(build_dir)["spans"]}
    for line in reversed(stops):
        span = spans.get(line.get("question"))
        if span is not None and span.get("status") == "running":
            return line["question"]
    return None


def once_fallback(build_dir, role):
    """The owner's unused "fallback once" answer for this role ({"question", "model"}), or None."""
    used = {l.get("question") for l in _trusted(build_dir) if l.get("kind") == USED_KIND}
    for line in reversed(_answers(build_dir)):
        if line.get("role") == role and line.get("choice") == "fallback" and line.get("question") not in used:
            return line
    return None


def waiting_until(build_dir, role, now=None):
    """(epoch, plain time) while the owner's newest answer for this role is to wait and that time has not come."""
    now = time.time() if now is None else now
    for line in reversed(_answers(build_dir)):
        if line.get("role") != role:
            continue
        if line.get("choice") == "wait" and isinstance(line.get("until_epoch"), (int, float)) \
                and line["until_epoch"] > now:
            return line["until_epoch"], line.get("until") or _clock(line["until_epoch"])
        return None
    return None


def mark_used(build_dir, answer, call):
    lib.append(build_dir, {"kind": USED_KIND, "actor": "kit", "start": lib.now(), "question": answer.get("question"),
                           "role": answer.get("role"), "model": answer.get("model"), "call": call})


# ---------------------------------------------------------------------------
# the reset time a program printed
# ---------------------------------------------------------------------------

def _clock(epoch, now=None):
    now = time.time() if now is None else now
    text = time.strftime("%I:%M %p", time.localtime(epoch)).lstrip("0")
    if time.localtime(epoch).tm_yday != time.localtime(now).tm_yday:
        text = "tomorrow at " + text if epoch - now < 2 * 86400 else time.strftime("%B %d at ", time.localtime(
            epoch)) + text
    return text


_UNITS = {"h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "m": 60, "min": 60, "mins": 60,
          "minute": 60, "minutes": 60, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}


def reset_of(text, now=None):
    """(epoch or None, plain words or None): when the program said its usage comes back."""
    now = time.time() if now is None else now
    text = str(text or "")
    found = re.search(r"(?i)limit reached\|(\d{9,11})", text)
    if found:
        epoch = int(found.group(1))
        return epoch, _clock(epoch, now)
    found = re.search(r"(?i)(?:try again|retry|resets?|available again)\s+(?:in|after)\s+"
                      r"((?:\d+\s*[a-z]+[\s,]*(?:and\s+)?)+)", text)
    if found:
        total = 0
        for number, unit in re.findall(r"(\d+)\s*([a-z]+)", found.group(1).lower()):
            total += int(number) * _UNITS.get(unit, 0)
        if total > 0:
            return now + total, _clock(now + total, now)
    found = re.search(r"(?i)retry-after:\s*(\d+)", text)
    if found:
        return now + int(found.group(1)), _clock(now + int(found.group(1)), now)
    found = re.search(r"(?i)(?:try again at|resets? at|resets|reset at)\s+(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s?m\b",
                      text)
    if found:
        hour = int(found.group(1)) % 12 + (12 if found.group(3).lower() == "p" else 0)
        minute = int(found.group(2) or 0)
        here = time.localtime(now)
        epoch = time.mktime((here.tm_year, here.tm_mon, here.tm_mday, hour, minute, 0, 0, 0, -1))
        if epoch <= now:
            epoch += 86400
        return epoch, _clock(epoch, now)
    return None, None


def _until_of(text, now=None):
    """--until: a clock time (3:05 PM, 15:05) or a number of minutes from now (90m, 2h)."""
    now = time.time() if now is None else now
    value = str(text or "").strip().lower()
    found = re.fullmatch(r"(\d+)\s*(m|min|minutes|h|hours?)", value)
    if found:
        seconds = int(found.group(1)) * (3600 if found.group(2).startswith("h") else 60)
        return now + seconds
    found = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?\s?m?\.?", value)
    if found:
        hour = int(found.group(1))
        if found.group(3):
            hour = hour % 12 + (12 if found.group(3) == "p" else 0)
        if hour > 23:
            return None
        here = time.localtime(now)
        epoch = time.mktime((here.tm_year, here.tm_mon, here.tm_mday, hour, int(found.group(2) or 0), 0, 0, 0, -1))
        return epoch + 86400 if epoch <= now else epoch
    return None


# ---------------------------------------------------------------------------
# the question
# ---------------------------------------------------------------------------

def question_text(role, reset_words=None, fallback=None, allowed=()):
    """One plain owner question, short enough for the gate (300 characters), with the four choices."""
    who = lib.role_label(role).lower()
    when = ("at " + reset_words if reset_words[:1].isdigit() else reset_words) if reset_words else ""
    heads = ["The %s stopped because its AI service hit a usage limit%s." % (
        who, " that resets %s" % when if when else ""),
        "The %s stopped because its AI service hit a usage limit." % who]
    middle = "Factory did not switch it to a smaller model or skip a step."
    tails = []
    for name in ([fallback, None] if fallback else [None]):
        tails.append("Wait until it resets, allow %s once, raise the limit, or stop?" % (
            "the fallback %s" % name if name else "its fallback model"))
    for head in heads:
        for tail in tails:
            text = " ".join((head, middle, tail))
            if len(text) <= 300 and not lib.plain_check(text, allowed):
                return text
    return "The %s hit a usage limit. Wait, allow its fallback model once, raise the limit, or stop?" % who


def recommend_text(reset_words):
    if reset_words:
        return "Wait until the limit resets, then run the build again."
    return "Stop for now, and run the build again when your usage is back."


def fallback_for(cfg, role, model):
    """The first configured fallback of the role that is not the model that hit its limit, or None."""
    entry = (cfg.get("roles") or {}).get(role)
    if not isinstance(entry, dict):
        return None
    items = entry.get("fallback")
    for item in (items if isinstance(items, list) else [items] if isinstance(items, dict) else []):
        if isinstance(item, dict) and item.get("model") and item.get("model") != model:
            return item["model"]
    return None


def ask(build, cfg, role, node, model, said, call=None):
    """Record the usage stop and open its one owner question (or name the one already open). Returns the id."""
    already = open_question(build.dir, role)
    if already:
        return already
    epoch, words = reset_of(said)
    fallback = fallback_for(cfg, role, model)
    allowed = lib.plain_words_of(cfg)
    question = question_text(role, words, fallback, allowed)
    argv = [sys.executable, str(SCRIPT_DIR / "factory.py"), "gate", "open", "--name", GATE, "--question", question,
            "--recommend", recommend_text(words), "--build", "%s/%s" % (build.project, build.id)]
    if node:
        argv += ["--node", str(node)]
    env = dict(os.environ, FACTORY_ONE_WAIT_LINE="1")
    env.pop("FACTORY_NOTIFY", None)  # the owner's own question is a decision: it is sent like every other gate
    done = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, stdin=subprocess.DEVNULL)
    lines = (done.stdout or "").strip().splitlines()
    span_id = lines[0].strip() if done.returncode == 0 and lines else None
    if not span_id:
        raise Problem("the usage question could not be opened (%s)" % ((done.stderr or "").strip()[-200:] or
                                                                    "no reason given"))
    lib.append(build.dir, {"kind": STOP_KIND, "actor": "kit", "start": lib.now(), "role": role, "node": node,
                           "model": model, "call": call, "question": span_id, "reset": words,
                           "reset_epoch": epoch, "fallback": fallback})
    return span_id


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def _owner_only(build):
    contracts = __import__("contracts")
    try:
        contracts._refuse_agents(build)
    except contracts.Problem as exc:
        raise Problem(str(exc).replace("approve or waive a contract", "set the spending rules or answer a usage "
                                                                        "question"))


def _cfg():
    return lib.load_config(Path(os.getcwd()))[0]


def _cmd_set(args):
    if args.mode not in MODES:
        raise Problem("--mode must be keep or save. Nothing was written.")
    if not (args.note or "").strip():
        raise Problem("the spending rules need --note saying what the owner agreed to. Nothing was written.")
    cfg = _cfg()
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    lower = []
    for value in args.lower or []:
        role, equals, floor = str(value).partition("=")
        role, floor = role.strip(), floor.strip()
        if not equals or role not in roles:
            raise Problem("--lower must be ROLE=MODEL with a role from the settings (%s), got %s. Nothing was "
                          "written." % (", ".join(sorted(roles)) or "none", json.dumps(value)))
        if model_level(cfg, floor) is None:
            raise Problem("--lower names the model %s, which is not in the models list. Nothing was written." % floor)
        lower.append({"role": role, "floor": floor})
    if args.mode == "keep" and lower:
        raise Problem("--lower goes only with --mode save. Nothing was written.")
    if args.mode == "save" and not lower:
        raise Problem("--mode save needs at least one --lower ROLE=MODEL: the role that may be moved down and the "
                      "smallest model it may use. Nothing was written.")
    build = lib.select_build(args.build)
    _owner_only(build)
    at_approval = {}
    for role, entry in sorted(roles.items()):
        if isinstance(entry, dict) and entry.get("model"):
            at_approval[role] = {"model": entry["model"], "level": model_level(cfg, entry["model"])}
    lib.append(build.dir, {"kind": RULES_KIND, "actor": "owner", "by": "owner", "start": lib.now(),
                           "mode": args.mode, "lower": lower, "roles_at_approval": at_approval,
                           "note": args.note.strip()})
    if args.mode == "keep":
        print("factory: spending rules recorded: no role is moved to a smaller model to save usage.")
    else:
        print("factory: spending rules recorded: to save usage, in this order: %s; no other role is moved down." % (
            "; ".join("%s down to %s at the lowest" % (i["role"], i["floor"]) for i in lower)))
    return lib.EXIT.OK


def _cmd_show(args):
    build = lib.select_build(args.build)
    found = rules(build.dir)
    data = {"rules": found, "open_questions": [], "answers": _answers(build.dir)}
    for qid, line in _questions(build.dir).items():
        if open_question(build.dir, line.get("role")) == qid:
            data["open_questions"].append(line)
    if args.json:
        print(json.dumps(data, indent=2, default=str))
        return lib.EXIT.OK
    for text in summary_lines(build.dir):
        print(text)
    return lib.EXIT.OK


def summary_lines(build_dir):
    """Plain lines on the spending rules and the usage questions, for `spend show`, status and the owner report."""
    found = rules(build_dir)
    out = []
    if not found:
        out.append("Spending rules: not set, so no role is moved to a smaller model to save usage.")
    elif found.get("mode") == "keep":
        out.append("Spending rules (yours): keep every role on its model; nothing is lowered to save usage.")
    else:
        out.append("Spending rules (yours): to save usage, %s; no other role is lowered." % "; ".join(
            "%s down to %s at the lowest" % (i.get("role"), i.get("floor")) for i in found.get("lower") or []))
    for line in _answers(build_dir):
        extra = ""
        if line.get("choice") == "fallback":
            extra = " (%s, once)" % line.get("model")
        elif line.get("choice") == "wait" and line.get("until"):
            extra = " (until %s)" % line.get("until")
        out.append("Usage limit of the %s: you chose %s%s." % (lib.role_label(line.get("role")).lower(),
                                                               line.get("choice"), extra))
    return out


def _cmd_answer(args):
    if args.choice not in CHOICES:
        raise Problem("--choice must be wait, fallback, raise or stop. Nothing was written.")
    build = lib.select_build(args.build)
    stop = _questions(build.dir).get(args.question)
    if stop is None:
        raise Problem("there is no usage question with the id %s. Nothing was written." % args.question)
    if open_question(build.dir, stop.get("role")) != args.question:
        raise Problem("that usage question already has an answer. Nothing was written.")
    cfg = _cfg()
    fields = {"kind": ANSWER_KIND, "actor": "owner", "by": "owner", "start": lib.now(), "question": args.question,
              "role": stop.get("role"), "node": stop.get("node"), "choice": args.choice}
    answer = args.choice
    if args.choice == "fallback":
        model = args.model or stop.get("fallback")
        roles_mod = __import__("roles")
        entry = (cfg.get("roles") or {}).get(stop.get("role")) or {}
        names = [c["model"] for c in roles_mod._role_candidates(cfg, entry)[1:]] if isinstance(entry, dict) else []
        if not model or model not in names or model == stop.get("model"):
            raise Problem("a fallback must be one of the %s's configured fallbacks (%s). Nothing was written." % (
                lib.role_label(stop.get("role")).lower(), ", ".join(names) or "none"))
        fields["model"] = model
        answer = "allow %s once" % model
    elif args.choice == "wait":
        epoch = _until_of(args.until) if args.until else stop.get("reset_epoch")
        if args.until and epoch is None:
            raise Problem("--until must be a time such as 3:05pm or 15:05, or minutes or hours such as 90m or 2h. "
                          "Nothing was written.")
        if epoch is not None:
            fields.update({"until_epoch": epoch, "until": _clock(epoch)})
            answer = "wait until %s" % fields["until"]
        else:
            answer = "wait"
    elif args.choice == "raise":
        answer = "raise the limit"
    _owner_only(build)
    agents = __import__("agents")
    ns = argparse.Namespace(span_id=args.question, answer=answer + (". %s" % args.note.strip() if args.note else ""),
                            plain=None, build=args.build)
    agents._gate_close(ns)
    if args.note:
        fields["note"] = args.note.strip()
    lib.append(build.dir, fields)
    print("factory: recorded your answer for the %s: %s." % (lib.role_label(stop.get("role")).lower(), answer))
    if args.choice == "raise":
        print("factory: raise the limit where it lives (your plan with the AI company, or factory contracts approve "
              "--call-limit for outside services), then run the build again.")
    return lib.EXIT.OK


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: spend: %s (try: factory spend --help)" % message,
                               "invalid arguments")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    action = argv[0] if argv else ""
    try:
        if action == "set":
            p = _Parser(prog="factory spend set", allow_abbrev=False)
            p.add_argument("--mode", required=True)
            p.add_argument("--lower", action="append")
            p.add_argument("--note")
            p.add_argument("--build")
            return _cmd_set(p.parse_args(argv[1:]))
        if action == "show":
            p = _Parser(prog="factory spend show", allow_abbrev=False)
            p.add_argument("--json", action="store_true")
            p.add_argument("--build")
            return _cmd_show(p.parse_args(argv[1:]))
        if action == "answer":
            p = _Parser(prog="factory spend answer", allow_abbrev=False)
            p.add_argument("question")
            p.add_argument("--choice", required=True)
            p.add_argument("--model")
            p.add_argument("--until")
            p.add_argument("--note")
            p.add_argument("--build")
            return _cmd_answer(p.parse_args(argv[1:]))
        sys.stderr.write("usage: factory spend set|show|answer (try: factory spend --help)\n")
        return lib.EXIT.USAGE
    except Problem as exc:
        sys.stderr.write("factory: %s\n" % exc)
        return lib.EXIT.NO


if __name__ == "__main__":
    sys.exit(main())
