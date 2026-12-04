#!/usr/bin/env python3
"""factory run --role and factory roles check: the kit builds every agent launch from the role.

    run --role <role> --input <file>   build the whole command from settings (G3.1)
    --override-model <name> --reason   another model, with a deviation on the record (G3.2)
    roles check                        refuse settings that hide a free model (G3.4)

factory.py imports this file lazily and calls main(argv). For `run --role` argv is the
arguments after `run`; for `roles check` it is the arguments after `roles`.
`roles resolve` belongs to another piece and is refused here as not installed.

Python 3.9, standard library only. Nothing here deletes a file.
"""

import argparse
import importlib
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

# The fixed text every agent prompt starts with (G3.3; rule 4, issue 21). Do not reword it: tests compare byte for
# byte. agents._execute puts it in front of every agent prompt that does not start with it (every launch path).
MACHINE_BOUNDARY_TEXT = (
    "Machine rules for every agent. They come before everything else.\n"
    "1. Do not search or list anything outside your work folder (your worktree) and the "
    "temporary folders you made. No disk-wide searches.\n"
    "2. Stop only processes you started yourself, by the process id you saved. "
    "Never stop processes by name or pattern.\n"
    "3. Do not open a browser window, and do not send notifications.\n"
    "4. Stay in your folder. To find a program or tool, use `which <name>` or `command -v <name>`; never search "
    "the home folder or the whole disk for it (no find / or find ~, no mdfind, no locate). Your sandbox closes the "
    "owner's personal folders (Desktop, Documents, Downloads, Pictures, Movies, Music, Library, iCloud Drive and "
    "other volumes), so a search there finds nothing.\n"
)
BOUNDARY_SEPARATOR = "\n"
NOTIFY_ENV = ("FACTORY_NOTIFY", "off")
TOOLS_FLAG = "--allowedTools"


def _fail(code, message, reason=None):
    raise lib.FactoryError(code, "factory: " + message, reason)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: %s (try: factory run --role <role> --input <file>)"
                               % message, "invalid arguments")


def _models(cfg):
    models = cfg.get("models")
    return [m for m in models if isinstance(m, dict) and m.get("name")] if isinstance(models, list) else []


def _model_entry(cfg, name):
    for entry in _models(cfg):
        if entry.get("name") == name:
            return entry
    return None


OUTSIDE_ROLES = lib.OUTSIDE_ROLES
BUILDER_ROLE = "maker"
PROMOTE_AFTER = 2


def _role_candidates(cfg, entry):
    """The role's own model first, then its fallbacks, each joined to its models-list entry."""
    raw = [{"runner": entry.get("runner"), "model": entry.get("model")}]
    fallback = entry.get("fallback")
    if isinstance(fallback, list):
        raw += [c for c in fallback if isinstance(c, dict)]
    out, seen = [], set()
    for c in raw:
        info = _model_entry(cfg, c.get("model"))
        if info is None:
            continue
        runner = c.get("runner") or info.get("runner")
        if (runner, info["name"]) in seen:
            continue
        seen.add((runner, info["name"]))
        level = info.get("level")
        out.append({"runner": runner, "model": info["name"], "company": info.get("company"),
                    "level": level if isinstance(level, (int, float)) and not isinstance(level, bool) else 0})
    return out


def _family(c):
    """Canonical company of a candidate: known vendors by runner/model words, else the company text."""
    fam = lib.model_family(c.get("runner"), c.get("model"))
    if fam in ("anthropic", "openai"):
        return fam
    company = c.get("company")
    if isinstance(company, str) and company.strip():
        text = company.strip().lower()
        if any(w in text for w in lib._ANTHROPIC_WORDS):
            return "anthropic"
        if any(w in text for w in lib._OPENAI_WORDS):
            return "openai"
        return " ".join(text.split())
    return fam


def _next_level(cands, base):
    """The candidates on the next distinct level above the base, whatever the gap."""
    higher = sorted({c["level"] for c in cands if c["level"] > base["level"]})
    return [c for c in cands if higher and c["level"] == higher[0]]


def _active_builder(config, builder_failures):
    """The builder model that is in use now (no probe): the configured one, or one level up after two failures."""
    roles = config.get("roles") if isinstance(config.get("roles"), dict) else {}
    maker = roles.get(BUILDER_ROLE)
    if not isinstance(maker, dict):
        return None
    cands = _role_candidates(config, maker)
    if not cands:
        return None
    if int(builder_failures or 0) >= PROMOTE_AFTER:
        up = _next_level(cands, cands[0])
        if up:
            return up[0]
    return cands[0]


class UsageLimitStop(Exception):
    """A model of the role is out of usage and every model left that answers is smaller (issue 13): Factory does not
    move the role down by itself; the owner is asked."""

    def __init__(self, role, model, said=""):
        Exception.__init__(self, "the %s model %s is out of usage" % (role, model))
        self.role, self.model, self.said = role, model, said or ""


def _out_of_usage(answer):
    """True when a probe's answer says the model stopped for a usage limit (a dict or object with usage_limit)."""
    if isinstance(answer, dict):
        return bool(answer.get("usage_limit"))
    return bool(getattr(answer, "usage_limit", False))


def resolve_role(config, role, probe, builder_failures=0, allow_lower=None):
    """Pick the most capable model of the role that answers (G3.5).

    Outside roles never use the active builder's company (G3.6). A builder that failed twice
    starts one level above its configured model (G3.8). probe(runner, model) -> bool, or an answer whose
    `usage_limit` says the model stopped for usage. Issue 13: once a model is out of usage, a smaller one is used
    only when allow_lower(candidate) says the owner allowed it (spending rules or an answered question); otherwise
    UsageLimitStop is raised and nothing smaller is launched.
    """
    roles = config.get("roles") if isinstance(config.get("roles"), dict) else {}
    entry = roles.get(role)
    if not isinstance(entry, dict):
        raise ValueError("unknown role %s" % role)
    cands = _role_candidates(config, entry)
    # Factory 5: in build mode the one plan review round is part of planning, so it may come from any company
    if role in OUTSIDE_ROLES and not (role == "plan-reviewer" and lib.is_build_mode(config)):
        active = None
        if isinstance(roles.get(BUILDER_ROLE), dict):
            try:
                active = resolve_role(config, BUILDER_ROLE, probe, builder_failures)
            except lib.FactoryError:
                active = _active_builder(config, builder_failures)
        if active is not None:
            banned = _family(active)
            cands = [c for c in cands if _family(c) != banned]
    order = sorted(cands, key=lambda c: -c["level"])
    if role == BUILDER_ROLE and cands:
        # The builder keeps its configured model until it fails twice.
        order = [cands[0]] + [c for c in order if c is not cands[0]]
    if role == BUILDER_ROLE and cands and int(builder_failures or 0) >= PROMOTE_AFTER:
        base = cands[0]
        up = _next_level(cands, base)
        if up:
            for c in up:
                if probe(c["runner"], c["model"]):
                    return dict(c)
            raise lib.FactoryError(lib.EXIT.USAGE, "factory: no promoted builder available for role %s "
                                   "(no model above %s answered)" % (role, base["model"]),
                                   "no promoted builder available")
        # Nothing sits above the configured model: the builder cannot move up, so it keeps its model.
    if len(order) == 1:
        # Nothing to choose between: the one model is launched and a real failure shows in the launch itself.
        return dict(order[0])
    out_of_usage = None
    for c in order:
        if out_of_usage is not None and c["level"] < out_of_usage["level"] and not (
                callable(allow_lower) and allow_lower(c)):
            continue  # issue 13: never smaller than a model that ran out of usage, unless the owner allowed it
        answer = probe(c["runner"], c["model"])
        if answer and not _out_of_usage(answer):
            return dict(c)
        if out_of_usage is None and _out_of_usage(answer):
            out_of_usage = dict(c, said=(answer.get("said") if isinstance(answer, dict) else "") or "")
    if out_of_usage is not None:
        raise UsageLimitStop(role, out_of_usage["model"], out_of_usage["said"])
    raise lib.FactoryError(lib.EXIT.USAGE, "factory: no model of role %s answered" % role,
                           "no model answered")


def _make_probe(cfg):
    """A model answers only when the real one-line request of preflight gets the right answer."""
    import preflight

    def probe(runner_name, model_name):
        try:
            found = preflight._probe(cfg, runner_name, model_name)
        except Exception:
            return False
        if found.get("ok"):
            return True
        # issue 13: say when the model did not answer because it is out of usage, so the picker never moves down
        if "credit" in str(found.get("reason") or "") or "rate limited" in str(found.get("reason") or ""):
            return {"usage_limit": True, "said": str(found.get("said") or found.get("reason") or "")}
        return False
    return probe


def _builder_failures(build, node):
    """Consecutive rejected verdicts of the piece, counted back from the newest line."""
    if not node:
        return 0
    count = 0
    for line in reversed(lib.read_jsonl_tail(Path(build.dir) / "trace.jsonl")):
        if line.get("kind") == "verdict" and line.get("node") == node:
            if line.get("verdict") == "approved":
                break
            count += 1
    return count


def cmd_resolve(argv):
    p = _Parser(prog="factory roles resolve")
    p.add_argument("--role", required=True)
    p.add_argument("--builder-failures", dest="builder_failures", type=int, default=0)
    args = p.parse_args(list(argv))
    cfg = lib.load_config(Path(os.getcwd()))[0]
    try:
        picked = resolve_role(cfg, args.role, _make_probe(cfg), args.builder_failures)
    except ValueError as exc:
        _fail(lib.EXIT.USAGE, str(exc), "unknown role")
    print("%s %s" % (picked["runner"], picked["model"]))
    return lib.EXIT.OK


def _settings_problem(cfg):
    """Plain reason when the models list is not safe to launch from, else None."""
    import difflib
    if "models" in cfg and not isinstance(cfg.get("models"), list):
        return "the models setting must be a list of model entries (found %s). Not launched." % type(cfg["models"]).__name__
    seen = set()
    for m in _models(cfg):
        name = m["name"]
        if name in seen:
            return "the model %s is listed twice in the settings (duplicate name). Keep one entry." % name
        seen.add(name)
        for field in ("free", "keeps_data"):
            if not isinstance(m.get(field), bool):
                return ("the model %s needs %s set to true or false in the settings (found %r). Not launched."
                        % (name, field, m.get(field)))
        for key in m:
            if key in ("free", "keeps_data"):
                continue
            norm = re.sub(r"[^a-z0-9]", "", str(key).lower())
            for target in ("free", "keepsdata"):
                if norm == target or (len(norm) >= 3 and (target in norm or
                                      difflib.SequenceMatcher(None, norm, target).ratio() >= 0.7)):
                    return ("the model %s has a key %r that looks like a misspelling of free or keeps_data. "
                            "Fix the spelling." % (name, key))
    return None


def _restricted(model, cfg, runner):
    """True when the model is free, may keep what it is sent, or its runner retains data."""
    if model.get("free") is True or model.get("keeps_data") is True:
        return True
    try:
        import agents
        return bool(agents._may_keep_data(cfg, runner, model.get("name")))
    except Exception:
        return False


def _free_named_without_mark(cfg):
    return [m["name"] for m in _models(cfg)
            if "free" in str(m["name"]).lower() and m.get("free") is not True]


def _is_claude(runner_name, cmd):
    """Claude by runner name, or by the program it runs, also behind wrappers such as env."""
    if runner_name == "claude":
        return True
    for part in cmd:
        text = str(part)
        if text.startswith("-"):
            break
        if "=" in text:
            continue
        if os.path.basename(text) == "claude":
            return True
    return False


_TOOLS_NAMES = ("--allowedtools", "--allowed-tools", "--allowed_tools")


def _with_empty_tools(cmd):
    """Keep the runner's command as given; make sure the allowed-tools setting is empty."""
    out = list(cmd)
    found = False
    i = 0
    while i < len(out):
        text = str(out[i])
        low = text.lower()
        if low in _TOOLS_NAMES:
            found = True
            if i + 1 < len(out):
                out[i + 1] = ""
            else:
                out.append("")
            i += 2
            continue
        if "=" in text and low.split("=", 1)[0] in _TOOLS_NAMES:
            found = True
            out[i] = text.split("=", 1)[0] + "="
        i += 1
    if found:
        return out
    # An empty tools setting the runner already carries (for example --tools "") is enough.
    for i, part in enumerate(out):
        text = str(part)
        if text.startswith("--") and text.split("=", 1)[0].lower().lstrip("-") == "tools":
            if text.endswith("=") or (i + 1 < len(out) and str(out[i + 1]) == "" and "=" not in text):
                return out
    return out + [TOOLS_FLAG, ""]


# Claude flags a research launch drops: they could open files, commands or other tools.
_RESEARCH_DROP_ONE = ("--tools", "--allowedtools", "--allowed-tools", "--disallowedtools", "--disallowed-tools",
                      "--permission-mode", "--add-dir", "--mcp-config", "--settings", "--agents", "--plugin-dir",
                      "--output-format")
_RESEARCH_DROP_FLAG = ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--verbose")


def _with_web_tools_only(cmd):
    """A Claude research launch: only web search and web reading, no MCP servers, whatever the settings say."""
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
        if name in _RESEARCH_DROP_ONE:
            skip = "=" not in text
            continue
        if low in _RESEARCH_DROP_FLAG:
            continue
        out.append(part)
    # stream-json shows each page the researcher fetched, so research can confirm its sources (item 9)
    return out + ["--tools", WEB_TOOLS, "--allowedTools", WEB_TOOLS, "--strict-mcp-config",
                  "--output-format", "stream-json", "--verbose"]


WEB_TOOLS = "WebSearch,WebFetch"


# Roles the engine never starts through `factory run --role`: the summary writer (factory plain)
# picks its own effort when it has none.
NO_EFFORT_NEEDED = ("summaries",)
EFFORT_EXAMPLE = "medium"


def effort_problem(role, entry):
    """Plain reason when a role the engine launches has no usable effort, else None."""
    if role in NO_EFFORT_NEEDED or not isinstance(entry, dict):
        return None
    effort = entry.get("effort")
    if isinstance(effort, str) and effort.strip():
        return None
    return 'roles.%s.effort is missing (for example "%s")' % (role, EFFORT_EXAMPLE)


def effort_problems(cfg):
    """Every effort problem in the settings, one plain reason per role, sorted by role."""
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    return [p for p in (effort_problem(role, entry) for role, entry in sorted(roles.items())) if p]


def _fill(cmd, model, effort):
    return [str(part).replace("{model}", str(model)).replace("{effort}", str(effort)) for part in cmd]


def _write_deviation(build, role, planned, actual, reason):
    lib.append(build.dir, {
        "kind": "deviation", "actor": "roles", "status": "done", "start": lib.now(), "end": lib.now(),
        "duration_s": 0, "rule": "role-model",
        "expected": "model %s from the settings for role %s" % (planned, role),
        "actual": "model %s" % actual, "decided_by": "caller", "reason": reason,
        "owner_told": "no", "approved_by": "none", "failure_class": "rule-override"})


def cmd_check(argv):
    cfg = lib.load_config(Path(os.getcwd()))[0]
    bad = _free_named_without_mark(cfg)
    if bad:
        _fail(lib.EXIT.USAGE, "the model %s has the word free in its name but is not marked free: true. "
              "Mark it, or rename it." % ", ".join(bad), "free-named model without the free mark")
    problem = _settings_problem(cfg)
    if problem:
        _fail(lib.EXIT.USAGE, problem, "model flags not true or false")
    names = [m["name"] for m in _models(cfg)]
    for role, entry in sorted((cfg.get("roles") or {}).items()):
        if isinstance(entry, dict) and entry.get("model") and names and entry["model"] not in names:
            _fail(lib.EXIT.USAGE, "role %s names the model %s, which is not in the models list"
                  % (role, entry["model"]), "role model not in models list")
    import design
    wrong = design.settings_problems(cfg)
    if wrong:
        _fail(lib.EXIT.USAGE, "the design settings have problems: %s" % "; ".join(wrong), "design settings wrong")
    missing = effort_problems(cfg)
    if missing:
        _fail(lib.EXIT.USAGE, "%s. Every role the engine starts needs an effort: low, medium, high or xhigh."
              % "; ".join(missing), "role without effort")
    print("roles check: ok")
    return lib.EXIT.OK


def _spending_guard(cfg, build, args, entry, planned, found_rules, spend):
    """Issue 13 and 35, before any launch: refuse while the role's usage question waits for the owner or the owner
    chose to wait; refuse a decision that does not cover this role; refuse a role whose settings now give it a
    smaller model than at plan approval without a basis; refuse an override to a smaller model made to save usage
    without the owner's rules, answer or decision. Returns the owner's unused "fallback once" answer, or None."""
    qid = spend.open_question(build.dir, args.role)
    if qid:
        _fail(lib.EXIT.NO, "the %s is waiting for your answer on its usage limit (question %s), so nothing was "
              "launched; answer it with factory spend answer %s --choice wait|fallback|raise|stop: %s"
              % (args.role, qid, qid, spend.MARK), "usage question open")
    waiting = spend.waiting_until(build.dir, args.role)
    if waiting:
        _fail(lib.EXIT.NO, "you chose to wait until %s for the %s's usage to come back, so nothing was launched: %s"
              % (waiting[1], args.role, spend.MARK), "waiting for usage")
    decide = importlib.import_module("decide")
    for ident in (args.decision, entry.get("decision")):
        if isinstance(ident, str) and ident:
            problem = decide.decision_problem(build.dir, ident, role=args.role, piece=args.node)
            if problem:
                _fail(lib.EXIT.NO, problem + ". Nothing was launched.", "decision does not cover this role")
    level = lambda name: spend.model_level(cfg, name)  # noqa: E731
    at = ((found_rules or {}).get("roles_at_approval") or {}).get(args.role)
    if isinstance(at, dict) and isinstance(at.get("level"), (int, float)) and level(planned) is not None \
            and level(planned) < at["level"] and not spend.rules_allow(cfg, found_rules, args.role, planned) \
            and not entry.get("decision"):
        _fail(lib.EXIT.NO, "the settings now give the %s the smaller model %s instead of %s, the one at plan "
              "approval, and neither your spending rules nor a decision of yours covers the %s (name one with "
              "\"decision\" in its settings). Nothing was launched." % (args.role, planned, at.get("model"), args.role),
              "role lowered after approval without a basis")
    once = spend.once_fallback(build.dir, args.role)
    if args.override_model:
        lower = level(args.override_model) is not None and level(planned) is not None \
            and level(args.override_model) < level(planned)
        for_cost = bool(spend.COST_WORDS_RE.search(args.reason or ""))
        allowed = (spend.rules_allow(cfg, found_rules, args.role, args.override_model) or bool(args.decision)
                   or (once is not None and once.get("model") == args.override_model))
        if lower and for_cost and not allowed:
            _fail(lib.EXIT.NO, "moving the %s down to %s to save usage needs your spending rules (factory spend set "
                  "--mode save --lower %s=<smallest model>), your answer to a usage question, or a decision of yours "
                  "that covers the %s (--decision). None is on the record. Nothing was launched."
                  % (args.role, args.override_model, args.role, args.role), "lowered to save usage without a basis")
        return None
    return once


def cmd_run_role(argv):
    p = _Parser(prog="factory run --role")
    p.add_argument("--role", required=True)
    p.add_argument("--model")
    p.add_argument("--override-model", dest="override_model")
    p.add_argument("--reason")
    p.add_argument("--input")
    p.add_argument("--call")
    p.add_argument("--node")
    p.add_argument("--label")
    p.add_argument("--iteration", type=int)
    p.add_argument("--timeout", type=float)
    p.add_argument("--cwd")
    p.add_argument("--group")
    p.add_argument("--build")
    p.add_argument("--builder-failures", dest="builder_failures", type=int, default=None)
    p.add_argument("--text-only", dest="text_only", action="store_true")
    p.add_argument("--research", action="store_true")
    p.add_argument("--explore")  # the explorer (explore.py): its session file in the build folder
    p.add_argument("--decision")
    p.add_argument("--design", choices=("references", "review"))  # the design step (design.py)
    p.add_argument("--images")
    args = p.parse_args(list(argv))

    if args.model is not None:
        _fail(lib.EXIT.USAGE, "--model is not allowed with --role: the role picks the model from the "
              "settings. Use --override-model with --reason to change it.", "--model typed with a role")
    if args.override_model is not None and not (args.reason and args.reason.strip()):
        _fail(lib.EXIT.USAGE, "--override-model needs --reason, so the change is on the record.",
              "override without reason")
    if args.input is None:
        _fail(lib.EXIT.USAGE, "a role launch needs --input <prompt file>", "role launch without input")

    cfg = lib.load_config(Path(os.getcwd()))[0]
    unmarked = _free_named_without_mark(cfg)
    if unmarked:
        _fail(lib.EXIT.USAGE, "the model %s has the word free in its name but is not marked free: true. "
              "Mark it, or rename it." % ", ".join(unmarked), "free-named model without the free mark")
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    entry = roles.get(args.role)
    if not isinstance(entry, dict):
        _fail(lib.EXIT.USAGE, "unknown role %s. Roles in the settings: %s" % (args.role, ", ".join(sorted(roles)) or "none"),
              "unknown role")
    effort = entry.get("effort")
    if isinstance(effort, str) and effort and not effort.strip():
        _fail(lib.EXIT.USAGE, "role %s has a blank effort in the settings. Set roles.%s.effort." % (args.role, args.role),
              "role with blank effort")
    if not effort:
        _fail(lib.EXIT.USAGE, "role %s has no effort in the settings. Set roles.%s.effort in factory.json "
              "(for example \"%s\")." % (args.role, args.role, EFFORT_EXAMPLE), "role without effort")
    planned = entry.get("model")
    if _model_entry(cfg, planned) is None:
        _fail(lib.EXIT.USAGE, "role %s uses the model %s, which is not in the models list of the settings"
              % (args.role, planned), "role model not in models list")
    chosen = args.override_model or planned
    pick_runner = None
    # An explicit --builder-failures is authoritative. Without it the piece's recorded rejections
    # are read from the trace, for every role, so outside roles see the same promoted builder.
    failures = args.builder_failures
    if failures is None:
        failures = 0
        if args.node:
            try:
                failures = _builder_failures(lib.select_build(args), args.node)
            except Exception:
                failures = 0
    build = lib.select_build(args)
    spend = importlib.import_module("spend")
    found_rules = spend.rules(build.dir)
    once = _spending_guard(cfg, build, args, entry, planned, found_rules, spend)
    if once is not None:
        # the owner's answer to a usage question: this one launch uses the named fallback
        chosen = once["model"]
        pick_runner = (_model_entry(cfg, chosen) or {}).get("runner")
        spend.mark_used(build.dir, once, args.call)
    elif not args.override_model:
        try:
            picked = resolve_role(cfg, args.role, _make_probe(cfg), failures,
                                  allow_lower=lambda c: spend.rules_allow(cfg, found_rules, args.role, c["model"]))
        except UsageLimitStop as stop:
            qid = spend.ask(build, cfg, args.role, args.node, stop.model, stop.said, args.call)
            _fail(lib.EXIT.NO, "the %s model %s is out of usage and Factory may not move the %s to a smaller model "
                  "by itself, so nothing was launched and no step was skipped; question %s: %s"
                  % (args.role, stop.model, args.role, qid, spend.MARK), "usage limit")
        chosen, pick_runner = picked["model"], picked["runner"]
    model = _model_entry(cfg, chosen)
    if model is None:
        _fail(lib.EXIT.USAGE, "the model %s is not in the models list of the settings" % chosen,
              "override model not in models list")
    runner_name = pick_runner or model.get("runner") or entry.get("runner")
    runner = (cfg.get("runners") or {}).get(runner_name)
    if not isinstance(runner, dict):
        _fail(lib.EXIT.USAGE, "the runner %s of model %s is not in the settings" % (runner_name, chosen),
              "runner not in settings")

    problem = _settings_problem(cfg)
    if problem:
        _fail(lib.EXIT.USAGE, problem, "model flag is not true or false")
    restricted = _restricted(model, cfg, runner_name)
    # --text-only (the contract review): the reviewer gets only the prompt. Its verified text-only command
    # when the runner has one, and always an empty folder to work in, never the project.
    session = None
    if args.explore is not None:
        # The explorer: only a session explore.py put in the build folder and on the sealed record, with the app it
        # explores already started on the call's own private port (explore.py, launch_problem)
        import explore
        session, problem = explore.launch_session(args.explore, lib.select_build(args).dir, args.call, args.role,
                                                   args.input)
        if problem:
            _fail(lib.EXIT.USAGE, problem, "explorer session not prepared by Factory")
        if not _is_claude(runner_name, _fill(runner.get("cmd") or [], chosen, effort)):
            _fail(lib.EXIT.USAGE, "the explorer runs only with the claude runner: it is the one Factory starts with "
                  "exactly one MCP server (the browser tool) and no other tools. Not launched.",
                  "explorer runner is not claude")
        if restricted or args.text_only or args.research:
            _fail(lib.EXIT.USAGE, "the explorer uses a browser tool, so it never runs on a free model, a model that may "
                  "keep what it is sent, or as a text-only or research call. Not launched.",
                  "explorer on a restricted model")
    text_only = bool(args.text_only) or restricted or args.research
    if args.design:
        # The design step (design.py): the designer gets exactly one reference server and no built-in tools, in an
        # empty folder; the design reviewer sees only its screenshots. Both use tools, so never a restricted model.
        import design
        if restricted:
            _fail(lib.EXIT.USAGE, "the model %s is free or may keep what it is sent, so it cannot be the %s: the "
                  "design roles use tools. Not launched." % (chosen, args.role), "restricted model in a design role")
        if args.design == "review" and not (args.images and Path(args.images).is_dir()):
            _fail(lib.EXIT.USAGE, "the design reviewer needs --images <folder of screenshots>. Not launched.",
                  "design review without images")
        text_only = True
    key = "text_only_cmd" if restricted or (args.text_only and runner.get("text_only_verified") is True
                                            and runner.get("text_only_cmd")) else "cmd"
    if args.research:
        # The researcher: its runner's research_cmd (web search and web reading only), an empty folder,
        # and a prompt that passes the research privacy gate (research.py). Never the build command.
        key = "research_cmd"
        if not isinstance(runner.get(key), list) or not runner.get(key):
            _fail(lib.EXIT.USAGE, "runners.%s.research_cmd is missing in the settings, so the %s role cannot "
                  "look anything up. Not launched." % (runner_name, args.role), "runner without research_cmd")
        if runner.get("research_verified") is not True:
            _fail(lib.EXIT.USAGE, "the research command of runner %s is not verified (runners.%s.research_verified "
                  "is not true). Confirm it allows only web search and web reading, then set it. Not launched."
                  % (runner_name, runner_name), "research command not verified")
    if args.design == "review":
        key = design.reviewer_cmd_key(runner_name) if isinstance(runner.get(design.reviewer_cmd_key(runner_name)),
                                                                  list) else "cmd"
    cmd = runner.get(key)
    if not isinstance(cmd, list) or not cmd:
        if restricted:
            _fail(lib.EXIT.USAGE, "the model %s is free or may keep what it is sent, so it needs "
                  "runners.%s.text_only_cmd in the settings. Not launched." % (chosen, runner_name),
                  "restricted model without text_only_cmd")
        _fail(lib.EXIT.USAGE, "runners.%s.cmd is missing in the settings" % runner_name, "runner without cmd")

    if restricted and not args.research and runner.get("text_only_verified") is not True:
        _fail(lib.EXIT.USAGE, "the model %s is free or may keep what it is sent, and the text-only command of "
              "runner %s is not verified (runners.%s.text_only_verified is not true). Not launched."
              % (chosen, runner_name, runner_name), "text-only command not verified")
    import agents
    user_text = agents._read_prompt(args.input)
    if restricted:
        found = list(lib.scan_text(user_text, cfg.get("private_patterns_file")))
        if re.search(r"(^|[\s\"'(=:,])~[A-Za-z0-9_.-]*/", user_text):
            found.append("home path")
        if found:
            _fail(lib.EXIT.USAGE, "the privacy scan found %d private-looking things in the input (%s), and %s "
                  "is free or may keep what it is sent. Not launched."
                  % (len(found), ", ".join(sorted(set(found))), chosen), "privacy scan found private text")
    if args.research:
        # Only a prompt factory research put on the sealed record, built from owner-approved text (red team 4,
        # item 7); the privacy scan runs again, and an unreadable private patterns file stops it.
        import research
        problem = research.launch_problems(user_text, cfg, lib.select_build(args).dir)
        if problem:
            _fail(lib.EXIT.USAGE, problem, "research prompt not approved or not plain public words")
    argv_out = _fill(cmd, chosen, effort)
    design_extra = {}
    if session is not None:
        argv_out = explore.explorer_argv(argv_out, session)
    elif args.design == "references":
        if not _is_claude(runner_name, argv_out):
            _fail(lib.EXIT.USAGE, "the designer must run on claude, whose per-call MCP setting gives it exactly one "
                  "reference server (runner %s). Not launched." % runner_name, "designer not on claude")
        try:
            server = design.references_server(cfg)
        except design.Problem as exc:
            _fail(lib.EXIT.USAGE, "%s. Not launched." % exc, "design reference server not usable")
        shown = sorted(str(p) for p in Path(args.images).iterdir() if p.suffix.lower() == ".png") \
            if args.images and Path(args.images).is_dir() else []
        argv_out = design.designer_argv(argv_out, server, images=bool(shown))
        design_extra = {"design": "designer", "references_mcp": server["name"], "references_url": server["url"],
                        "images": len(shown)}
    elif args.design == "review":
        images = sorted(str(p) for p in Path(args.images).iterdir() if p.suffix.lower() == ".png")
        try:
            argv_out = design.reviewer_argv(argv_out, runner_name, images, _is_claude(runner_name, argv_out))
        except design.Problem as exc:
            _fail(lib.EXIT.USAGE, "%s. Not launched." % exc, "design reviewer cannot see images")
        design_extra = {"design": "review", "images": len(images)}
    elif _is_claude(runner_name, argv_out):
        argv_out = _with_web_tools_only(argv_out) if args.research else _with_empty_tools(argv_out)
    prompt = MACHINE_BOUNDARY_TEXT + BOUNDARY_SEPARATOR + user_text
    if args.design == "references" and design_extra.get("images"):
        # the designer sees the pages as they are now as images in its one message: no file tool is needed
        prompt = design.stream_input(prompt, shown)

    if args.cwd and not Path(args.cwd).is_dir():
        _fail(lib.EXIT.MISSING, "--cwd folder not found: %s" % args.cwd, "--cwd folder not found")
    timeout = args.timeout if args.timeout else lib.timers_of(cfg)["default_cmd_timeout_s"]
    call = args.call or "%s.%s" % (args.role, uuid.uuid4().hex[:8])
    spec = {
        "kind": "agent_call", "actor": args.role, "call": call, "node": args.node, "label": args.label,
        "iteration": args.iteration, "model": chosen, "effort": effort, "runner": runner_name,
        "argv": argv_out, "input_text": prompt, "input_as_arg": False, "timeout": timeout,
        "group": args.group, "no_expected": not args.call,
        "extra": dict({"text_only": True} if text_only else {}, **({"research": True} if args.research else {}),
                      **design_extra),
    }
    if session is not None:
        spec["extra"] = {"explore": session["id"], "explore_ports": list(session["ports"])}
    if args.override_model:
        _write_deviation(build, args.role, planned, chosen, args.reason.strip())

    stopped = {}

    def finalize(exit_code, tail, fields):
        # The closing line repeats what was planned, so the last line of the call shows it too.
        fields.update({"model": chosen, "effort": effort, "runner": runner_name})
        if exit_code != 0 and spend.USAGE_RE.search(tail or ""):
            # issue 13: a usage stop is the owner's question, never a quiet switch to a smaller model
            fields["stop_reason"] = "usage_limit"
            stopped["said"] = (tail or "")[-2000:]
        return exit_code

    agents._check_agent_limit(cfg)
    saved = os.environ.get(NOTIFY_ENV[0])
    os.environ[NOTIFY_ENV[0]] = NOTIFY_ENV[1]
    try:
        if session is not None:
            # the explorer works in its own session folder; a usage stop is the owner's question like any other
            spec["cwd"] = session["work"]
            code = agents._execute(build, spec, finalize)
        elif args.design == "review":
            spec["cwd"] = os.path.realpath(args.images)  # the screenshots and nothing else
            code = agents._execute(build, spec, finalize)
        elif text_only:
            with tempfile.TemporaryDirectory(prefix="factory-research-" if args.research else "factory-design-"
                                             if args.design else "factory-text-only-") as empty:
                spec["cwd"] = empty
                code = agents._execute(build, spec, finalize)
        else:
            spec["cwd"] = args.cwd
            code = agents._execute(build, spec, finalize)
        if stopped:
            try:
                qid = spend.ask(build, cfg, args.role, args.node, chosen, stopped["said"], call)
                sys.stderr.write("factory: the %s stopped for a usage limit; Factory did not switch it to another model "
                                 "or skip the step; question %s: %s\n" % (args.role, qid, spend.MARK))
            except (spend.Problem, OSError, lib.FactoryError, subprocess.SubprocessError) as exc:
                sys.stderr.write("factory: the %s stopped for a usage limit and the question could not be opened (%s); "
                                 "nothing else was launched\n" % (args.role, exc))
        return code
    finally:
        if saved is None:
            os.environ.pop(NOTIFY_ENV[0], None)
        else:
            os.environ[NOTIFY_ENV[0]] = saved


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "check":
        return cmd_check(argv[1:])
    if argv and argv[0] == "resolve":
        return cmd_resolve(argv[1:])
    if any(a == "--role" or a.startswith("--role=") for a in argv):
        return cmd_run_role(argv)
    print("usage: factory run --role <role> --input <file> | factory roles check")
    return lib.EXIT.USAGE


if __name__ == "__main__":
    sys.exit(main())
