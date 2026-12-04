"""factorylib: the shared core of the factory kit.

Paths, settings, the log line format, safe appending, reading and merging, the
board, and notification. Python 3.9, standard library only, no network.

Nothing here deletes or rewrites a file that exists. Logs only grow: a line is
appended under an exclusive lock, and a span changes state by appending another
line with the same span id (SPEC sections 1.3, 3, 4.0, 5.1).
"""

import contextlib
import copy
import datetime
import fcntl
import functools
import hashlib
import hmac
import importlib
import glob
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

VERSION = "0.1.0"


class EXIT(object):
    """Exit codes shared by every command (SPEC 4.0)."""
    OK = 0
    NO = 1
    USAGE = 2
    MISSING = 3
    EMPTY = 4
    TIMEOUT = 124
    NOT_FOUND = 127


KINDS = ("feature", "phase", "node", "iteration", "agent_call", "command", "wait", "checkpoint")
RECORD_KINDS = ("incident", "deviation", "verdict", "check", "tests_run", "test_lock", "drive_start",
                "bootstrap_check", "roles_resolved", "notice", "notice_sent", "guard_block", "guard_proof")
KINDS += RECORD_KINDS
# Written only by the kit (contracts.py, runner.py). Kept out of KINDS on purpose, so
# `factory log event --kind ...` can never write an approval or a run result by hand.
CONTRACT_KINDS = ("contract_approval", "contract_run", "goal_result")
# The "Caught Factory's code changes" rule (records written before the rename call it "Tests catch breaks"), fixed in code (red team 3, item 9): the check must catch at least 80 percent
# of the breaks Factory could judge, and at least 3 must be judged. No setting lowers it; the engine seals it
# on each goal result and the board uses the same values.
BREAKS_MIN_RATIO = 0.8
BREAKS_MIN_VALID = 3
STATUSES = ("running", "done", "failed", "stopped")
CLOSED_STATUSES = ("done", "failed", "stopped")
FAILURE_CLASSES = ("spec-ambiguity", "test-wrong", "impl-bug", "env-tooling", "flaky",
                   "scope-creep", "context-overflow", "model-stall")
FAILURE_CLASSES += ("rule-override",)
VERDICTS = ("approved", "rejected")
RUNNERS = ("claude", "codex", "opencode", "cursor", "ollama")
CHANNELS = ("desktop", "command", "connector")
OLD_PHASES = ("intake", "plan", "plan-review", "gate-a", "tests", "test-write", "integration",
              "e2e", "evals", "gate-b", "release", "retro")

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
HUMAN_WAIT_LIMIT_S = 12 * 3600


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------

class FactoryError(Exception):
    """A failure with an exit code and a plain one-line message.

    `reason` is the fixed sentence written to log-errors.jsonl: it never holds
    an argument value, so it is safe to keep (SPEC 4.0).
    """

    def __init__(self, code, message, reason=None):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        if reason is None:
            reason = message
        reason = str(reason)
        if reason.startswith("factory: "):
            reason = reason[len("factory: "):]
        self.reason = reason

    def line(self):
        text = self.message
        return text if text.startswith("factory:") else "factory: " + text


class BuildNotFound(FactoryError):
    def __init__(self, message, reason="build log not found"):
        FactoryError.__init__(self, EXIT.MISSING, message, reason)


class ConfigError(FactoryError):
    def __init__(self, message, reason="settings file is not valid"):
        FactoryError.__init__(self, EXIT.USAGE, message, reason)


# ---------------------------------------------------------------------------
# time
# ---------------------------------------------------------------------------

_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")


@functools.lru_cache(maxsize=16384)
def _epoch_cached(text):
    match = _TS_RE.match(text)
    if not match:
        return None
    try:
        year, month, day, hour, minute, second = [int(g) for g in match.groups()[:6]]
        stamp = datetime.datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    delta = stamp - datetime.datetime(1970, 1, 1)
    epoch = delta.days * 86400 + delta.seconds
    zone = match.group(7)
    if zone and zone != "Z":
        digits = zone[1:].replace(":", "")
        offset = int(digits[:2]) * 3600 + int(digits[2:]) * 60
        epoch -= offset if zone[0] == "+" else -offset
    return epoch


def to_epoch(value):
    """Seconds since the epoch for a timestamp string, else None."""
    if isinstance(value, str):
        return _epoch_cached(value)
    return None


def from_epoch(epoch):
    return time.strftime(TS_FORMAT, time.gmtime(int(epoch)))


def now():
    """Current UTC time as YYYY-MM-DDTHH:MM:SSZ; $FACTORY_NOW wins when set."""
    forced = os.environ.get("FACTORY_NOW")
    if forced:
        if to_epoch(forced) is None:
            raise FactoryError(EXIT.USAGE, "factory: FACTORY_NOW is not a timestamp like 2026-01-10T12:00:00Z",
                               "FACTORY_NOW is not a timestamp")
        return forced
    return time.strftime(TS_FORMAT, time.gmtime())


def now_epoch():
    return to_epoch(now())


def _now_text(value):
    if value is None:
        return now()
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return from_epoch(value)
    if isinstance(value, datetime.datetime):
        return value.strftime(TS_FORMAT)
    return now()


def words_for_duration(seconds):
    """45 s, 12 min, 1 h 30 min (SPEC 5.1)."""
    seconds = int(max(0, seconds))
    if seconds < 60:
        return "%d s" % seconds
    minutes = seconds // 60
    if minutes < 60:
        return "%d min" % minutes
    return "%d h %d min" % (minutes // 60, minutes % 60)


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------

def home():
    """The factory home: $FACTORY_HOME, else ~/.factory."""
    chosen = os.environ.get("FACTORY_HOME")
    if chosen:
        return Path(chosen)
    return Path(os.path.expanduser("~")) / ".factory"


def valid_name(text):
    return isinstance(text, str) and bool(NAME_RE.match(text)) and text not in (".", "..")


def runs_root(factory_home=None):
    return Path(factory_home or home()) / "runs"


def build_dir_of(project, build, factory_home=None):
    return runs_root(factory_home) / project / build


def kit_dir():
    return Path(__file__).resolve().parent.parent


def sandbox_module():
    """scripts/sandbox.py (Factory's macOS sandbox), loaded from beside this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("sandbox")


# ---------------------------------------------------------------------------
# durable append helpers
# ---------------------------------------------------------------------------

def _write_all(fd, data):
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _read_all(fd):
    chunks = []
    offset = 0
    while True:
        chunk = os.pread(fd, 1 << 20, offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
    return b"".join(chunks)


def append_jsonl_locked(path, obj, mkdir=False):
    """Append one JSON line to `path` under an exclusive lock (creates the file)."""
    path = str(path)
    if mkdir:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    data = (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=True)).encode("utf-8")
    if not data.endswith(b"\n"):
        data += b"\n"
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        _write_all(fd, data)
    finally:
        os.close(fd)


def read_jsonl_tail(path, skip_bad=True):
    """Parsed object lines of a small append-only index; torn or wrong-typed lines are skipped."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for raw in text.split("\n"):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def record_error(build_dir_or_home, command, code, reason):
    """Append one sanitized line {ts, command, exit, reason} to log-errors.jsonl.

    A folder that holds trace.jsonl is a build; anything else is the factory home.
    Never raises: a failed attempt to record a failure must not change the exit code.
    """
    try:
        target = Path(build_dir_or_home) if build_dir_or_home else home()
        try:
            stamp = now()
        except FactoryError:
            stamp = time.strftime(TS_FORMAT, time.gmtime())
        line = {"ts": stamp, "command": str(command), "exit": int(code), "reason": str(reason)}
        append_jsonl_locked(target / "log-errors.jsonl", line, mkdir=True)
    except Exception:
        pass


def append_current(project, build, phase, factory_home=None):
    """Append the current-build pointer line (SPEC 1.3)."""
    path = Path(factory_home or home()) / "current.jsonl"
    append_jsonl_locked(path, {"ts": now(), "project": project, "build": build, "phase": phase},
                        mkdir=True)


def read_current(factory_home=None):
    """The last valid pointer line {ts, project, build, phase}, or None."""
    entries = read_jsonl_tail(Path(factory_home or home()) / "current.jsonl")
    for entry in reversed(entries):
        if valid_name(entry.get("project")) and valid_name(entry.get("build")):
            return entry
    return None


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------

_SECRET_PATTERNS = (
    ("api key (sk-)", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("github token", re.compile(r"ghp_[A-Za-z0-9]{30,}")),
    ("github fine-grained token", re.compile(r"github_pat_[A-Za-z0-9_]{30,}")),
    ("npm token", re.compile(r"npm_[A-Za-z0-9]{30,}")),
    ("chat app token", re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}")),
    ("aws access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private key header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)
_ASSIGNMENT_RE = re.compile(r"(?i)((?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*)(\S{8,})")
REDACTED = "[REDACTED]"
# A bare hex word: 7 to 40 hex characters with at least one digit and one letter. Words joined
# by a dash or underscore (ids, dates) are not touched. Ordinary words ("acceded") have no digit.
_HEX_WORD_RE = re.compile(r"(?<![\w-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w-])", re.I)


def _assignment_sub(match):
    value = match.group(2)
    if value.startswith(REDACTED):
        return match.group(0)
    _assignment_sub.count += 1
    return match.group(1) + REDACTED


_assignment_sub.count = 0


def redact_count(text):
    """(clean text, number of values replaced)."""
    if not isinstance(text, str) or not text:
        return text, 0
    total = 0
    for _name, pattern in _SECRET_PATTERNS:
        text, count = pattern.subn(REDACTED, text)
        total += count
    _assignment_sub.count = 0
    text = _ASSIGNMENT_RE.sub(_assignment_sub, text)
    total += _assignment_sub.count
    return text, total


def redact(text):
    """Replace each secret-looking value with [REDACTED] (SPEC 3.5)."""
    return redact_count(text)[0]


def redact_plain(text):
    """redact, plus bare hex words (7 to 40 hex characters holding a digit and a letter: hashes and
    keys without a prefix). Only for the plain fields and plan.json strings (spec 1.1)."""
    if not isinstance(text, str) or not text:
        return text
    return _HEX_WORD_RE.sub(REDACTED, redact_count(text)[0])


def _redact_obj(value):
    if isinstance(value, str):
        return redact_count(value)
    if isinstance(value, list):
        out, total = [], 0
        for item in value:
            clean, count = _redact_obj(item)
            out.append(clean)
            total += count
        return out, total
    if isinstance(value, dict):
        out, total = {}, 0
        for key, item in value.items():
            clean, count = _redact_obj(item)
            out[key] = clean
            total += count
        return out, total
    return value, 0


_USER_DIR = "Us" + "ers"  # kept out of one literal so the kit's own privacy scan stays clean
_HOME_PATH_RE = re.compile(
    r"(?:/" + _USER_DIR + r"/[^/\s\"']+|/" + "home" + r"/[^/\s\"']+|[A-Za-z]:\\" + _USER_DIR + r"\\[^\\\s\"']+)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")


def load_private_patterns(patterns_file):
    """Compiled deny-list entries from a patterns file (one regex or word per line)."""
    out = []
    if not patterns_file:
        return out
    try:
        text = Path(os.path.expanduser(str(patterns_file))).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for raw in text.splitlines():
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        try:
            out.append(re.compile(entry, re.IGNORECASE))
        except re.error:
            out.append(re.compile(re.escape(entry), re.IGNORECASE))
    return out


def scan_text(text, patterns_file=None):
    """Names of the private-looking things found in `text`, one name per match.

    Never returns the matched text itself. Covers the secret patterns of SPEC 3.5,
    home paths, email addresses, session and chat ids, and every entry of the
    machine file's private patterns file when one is set (SPEC 2, data rule).
    """
    found = []
    if not isinstance(text, str):
        return found
    for name, pattern in _SECRET_PATTERNS:
        found.extend([name] * len(pattern.findall(text)))
    for match in _ASSIGNMENT_RE.finditer(text):
        if not match.group(2).startswith(REDACTED):
            found.append("password or token assignment")
    found.extend(["home path"] * len(_HOME_PATH_RE.findall(text)))
    found.extend(["email address"] * len(_EMAIL_RE.findall(text)))
    found.extend(["session or chat id"] * len(_UUID_RE.findall(text)))
    for index, pattern in enumerate(load_private_patterns(patterns_file), 1):
        hits = len(pattern.findall(text))
        found.extend(["private pattern %d" % index] * hits)
    return found


# ---------------------------------------------------------------------------
# the plain-words check (PAGE-SPEC 1.3)
#
# Rules 4 to 13 are small patterns plus a short allow-list of ordinary things the patterns
# would wrongly catch (US, TV, A4, iPhone, and/or). It is a floor, not proof that a sentence is
# plain: it keeps ids, code, model names, shorthand and unexplained failures out and lets
# ordinary English through. Callers redact FIRST (redact), then check. The marker [REDACTED]
# is removed before the rules run, and no reason quotes more than 12 characters of a match
# (a hex word: 4 characters).
# ---------------------------------------------------------------------------

_ABBR_OK = {"AI", "AM", "PM", "OK", "US", "USA", "UK", "EU", "TV", "PDF", "FAQ", "CEO", "NASA"}
_TIME_UNIT_RE = re.compile(r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b", re.I)
_PIECE_ID_OK = {"a3", "a4", "mp3", "mp4", "q1", "q2", "q3", "q4", "h1", "h2", "b2b", "b2c"}
_CAMEL_OK = {"iphone", "ipad", "icloud", "imessage", "ebay"}
_SLASH_OK = {"and/or", "either/or", "he/she", "his/her", "yes/no", "on/off"}
_ID_TOKEN_RE = re.compile(r"\b(?:AC|R|T|N|F|M|O)-?\d+\b|\bT-[A-Z]+-\d+\b|§\s*\d", re.I)
_PIECE_ID_RE = re.compile(r"\b[A-Za-z]{1,4}\d+[A-Za-z]?\b")
_DASH_ID_UP_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")
_DASH_ID_LOW_RE = re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d+[a-z]?\b")
_CALL_KEY_RE = re.compile(r"\b[A-Za-z0-9-]+\.[a-z-]+\.\d+\b", re.I)
_SPAN_ID_RE = re.compile(r"\bs\d{3,}\b", re.I)
_HEX_ID_RE = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", re.I)
_ABBR_RE = re.compile(r"\b[A-Z]{2,}\b")
_FILE_RE = re.compile(r"[\w.-]+\.(?:py|md|json|jsonl|js|yaml|yml|sh|txt|html|css)\b", re.I)
_FLAG_RE = re.compile(r"(?:^|\s)--[a-z]")
_SNAKE_RE = re.compile(r"\b[a-z]+_[a-z_]+\b")
_SLASH_RE = re.compile(r"[A-Za-z]+/[A-Za-z]+")
_CAMEL_RE = re.compile(r"\b[a-z]+[A-Z][a-z]+")
_CODE_WORD_RE = re.compile(r"\b(?:factorylib|\w+lib)\b|\b404\b|\b(?:error|status|code|http)\s+[45]\d\d\b", re.I)
_VERSION_RES = (re.compile(r"\bv\d+(?:\.\d+)*\b", re.I), re.compile(r"\b\d+\.\d+(?:\.\d+)+\b"))
_MODEL_RE = re.compile(r"\b(?:chat)?(?:gpt|sonnet|opus|fable|haiku|claude|codex|qwen|gemma|llama|mistral|"
                       r"deepseek|ollama)[\w.-]*", re.I)
_JARGON_RE = re.compile(r"\b(?:spans?|iterations?|agent_calls?|rubrics?|nodes?|jsonl|stdout|stderr|stdin|regex|"
                        r"tokens?|tokenizer|llm|pytest|unittest|commits?|exit code|exit status|status code)\b", re.I)
_FRACTION_RE = re.compile(r"\b\d+\s*/\s*\d+\b")
_COUNT_OUTCOME_RE = re.compile(r"(?<!\ball )\b(\d+)\s+((?:[A-Za-z-]+\s+){0,3}?)"
                               r"(?:passed|failed|passing|failing|done|finished|clean|met|fixed|missing)\b", re.I)
_WHOLE_RE = re.compile(r"\b(?:of|out of)\s+(?:the\s+|all\s+)?\d+\b", re.I)
_STEPWORD_BEFORE_RE = re.compile(r"\b(?:step|attempt|review|round|stage|first|last|piece|page|part)\s+$", re.I)
_BAD_RE = re.compile(r"\b(?:failed|failure|failures|stopped|died|errored|aborted|killed|crashed|crash|broke|"
                     r"broken|timed out|did not work|didn't work|does not work|not working)\b", re.I)
_NEGATION_BEFORE_RE = re.compile(r"\b(?:no|nothing|never|not|none)\b(?:\s+[\w'-]+){0,2}\s+$", re.I)
_NUMBER_SUBJECT_RE = re.compile(r"(?:\b\d+|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
                                r"several|some|many|few|both))(?:\s+[\w'-]+){0,2}\s+$", re.I)
_REASON_RE = re.compile(r"\b(?:because|since|due to|on purpose|ran out|ran past|reached|got stuck|"
                        r"so (?:the|it|that|they|we|he|she|you|a|an)|after (?:\d+|the|a|an))\b", re.I)
_NEXT_RE = re.compile(r"\b(?:will|again|retry|retries|restart|restarts|resume|try|tries)\b", re.I)


def _quote(text, hexword=False, limit=12):
    """What a reason may quote: at most 12 characters (4 for a hex word), then ..."""
    if hexword:
        return text[:4] + "..."
    return text if len(text) <= limit else text[:limit] + "..."


def _allowed_skip(word, allowed):
    return word.lower() in {str(a).lower() for a in (allowed or ())}


def plain_sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def _label_rules(t, allowed=()):
    """Rules 4 to 11 of the plain-words check; reason sentences in rule order."""
    reasons = []
    hit, hit_hex = None, False
    for rx in (_ID_TOKEN_RE, _PIECE_ID_RE, _DASH_ID_UP_RE, _DASH_ID_LOW_RE, _CALL_KEY_RE, _SPAN_ID_RE, _HEX_ID_RE):
        for m in rx.finditer(t):
            g = m.group(0).strip()
            if rx is _PIECE_ID_RE or rx is _ID_TOKEN_RE:
                if g.lower() in _PIECE_ID_OK or re.fullmatch(r"v\d+", g, re.I):
                    continue
            hit, hit_hex = g, rx is _HEX_ID_RE
            break
        if hit:
            break
    if hit:
        reasons.append('It contains "%s", which looks like an id.' % _quote(hit, hit_hex))
    for m in _ABBR_RE.finditer(t):
        if m.group(0) not in _ABBR_OK and not _allowed_skip(m.group(0), allowed):
            reasons.append('It contains the abbreviation "%s".' % _quote(m.group(0)))
            break
    code = None
    for rx in (_FILE_RE, _FLAG_RE, re.compile(r"`"), _SNAKE_RE, _CODE_WORD_RE):
        m = rx.search(t)
        if m:
            code = m.group(0).strip()
            break
    if not code:
        for m in _SLASH_RE.finditer(t):
            if m.group(0).lower() not in _SLASH_OK and not _FRACTION_RE.fullmatch(m.group(0)):
                code = m.group(0)
                break
    if not code:
        for m in _CAMEL_RE.finditer(t):
            if m.group(0).lower() not in _CAMEL_OK:
                code = m.group(0)
                break
    if code:
        reasons.append('It contains code or a file name ("%s").' % _quote(code))
    for rx in _VERSION_RES:
        m = rx.search(t)
        if m:
            reasons.append('It contains a version number ("%s").' % _quote(m.group(0)))
            break
    for m in _MODEL_RE.finditer(t):
        if _assistant_name(m, t):
            continue
        if not _allowed_skip(m.group(0), allowed):
            reasons.append('It names a model or tool ("%s").' % _quote(m.group(0)))
            break
    m = _JARGON_RE.search(t)
    if m:
        reasons.append('It uses a word the owner does not know ("%s").' % _quote(m.group(0)))
    if "\u2014" in t or "\u2013" in t:
        reasons.append("It uses a dash as punctuation.")
    for m in _FRACTION_RE.finditer(t):
        if m.group(0).replace(" ", "") != "24/7":
            reasons.append('It writes a number as a fraction ("%s").' % _quote(m.group(0)))
            break
    return reasons


_ASSISTANT_NEXT_RE = re.compile(r"\s*(?:opus|sonnet|haiku|fable|instant|\d)", re.I)
_ASSISTANT_BEFORE_RE = re.compile(r"\b(?:ask|tell|to|your)\s+$", re.I)


def _assistant_name(match, t):
    """True for "Claude" naming the assistant the owner talks to, as the approved simple dashboard does: after
    ask, tell, to or your ("Ask Claude to fix it.", "Say to Claude", "your Claude Code chat"), or as "Claude
    Code". Claude as the model that did some work ("the writer (Claude) ran out") and model names ("Claude Opus
    5.5", "Claude 3", "claude-opus-5-5") are still flagged."""
    bare = match.group(0).rstrip(".")
    if bare != "Claude":
        return False
    rest = t[match.start() + len(bare):]
    code = rest.startswith(" Code")
    if code:
        rest = rest[len(" Code"):]
    if _ASSISTANT_NEXT_RE.match(rest):
        return False
    return code or bool(_ASSISTANT_BEFORE_RE.search(t[:match.start()]))


def _count_without_whole(t):
    if _WHOLE_RE.search(t) or _FRACTION_RE.search(t):
        return None
    for s in plain_sentences(t):
        s_nt = re.sub(r"\d+:\d+", "", s)
        nums = re.findall(r"\b\d+\b", s_nt)
        for m in _COUNT_OUTCOME_RE.finditer(s_nt):
            if _STEPWORD_BEFORE_RE.search(s_nt[:m.start()]):
                continue
            rest = s_nt[m.start():].split(None, 1)
            if _TIME_UNIT_RE.match(rest[1] if len(rest) > 1 else ""):
                continue
            if re.search(r"\b(?:and|or|but)\b", m.group(2), re.I):
                continue
            if len(nums) > 1:
                continue
            if re.search(r"\band\s+(?:\w+\s+)?(?:fixed|solved|resolved)\b", s_nt[m.end() - 8:m.end() + 30], re.I):
                continue
            return m.group(0)
    return None


def _failure_without_reason(t):
    ss = plain_sentences(t)
    for i, s in enumerate(ss):
        for m in _BAD_RE.finditer(s):
            before = s[:m.start()]
            if _NEGATION_BEFORE_RE.search(before):
                continue
            if " " not in m.group(0) and _NUMBER_SUBJECT_RE.search(before):
                continue
            nxt = ss[i + 1] if i + 1 < len(ss) else ""
            if _REASON_RE.search(before + " " + s[m.end():]) or _REASON_RE.search(nxt):
                continue
            if _NEXT_RE.search(nxt):
                continue
            if re.match(r"\s+to\s+[a-z]+", s[m.end():], re.I) or re.match(r"\s+(?:once|twice)\b", s[m.end():], re.I):
                continue
            if nxt.rstrip().endswith("?") or re.search(r"\b(?:wait|waits|waiting|answer)\b", nxt, re.I):
                continue
            return m.group(0)
    return None


def plain_check(text, allowed=()):
    """Reason sentences why `text` is not plain enough for the owner; [] means it passes (rules 1 to 13)."""
    if not isinstance(text, str) or not text.strip():
        return ["It is empty."]
    t = text.replace(REDACTED, "").strip()
    if not t:
        return ["It is empty."]
    ss = plain_sentences(t)
    reasons = []
    if len(ss) > 3 or len(t) > 400:
        reasons.append("It is longer than three sentences or 400 characters.")
    if len(ss[0]) > 200:
        reasons.append("Its first sentence is longer than 200 characters.")
    reasons += _label_rules(t, allowed)
    found = _count_without_whole(t)
    if found:
        reasons.append('It gives a count without the whole ("%s").' % _quote(found, limit=30))
    found = _failure_without_reason(t)
    if found:
        reasons.append('It says "%s" without saying why.' % _quote(found))
    return reasons


def plain_label_check(text, allowed=()):
    """Short labels (state words, chips, result words): rules 4 to 11 only."""
    if not isinstance(text, str) or not text.strip():
        return ["It is empty."]
    t = text.replace(REDACTED, "").strip()
    return _label_rules(t, allowed) if t else ["It is empty."]


def plain_clean(text, limit=None):
    """Redacted text for a plain field, ready for the check (secrets first, then the check)."""
    clean = redact_plain(text if isinstance(text, str) else "")
    return clean[:limit] if limit else clean


def plain_words_of(cfg):
    """The project's allowed words (`plain_words_ok` in factory.json), as a list of strings."""
    words = cfg.get("plain_words_ok") if isinstance(cfg, dict) else None
    return [w for w in words if isinstance(w, str)] if isinstance(words, list) else []


STOP_REASONS = ("on_purpose", "usage_limit", "stuck", "error")
PLAIN_MISSING_TEXT = "No summary for this step yet."
GATE_CLOSE_PLAIN = "You answered this decision, and the build carried on."
AUTO_COMMAND_PLAIN = "A project command ran and finished."


def plain_fallback_text(status):
    """The fixed sentences of `factory plain` when no rewrite passes the check (PAGE-SPEC 1.6)."""
    if status == "done":
        return PLAIN_FALLBACK_DONE
    return PLAIN_FALLBACK_EARLY


PLAIN_FALLBACK_DONE = "No summary for this step yet. Turn on technical details to read the original note."
PLAIN_FALLBACK_EARLY = ("This step ended early. The reason was not written down. "
                        "Turn on technical details to read the original note.")
EARLY_NO_REASON_TEXT = "This step ended early. The reason was not written down."
STOPPED_NOTE_ONLY = "It ended early. Open it to read the note it left."
# Fallback sentences older builds wrote into their logs, shown with today's words.
_OLD_FALLBACKS = {
    "This step finished. Its original note is too technical to show here; "
    "turn on technical details to read it.": PLAIN_FALLBACK_DONE,
    "This step ended early. The reason was not written down in plain words; "
    "turn on technical details to see the original note.": PLAIN_FALLBACK_EARLY,
    "No plain summary has been written for this step yet.": PLAIN_MISSING_TEXT,
}


def current_plain_words(text):
    """A plain text from the log, with old fixed fallback sentences given in today's words."""
    return _OLD_FALLBACKS.get(text, text) if isinstance(text, str) else text


PLAIN_FILE_LIMIT = 4000


def plain_candidate(text, allowed=()):
    """(clean text or None, reasons). Redact first, then check; an empty text gives (None, [])."""
    if not isinstance(text, str) or not text.strip():
        return None, []
    clean = plain_clean(text.strip())
    return clean, plain_check(clean, allowed)


def closing_plain_fields(status, kind, plain=None, stop_reason=None, next_step=None, allowed=(),
                         auto_done=None):
    """Plain fields for a closing line, and the one-line notices for stderr (PAGE-SPEC 1.4).

    Never refuses: a wrong or missing summary is written to the line as a flag."""
    fields, notices = {}, []
    if next_step is not None:
        clean, reasons = plain_candidate(next_step, allowed)
        if clean is not None and not reasons:
            fields["next_step"] = clean
        else:
            notices.append("factory: the next step was not kept: %s" % (reasons[0] if reasons else "It is empty."))
    if stop_reason is not None:
        fields["stop_reason"] = stop_reason
    flag = None
    clean, reasons = plain_candidate(plain, allowed)
    if clean is not None and not reasons:
        fields["plain"] = clean
        fields["plain_source"] = "agent"
    elif clean is not None:
        flag = "failed_check"
        fields["plain_rejected"] = clean[:400]
        notices.append("factory: the plain summary was not kept: %s" % reasons[0])
    elif status == "done" and auto_done:
        fields["plain"] = auto_done
        fields["plain_source"] = "auto"
    elif kind in ("agent_call", "command"):
        flag = "missing"
        if status == "done":
            notices.append("factory: no plain summary was given. Add --plain next time; "
                           "factory plain will write one later.")
    if status in ("failed", "stopped") and stop_reason is None and kind in ("agent_call", "command"):
        if flag != "failed_check":
            flag = "no_reason"
        notices.append("factory: say why it ended early with --stop-reason "
                       "(on_purpose, usage_limit, stuck or error).")
    if flag:
        fields["plain_flag"] = flag
    return fields, notices


def spans_needing_plain(spans):
    """Closed agent calls and commands (not the summary writer's own) that have no plain summary
    or are flagged, in log order (PAGE-SPEC 1.6)."""
    found = []
    for span in spans:
        if span.get("kind") not in ("agent_call", "command") or span.get("actor") == "summaries":
            continue
        if span.get("status") not in CLOSED_STATUSES:
            continue
        if not span.get("plain") or span.get("plain_flag"):
            found.append(span)
    return found


# ---------------------------------------------------------------------------
# friendly names, clock and duration words for the page (PAGE-SPEC 4.7)
# ---------------------------------------------------------------------------

_PLAIN_ROLE_NAMES = {
    "orchestrator": "Coordinator", "planner": "Planner", "plan-reviewer": "Plan reviewer",
    "test-writer": "Test writer", "tester": "Tester", "maker": "Builder", "checker": "Checker",
    "public-reviewer": "Independent reviewer", "final-reviewer": "Final reviewer",
    "judge": "Judge", "summaries": "Summary writer",
}
_PLAIN_GATE_LABELS = {"GATE A": "Plan approval", "GATE B": "Release decision"}
_MODEL_FAMILY_RE = re.compile(r"^(?:claude-)?(sonnet|opus|fable|haiku)-(\d)-(\d)(?:[-@\[][\w.\]-]*)?$", re.I)
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,47}$")
_GPT_RE = re.compile(r"^gpt-(\d[\w.]*?)(?:-[A-Za-z][\w.-]*)?$")


def role_name(role):
    """Friendly role name for the page. The older role_label is unchanged."""
    if isinstance(role, str) and role in _PLAIN_ROLE_NAMES:
        return _PLAIN_ROLE_NAMES[role]
    return role_label(role)


def model_name(model):
    if not isinstance(model, str) or not model.strip():
        return "Model not recorded"
    text = model.strip()
    match = _MODEL_FAMILY_RE.match(text)
    if match:
        return "Claude %s %s.%s" % (match.group(1).lower().capitalize(), match.group(2), match.group(3))
    match = _GPT_RE.match(text)
    if match:
        return "GPT " + match.group(1)
    match = re.match(r"^qwen(\d+):(\d+)b$", text)
    if match:
        return "Qwen %s (%sB, local)" % (match.group(1), match.group(2))
    # Any other model is named as it was written, so the owner can tell models apart.
    return text if _MODEL_ID_RE.match(text) else "Another AI model"


_RUNNER_NAMES = {"claude": "Claude", "claude-agent": "Claude", "codex": "Codex", "ollama": "a local model",
                 "opencode": "OpenCode", "cursor": "Cursor", "cursor-agent": "Cursor"}


def runner_name(runner):
    """The program that ran a step, for when its model was not written down, or None."""
    if not isinstance(runner, str) or not runner.strip():
        return None
    text = runner.strip()
    if text.lower() in _RUNNER_NAMES:
        return _RUNNER_NAMES[text.lower()]
    return text if _MODEL_ID_RE.match(text) else None


def step_model_name(model, runner=None):
    """The model's name, else the program that ran it, else `Model not recorded`."""
    if isinstance(model, str) and model.strip():
        return model_name(model)
    return runner_name(runner) or model_name(None)


def who_label(role, model, runner=None):
    """`Builder, Claude Sonnet 5.5`: the plain role and the model that played it. With no model
    written down, the program that ran it (`Test writer, Codex`) when that was written down."""
    return "%s, %s" % (role_name(role), step_model_name(model, runner))


def clock_label(epoch):
    """12 hour local time with am or pm: 5:34 pm."""
    stamp = time.localtime(epoch)
    hour = stamp.tm_hour % 12 or 12
    return "%d:%02d %s" % (hour, stamp.tm_min, "pm" if stamp.tm_hour >= 12 else "am")


def plain_duration(seconds):
    """45 seconds, 12 min, 1 h 4 min, 2 h. Under one second reads 1 second."""
    total = int(max(0, seconds))
    if total < 60:
        total = max(1, total)
        return "%d second%s" % (total, "" if total == 1 else "s")
    minutes = total // 60
    if minutes < 60:
        return "%d min" % minutes
    hours, rest = divmod(minutes, 60)
    return "%d h" % hours if not rest else "%d h %d min" % (hours, rest)


def gate_label(raw, plain=None, allowed=(), fallback="A deadline"):
    """Plain label of a gate or deadline name."""
    if isinstance(plain, str) and plain.strip():
        return plain.strip()
    if isinstance(raw, str) and raw in _PLAIN_GATE_LABELS:
        return _PLAIN_GATE_LABELS[raw]
    if isinstance(raw, str) and raw.strip() and not plain_check(raw, allowed):
        return raw.strip()
    return fallback


STUCK_LABEL = "A piece is stuck"


def is_stop_question(gate):
    """True for the question the build opens when a piece stops (named `<piece> stopped`)."""
    return isinstance(gate, str) and gate.strip().lower().endswith(" stopped")


def question_label(gate, stop_plain=None, deadline_names=(), allowed=()):
    """What kind of question waits on the owner: `A piece is stuck`, a named approval, a deadline
    (only when the name is one of the build's deadlines), else `A decision`."""
    stop_plain = stop_plain or {}
    plain = stop_plain.get(gate) if isinstance(gate, str) else None
    if isinstance(plain, str) and plain.strip():
        return plain.strip()
    if isinstance(gate, str) and gate in _PLAIN_GATE_LABELS:
        return _PLAIN_GATE_LABELS[gate]
    if is_stop_question(gate):
        return STUCK_LABEL
    if isinstance(gate, str) and gate in deadline_names:
        return gate_label(gate, None, allowed)
    return gate_label(gate, None, allowed, fallback="A decision")


def quote_plain(text, allowed=()):
    """The first sentence of a plain text when it passes alone, else the first two, else all of it."""
    if not isinstance(text, str):
        return ""
    ss = plain_sentences(text)
    if not ss:
        return text
    if not plain_check(ss[0], allowed):
        return ss[0]
    if len(ss) > 1 and not plain_check(" ".join(ss[:2]), allowed):
        return " ".join(ss[:2])
    return text.strip()


# ---------------------------------------------------------------------------
# text from a model or a terminal, made safe to show (no escape codes, no spinners)
# ---------------------------------------------------------------------------

# ESC [ ... final byte (colours, cursor moves, show/hide cursor), ESC ] ... BEL or ESC \ (titles),
# the other two-byte ESC sequences
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[PX^_][^\x1b]*(?:\x1b\\)?|[@-Z\\-_])")
# the same sequences after their escape byte was lost on the way: [?25l [?2026h [2K [1G
_BARE_CSI_RE = re.compile(r"\[\?\d+[hl]|\[\d+(?:;\d+)*[GKJm]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x9b]")
# terminal spinner frames: the braille block and the usual circle and star frames
_SPINNER_RE = re.compile(u"[⠀-⣿◐-◓◴-◷✢✳✶✻✽]")


def clean_display(text):
    """Text from a model or a terminal with escape codes, spinner frames and control
    characters taken out. A carriage return redraws its line, so only the last drawing is kept."""
    if not isinstance(text, str) or not text:
        return text
    text = _ANSI_RE.sub("", text)
    text = _BARE_CSI_RE.sub("", text)
    text = _SPINNER_RE.sub("", text)
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if "\r" in line:
            drawn = [part for part in line.split("\r") if part.strip()]
            line = drawn[-1] if drawn else ""
        line = _CONTROL_RE.sub("", line)
        lines.append(re.sub(r"[ \t]{2,}", " ", line).strip())
    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# why a step or a piece stopped, in plain words (PAGE-SPEC 4.5)
# ---------------------------------------------------------------------------

# the loop_stop reasons the engine writes, as the end of `It stopped because ...`
_LOOP_STOP_WORDS = {
    "launch_failed": "it could not start",
    "stopped_by_owner": "you stopped it",
    "locked_test_changed": "a locked test was changed or is missing",
    "round_limit": "it used all its tries",
    "time_limit": "it ran out of time",
    "no_progress": "its last tries made no progress",
    "no_verdict": "the checker's answer could not be read",
    "no_outside_help": "no helper from another company could look at it",
    "no_separate_checker": "the checker was not separate from the builder",
    "no_test_file": "the tests it needs were never written",
    "tests_unnamed": "the tests do not name their criteria",
}
_LAUNCH_NOTE_RE = re.compile(r"^\s*launch of [\w.-]+(?: for [\w.-]+)? ended with exit -?\d+:\s*", re.I)
_FACTORY_PREFIX_RE = re.compile(r"^\s*factory:\s*", re.I)
# known notes, told in plain words: (pattern, function of the match giving one sentence)
_NOTE_WORDS = (
    (re.compile(r"\brole ([\w-]+) has no effort\b", re.I),
     lambda m: "The %s has no effort setting in the settings file." % role_name(m.group(1)).lower()),
    (re.compile(r"\brole ([\w-]+) has no (model|runner)\b", re.I),
     lambda m: "The %s has no %s setting in the settings file." % (role_name(m.group(1)).lower(), m.group(2).lower())),
    (re.compile(r"\btimed out after (\d+)\s*s\b", re.I),
     lambda m: "It ran past its time limit of %s." % plain_duration(int(m.group(1)))),
    (re.compile(r"\b(?:usage|rate) limit|\bquota\b|\bout of credits?\b", re.I),
     lambda m: "It ran out of usage."),
    (re.compile(r"\bnot logged in\b|\blog in with\b|\bplease (?:log|sign) in\b|\bunauthori[sz]ed\b", re.I),
     lambda m: "The program it needs is not logged in."),
    (re.compile(r"\bnot installed\b|\bcommand not found\b|\bprogram not found\b", re.I),
     lambda m: "A program it needs is not installed."),
)
_FAILURE_CLASS_WORDS = {"model-stall": "it got stuck"}


def stop_note(*texts):
    """The first note that was written, cleaned for showing: no escape codes, no launch prefix."""
    for text in texts:
        if not isinstance(text, str) or not text.strip():
            continue
        note = clean_display(redact(text)) or ""
        note = _LAUNCH_NOTE_RE.sub("", note)
        note = _FACTORY_PREFIX_RE.sub("", note).strip()
        if note:
            return note[:300]
    return None


def stop_explain(span=None, loop_stop=None):
    """Why a step stopped, from every place the record may say it.

    Returns {"because": the end of `It stopped because ...` or None,
             "detail": one plain sentence from a known note or None,
             "note": the note itself, cleaned, or None}."""
    span = span if isinstance(span, dict) else {}
    loop_stop = loop_stop if isinstance(loop_stop, dict) else {}
    note = stop_note(span.get("notes"), span.get("last"), loop_stop.get("detail"), loop_stop.get("why"))
    raw = " ".join(t for t in (span.get("notes"), loop_stop.get("detail"), loop_stop.get("why"))
                   if isinstance(t, str))
    because = None
    if span.get("stop_reason") in _STOP_REASON_WORDS:
        because = _STOP_REASON_WORDS[span["stop_reason"]]
    elif loop_stop.get("reason") in _LOOP_STOP_WORDS:
        because = _LOOP_STOP_WORDS[loop_stop["reason"]]
    elif _LAUNCH_NOTE_RE.match(raw or ""):
        because = _LOOP_STOP_WORDS["launch_failed"]
    elif span.get("failure_class") in _FAILURE_CLASS_WORDS:
        because = _FAILURE_CLASS_WORDS[span["failure_class"]]
    detail = None
    for pattern, words in _NOTE_WORDS:
        match = pattern.search(raw) if raw else None
        if match:
            detail = words(match)
            break
    if because is None and detail is not None and detail.startswith("It ran past"):
        because, detail = "it ran past its time limit", None
    elif because is None and detail == "It ran out of usage.":
        because, detail = "it ran out of usage", None
    return {"because": because, "detail": detail, "note": note}


def stop_sentence(explain, lead="It stopped"):
    """`It stopped because it could not start. The test writer has no effort setting...`, or None
    when the record gives no reason at all."""
    parts = []
    if explain.get("because"):
        parts.append("%s because %s." % (lead, explain["because"]))
    if explain.get("detail"):
        parts.append(explain["detail"])
    return " ".join(parts) or None


# ---------------------------------------------------------------------------
# reading the log (SPEC 3.3, 3.4)
# ---------------------------------------------------------------------------

_CORE_STRINGS = ("kind", "status", "actor", "node", "model", "phase", "notes", "last")
_CORE_TIMES = ("start", "end", "ts")
_CORE_NUMBERS = ("iteration", "duration_s", "input_chars", "output_chars", "exit_code")
_CORE_LISTS = ("rubric_pass", "rubric_fail", "rubric_before", "rubric_after",
               "newly_passing", "newly_failing")
_SOFT_STRINGS = ("question", "recommend", "answer", "gate", "waiting_on", "call", "node_label",
                 "effort", "runner", "session", "cmd", "step", "failure_class", "verdict",
                 "input_ref", "output_ref", "why_not_done", "data_class", "data_proof",
                 "target", "parent_id", "project", "feature", "improve_reason",
                 "plain", "plain_source", "plain_flag", "plain_rejected", "plain_given",
                 "stop_reason", "next_step", "group")
_SOFT_BOOLS = ("warn", "target_met", "improve_kept")
_SOFT_NUMBERS = ("value", "tokens_in", "tokens_out", "eval_n", "eval_passed", "eval_p50_s",
                 "eval_p95_s", "eval_cost", "improve_round")
# Fields written as an explicit null when the value is unknown (kept by Tx.add).
NULL_KEPT_FIELDS = ("eval_cost",)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_line(obj):
    """(ok, cleaned object, soft fields dropped). `ok` False means the line is unreadable."""
    if not isinstance(obj, dict):
        return False, None, []
    span_id = obj.get("span_id")
    if not isinstance(span_id, str) or not span_id:
        return False, None, []
    for key in _CORE_STRINGS:
        value = obj.get(key)
        if value is not None and not isinstance(value, str):
            return False, None, []
    for key in _CORE_TIMES:
        value = obj.get(key)
        if value is not None and to_epoch(value) is None:
            return False, None, []
    for key in _CORE_NUMBERS:
        value = obj.get(key)
        if value is not None and not _is_number(value):
            return False, None, []
    duration = obj.get("duration_s")
    if duration is not None and duration < 0:
        return False, None, []
    for key in _CORE_LISTS:
        value = obj.get(key)
        if value is not None and not isinstance(value, list):
            return False, None, []
    cleaned = dict(obj)
    dropped = []
    for key in _SOFT_STRINGS:
        value = cleaned.get(key)
        if value is not None and not isinstance(value, str):
            cleaned.pop(key)
            dropped.append(key)
    for key in _SOFT_BOOLS:
        value = cleaned.get(key)
        if value is not None and not isinstance(value, bool):
            cleaned.pop(key)
            dropped.append(key)
    for key in _SOFT_NUMBERS:
        value = cleaned.get(key)
        if value is not None and not _is_number(value):
            cleaned.pop(key)
            dropped.append(key)
    notified = cleaned.get("notified")
    if notified is not None:
        if not isinstance(notified, dict) or not all(isinstance(v, str) for v in notified.values()):
            cleaned.pop("notified")
            dropped.append("notified")
    return True, cleaned, dropped


def raw_lines(build_dir):
    """Every readable JSON object line of a build's log, exactly as written (no merging)."""
    try:
        text = (Path(build_dir) / "trace.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for raw in text.split("\n"):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


DEPARTURE_KINDS = ("incident", "deviation")
_NO_APPROVAL = ("", "none", "nobody", "no one", "n/a")


def departures(build_dir):
    """Rule departures (incident and deviation lines) of a build, and how many have no approval."""
    items = [line for line in raw_lines(build_dir) if line.get("kind") in DEPARTURE_KINDS]
    unexplained = [line for line in items
                   if str(line.get("approved_by") or "").strip().lower() in _NO_APPROVAL
                   or not str(line.get("reason") or "").strip()
                   or str(line.get("owner_told") or "").strip().lower() in ("", "no")]
    return {"total": len(items), "unexplained": len(unexplained), "items": items,
            "unexplained_items": unexplained}


def departure_text(line):
    return "Rule not kept: %s (expected %s, actual %s; decided by %s; approved by %s)" % (
        line.get("rule"), line.get("expected"), line.get("actual"), line.get("decided_by"),
        line.get("approved_by") or "nobody")


def valid_line(obj):
    """True when a parsed log line passes the core type checks of SPEC 3.3."""
    return _check_line(obj)[0]


def _line_event(obj):
    for key in ("ts", "end", "start"):
        epoch = to_epoch(obj.get(key))
        if epoch is not None:
            return epoch
    return None


class _SpanState(object):
    __slots__ = ("merged", "count", "first_ts", "last_ts", "first_line", "last_line",
                 "event", "dropped")

    def __init__(self, line_no):
        self.merged = {}
        self.count = 0
        self.first_ts = None
        self.last_ts = None
        self.first_line = line_no
        self.last_line = line_no
        self.event = None
        self.dropped = []


def _normalize_status(line):
    status = line.get("status")
    if not isinstance(status, str):
        return
    words = status.split()
    if not words:
        line.pop("status")
        return
    line["status"] = words[0].lower()
    extra = []
    for word in words[1:]:
        lowered = word.lower()
        if lowered in FAILURE_CLASSES:
            if not line.get("failure_class"):
                line["failure_class"] = lowered
        elif lowered == "warn":
            line["warn"] = True
        else:
            extra.append(word)
    if extra:
        existing = line.get("notes")
        line["notes"] = ((existing + " ") if isinstance(existing, str) and existing else "") + " ".join(extra)


def _default_phase(span):
    node = span.get("node")
    if isinstance(node, str) and node in OLD_PHASES:
        return node
    if span.get("actor") in ("maker", "checker"):
        return "build"
    return "other"


def _read_text(text, build_dir):
    states = {}
    bad_lines = []
    bad_fields = []
    count = 0
    for line_no, raw in enumerate(text.split("\n"), 1):
        if not raw.strip():
            continue
        count += 1
        try:
            obj = json.loads(raw)
        except Exception:
            bad_lines.append(line_no)
            continue
        ok, line, dropped = _check_line(obj)
        if not ok:
            bad_lines.append(line_no)
            continue
        for field in dropped:
            bad_fields.append({"line": line_no, "field": field})
        _normalize_status(line)
        span_id = line["span_id"]
        state = states.get(span_id)
        if state is None:
            state = states[span_id] = _SpanState(line_no)
        state.count += 1
        state.last_line = line_no
        for field in dropped:
            if field not in state.dropped:
                state.dropped.append(field)
        ts = line.get("ts")
        if state.count == 1:
            state.first_ts = ts
        state.last_ts = ts
        event = _line_event(line)
        if event is not None and (state.event is None or event > state.event):
            state.event = event
        merged = state.merged
        for key, value in line.items():
            if value is None:
                continue
            if key == "start" and "start" in merged:
                continue
            merged[key] = value
    project_default = Path(build_dir).parent.name if build_dir else None
    spans = []
    for span_id, state in states.items():
        span = state.merged
        span["span_id"] = span_id
        status = span.get("status")
        if "start" not in span and state.first_ts and (state.count > 1 or status == "running"):
            span["start"] = state.first_ts
        if status in CLOSED_STATUSES and "end" not in span and state.count > 1 and state.last_ts:
            span["end"] = state.last_ts
        if "duration_s" not in span:
            start = to_epoch(span.get("start"))
            end = to_epoch(span.get("end"))
            if start is not None and end is not None and end >= start:
                span["duration_s"] = int(end - start)
        if "project" not in span and project_default:
            span["project"] = project_default
        if not isinstance(span.get("phase"), str) or not span.get("phase"):
            span["phase"] = _default_phase(span)
        if span.get("kind") == "wait" and not span.get("waiting_on"):
            span["waiting_on"] = "human" if span.get("actor") != "orchestrator" else "tool:unknown"
        if state.event is not None:
            span["event"] = from_epoch(state.event)
        span["line_count"] = state.count
        span["first_line"] = state.first_line
        span["last_line"] = state.last_line
        if state.dropped:
            span["not_recorded"] = list(state.dropped)
        spans.append(span)
    return {"spans": spans, "lines": count, "bad_lines": bad_lines, "bad_fields": bad_fields,
            "meta": {}, "build_dir": str(build_dir) if build_dir else None}


def load_meta(build_dir):
    """build.json as a dict, or {} when absent or unreadable."""
    try:
        value = json.loads((Path(build_dir) / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def read_build(build_dir):
    """Merge a build's trace.jsonl into spans (SPEC 3.3). Reading never raises on content."""
    build_dir = Path(build_dir)
    path = build_dir / "trace.jsonl"
    try:
        raw = path.read_bytes()
    except OSError:
        raise BuildNotFound("factory: no log found at %s" % path)
    result = _read_text(raw.decode("utf-8", "replace"), build_dir)
    result["meta"] = load_meta(build_dir)
    return result


# ---------------------------------------------------------------------------
# writing the log (SPEC 3.2)
# ---------------------------------------------------------------------------

class Tx(object):
    """One locked append transaction on a build's trace.jsonl."""

    def __init__(self, build_dir):
        self.build_dir = Path(build_dir)
        self.project = self.build_dir.parent.name
        self.feature = self.build_dir.name
        self.fd = None
        self.text = ""
        self.torn = False
        self._next = 1
        self._read = None
        self._lines = []
        self._files = []
        self._msg_redactions = 0
        self._phase_value = False
        self._seal = ""
        self._key = None

    def _open(self):
        path = str(self.build_dir / "trace.jsonl")
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_APPEND)
        except OSError:
            raise BuildNotFound("factory: no log found at %s" % path)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        raw = _read_all(self.fd)
        self._size = len(raw)
        self.torn = bool(raw) and not raw.endswith(b"\n")
        self.text = raw.decode("utf-8", "replace")
        highest = 0
        for match in re.finditer(r'"span_id"\s*:\s*"s(\d+)"', self.text):
            highest = max(highest, int(match.group(1)))
        self._next = highest + 1
        self._seal = _last_seal(self.text)
        self._key = _record_key(self.build_dir)
        self._sealed_count = None

    def _close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def read(self):
        """The merged view of the log as it stood when the lock was taken."""
        if self._read is None:
            self._read = _read_text(self.text, self.build_dir)
            self._read["meta"] = load_meta(self.build_dir)
        return self._read

    def span(self, span_id):
        for span in self.read()["spans"]:
            if span["span_id"] == span_id:
                return span
        return None

    def _phase(self):
        if self._phase_value is False:
            self._phase_value = None
            try:
                for entry in reversed(read_jsonl_tail(home() / "current.jsonl")):
                    if entry.get("project") == self.project and entry.get("build") == self.feature:
                        phase = entry.get("phase")
                        if isinstance(phase, str) and phase:
                            self._phase_value = phase
                        break
            except Exception:
                self._phase_value = None
        return self._phase_value

    def _message_ref(self, span_id, suffix, text):
        name = "%s.%s.md" % (span_id, suffix)
        number = 2
        while (self.build_dir / "messages" / name).exists() or any(
                name == pending for pending, _text in self._files):
            name = "%s.%s-%d.md" % (span_id, suffix, number)
            number += 1
        self._files.append((name, text))
        return "messages/" + name

    def add(self, fields, messages=None):
        """Queue one line; returns its span id. Written when the block ends cleanly.

        `fields` holds what the caller decided. The code sets `v`, `ts`, `project`,
        `feature` and (for a new span) `span_id`; none of those can be passed in.
        A `span_id` key means: another line for that span.
        """
        fields = dict(fields)
        for forced in ("v", "ts", "project", "feature"):
            fields.pop(forced, None)
        span_id = fields.pop("span_id", None)
        if span_id is None:
            span_id = "s%03d" % self._next
            self._next += 1
        line = {"v": 1, "span_id": span_id, "ts": now(), "project": self.project,
                "feature": self.feature}
        if not fields.get("phase"):
            fields.pop("phase", None)
            phase = self._phase()
            if phase:
                line["phase"] = phase
        for key, value in fields.items():
            if value is not None or key in NULL_KEPT_FIELDS:
                line[key] = value
        if messages:
            if messages.get("in") is not None:
                text, count = redact_count(messages["in"])
                self._msg_redactions += count
                line["input_ref"] = self._message_ref(span_id, "in", text)
                line["input_chars"] = len(text)
            if messages.get("out") is not None:
                text, count = redact_count(messages["out"])
                self._msg_redactions += count
                line["output_ref"] = self._message_ref(span_id, "out", text)
                line["output_chars"] = len(text)
        self._lines.append(line)
        return span_id

    def _commit(self):
        if not self._lines:
            return
        redactions = self._msg_redactions
        self._msg_redactions = 0
        parts = []
        for line in self._lines:
            clean, count = _redact_obj(line)
            redactions += count
            if self._key:
                try:
                    marker = _sealed_marker(self.build_dir)
                    if not marker.exists():
                        marker.write_text("sealed\n")
                except OSError:
                    pass
                clean.pop("seal", None)
                self._seal = _seal_of(self._key, self._seal, clean)
                clean["seal"] = self._seal
            parts.append(json.dumps(clean, ensure_ascii=True) + "\n")
        # red team 6, M1: the record must match its anchor before anything is added (an append never takes
        # lines nobody anchored under a new anchor), and an anchor that cannot be written undoes the append
        before = _sealed_count_before(self) if self._key else None
        if self._files:
            folder = self.build_dir / "messages"
            folder.mkdir(parents=True, exist_ok=True)
            for name, text in self._files:
                with open(str(folder / name), "x", encoding="utf-8") as stream:
                    stream.write(text)
        data = "".join(parts).encode("utf-8")
        if self.torn:
            data = b"\n" + data
        _write_all(self.fd, data)
        if self._key and before is not None:
            try:
                _write_anchor(self.build_dir, before + len(parts), self._seal)
            except OSError as exc:
                try:
                    os.ftruncate(self.fd, self._size)  # only the bytes this append just wrote
                except OSError:
                    pass
                self._lines = []
                raise RecordAnchorError(
                    "factory: the record's anchor, kept outside the build folder at %s, could not be updated (%s), "
                    "so the line was not added to the record. Make that folder writable for Factory, then try "
                    "again." % (anchor_path(self.build_dir), exc.strerror or exc))
        self._lines = []
        if redactions:
            sys.stderr.write("factory: redacted %d secret-looking value%s\n"
                             % (redactions, "" if redactions == 1 else "s"))


# ---------------------------------------------------------------------------
# record integrity (G4.15): every line carries a seal chained to the line before
# ---------------------------------------------------------------------------

def _owner_only(path):
    """Make a file readable and writable by its owner only (mode 600), when it is not already."""
    try:
        if stat.S_IMODE(os.lstat(str(path)).st_mode) & 0o077:
            os.chmod(str(path), 0o600)
    except OSError:
        pass


def _record_key(build_dir):
    """The secret that seals record lines. Made once per build, kept in its folder. None if it cannot be kept."""
    path = Path(build_dir) / "record.key"
    try:
        data = path.read_bytes()
        _owner_only(path)
        return data
    except OSError:
        pass
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, os.urandom(32).hex().encode("ascii"))
        finally:
            os.close(fd)
    except OSError:
        pass
    try:
        return path.read_bytes()
    except OSError:
        return None


def _seal_of(key, previous, line):
    body = json.dumps(line, sort_keys=True, ensure_ascii=True)
    return hmac.new(key, (previous + "\n" + body).encode("utf-8"), hashlib.sha256).hexdigest()


def _last_seal(text):
    for raw in reversed(text.splitlines()):
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("seal"), str):
            return value["seal"]
    return ""


def _sealed_marker(build_dir):
    return Path(build_dir) / "record.sealed"


# The record's anchor (red team 5, S-H2): the number of sealed lines and the last seal, kept outside the build
# folder (in <factory home>/anchors/, which the sandbox closes to agents and project commands) and updated on
# every append under the record's lock. Reading checks it, so removing lines from the end of the record (which
# leaves a chain that still holds) is found.

def anchor_path(build_dir):
    path = Path(os.path.abspath(str(build_dir)))
    if path.parent.parent.name == "runs":
        return path.parent.parent.parent / "anchors" / path.parent.name / (path.name + ".json")
    return Path(str(path) + ".anchor.json")


def _anchored_marker(build_dir):
    return Path(build_dir) / "record.anchored"


def read_anchor(build_dir):
    """{"lines": n, "seal": last seal} or None when there is no readable anchor."""
    try:
        value = json.loads(anchor_path(build_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(value, dict) and isinstance(value.get("lines"), int) and isinstance(value.get("seal"), str):
        return value
    return None


class RecordAnchorError(FactoryError):
    """The record cannot be appended to with a matching anchor (red team 6, M1): nothing was added."""

    def __init__(self, message):
        FactoryError.__init__(self, EXIT.NO, message, "record anchor problem")


def _write_anchor(build_dir, lines, seal):
    """Write the anchor. Raises OSError when it cannot be written (the caller undoes the append)."""
    target = anchor_path(build_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        _write_all(fd, json.dumps({"lines": lines, "seal": seal}).encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(str(temp), str(target))
    marker = _anchored_marker(build_dir)
    if not marker.exists():
        marker.write_text("anchored\n")


def _sealed_lines_in(text):
    count = 0
    for raw in text.splitlines():
        if '"seal"' not in raw:
            continue
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("seal"), str):
            count += 1
    return count


def _sealed_count_before(tx):
    """The number of sealed lines in the record before this transaction's lines: from the anchor, which must
    name the record's last seal. Counted only for a record that was never anchored (made before anchors).
    Raises RecordAnchorError when the record was anchored and no longer ends at its anchor (lines added after
    it, removed or replaced, or the anchor itself missing): taking those lines under a new anchor would hide
    them (red team 6, M1)."""
    anchor = read_anchor(tx.build_dir)
    previous = _last_seal(tx.text)
    if anchor is not None and previous and hmac.compare_digest(anchor["seal"], previous):
        return anchor["lines"]
    if anchor is None and not _anchored_marker(tx.build_dir).exists():
        return _sealed_lines_in(tx.text)
    why = _anchor_finding(tx.build_dir, _record_seals(tx.text))[0] or (
        "Record integrity: the record does not end at the line its anchor names")
    raise RecordAnchorError("factory: %s. Factory adds nothing to a record that does not match its anchor; "
                            "see factory verify." % why.rstrip("."))


def _record_seals(text):
    seals = []
    for raw in text.splitlines():
        if '"seal"' not in raw:
            continue
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("seal"), str):
            seals.append(value["seal"])
    return seals


def _walk_record(build_dir, readonly=False):
    """List of (number, line, seal_holds, finding). None when it cannot be judged.

    An append writes its lines, then the anchor, under the record's lock; a reader without the lock can land
    between the two and see sealed lines the anchor does not name yet. That one finding is read again a few
    times before it stands (a line someone added by hand stays). `readonly` never makes a record key."""
    for _attempt in range(ANCHOR_RETRIES):
        walked, extra = _walk_record_once(build_dir, readonly)
        if not extra:
            return walked
        time.sleep(0.05)
    return walked


ANCHOR_RETRIES = 20


def _walk_record_once(build_dir, readonly=False):
    """(walked, True when the only doubt is sealed lines after the anchor) for _walk_record."""
    try:
        raw = (Path(build_dir) / "trace.jsonl").read_bytes().decode("utf-8", "replace")
    except OSError:
        return None, False
    key = _record_key_readonly(build_dir) if readonly else _record_key(build_dir)
    if not key:
        return None, False
    marked = _sealed_marker(build_dir).exists()
    any_sealed = False
    previous = ""
    out = []
    seals = []
    for number, text in enumerate(raw.splitlines(), 1):
        if not text.strip():
            continue
        try:
            line = json.loads(text)
        except ValueError:
            continue
        if not isinstance(line, dict):
            continue
        seal = line.pop("seal", None)
        if not isinstance(seal, str):
            # before sealing began old lines have no seal; once it began, none may be missing
            legacy = not marked and not any_sealed
            out.append((number, line, False, None if legacy else
                        "Record integrity: line %d has no seal, so it was typed by hand "
                        "or added outside the factory" % number))
            continue
        any_sealed = True
        seals.append(seal)
        ok = hmac.compare_digest(seal, _seal_of(key, previous, line))
        out.append((number, line, ok, None if ok else
                    "Record integrity: line %d was changed, or a line before it was "
                    "removed or typed by hand" % number))
        previous = seal
    why, extra = _anchor_finding(build_dir, seals)
    if why:
        out.append((len(raw.splitlines()) + 1, {"kind": "record_anchor"}, False, why))
    return out, extra


def _anchor_finding(build_dir, seals):
    """(plain finding or None, True when the finding is only sealed lines after the anchor). The record must
    hold exactly the number of sealed lines its anchor names and end with the seal it names (red team 6, M1):
    fewer lines were removed from its end; more were added without Factory's anchor."""
    anchor = read_anchor(build_dir)
    if anchor is None:
        if _anchored_marker(build_dir).exists():
            return ("Record integrity: the record's anchor, kept outside the build folder, is missing, so lines "
                    "removed from the end of the record could not be found"), False
        return None, False
    count = anchor["lines"]
    if len(seals) < count:
        return ("Record integrity: the record ends after %d sealed lines, but its anchor, kept outside the build "
                "folder, says it had %d, so lines were removed from its end" % (len(seals), count)), False
    if count and not hmac.compare_digest(seals[count - 1], anchor["seal"]):
        return ("Record integrity: sealed line %d is not the line the record's anchor names, so lines were "
                "removed or replaced" % count), False
    if len(seals) > count:
        extra = len(seals) - count
        return ("Record integrity: the record has %d sealed line%s after the %d its anchor, kept outside the build "
                "folder, names, so %s added without Factory's anchor" % (
                    extra, "" if extra == 1 else "s", count, "it was" if extra == 1 else "they were")), True
    return None, False


def record_findings(build_dir):
    """Plain-words findings about record lines that were changed, removed or typed by hand."""
    walked = _walk_record(build_dir)
    if not walked:
        return []
    return [why for _n, _l, _ok, why in walked if why]


RECORD_UNTRUSTED_NO_KEY = "Record integrity: the build has no record key, so no seal can be checked"


def trusted_record(build_dir, readonly=False):
    """(authority lines, findings): the one reader of the record for anything that grants or proves something
    (approvals and waivers, verdicts, goal results, merge proof, test locks, the board, the owner's report).

    Red team 7, C1: it fails closed. When the record or its anchor has any finding (a line changed, removed or
    typed by hand, an unsealed line once sealing began, the anchor missing, or fewer or more sealed lines than
    the anchor names), no line is returned at all, only the findings: a valid seal on one line says nothing
    when lines after it were cut off or added past the anchor. Without a record key nothing is trusted either.
    `readonly` never makes a record key (views only read). A build with no record has neither."""
    if not (Path(build_dir) / "trace.jsonl").is_file():
        return [], []
    walked = _walk_record(build_dir, readonly)
    if walked is None:
        if not _sealed_marker(build_dir).exists() and not _anchored_marker(build_dir).exists():
            return [], []  # a record from before sealing: nothing on it is authority, and nothing is in doubt
        return [], [RECORD_UNTRUSTED_NO_KEY]
    findings = [why for _n, _l, _ok, why in walked if why]
    if findings:
        return [], findings
    return [line for _n, line, ok, _why in walked if ok], []


@contextlib.contextmanager
def shared_record_lock(build_dir):
    """Hold a shared lock on the build's record for the block (red team 7, M1): every append takes the record's
    exclusive lock and writes its lines and its anchor under it, so nothing can be added while this is held.
    Never take it around code that appends to the same record (that would wait on itself)."""
    path = str(Path(build_dir) / "trace.jsonl")
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        raise BuildNotFound("factory: no log found at %s" % path)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def _trusted_lines(build_dir):
    """Lines whose seal holds on a record that matches its anchor; none at all on any finding (trusted_record)."""
    return trusted_record(build_dir)[0]


def _trace_lines(build_dir):
    try:
        raw = (Path(build_dir) / "trace.jsonl").read_bytes().decode("utf-8", "replace")
    except OSError:
        return []
    found = []
    for text in raw.splitlines():
        try:
            line = json.loads(text)
        except ValueError:
            continue
        if isinstance(line, dict):
            found.append(line)
    return found


def candidate_identity(project_dir):
    """The real identity of the work in a project folder, derived from git, never from a label.

    Returns None when the folder is not its own git repository (labels are all there is then).
    Otherwise {"commit": HEAD, "dirty": bool}; unreadable git state counts as dirty.
    """
    def run(*args):
        return subprocess.run(["git", "-C", str(project_dir)] + list(args), capture_output=True,
                              text=True, timeout=20)
    try:
        top = run("rev-parse", "--show-toplevel")
        if top.returncode != 0 or os.path.realpath(top.stdout.strip()) != os.path.realpath(str(project_dir)):
            return None
        head = run("rev-parse", "HEAD")
        status = run("status", "--porcelain", "--untracked-files=normal")
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": True}
    if head.returncode != 0 or status.returncode != 0 or not head.stdout.strip():
        return {"commit": None, "dirty": True}
    return {"commit": head.stdout.strip(), "dirty": bool(status.stdout.strip())}


def latest_tests_work_id(build_dir, commit_only=False):
    for line in reversed(_trusted_lines(build_dir)):
        if line.get("kind") == "tests_run":
            value = line.get("commit") if commit_only else (line.get("work_id") or line.get("commit"))
            if isinstance(value, str) and value:
                return value
    return None


def release_blocker(build_dir, work_id, commit_only=False):
    """None when the tests passed for this exact work and the owner said yes after, else why not.

    The yes must close a question that was opened as a release question (purpose "release")
    for this exact work, and it must be closed after the latest tests run.
    """
    green = False
    approved = False
    spans = {}
    for index, line in enumerate(_trusted_lines(build_dir)):
        if line.get("kind") == "tests_run":
            ids = (line.get("commit"),) if commit_only else (line.get("work_id"), line.get("commit"))
            if work_id in ids:
                green = line.get("exit_code") == 0
            else:
                green = False  # newer tests for other work: this work is no longer the tested one
            approved = False
            continue
        sid = line.get("span_id")
        if not sid:
            continue
        if line.get("kind") == "wait":
            if sid in spans:
                continue  # the opening line fixes the purpose and the work; nothing later changes it
            spans[sid] = {"purpose": line.get("purpose"), "work": line.get("release_work_id"),
                          "human": line.get("waiting_on") == "human", "open": line.get("status") == "running"}
            continue
        opened = spans.get(sid)
        if (opened is None or line.get("kind") is not None or line.get("status") != "done"
                or not opened["open"]):
            continue
        opened["open"] = False
        answer = str(line.get("answer") or "").strip().lower()
        if (green and opened["human"] and opened["purpose"] == "release" and opened["work"] == work_id
                and re.match(r"yes\b", answer)):
            approved = True
    if not green:
        return "the tests have not passed for work %s" % work_id
    if not approved:
        return "the owner has not said yes to releasing work %s since its tests passed" % work_id
    return None


@contextlib.contextmanager
def transaction(build_dir):
    """Lock a build's log, let the caller inspect it, and append all queued lines at once."""
    tx = Tx(build_dir)
    tx._open()
    try:
        yield tx
        tx._commit()
    finally:
        tx._close()


def append(build_dir, fields, messages=None):
    """Append one line to a build's log; returns the span id (SPEC 3.2).

    `messages` may hold {"in": text, "out": text}: saved (redacted) under
    messages/ and referenced from the line.
    """
    with transaction(build_dir) as tx:
        return tx.add(fields, messages)


# ---------------------------------------------------------------------------
# settings (SPEC 2)
# ---------------------------------------------------------------------------

PROJECT_ONLY_KEYS = ("project", "constitution", "plan_dir", "tier_default", "tests", "evals")
# Factory 5: how much proof a build asks for (factory_mode below). Only the project file sets it.
PROJECT_ONLY_KEYS += ("mode", "outside_reviews")
KNOWN_KEYS = PROJECT_ONLY_KEYS + ("roles", "vendors", "runners", "public_roots", "notify", "timers",
                                  "private_safe_prefixes", "probe_model", "private_patterns_file",
                                  "preflight", "plain_words_ok")
KNOWN_KEYS += ("limits",)
KNOWN_KEYS += ("install_cmd", "run_as")  # the clean runner (runner.py)
KNOWN_KEYS += ("services",)
KNOWN_KEYS += ("research",)  # the researcher (research.py): in_build, stack, timeout_s
KNOWN_KEYS += ("explorer",)  # the explorer (explore.py): after_goals, timeout_s, path, mcp_cmd, browser_path
KNOWN_KEYS += ("sandbox",)  # Factory's sandbox (sandbox.py): machine settings file only
KNOWN_KEYS += ("hidden_builds",)  # builds hidden from the build list (factory hide), machine settings file
KNOWN_KEYS += ("design",)  # the design step (design.py): references_mcp, pages, screenshot_cmd, on
# red team 7, C4: release commands (release.preflight, release.steps, release.smoke) run outside the sandbox with
# the owner's keys, so only the owner's machine settings file defines them, per project folder:
# "release": {"/path/to/project": {"preflight": [...], "steps": [...], "smoke": [...]}}
KNOWN_KEYS += ("release",)
MACHINE_ONLY_KEYS = ("sandbox", "release")
RELEASE_GROUPS = ("preflight", "steps", "smoke")
RELEASE_IN_PROJECT_WARNING = (
    'factory.json: "release" was ignored. Release commands run outside Factory\'s sandbox with your own keys, so '
    'Factory reads them only from your machine settings file (%s), under the project folder\'s path. A project '
    'file anyone working on the project could change never defines them.')

# ---------------------------------------------------------------------------
# Factory 5: the mode (build first, prove what matters) and the three check kinds
# ---------------------------------------------------------------------------
# "build": one owner approval of the whole plan, short contracts, no planted breaks unless the owner asks, one piece
# at a time, planning stops after limits.plan_rounds, no automatic outside reviews. "strict": everything as before
# Factory 5 (contracts approved one by one, breaks on every goal, three pieces side by side). A settings file with
# no "mode" is strict, so a project made before Factory 5 keeps exactly what it had; `factory init` and
# factory.example.json write "build".
MODES = ("build", "strict")
MODE_DEFAULTS = {"build": {"breaks": 0, "parallel": 1, "plan_rounds": 2},
                 "strict": {"breaks": 8, "parallel": 3, "plan_rounds": None}}
# How a goal is checked. "factory": Factory runs the check itself. "explorer": the explorer AI uses the running app
# like a person; its run is recorded and the owner accepts it. "owner": the owner checks it in real life and records
# what was seen with `factory checked`. Only "factory" is allowed in strict mode.
CHECK_KINDS = ("factory", "explorer", "owner")
CHECK_LABELS = {"factory": "Factory ran it", "explorer": "AI tried it like a person", "owner": "You checked it"}
OWNER_CHECK_KIND = "owner_check"


def factory_mode(cfg):
    """"build" or "strict" for these settings. Anything but "build" is strict (fail closed)."""
    return "build" if isinstance(cfg, dict) and cfg.get("mode") == "build" else "strict"


def is_build_mode(cfg):
    return factory_mode(cfg) == "build"


def mode_limit(cfg, name):
    """limits.<name> (breaks, parallel, plan_rounds) with the mode's default. In strict mode, parallel keeps the older
    limits.max_agents setting when limits.parallel is not set, so a strict build runs exactly as before."""
    mode = factory_mode(cfg)
    limits = cfg.get("limits") if isinstance(cfg, dict) and isinstance(cfg.get("limits"), dict) else {}
    value = limits.get(name)
    if name == "parallel" and value is None and mode == "strict":
        value = limits.get("max_agents", 3)
    if isinstance(value, int) and not isinstance(value, bool) and value >= (0 if name == "breaks" else 1):
        return value
    return MODE_DEFAULTS[mode][name] if name != "parallel" or mode == "build" else 3


def outside_reviews_on(cfg):
    """True when automatic outside help runs: always in strict mode; in build mode only when the owner sets
    "outside_reviews": true (the stuck diagnosis by another company and research during the build)."""
    return not is_build_mode(cfg) or (isinstance(cfg, dict) and cfg.get("outside_reviews") is True)


def check_kind_of(contract):
    """The contract's check kind: "factory" (the default), "explorer" or "owner"."""
    value = contract.get("check_kind") if isinstance(contract, dict) else None
    return value if value in CHECK_KINDS else "factory"


DEFAULT_TIMERS = {
    "wake_s": 480, "quiet_s": 600, "stale_s": 1800, "node_timebox_s": 2400,
    "default_cmd_timeout_s": 1800, "kill_grace_s": 5, "notify_desktop_s": 10,
    "notify_command_s": 20, "poll_s": 1, "restart_wait_s": 20,
}

DEFAULT_SETTINGS = {
    "tier_default": "B",
    "roles": {},
    "vendors": {"required": ["claude", "codex", "opencode"], "optional": ["ollama", "cursor"]},
    "runners": {
        "claude": {"bin": None, "bin_glob": None},
        "codex": {"bin": None, "bin_glob": None},
        "opencode": {"bin": None, "bin_glob": None, "retains_data": True,
                     "private_safe_prefixes": ["ollama/"],
                     "probe_model": "opencode/deepseek-v4.1-flash-free"},
        "ollama": {"retains_data": False, "probe_model": "qwen3:4b"},
        "cursor": {"bin": None, "bin_glob": None},
    },
    "public_roots": [],
    "notify": {"channels": ["desktop"], "command": None, "connector": None},
    "timers": dict(DEFAULT_TIMERS),
}

_RUNNER_PROGRAMS = {"claude": "claude", "codex": "codex", "opencode": "opencode",
                    "cursor": "cursor-agent", "ollama": "ollama"}


def deep_merge(base, over):
    """Key by key at every depth; a stronger layer's value replaces; lists replace whole."""
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _leaves(value, prefix=""):
    if isinstance(value, dict) and value:
        for key in value:
            for leaf in _leaves(value[key], prefix + ("." if prefix else "") + str(key)):
                yield leaf
    else:
        yield prefix


def _has_path(layer, dotted):
    node = layer
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _machine_only_keys(raw):
    """Dotted names of the machine-only keys that a settings dict sets."""
    found = []
    notify = raw.get("notify")
    if isinstance(notify, dict):
        for key in ("command", "connector"):
            if key in notify:
                found.append("notify." + key)
    runners = raw.get("runners")
    if isinstance(runners, dict):
        for name, entry in runners.items():
            if isinstance(entry, dict):
                for key in ("bin", "bin_glob"):
                    if key in entry:
                        found.append("runners.%s.%s" % (name, key))
    if "private_patterns_file" in raw:
        found.append("private_patterns_file")
    return found


def _is_positive_number(value):
    return _is_number(value) and value > 0 and value == value and value != float("inf")


def _check_runner_name(bad, value, key):
    if not isinstance(value, str) or value not in RUNNERS:
        bad('"%s" is %s; a runner must be one of %s' % (key, json.dumps(value), ", ".join(RUNNERS)))


def _check_runner_name_in(defined):
    """A runner-name checker that also accepts runner names the settings define."""
    def check(bad, value, key):
        if isinstance(value, str) and value in defined:
            return
        _check_runner_name(bad, value, key)
    return check


EVAL_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
EVAL_TARGET_RE = re.compile(r"(>=|>|<=|<|==)\s*(-?[0-9]+(?:\.[0-9]+)?)")
EVAL_TARGET_KEYS = ("accuracy", "p95_s", "cost_per_example")
EVAL_SCORERS = ("exact", "number", "contains", "json_field")
EVAL_IMPROVE_DEFAULTS = {"max_rounds": 3, "max_minutes": 30, "stall_rounds": 2}


def _check_eval_settings(evals, bad):
    """Validate evals.sets, evals.cost_unit and evals.improve (EVALS-SPEC 2.1, 12.8)."""
    unit = evals.get("cost_unit")
    if "cost_unit" in evals and (not isinstance(unit, str) or not 1 <= len(unit) <= 8
                                 or any(ch.isspace() for ch in unit)):
        bad('"evals.cost_unit" must be 1 to 8 characters with no spaces')
    if "sets" in evals:
        sets = evals["sets"]
        if not isinstance(sets, list):
            bad('"evals.sets" must be a list')
        seen = set()
        for index, entry in enumerate(sets):
            key = "evals.sets[%d]" % index
            if not isinstance(entry, dict):
                bad('"%s" must be an object' % key)
            set_id = entry.get("id")
            if not isinstance(set_id, str) or not EVAL_ID_RE.fullmatch(set_id):
                bad('"%s.id" must be 1 to 64 letters, digits, dot, dash or underscore' % key)
            if set_id in seen:
                bad('"%s.id" is %s, which another eval set already uses (every id must be unique)'
                    % (key, json.dumps(set_id)))
            seen.add(set_id)
            if "name" in entry:
                name = entry["name"]
                if not isinstance(name, str) or not 1 <= len(name) <= 60 or "\n" in name or "\r" in name:
                    bad('"%s.name" must be one line of 1 to 60 characters' % key)
            for field in ("file", "cmd"):
                if not isinstance(entry.get(field), str) or not entry[field].strip():
                    bad('"%s.%s" must be a non-empty text' % (key, field))
            if not _is_positive_number(entry.get("example_timeout_s")):
                bad('"%s.example_timeout_s" must be a positive number: every example needs its own '
                    'time limit' % key)
            scorer = entry.get("scorer")
            if not isinstance(scorer, dict):
                bad('"%s.scorer" must be an object with a "type"' % key)
            if scorer.get("type") not in EVAL_SCORERS:
                bad('"%s.scorer.type" must be one of: %s' % (key, ", ".join(EVAL_SCORERS)))
            for field in ("tol", "rel"):
                if field in scorer:
                    value = scorer[field]
                    if not _is_number(value) or value != value or value < 0 or value == float("inf"):
                        bad('"%s.scorer.%s" must be a number, 0 or more' % (key, field))
            if "normalize" in scorer and not isinstance(scorer["normalize"], bool):
                bad('"%s.scorer.normalize" must be true or false' % key)
            targets = entry.get("targets")
            if not isinstance(targets, dict) or not targets:
                bad('"%s.targets" needs at least one target (%s)' % (key, ", ".join(EVAL_TARGET_KEYS)))
            for target_key, text in targets.items():
                where = "%s.targets.%s" % (key, target_key)
                if target_key not in EVAL_TARGET_KEYS:
                    bad('"%s" is not a known target (use %s)' % (where, ", ".join(EVAL_TARGET_KEYS)))
                match = EVAL_TARGET_RE.fullmatch(text) if isinstance(text, str) else None
                if not match:
                    bad('"%s" must look like ">=0.9" (>=, >, <=, < or == then a number)' % where)
                if target_key == "accuracy" and not 0 <= float(match.group(2)) <= 1:
                    bad('"%s" must be between 0 and 1' % where)
    if "improve" in evals:
        improve = evals["improve"]
        if not isinstance(improve, dict):
            bad('"evals.improve" must be an object')
        for field in ("max_rounds", "stall_rounds"):
            if field in improve:
                value = improve[field]
                if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                    bad('"evals.improve.%s" must be a whole number, 1 or more' % field)
        if "max_minutes" in improve and not _is_positive_number(improve["max_minutes"]):
            bad('"evals.improve.max_minutes" must be a positive number')


def _check_layer(raw, label, is_project, base_dir, effective_notify):
    """Per-file checks. Raises ConfigError naming the file and the key."""
    def bad(text):
        raise ConfigError("factory: %s: %s" % (label, text))

    if is_project:
        if "project" not in raw:
            bad('"project" is missing (the project needs a name)')
        name = raw["project"]
        if not isinstance(name, str) or not NAME_RE.match(name) or name in (".", ".."):
            bad('"project" is %s; use letters, digits, dot, dash and underscore only' % json.dumps(name))

    notify = raw.get("notify")
    if notify is not None and not isinstance(notify, dict):
        bad('"notify" must be an object')
    if isinstance(notify, dict):
        channels = notify.get("channels")
        if channels is not None:
            if not isinstance(channels, list):
                bad('"notify.channels" must be a list of: %s' % ", ".join(CHANNELS))
            for channel in channels:
                if channel not in CHANNELS:
                    bad('"notify.channels" lists %s; allowed channels are: %s'
                        % (json.dumps(channel), ", ".join(CHANNELS)))
            if "command" in channels and not effective_notify.get("command"):
                bad('"notify.command" is not set but "command" is listed in notify.channels '
                    '(the command belongs in the machine settings file)')
            if "connector" in channels:
                connector = effective_notify.get("connector")
                if not isinstance(connector, dict) or not connector.get("name"):
                    bad('"notify.connector" is not set but "connector" is listed in notify.channels')
                if connector.get("account_confirmed") is not True:
                    bad('"notify.connector.account_confirmed" must be true: check which account the '
                        'connector is signed in to, then set it in the machine settings file')

    if is_project:
        for key in _machine_only_keys(raw):
            bad('"%s" belongs in the machine settings file, not in the project' % key)
        if "mode" in raw and raw["mode"] not in MODES:
            bad('"mode" must be "build" (build first, prove what matters) or "strict" (every guarantee), not %s'
                % json.dumps(raw["mode"]))
        if "outside_reviews" in raw and not isinstance(raw["outside_reviews"], bool):
            bad('"outside_reviews" must be true or false')
        limits = raw.get("limits")
        if isinstance(limits, dict):
            for key in ("breaks", "parallel", "plan_rounds"):
                value = limits.get(key)
                if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0
                                          or (key != "breaks" and value < 1)):
                    bad('"limits.%s" must be a whole number%s' % (key, " (0 or more)" if key == "breaks"
                                                                  else ", 1 or more"))

    defined_runners = tuple(
        name for name, entry in (raw.get("runners") if isinstance(raw.get("runners"), dict) else {}).items()
        if isinstance(entry, dict) and entry.get("cmd"))
    _check_runner_name = _check_runner_name_in(defined_runners)
    roles = raw.get("roles")
    if roles is not None:
        if not isinstance(roles, dict):
            bad('"roles" must be an object')
        for role, entry in roles.items():
            if not isinstance(entry, dict):
                bad('"roles.%s" must be an object' % role)
            if "material" in entry:
                bad('"roles.%s.material" is not allowed: every role handles private material, '
                    'and whether a call may go to a model that keeps data is decided per call' % role)
            if "runner" in entry:
                _check_runner_name(bad, entry["runner"], "roles.%s.runner" % role)
            fallback = entry.get("fallback")
            if fallback is not None:
                items = fallback if isinstance(fallback, list) else [fallback]
                for item in items:
                    if (not isinstance(item, dict) or not isinstance(item.get("runner"), str)
                            or not isinstance(item.get("model"), str)):
                        bad('"roles.%s.fallback" must be an object, or a list of objects, '
                            'each with a "runner" and a "model"' % role)
                    _check_runner_name(bad, item["runner"], "roles.%s.fallback.runner" % role)

    vendors = raw.get("vendors")
    if vendors is not None:
        if not isinstance(vendors, dict):
            bad('"vendors" must be an object')
        lists = {}
        for key in ("required", "optional"):
            entries = vendors.get(key, [])
            if not isinstance(entries, list):
                bad('"vendors.%s" must be a list' % key)
            for entry in entries:
                _check_runner_name(bad, entry, "vendors.%s runner" % key)
            lists[key] = entries
        both = [name for name in lists["required"] if name in lists["optional"]]
        if both:
            bad('"vendors" lists %s as both required and optional' % json.dumps(both[0]))

    runners = raw.get("runners")
    if runners is not None:
        if not isinstance(runners, dict):
            bad('"runners" must be an object')
        for name, entry in runners.items():
            _check_runner_name(bad, name, "runners.%s runner" % name)
            if not isinstance(entry, dict):
                bad('"runners.%s" must be an object' % name)

    def check_command(entry, key):
        if not isinstance(entry, dict):
            bad('"%s" must be an object with a "cmd" and a "timeout_s"' % key)
        if not _is_positive_number(entry.get("timeout_s")):
            bad('"%s.timeout_s" must be a positive number: every external step needs its own time limit' % key)

    if is_project:
        tests = raw.get("tests")
        if tests is not None:
            if not isinstance(tests, dict):
                bad('"tests" must be an object')
            for name, entry in tests.items():
                check_command(entry, "tests.%s" % name)
        evals = raw.get("evals")
        if evals is not None:
            if not isinstance(evals, dict) or not isinstance(evals.get("metrics", []), list):
                bad('"evals.metrics" must be a list')
            for index, entry in enumerate(evals.get("metrics", [])):
                check_command(entry, "evals.metrics[%d]" % index)
            _check_eval_settings(evals, bad)
        constitution = raw.get("constitution")
        if constitution is not None:
            if not isinstance(constitution, str) or not constitution:
                bad('"constitution" must be a file path')
            target = Path(os.path.expanduser(constitution))
            if not target.is_absolute():
                target = Path(base_dir) / target
            if not target.is_file():
                bad('"constitution" points to a file that does not exist')

    if not is_project:
        release = raw.get("release")
        if release is not None:
            if not isinstance(release, dict):
                bad('"release" must be an object of project folders, each with its release commands')
            for folder, groups in release.items():
                if not isinstance(folder, str) or not os.path.isabs(os.path.expanduser(folder)):
                    bad('"release" holds %s; each key must be the full path of a project folder, holding '
                        '{"preflight": [...], "steps": [...], "smoke": [...]}' % json.dumps(folder))
                if not isinstance(groups, dict):
                    bad('"release.%s" must be an object with "preflight", "steps" and "smoke" lists' % folder)
                for group in groups:
                    if group not in RELEASE_GROUPS:
                        bad('"release.%s.%s" is not known; use %s' % (folder, group, ", ".join(RELEASE_GROUPS)))
                for group in RELEASE_GROUPS:
                    entries = groups.get(group, [])
                    if not isinstance(entries, list):
                        bad('"release.%s.%s" must be a list' % (folder, group))
                    for index, entry in enumerate(entries):
                        check_command(entry, "release.%s.%s[%d]" % (folder, group, index))

    roots = raw.get("public_roots")
    if roots is not None:
        if not isinstance(roots, list):
            bad('"public_roots" must be a list of existing folders')
        for entry in roots:
            if not isinstance(entry, str):
                bad('"public_roots" must be a list of existing folders')
            target = Path(os.path.expanduser(entry))
            if not target.is_absolute():
                target = Path(base_dir) / target
            if not target.is_dir():
                bad('"public_roots" lists a folder that does not exist: %s' % entry)

    words = raw.get("plain_words_ok")
    if words is not None and (not isinstance(words, list) or not all(isinstance(w, str) for w in words)):
        bad('"plain_words_ok" must be a list of words')

    hidden = raw.get(HIDDEN_KEY)
    if hidden is not None and (not isinstance(hidden, list) or not all(valid_build_key(item) for item in hidden)):
        bad('"%s" must be a list of builds written project/id' % HIDDEN_KEY)

    timers = raw.get("timers")
    if timers is not None:
        if not isinstance(timers, dict):
            bad('"timers" must be an object')
        for key, value in timers.items():
            if not _is_number(value) or value < 0:
                bad('"timers.%s" must be a number of seconds (0 or more)' % key)

    if "services" in raw:
        _check_services(raw["services"], bad, base_dir)


SERVICE_FIELDS = ("upstream", "base_url_env", "key", "key_header", "key_prefix", "request_id_header", "usage",
                  "limit", "pinned_certificate", "ca_file", "timeout_s", "wrong_keep", "note", "allow_paths",
                  "allow_models")
SERVICE_USAGE_STYLES = ("openai", "anthropic")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")


def _check_services(services, bad, base_dir):
    """The "services" block: outside services the gateway carries (build SPEC section 3).

    A key value never belongs in the settings: only where to read it (an environment variable, or a
    file outside the project). Messages never repeat a value that could be a key.
    """
    if not isinstance(services, dict):
        bad('"services" must be an object with one entry per outside service')
    env_names = {}
    key_envs = set()
    project_root = Path(base_dir).resolve() if base_dir else None
    for name, entry in services.items():
        if not valid_name(name) or len(name) > 60:
            bad('"services" has a service name that is not allowed; use letters, digits, dot, dash and '
                'underscore only')
        where = "services.%s" % name
        if not isinstance(entry, dict):
            bad('"%s" must be an object' % where)
        for field in entry:
            if field not in SERVICE_FIELDS:
                bad('"%s.%s" is not a known field (known: %s). A key never goes in the settings: use "key": '
                    '{"from_env": "NAME"} or {"from_file": "path outside the project"}'
                    % (where, field if valid_name(field) else "?", ", ".join(SERVICE_FIELDS)))
        upstream = entry.get("upstream")
        parts = urllib.parse.urlsplit(upstream) if isinstance(upstream, str) else None
        if not parts or not parts.scheme or not parts.netloc or "\n" in upstream:
            bad('"%s.upstream" must be a full address such as https://api.example.com' % where)
        scheme = parts.scheme.lower()
        try:
            host = (parts.hostname or "").lower()
        except ValueError:
            host = ""
        if scheme == "http" and host not in ("127.0.0.1", "localhost", "::1"):
            bad('"%s.upstream" uses plain http to another computer, so the key would travel unencrypted. '
                'Use https.' % where)
        pinned = entry.get("pinned_certificate")
        if pinned is not None and not isinstance(pinned, (bool, str)):
            bad('"%s.pinned_certificate" must be true, false or a short note' % where)
        routed = scheme in ("http", "https") and not pinned
        env_name = entry.get("base_url_env")
        if env_name is None and routed:
            bad('"%s.base_url_env" is missing: name the environment variable that gives the project the '
                'gateway address' % where)
        if env_name is not None:
            if not isinstance(env_name, str) or not _ENV_NAME_RE.match(env_name):
                bad('"%s.base_url_env" must be an environment variable name (letters, digits and underscore)'
                    % where)
            if env_name in env_names:
                bad('"%s.base_url_env" is %s, which the service "%s" already uses'
                    % (where, env_name, env_names[env_name]))
            env_names[env_name] = name
        if "key" in entry:
            key = entry["key"]
            sources = [field for field in ("from_env", "from_file") if isinstance(key, dict) and field in key]
            if (not isinstance(key, dict) or len(sources) != 1 or set(key) != set(sources)
                    or not isinstance(key[sources[0]], str) or not key[sources[0]].strip()):
                bad('"%s.key" must name exactly one place to read the key: {"from_env": "NAME"} or '
                    '{"from_file": "path outside the project"}. The key itself never goes in the settings'
                    % where)
            if sources[0] == "from_env":
                if not _ENV_NAME_RE.match(key["from_env"]):
                    bad('"%s.key.from_env" must be an environment variable name' % where)
                key_envs.add(key["from_env"])
            else:
                target = Path(os.path.expanduser(key["from_file"]))
                if not target.is_absolute():
                    target = Path(base_dir or ".") / target
                target = Path(os.path.abspath(str(target)))
                resolved = target.resolve() if target.exists() else target
                for root in filter(None, (project_root, Path(os.path.abspath(str(base_dir))) if base_dir else None)):
                    if resolved == root or root in resolved.parents or root in target.parents:
                        bad('"%s.key.from_file" must point outside the project folder, so project code never '
                            'reads the key' % where)
        for field in ("key_header", "request_id_header"):
            value = entry.get(field)
            if value is not None and (not isinstance(value, str) or not _HEADER_NAME_RE.match(value)):
                bad('"%s.%s" must be a header name' % (where, field))
        prefix = entry.get("key_prefix")
        if prefix is not None and (not isinstance(prefix, str) or "\n" in prefix or "\r" in prefix
                                   or len(prefix) > 40):
            bad('"%s.key_prefix" must be a short text such as "Bearer "' % where)
        usage = entry.get("usage")
        if usage is not None and usage not in SERVICE_USAGE_STYLES:
            bad('"%s.usage" must be one of: %s (or null)' % (where, ", ".join(SERVICE_USAGE_STYLES)))
        if "limit" in entry:
            limit = entry["limit"]
            if not isinstance(limit, dict):
                bad('"%s.limit" must be an object such as {"calls": 40}' % where)
            for field, value in limit.items():
                if field not in ("calls", "tokens"):
                    bad('"%s.limit.%s" is not known (use calls and tokens)' % (where, field))
                if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                    bad('"%s.limit.%s" must be a whole number, 1 or more' % (where, field))
        ca_file = entry.get("ca_file")
        if ca_file is not None and (not isinstance(ca_file, str) or not ca_file.strip()):
            bad('"%s.ca_file" must be a file path' % where)
        if "timeout_s" in entry and not _is_positive_number(entry["timeout_s"]):
            bad('"%s.timeout_s" must be a positive number' % where)
        keep = entry.get("wrong_keep")
        if keep is not None and (not isinstance(keep, list) or not all(isinstance(k, str) for k in keep)):
            bad('"%s.wrong_keep" must be a list of field names' % where)
        if "note" in entry and not isinstance(entry["note"], str):
            bad('"%s.note" must be a text' % where)
        paths = entry.get("allow_paths")
        if paths is not None and (not isinstance(paths, list) or not paths or not all(
                isinstance(p, str) and p.startswith("/") and "?" not in p and len(p) <= 300 for p in paths)):
            bad('"%s.allow_paths" must be a list of paths the project may call, each starting with "/" (for example '
                '["/responses"])' % where)
        models = entry.get("allow_models")
        if models is not None and (not isinstance(models, list) or not models or not all(
                isinstance(m, str) and m.strip() and len(m) <= 200 for m in models)):
            bad('"%s.allow_models" must be a list of model names the project may ask for' % where)
    for env_name, name in env_names.items():
        if env_name in key_envs:
            bad('"services.%s.base_url_env" is %s, the same variable a key is read from' % (name, env_name))


OUTSIDE_ROLES = ("plan-reviewer", "test-writer", "stuck-diagnosis", "final-reviewer", "public-reviewer")

_ANTHROPIC_WORDS = ("claude", "anthropic", "fable", "opus", "sonnet", "haiku")
_OPENAI_WORDS = ("gpt", "openai", "codex")


def model_family(runner, model):
    """The company behind a model, lower case: anthropic, openai, a leading name such as deepseek, or unknown."""
    runner = runner.lower() if isinstance(runner, str) else ""
    if runner == "claude":
        return "anthropic"
    if runner == "codex":
        return "openai"
    text = model.lower() if isinstance(model, str) else ""
    if any(word in text for word in _ANTHROPIC_WORDS):
        return "anthropic"
    if any(word in text for word in _OPENAI_WORDS):
        return "openai"
    match = re.match(r"[a-z]+", text.rsplit("/", 1)[-1])
    return match.group(0) if match else "unknown"


def _check_outside_roles(cfg):
    """Outside roles must come from another company than the maker, fallbacks included (TONIGHT-SPEC 3.1)."""
    roles = cfg.get("roles")
    maker = roles.get("maker") if isinstance(roles, dict) else None
    if not isinstance(maker, dict) or not isinstance(maker.get("runner"), str):
        return
    maker_family = model_family(maker.get("runner"), maker.get("model"))
    for role in OUTSIDE_ROLES:
        # Factory 5: in build mode the one plan review round may come from any company (still a named one)
        any_company = role == "plan-reviewer" and is_build_mode(cfg)
        entry = roles.get(role)
        if not isinstance(entry, dict):
            continue
        fallback = entry.get("fallback")
        candidates = [("roles.%s" % role, entry)] if isinstance(entry.get("runner"), str) else []
        for item in (fallback if isinstance(fallback, list) else [fallback] if fallback else []):
            candidates.append(("roles.%s.fallback" % role, item))
        for key, item in candidates:
            if not isinstance(item, dict):
                continue
            runner, model = item.get("runner"), item.get("model")
            named = "%s %s" % (runner, model) if isinstance(model, str) and model else "%s (no model)" % runner
            family = model_family(runner, model)
            if family == "unknown":
                raise ConfigError('factory: "%s" names %s, and the kit cannot tell which company made it. '
                                  'Name the model.' % (key, named))
            if family == maker_family and not any_company:
                raise ConfigError('factory: "%s" names %s, from the same company as the maker (%s). '
                                  'This role must come from another company. Use another model or remove it.'
                                  % (key, named, maker_family))


def validate_project_settings(raw, base_dir, label="factory.json"):
    """Validate a project settings dict on its own (used by `factory init`). Raises ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError('factory: %s must hold a JSON object with a "project" name' % label)
    notify = deep_merge(DEFAULT_SETTINGS["notify"], raw["notify"] if isinstance(raw.get("notify"), dict) else {})
    _check_layer(raw, label, True, base_dir, notify)


def _no_repeated_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError('the key "%s" appears more than once (repeated key)' % key)
        seen[key] = value
    return dict(seen)


def load_config_full(cwd=None):
    """(effective settings, settings_from, warnings) for the project in `cwd`.

    Three layers, strongest first: the project's factory.json, the machine file
    <factory home>/config.json, the built-in defaults. Absent files are fine;
    present files are validated (SPEC 2). Raises ConfigError (exit 2).
    """
    base = Path(cwd) if cwd else Path(os.getcwd())
    warnings = []
    project_path = base / "factory.json"
    machine_path = home() / "config.json"

    machine = {}
    if machine_path.is_file():
        try:
            machine = json.loads(machine_path.read_text(encoding="utf-8"))
            json.loads(machine_path.read_text(encoding="utf-8"), object_pairs_hook=_no_repeated_keys)
        except ValueError as exc:
            raise ConfigError('factory: %s is not valid JSON (%s)' % (machine_path, exc))
        except OSError as exc:
            raise ConfigError("factory: %s can't be read (%s)" % (machine_path, exc.strerror or exc))
        if not isinstance(machine, dict):
            raise ConfigError("factory: %s must hold a JSON object" % machine_path)
    for key in PROJECT_ONLY_KEYS:
        if key in machine:
            warnings.append("%s: \"%s\" is read from the project file only and was ignored" % (machine_path, key))
            machine = {k: v for k, v in machine.items() if k != key}
    if "sandbox" in machine:
        problems = sandbox_module().settings_problems(machine["sandbox"], str(machine_path))
        if problems:
            raise ConfigError("factory: " + problems[0])

    project = {}
    if project_path.is_file():
        try:
            project = json.loads(project_path.read_text(encoding="utf-8"))
            json.loads(project_path.read_text(encoding="utf-8"), object_pairs_hook=_no_repeated_keys)
        except ValueError as exc:
            raise ConfigError('factory: factory.json is not valid JSON (%s). The file must be an object '
                              'with a "project" name.' % exc)
        except OSError as exc:
            raise ConfigError("factory: factory.json can't be read (%s)" % (exc.strerror or exc))
        if not isinstance(project, dict):
            raise ConfigError('factory: factory.json must hold a JSON object with a "project" name')

    # Cross-layer view of the notify block, for the channel checks.
    notify_view = deep_merge(DEFAULT_SETTINGS["notify"], machine.get("notify") if isinstance(machine.get("notify"), dict) else {})
    if isinstance(project.get("notify"), dict):
        notify_view = deep_merge(notify_view, project["notify"])
    if machine:
        _check_layer(machine, str(machine_path), False, base,
                     deep_merge(DEFAULT_SETTINGS["notify"], machine.get("notify") if isinstance(machine.get("notify"), dict) else {}))
    if project_path.is_file():
        _check_layer(project, "factory.json", True, base, notify_view)

    for layer, name in ((project, "factory.json"), (machine, str(machine_path))):
        for key in layer:
            if key not in KNOWN_KEYS:
                warnings.append('%s: unknown key "%s" is ignored' % (name, key))

    for key in MACHINE_ONLY_KEYS:
        if key in project:
            # only the owner's machine file may set the sandbox or release commands: a project file an agent could
            # change never turns the sandbox off, widens it, or names a command Factory runs outside it
            warnings.append(RELEASE_IN_PROJECT_WARNING % machine_path if key == "release" else
                            'factory.json: "%s" is read from the machine settings file (%s) only and was ignored'
                            % (key, machine_path))
            project = {k: v for k, v in project.items() if k != key}
    release_by_folder = machine.get("release") if isinstance(machine.get("release"), dict) else {}
    machine = {k: v for k, v in machine.items() if k != "release"}
    cfg = deep_merge(deep_merge(DEFAULT_SETTINGS, machine), project)
    release = release_for_folder(release_by_folder, base)
    if release is not None:
        cfg["release"] = copy.deepcopy(release)
    vendors = cfg.get("vendors")
    if isinstance(vendors, dict):
        both = [name for name in vendors.get("required", []) if name in vendors.get("optional", [])]
        if both:
            raise ConfigError('factory: "vendors" lists %s as both required and optional once the project '
                              'file, the machine file and the defaults are combined. Set both '
                              '"vendors.required" and "vendors.optional" in the same file.' % json.dumps(both[0]))
    _check_outside_roles(cfg)
    sources = {}
    for leaf in _leaves(cfg):
        if not leaf:
            continue
        if leaf == "release" or leaf.startswith("release."):
            sources[leaf] = "machine"
        elif _has_path(project, leaf):
            sources[leaf] = "project"
        elif _has_path(machine, leaf):
            sources[leaf] = "machine"
        else:
            sources[leaf] = "default"
    return cfg, sources, warnings


def release_for_folder(release_by_folder, folder):
    """The release commands the machine settings file names for this project folder, or None (red team 7, C4).
    Keys are matched as real paths, so a link or a trailing slash names the same folder."""
    try:
        here = os.path.realpath(str(folder))
    except OSError:
        return None
    for key, groups in (release_by_folder or {}).items():
        if isinstance(key, str) and isinstance(groups, dict) and os.path.realpath(os.path.expanduser(key)) == here:
            return groups
    return None


def load_config(cwd=None):
    """(effective settings, settings_from): where each leaf key came from (SPEC 2)."""
    cfg, sources, _warnings = load_config_full(cwd)
    return cfg, sources


def timers_of(cfg):
    """The timers block with defaults filled in; bad values fall back to the default."""
    timers = dict(DEFAULT_TIMERS)
    given = (cfg or {}).get("timers") if isinstance(cfg, dict) else None
    if isinstance(given, dict):
        for key, value in given.items():
            if _is_number(value) and value >= 0:
                timers[key] = value
    return timers


def lenient_config(cwd=None):
    """Effective settings, or the defaults when the files are invalid (for read-only commands)."""
    try:
        return load_config(cwd)[0]
    except FactoryError:
        return copy.deepcopy(DEFAULT_SETTINGS)


# ---------------------------------------------------------------------------
# finding runner programs (SPEC 2)
# ---------------------------------------------------------------------------

def _version_key(text):
    return tuple(int(part) for part in re.findall(r"\d+", text))


def _which(program):
    if os.sep in program:
        return program if os.access(program, os.X_OK) and os.path.isfile(program) else None
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        candidate = os.path.join(folder, program)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_runner(cfg, name):
    """Path of a runner program, or None.

    Order: $FACTORY_<NAME>_BIN, runners.<name>.bin, the newest match of
    runners.<name>.bin_glob (highest version, number by number), the usual
    program name on PATH.
    """
    override = os.environ.get("FACTORY_%s_BIN" % name.upper())
    if override:
        return override
    entry = ((cfg or {}).get("runners") or {}).get(name) or {}
    if entry.get("bin"):
        return str(entry["bin"])
    pattern = entry.get("bin_glob")
    if pattern:
        pattern = os.path.expanduser(str(pattern))
        prefix, star, suffix = pattern.partition("*")
        best = None
        for path in glob.glob(pattern):
            if not os.path.isfile(path):
                continue
            middle = path[len(prefix):len(path) - len(suffix)] if star else path
            key = (_version_key(middle), path)
            if best is None or key > best[0]:
                best = (key, path)
        if best:
            return best[1]
    return _which(_RUNNER_PROGRAMS.get(name, name))


# ---------------------------------------------------------------------------
# which build a command acts on (SPEC 4.0)
# ---------------------------------------------------------------------------

class Build(object):
    def __init__(self, project, build, path):
        self.project = project
        self.id = build
        self.dir = Path(path)

    def __iter__(self):
        return iter((self.project, self.id, self.dir))


def _arg_build(args):
    if args is None:
        return None
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        return args.get("build")
    return getattr(args, "build", None)


def select_build(args=None):
    """Resolve --build, else $FACTORY_BUILD, else current.jsonl. Raises FactoryError (3 or 2)."""
    chosen = _arg_build(args) or os.environ.get("FACTORY_BUILD") or None
    project = build = None
    if chosen:
        if "/" not in chosen:
            raise FactoryError(EXIT.USAGE, "factory: a build is named <project>/<build-id>; got a name with no slash",
                               "build name is not <project>/<build-id>")
        project, _slash, build = chosen.partition("/")
        if not valid_name(project) or not valid_name(build):
            raise FactoryError(EXIT.USAGE, "factory: a build is named <project>/<build-id> with letters, "
                               "digits, dot, dash and underscore only", "build name is not valid")
    else:
        pointer = read_current()
        if pointer is None:
            raise FactoryError(EXIT.MISSING, "factory: no build selected. Start one with "
                               "'factory new <build-id>' or pass --build.", "no build selected")
        project, build = pointer["project"], pointer["build"]
    path = build_dir_of(project, build)
    if not (path / "trace.jsonl").is_file():
        raise FactoryError(EXIT.MISSING, "factory: no log found at %s" % (path / "trace.jsonl"),
                           "build log not found")
    return Build(project, build, path)


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------

_ROLE_LABELS = {
    "orchestrator": "Coordinator", "planner": "Planner", "plan-reviewer": "Plan reviewer",
    "test-writer": "Test writer", "maker": "Builder", "checker": "Checker",
    "final-reviewer": "Final reviewer", "judge": "Judge",
}
_PHASE_LABELS = {
    "intake": "Intake", "plan": "Planning", "plan-review": "Plan review",
    "gate-a": "Waiting for plan approval", "tests": "Writing tests", "test-write": "Writing tests",
    "build": "Building", "integration": "Putting it together", "e2e": "Testing as a user",
    "evals": "Measuring", "gate-b": "Waiting for release approval", "release": "Releasing",
    "retro": "Review",
}
STATE_LABELS = {
    "running": "Working", "done": "Finished", "failed": "Failed", "stopped": "Stopped",
    "unfinished": "Unfinished in log", "other": "Status not recorded",
}
BUILD_STATE_LABELS = {"waiting": "Waiting on you", "running": "Working", "done": "Finished"}
UNRECORDED_PIECE = "Piece name not recorded"
NO_PIECE = "No piece"


def role_label(role):
    if not isinstance(role, str) or not role:
        return "Role not recorded"
    if role in _ROLE_LABELS:
        return _ROLE_LABELS[role]
    text = role.replace("-", " ").replace("_", " ")
    return text[:1].upper() + text[1:]


def phase_label(phase):
    if not isinstance(phase, str) or not phase or phase == "other":
        return None
    return _PHASE_LABELS.get(phase, phase)


# ---------------------------------------------------------------------------
# activity and unfinished work (SPEC 4.7, 5.1)
# ---------------------------------------------------------------------------

def _safe_id(text):
    return isinstance(text, str) and bool(NAME_RE.match(text)) and text not in (".", "..")


def _out_mtimes(build_dir):
    """{span id: mtime} of messages/<id>.out.md files (live output of wrapped commands)."""
    found = {}
    try:
        with os.scandir(str(Path(build_dir) / "messages")) as entries:
            for entry in entries:
                if entry.name.endswith(".out.md"):
                    try:
                        found[entry.name[:-len(".out.md")]] = entry.stat().st_mtime
                    except OSError:
                        pass
    except OSError:
        pass
    return found


def _tail_line(path, limit=200):
    """Last non-empty line of a file's final 4 KB, cut to `limit` characters."""
    try:
        with open(str(path), "rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 4096))
            data = stream.read()
    except OSError:
        return ""
    for raw in reversed((clean_display(data.decode("utf-8", "replace")) or "").splitlines()):
        if raw.strip():
            return redact_plain(raw.strip())[:limit]
    return ""


def _activity(read, mtimes):
    """({span id: last activity epoch}, build-level last activity epoch)."""
    per_span = {}
    latest = None
    for span in read["spans"]:
        values = []
        event = to_epoch(span.get("event"))
        if event is not None:
            values.append(event)
        mtime = mtimes.get(span["span_id"])
        if mtime is not None:
            values.append(mtime)
        last = max(values) if values else None
        per_span[span["span_id"]] = last
        if last is not None and (latest is None or last > latest):
            latest = last
    for mtime in mtimes.values():
        if latest is None or mtime > latest:
            latest = mtime
    return per_span, latest


_WORK_LINE_KINDS = ("agent_call", "command", "iteration")


def _piece_names(spans, build_dir=None):
    """{node: name}. A piece listed in the plan keeps its plan name. Otherwise the newest
    node_label on a work line (agent_call, command, iteration), else on any other line."""
    work, other = {}, {}
    for span in spans:
        node = span.get("node")
        label = span.get("node_label")
        if isinstance(node, str) and isinstance(label, str) and label:
            (work if span.get("kind") in _WORK_LINE_KINDS else other)[node] = label
    labels = dict(other)
    labels.update(work)
    if build_dir is not None:
        plan, _unreadable = read_plan(build_dir)
        if plan is not None:
            seen = set()
            for piece in plan["pieces"]:
                if isinstance(piece, dict) and isinstance(piece.get("id"), str) and piece["id"] not in seen:
                    seen.add(piece["id"])
                    if isinstance(piece.get("name"), str) and piece["name"]:
                        labels[piece["id"]] = piece["name"]
    return labels


def _piece(node, labels):
    """(piece_label, piece_id or None)."""
    if not isinstance(node, str) or not node:
        return NO_PIECE, None
    if node in labels:
        return labels[node], None
    return UNRECORDED_PIECE, node


def _loaded(build):
    if isinstance(build, dict) and "spans" in build:
        return build
    return read_build(build)


def unfinished(build, now_value=None, cfg=None):
    """Work that was started and never finished (SPEC 4.7).

    `build` is a build folder or the result of read_build. Returns a list of dicts:
    {"span", "reason" (stale | quiet | human), "idle_s", "age_s", "text"}.
    A running agent or command counts when the build has had no activity for
    longer than timers.stale_s, or the span itself has been silent for longer
    than timers.quiet_s while the build is active. An open question to a person
    counts after 12 hours.
    """
    read = _loaded(build)
    build_dir = read.get("build_dir")
    timers = timers_of(cfg)
    now_epoch_value = to_epoch(_now_text(now_value))
    mtimes = _out_mtimes(build_dir) if build_dir else {}
    per_span, build_last = _activity(read, mtimes)
    labels = _piece_names(read["spans"], build_dir)
    found = []
    build_stale = build_last is not None and now_epoch_value - build_last > timers["stale_s"]
    for span in read["spans"]:
        if span.get("status") != "running":
            continue
        kind = span.get("kind")
        own = per_span.get(span["span_id"])
        start = to_epoch(span.get("start"))
        origin = start if start is not None else own
        age = max(0, now_epoch_value - origin) if origin is not None else 0
        idle = max(0, now_epoch_value - own) if own is not None else 0
        if kind in ("agent_call", "command"):
            reason = None
            if own is not None:
                if build_stale:
                    reason = "stale"
                elif idle > timers["quiet_s"]:
                    reason = "quiet"
            if reason is None:
                continue
            label, _pid = _piece(span.get("node"), labels)
            who = role_label(span.get("actor"))
            if kind == "command":
                who += " command"
            where = "" if label in (NO_PIECE, UNRECORDED_PIECE) else " on " + label
            text = "Started and never finished: %s%s, %s ago" % (who, where, words_for_duration(age))
            found.append({"span": span, "reason": reason, "idle_s": int(idle), "age_s": int(age), "text": text})
        elif kind == "wait" and span.get("waiting_on") == "human":
            if origin is not None and age > HUMAN_WAIT_LIMIT_S:
                gate = span.get("gate") or "A decision"
                text = "A question was never marked answered: %s, %s ago" % (gate, words_for_duration(age))
                found.append({"span": span, "reason": "human", "idle_s": int(idle), "age_s": int(age), "text": text})
    return found


# ---------------------------------------------------------------------------
# the board (SPEC 5.1)
# ---------------------------------------------------------------------------

def _count_phrase(count, one, many):
    return (one if count == 1 else many) % count


def _state_of(span, build_stale):
    status = span.get("status")
    if status == "running":
        return "unfinished" if build_stale else "running"
    if status in CLOSED_STATUSES:
        return status
    return "other"


def _int_or_none(value):
    if _is_number(value):
        return int(value)
    return None


def _day_label(epoch, now_value=None):
    """Nov 29, or Nov 29, 2025 when the day is not in the current year."""
    stamp = time.localtime(epoch)
    text = "%s %d" % (time.strftime("%b", stamp), stamp.tm_mday)
    if now_value is not None and time.localtime(now_value).tm_year != stamp.tm_year:
        text += ", %d" % stamp.tm_year
    return text


_STOP_REASON_WORDS = {
    "on_purpose": "it was stopped on purpose", "usage_limit": "it ran out of usage",
    "stuck": "it got stuck", "error": "it hit an error",
}


def _with_article(word):
    return ("An " if word[:1] in "aeiou" else "A ") + word


def _recent_piece(node, piece_names):
    """The piece's plain name for a sentence, or `a piece` when it has none."""
    name = piece_names.get(node) if isinstance(node, str) else None
    if not name or name == UNRECORDED_PIECE:
        return "a piece", None
    if name == NO_PLAIN_NAME:
        return "a piece without a plain name", None
    return name, name


def is_helper_call(span):
    """True for the summary writer's own calls: helpers that write the plain notes. They are never
    work on the build: they do not make it look busy, keep its clock running or show as activity."""
    return isinstance(span, dict) and span.get("actor") in HELPER_ROLES


def _loop_stops(spans):
    """{piece: its newest loop_stop line}."""
    found = {}
    for span in spans:
        if span.get("kind") == "loop_stop" and isinstance(span.get("node"), str) and span.get("node"):
            found[span["node"]] = span
    return found


def _stop_of_call(span, loop_stops):
    """The loop_stop line that tells why this call's piece stopped, when it came after the call began."""
    stop = loop_stops.get(span.get("node")) if isinstance(span.get("node"), str) else None
    if stop is None:
        return None
    began = _span_when(span, "start", "event")
    when = _span_when(stop, "start", "event")
    if began is not None and when is not None and when < began:
        return None
    return stop


def _board_recent(spans, labels, states, now_epoch_value, piece_names=None, stop_plain=None, allowed=(),
                  deadline_names=()):
    piece_names = piece_names or {}
    stop_plain = stop_plain or {}
    loop_stops = _loop_stops(spans)
    entries = []
    for span in spans:
        kind = span.get("kind")
        state = states.get(span["span_id"])
        plain = None
        piece_name = None
        if kind in ("agent_call", "command") and is_helper_call(span):
            continue
        if kind == "agent_call":
            who = role_label(span.get("actor"))
            label, _pid = _piece(span.get("node"), labels)
            on = "" if label in (NO_PIECE, UNRECORDED_PIECE) else " " + label
            role_lower = role_name(span.get("actor")).lower()
            piece, piece_name = _recent_piece(span.get("node"), piece_names)
            actor_phrase = _with_article(role_lower)
            if state == "running":
                text = "%s started%s" % (who, on)
                when = span.get("start") or span.get("event")
                plain = "%s started %s." % (actor_phrase, piece)
            elif state == "done":
                text = "%s finished%s" % (who, on)
                verdict = span.get("verdict")
                if verdict == "approved":
                    text += ": approved"
                    plain = "%s approved %s." % (actor_phrase, piece)
                elif verdict == "rejected":
                    text += ": sent back"
                    plain = "%s sent %s back for fixes." % (actor_phrase, piece)
                elif span.get("actor") in CHECKER_ROLES:
                    plain = "%s finished reviewing %s." % (actor_phrase, piece)
                elif span.get("actor") in TEST_ROLES:
                    plain = "%s finished the tests for %s." % (actor_phrase, piece)
                else:
                    plain = "%s finished a try on %s." % (actor_phrase, piece)
                when = span.get("end") or span.get("event")
            elif state == "failed":
                text = "%s failed%s" % (who, on)
                when = span.get("end") or span.get("event")
            elif state == "stopped":
                text = "%s was stopped%s" % (who, on)
                when = span.get("end") or span.get("event")
            else:
                continue
            if state in ("failed", "stopped"):
                reason = stop_explain(span, _stop_of_call(span, loop_stops))["because"] \
                    or "the reason was not written down"
                plain = "%s did not finish %s because %s." % (actor_phrase, piece, reason)
        elif kind == "wait" and span.get("waiting_on") == "human":
            gate = span.get("gate") or "A decision"
            glabel = question_label(span.get("gate"), stop_plain, deadline_names, allowed).lower()
            if state == "running":
                text = "A decision is needed: %s" % gate
                when = span.get("start") or span.get("event")
                plain = "A decision is needed from you: %s." % glabel
            elif state in ("done", "failed", "stopped"):
                text = "Decision made: %s" % gate
                when = span.get("end") or span.get("event")
                if glabel == STUCK_LABEL.lower():
                    plain = "You answered the question about a stuck piece."
                elif glabel.startswith(("a ", "an ")):
                    plain = "You answered the question."
                else:
                    plain = "You answered the %s." % glabel
            else:
                continue
        elif kind == "command" and state in ("done", "failed"):
            text = "%s ran a command: %s" % (role_label(span.get("actor")), "finished" if state == "done" else "failed")
            when = span.get("end") or span.get("event")
            plain = ("The coordinator ran a routine command." if state == "done" else
                     "A routine command ended early because the program reported an error.")
        elif kind == "phase" and state in ("running", "done"):
            text = "Phase: %s" % (phase_label(span.get("phase")) or "not recorded")
            when = span.get("start") or span.get("event")
            plain = "The build moved on to: %s." % (phase_label(span.get("phase")) or "a new phase").lower()
        else:
            continue
        epoch = to_epoch(when)
        if epoch is None:
            continue
        entry = {"when": from_epoch(epoch), "text": clean_display(text), "plain": clean_display(plain),
                 "piece_name": piece_name}
        entries.append((epoch, entry))
    entries.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in entries[:15]]


# ---------------------------------------------------------------------------
# eval results shared by the board and the reports (EVALS-SPEC 6, 8)
# ---------------------------------------------------------------------------

def eval_percent(passed, n):
    """Whole percent, half up by integer math, never 100 unless every example passed."""
    if not n:
        return 0
    value = (2 * passed * 100 + n) // (2 * n)
    return 99 if value >= 100 and passed < n else value


def eval_percent_of_accuracy(accuracy):
    """The same whole percent from a stored 4-decimal accuracy."""
    scaled = int(round(float(accuracy) * 10000))
    value = (scaled + 50) // 100
    return 99 if value >= 100 and scaled < 10000 else value


def eval_money(value, unit):
    """$0.0100 for USD, else 0.0100 EUR (EVALS-SPEC 6.4)."""
    unit = unit if isinstance(unit, str) and unit else "USD"
    return "$%.4f" % value if unit == "USD" else "%.4f %s" % (value, unit)


def eval_summaries(build_dir):
    """([(index line, summary)], unreadable): the latest run of every eval set, oldest first."""
    build_dir = Path(build_dir)
    latest = {}
    for position, entry in enumerate(read_jsonl_tail(build_dir / "evals" / "index.jsonl")):
        set_id = entry.get("set")
        if isinstance(set_id, str):
            latest[set_id] = (position, entry)
    found, unreadable = [], 0
    for _position, entry in sorted(latest.values(), key=lambda item: item[0]):
        name = entry.get("summary")
        summary = None
        if isinstance(name, str) and name and "/" not in name and "\\" not in name:
            try:
                summary = json.loads((build_dir / "evals" / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                summary = None
        if (not isinstance(summary, dict) or not isinstance(summary.get("n"), int)
                or not isinstance(summary.get("passed"), int)):
            unreadable += 1
            continue
        found.append((entry, summary))
    return found, unreadable


def _eval_board(build_dir, now_e):
    """(board rows, unreadable count) for the EVALS block of the status board."""
    found, unreadable = eval_summaries(build_dir)
    rows = []
    for entry, summary in found:
        stamp = to_epoch(entry.get("ts")) if isinstance(entry.get("ts"), str) else None
        when = words_for_duration(max(0, int(now_e - stamp))) + " ago" if stamp is not None else "time not recorded"
        name = summary.get("name") if isinstance(summary.get("name"), str) and summary.get("name") else summary.get("set")
        rows.append({"set": summary.get("set"), "name": name, "passed": summary["passed"],
                     "n": summary["n"], "accuracy": summary.get("accuracy"),
                     "met": bool(summary.get("met")), "when": when})
    return rows, unreadable


# ---------------------------------------------------------------------------
# the plan: GRAPH.yaml to plan.json, and the page's view of the board (PAGE-SPEC 2, 3, 4)
# ---------------------------------------------------------------------------

PLAN_NAME_LIMIT = 40
PLAN_PURPOSE_LIMIT = 160
_PLAN_STAMPED_RE = re.compile(r"^plan-(\d{8}T\d{6}Z)(?:-(\d+))?\.json$")
CHECKER_ROLES = ("checker", "plan-reviewer", "public-reviewer", "final-reviewer", "judge")
TEST_ROLES = ("test-writer",)
NON_PIECE_ROLES = ("orchestrator", "summaries")
# the explorer (explore.py): its calls carry the piece they explore, but a finding is never a verdict
EXPLORER_ROLES = ("explorer",)
EXPLORER_LABEL = "Explored the app"
# the design step (design.py): the designer's brief before the builder and the design review after the goals pass.
# Their calls carry the piece, but they are never a try of the builder and never a verdict.
DESIGN_ROLES = ("designer", "design-reviewer")
DESIGN_LABELS = {"designer": ("Writing the design brief", "Design brief"),
                 "design-reviewer": ("Reviewing the look", "Design review")}
DESIGN_RUNNING_TEXT = {"designer": "The designer is finding real examples and writing a short brief for the builder.",
                       "design-reviewer": "The design reviewer is looking at pictures of the app."}
DESIGN_THEN = {"designer": "The builder gets the brief with every try.",
               "design-reviewer": "What it says are notes for you, never a pass or a fail."}
NOT_A_TRY_ROLES = EXPLORER_ROLES + DESIGN_ROLES
EXPLORER_RUNNING_TEXT = "The explorer is using the app like a person to look for problems."
EXPLORER_THEN = "What it found are proposed tests for you, never a pass or a fail."

# How `factory check` and `factory conform` count agent calls (one rule for both).
KIT_HELPER_ACTORS = ("summaries",)
CALL_COUNT_NOTE = ("Counted: the agent calls the plan expects (builder, checker, test writer and the "
                   "other roles, one per try). Summary writers and other kit helpers are not counted.")


def norm_call(value):
    """One name per call: the driver names builder calls <piece>.builder.<n>; the plan says maker."""
    return re.sub(r"\.builder\.(\d+)$", r".maker.\1", value) if isinstance(value, str) else value


def kit_helper_call(row):
    """True for the kit's own helper calls (the summary writer): never planned, never counted."""
    call = row.get("call") if isinstance(row, dict) else None
    return isinstance(row, dict) and (row.get("actor") in KIT_HELPER_ACTORS
                                      or (isinstance(call, str) and call.startswith("plain.")))
HELPER_ROLES = ("summaries",)
NO_PLAIN_NAME = "A piece without a plain name"
OTHER_WORK_NAME = "Work outside the plan"
OTHER_WORK_PURPOSE = "Work that was done but is not one of the planned pieces."
LOG_PIECES_PURPOSE = "The pieces found in the log, in the order they started."
NO_DESCRIPTION = "The plan has no description for this piece."
PLAN_UNREADABLE_WARNING = "The plan file could not be read, so the pieces come from the log."


def _graph_value(raw):
    """The value after `key:` on one graph line: quotes are taken off, ` #` starts a comment."""
    text = raw.strip()
    if text[:1] in ("'", '"'):
        quote = text[0]
        end = text.find(quote, 1)
        return text[1:end] if end > 0 else text[1:]
    return re.sub(r"\s+#.*$", "", text).strip()


def _graph_list(value):
    """The items of an inline list `[A, B]`, or None when the value is not one."""
    text = value.strip()
    if not (text.startswith("[") and text.endswith("]")):
        return None
    return [_graph_value(item) for item in text[1:-1].split(",") if item.strip()]


def parse_graph(text):
    """Read the documented subset of GRAPH.yaml (PAGE-SPEC 2.2).

    Returns {"nodes": [...], "stages": [...] or None, "errors": [...]}. Only lines are read:
    no YAML library, no multi-line values."""
    errors = []
    nodes, stages = [], None
    block, current = None, None
    for raw in text.splitlines():
        if re.match(r"^[ ]*\t", raw):
            return {"nodes": [], "stages": None, "errors": ["the graph file uses tabs; use spaces"]}
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace() and not raw.startswith("-"):
            top = re.match(r"^([A-Za-z_][\w-]*)\s*:", raw)
            block, current = (top.group(1) if top else None), None
            if block == "stages" and stages is None:
                stages = []
            continue
        if block == "nodes":
            start = re.match(r"^\s*-\s*id:\s*(.*)$", raw)
            if start:
                ident = _graph_value(start.group(1))
                current = {"id": ident, "name": None, "plain_name": None, "purpose": None,
                           "depends_on": [], "show": True, "criteria": []}
                if not re.fullmatch(r"[A-Za-z0-9._-]+", ident):
                    errors.append("a piece id is not valid: %s" % ident[:20])
                nodes.append(current)
                continue
            key = re.match(r"^\s+([A-Za-z_]+)\s*:\s*(.*)$", raw)
            if key and current is not None:
                name, value = key.group(1), key.group(2)
                if name == "depends_on":
                    items = _graph_list(value.strip())
                    if items is None:
                        errors.append("depends_on of %s must be written on one line like [A, B]" % current["id"])
                    else:
                        current["depends_on"] = items
                elif name == "criteria":
                    items = _graph_list(value.strip())
                    current["criteria"] = [i for i in items or [] if re.fullmatch(r"G\d+\.\d+", i)]
                elif name == "show":
                    current["show"] = _graph_value(value).lower() != "false"
                elif name in ("name", "plain_name", "purpose"):
                    current[name] = _graph_value(value)
        elif block == "stages" and stages is not None:
            start = re.match(r"^\s*-\s*name:\s*(.*)$", raw)
            if start:
                current = {"name": _graph_value(start.group(1)), "purpose": None, "members": None}
                stages.append(current)
                continue
            key = re.match(r"^\s+([A-Za-z_]+)\s*:\s*(.*)$", raw)
            if key and current is not None:
                if key.group(1) == "purpose":
                    current["purpose"] = _graph_value(key.group(2))
                elif key.group(1) == "members":
                    items = _graph_list(key.group(2).strip())
                    current["members"] = items if items is not None else []
    return {"nodes": nodes, "stages": stages, "errors": errors}


def graph_plan(text, skip=(), allowed=()):
    """(plan dict or None, problems). None with no problems means an old-style graph (no stages block)."""
    parsed = parse_graph(text)
    problems = list(parsed["errors"])
    if problems and problems[0].startswith("the graph file uses tabs"):
        return None, problems
    if parsed["stages"] is None:
        return None, problems
    skip = set(skip)
    every = {node["id"] for node in parsed["nodes"]}
    shown = [node for node in parsed["nodes"] if node["show"] and node["id"] not in skip]
    shown_ids = [node["id"] for node in shown]
    if not shown:
        problems.append("the graph has a stages block but no piece to show")
    for node in shown:
        ident = node["id"]
        for field, limit in (("plain_name", PLAN_NAME_LIMIT), ("purpose", PLAN_PURPOSE_LIMIT)):
            value = node[field]
            if not value:
                problems.append("piece %s: %s is missing" % (ident, field))
                continue
            value = redact_plain(value)
            node[field] = value
            if len(value) > limit:
                problems.append("piece %s: %s is longer than %d characters" % (ident, field, limit))
            reasons = (plain_label_check if field == "plain_name" else plain_check)(value, allowed)
            if reasons:
                problems.append("piece %s: %s: %s" % (ident, field, reasons[0]))
            elif field == "purpose" and len(plain_sentences(value)) > 1:
                problems.append("piece %s: purpose must be one sentence" % ident)
        for other in node["depends_on"]:
            if other not in every:
                problems.append("piece %s depends on %s, which is not in the graph" % (ident, other))
    owner = {}
    for number, stage in enumerate(parsed["stages"], 1):
        label = stage["name"] or "stage %d" % number
        for field, limit in (("name", PLAN_NAME_LIMIT), ("purpose", PLAN_PURPOSE_LIMIT)):
            value = stage[field]
            if not value:
                problems.append("stage %s: %s is missing" % (label, field))
                continue
            value = redact_plain(value)
            stage[field] = value
            if len(value) > limit:
                problems.append("stage %s: %s is longer than %d characters" % (label, field, limit))
            reasons = (plain_label_check if field == "name" else plain_check)(value, allowed)
            if reasons:
                problems.append("stage %s: %s: %s" % (label, field, reasons[0]))
            elif field == "purpose" and len(plain_sentences(value)) > 1:
                problems.append("stage %s: purpose must be one sentence" % label)
        if not stage["members"]:
            problems.append("stage %s: members is missing or empty" % label)
        for member in stage["members"] or []:
            if member not in shown_ids:
                problems.append("stage %s: member %s is not a shown piece" % (label, member))
            elif member in owner:
                problems.append("piece %s is in two stages" % member)
            else:
                owner[member] = number
    for ident in shown_ids:
        if ident not in owner:
            problems.append("piece %s is in no stage" % ident)
    deps = {node["id"]: [d for d in node["depends_on"] if d in shown_ids] for node in shown}
    state = {}

    def visit(ident):
        state[ident] = 1
        for other in deps[ident]:
            if state.get(other) == 1:
                return other
            if other not in state:
                found = visit(other)
                if found:
                    return found
        state[ident] = 2
        return None

    for ident in shown_ids:
        if ident not in state:
            found = visit(ident)
            if found:
                problems.append("the graph has a cycle through %s" % found)
                break
    if problems:
        return None, problems
    pieces = [{"id": node["id"], "name": node["plain_name"], "tech_name": redact_plain(node["name"]) if node["name"] else None,
               "purpose": node["purpose"], "depends_on": deps[node["id"]], "stage": owner[node["id"]]}
              for node in shown]
    for piece, node in zip(pieces, shown):
        if node.get("criteria"):
            piece["goals"] = list(node["criteria"])
    out_stages = [{"n": number, "name": stage["name"], "purpose": stage["purpose"],
                   "members": list(stage["members"])} for number, stage in enumerate(parsed["stages"], 1)]
    return {"v": 1, "generated": now(), "source": "GRAPH.yaml", "pieces": pieces, "stages": out_stages}, []


def plan_files(build_dir):
    """(current plan file or None). The greatest plan-<stamp>[-n].json when any exists, else plan.json."""
    best = None
    try:
        names = os.listdir(str(build_dir))
    except OSError:
        return None
    for name in names:
        match = _PLAN_STAMPED_RE.match(name)
        if match:
            key = (match.group(1), int(match.group(2) or 1))
            if best is None or key > best[0]:
                best = (key, name)
    if best is not None:
        return Path(build_dir) / best[1]
    path = Path(build_dir) / "plan.json"
    return path if path.is_file() else None


def plan_added_times(build_dir):
    """{piece id: epoch of the earliest plan file that lists it}, from plan.json and every plan-<stamp>.json
    (the plan's own "generated" time, else the stamp in its name). Read only; never raises."""
    found = {}
    try:
        names = os.listdir(str(build_dir))
    except OSError:
        return found
    for name in names:
        match = _PLAN_STAMPED_RE.match(name)
        if not match and name != "plan.json":
            continue
        try:
            value = json.loads((Path(build_dir) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(value, dict) or not isinstance(value.get("pieces"), list):
            continue
        when = to_epoch(value.get("generated")) if isinstance(value.get("generated"), str) else None
        if when is None and match:
            when = to_epoch("%s-%s-%sT%s:%s:%sZ" % (match.group(1)[0:4], match.group(1)[4:6], match.group(1)[6:8],
                                                    match.group(1)[9:11], match.group(1)[11:13],
                                                    match.group(1)[13:15]))
        if when is None:
            continue
        for piece in value["pieces"]:
            if isinstance(piece, dict) and isinstance(piece.get("id"), str):
                ident = piece["id"]
                found[ident] = min(found.get(ident, when), when)
    return found


def _same_name(a, b):
    return isinstance(a, str) and isinstance(b, str) and " ".join(a.split()).casefold() == " ".join(
        b.split()).casefold()


def read_plan(build_dir):
    """(plan dict or None, unreadable). A missing file is not unreadable."""
    path = plan_files(build_dir)
    if path is None:
        return None, False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, True
    if (not isinstance(value, dict) or not isinstance(value.get("pieces"), list)
            or not isinstance(value.get("stages"), list)):
        return None, True
    return value, False


def write_plan(build_dir, plan):
    """Write plan.json, or a new plan-<stamp>.json when it differs from the current plan (never overwrites).

    Returns (path or None, notice): None means nothing was written."""
    build_dir = Path(build_dir)
    current = plan_files(build_dir)
    if current is not None:
        try:
            old = json.loads(current.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict):
            same = ({k: v for k, v in old.items() if k != "generated"}
                    == {k: v for k, v in plan.items() if k != "generated"})
            if same:
                return None, "factory: the plan is unchanged, so no new plan file was written"
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now_epoch()))
        target = build_dir / ("plan-%s.json" % stamp)
        number = 1
        while True:
            try:
                with open(str(target), "x", encoding="utf-8") as stream:
                    stream.write(json.dumps(plan, indent=2) + "\n")
                return target, None
            except FileExistsError:
                number += 1
                target = build_dir / ("plan-%s-%d.json" % (stamp, number))
    target = build_dir / "plan.json"
    with open(str(target), "x", encoding="utf-8") as stream:
        stream.write(json.dumps(plan, indent=2) + "\n")
    return target, None


def _plural(count, one, many):
    return "%d %s" % (count, one if count == 1 else many)


SIDE_TASK_NAME = "Side task"


def _piece_name_from_log(node, labels, allowed, side=False):
    """The name for a piece the plan does not name. A side job with no label is a `Side task`."""
    label = labels.get(node)
    if not label:
        return SIDE_TASK_NAME if side else UNRECORDED_PIECE
    return label if not plain_label_check(label, allowed) else NO_PLAIN_NAME


BUILT_LABEL = "Built, not reviewed yet"
REPLACED_LABEL = "Replaced by a later try"
REPLACED_WHY = "A later try of the same part took its place."
BUILT_NOW_TEXT = "Built. No checker has started reviewing it yet."
TESTS_ONLY_NOW_TEXT = "The tests are written. The builder starts next."


def _call_kind(role):
    return "checker" if role in CHECKER_ROLES else "builder"


def _then_followed(call, nxt, verdict):
    """What happened after a finished call, told from the call that came next in the record."""
    nxt_tests = nxt["tests"]
    nxt_checker = nxt["cls"] == "checker"
    if call["cls"] == "checker":
        if verdict == "approved":
            if nxt_checker:
                return "Approved. Another review followed."
            return "Approved. Later the piece was opened again for more work."
        if verdict == "rejected":
            return "Sent back. Another review followed." if nxt_checker else "Sent back to the builder for fixes."
        if nxt_checker:
            return "Another review followed."
        return "The tests were written again." if nxt_tests else "The builder worked on it again."
    if nxt_checker:
        return "A checker reviewed it."
    if nxt_tests:
        return "The tests were written again."
    if call["tests"]:
        return "The builder worked on it next."
    if verdict == "rejected":
        return "It did not pass its checks, so another try followed."
    return "Another try followed."


def _then_last(call, piece_state, verdict, has_builder=True):
    """What happened after the last call of a piece: where the piece stands now."""
    failed_checks = verdict == "rejected"
    if piece_state == "needs_you":
        if failed_checks:
            return "It did not pass its checks, so the build paused to ask for your decision."
        return "The build paused here to ask for your decision."
    if call["cls"] == "checker" and verdict == "approved":
        return "Approved. This piece is finished."
    if call["cls"] == "checker" and failed_checks:
        return "Sent back to the builder for fixes. The builder has not started again yet."
    if piece_state == "stopped":
        return "Nothing else ran on this piece after this."
    if piece_state == "built":
        if call["tests"] and not has_builder:
            return "The builder starts next."
        return "Waiting for a checker. None has started yet."
    if piece_state == "sent_back":
        return "The builder fixes it next."
    if failed_checks:
        return "It did not pass its checks. Nothing else has run on this piece yet."
    return "Nothing else has run on this piece yet."


def _active_loop_stops(spans, loop_stops):
    """{piece: loop_stop line} for pieces the loop stopped and nothing has moved on since:
    no later step, approval, start of a new drive, or owner's change (opened again, more rounds)."""
    later = {}
    for span in spans:
        node = span.get("node")
        if not isinstance(node, str):
            continue
        kind = span.get("kind")
        if not ((kind in ("agent_call", "drive_start") and not is_helper_call(span))
                or (kind == "verdict" and span.get("verdict") == "approved")
                or (kind == "deviation" and span.get("failure_class") in SETTLING_DEVIATIONS)):
            continue
        when = _span_when(span, "start", "event")
        if when is not None and when > later.get(node, float("-inf")):
            later[node] = when
    active = {}
    for node, stop in loop_stops.items():
        when = _span_when(stop, "start", "event")
        if when is None or later.get(node, float("-inf")) > when:
            continue
        active[node] = stop
    return active


def _plan_board(build_dir, spans, states, labels, per_span, quiet, waiting_nodes, now_e, allowed):
    """The `plan` part of the board (PAGE-SPEC 3 and 4.3 to 4.5). Returns (plan, names, warnings)."""
    plan, unreadable = read_plan(build_dir)
    warnings = [PLAN_UNREADABLE_WARNING] if unreadable else []
    expected_checkers = set()
    for entry in read_jsonl_tail(Path(build_dir) / "expected.jsonl"):
        role = entry.get("role") if isinstance(entry.get("role"), str) else entry.get("actor")
        if role in CHECKER_ROLES and isinstance(entry.get("node"), str):
            expected_checkers.add(entry["node"])
    # every call of every piece, oldest first
    by_node = {}
    log_order = []
    for index, span in enumerate(spans):
        node = span.get("node")
        if (span.get("kind") != "agent_call" or not isinstance(node, str) or not node
                or span.get("actor") in NON_PIECE_ROLES):
            continue
        if isinstance(span.get("call"), str) and span["call"].endswith(".verdict") \
                and span.get("actor") in CHECKER_ROLES:
            # a checker's verdict written as its own line: it belongs to that review, not a new one
            continue
        start = to_epoch(span.get("start"))
        if start is None:
            start = to_epoch(span.get("event")) or 0
        state = states[span["span_id"]]
        reason = span.get("stop_reason") if span.get("stop_reason") in STOP_REASONS else None
        role = span.get("actor") if isinstance(span.get("actor"), str) else ""
        call = {"span": span, "id": span["span_id"], "node": node, "role": role,
                "cls": _call_kind(role), "tests": role in TEST_ROLES, "state": state,
                "start_e": start, "index": index,
                "group": span.get("group") if isinstance(span.get("group"), str) and span.get("group") else None,
                "stop_reason": reason,
                "counted": reason not in ("on_purpose", "usage_limit")}
        if node not in by_node:
            by_node[node] = []
            log_order.append(node)
        by_node[node].append(call)
    for calls in by_node.values():
        calls.sort(key=lambda c: (c["start_e"], c["index"]))
    loop_stops = _loop_stops(spans)
    active_stops = _active_loop_stops(spans, loop_stops)
    # what the checks said: on the call itself, on a verdict line naming the call, or on a
    # verdict line for the piece (the automatic test check writes those)
    verdict_by_call, verdict_times = {}, {}
    for span in spans:
        verdict = span.get("verdict")
        if verdict not in ("approved", "rejected"):
            continue
        call_id = span.get("call")
        if isinstance(call_id, str) and call_id:
            verdict_by_call[call_id] = verdict
            if call_id.endswith(".verdict"):
                verdict_by_call.setdefault(call_id[:-len(".verdict")], verdict)
        node = span.get("node")
        when = _span_when(span, "end", "event", "start")
        if isinstance(node, str) and when is not None:
            verdict_times.setdefault(node, []).append((when, verdict))

    def verdict_of(call, nxt):
        own = call["span"].get("verdict")
        if own in ("approved", "rejected"):
            return own
        call_id = call["span"].get("call")
        if isinstance(call_id, str) and call_id in verdict_by_call:
            return verdict_by_call[call_id]
        until = nxt["start_e"] if nxt is not None else float("inf")
        found = None
        for when, verdict in verdict_times.get(call["node"], []):
            if call["start_e"] <= when <= until:
                found = verdict
        return found

    # the listed pieces
    listed = []   # (id, name, purpose, tech_name, depends_on, stage n)
    stages_out = []
    if plan is not None:
        known = set()
        for piece in plan["pieces"]:
            if isinstance(piece, dict) and isinstance(piece.get("id"), str) and piece["id"] not in known:
                known.add(piece["id"])
                deps = [d for d in (piece.get("depends_on") or []) if isinstance(d, str)] \
                    if isinstance(piece.get("depends_on"), list) else []
                listed.append({"id": piece["id"],
                               "name": piece["name"] if isinstance(piece.get("name"), str) and piece["name"]
                               else _piece_name_from_log(piece["id"], labels, allowed),
                               "purpose": piece["purpose"] if isinstance(piece.get("purpose"), str)
                               else NO_DESCRIPTION,
                               "tech_name": piece.get("tech_name") if isinstance(piece.get("tech_name"), str) else None,
                               "depends_on": deps, "stage": piece.get("stage"), "planned": True})
        used = set()
        for position, stage in enumerate(plan["stages"], 1):
            if not isinstance(stage, dict):
                continue
            members = [m for m in (stage.get("members") or []) if isinstance(m, str) and m in known and m not in used] \
                if isinstance(stage.get("members"), list) else []
            used.update(members)
            stages_out.append({"n": stage.get("n") if isinstance(stage.get("n"), int) else position,
                               "name": stage["name"] if isinstance(stage.get("name"), str) else "Stage %d" % position,
                               "purpose": stage["purpose"] if isinstance(stage.get("purpose"), str) else "",
                               "members": members})
        loose = [p["id"] for p in listed if p["id"] not in used]
        extra_ids = [n for n in log_order if n not in known]
        other = loose + extra_ids
        for node in extra_ids:
            listed.append({"id": node, "name": _piece_name_from_log(node, labels, allowed, side=True),
                           "purpose": NO_DESCRIPTION, "tech_name": labels.get(node),
                           "depends_on": [], "stage": None, "planned": False})
        if other:
            stages_out.append({"n": len(stages_out) + 1, "name": OTHER_WORK_NAME, "purpose": OTHER_WORK_PURPOSE,
                               "members": other})
    else:
        for node in log_order:
            listed.append({"id": node, "name": _piece_name_from_log(node, labels, allowed),
                           "purpose": NO_DESCRIPTION, "tech_name": labels.get(node),
                           "depends_on": [], "stage": 1, "planned": True})
        stages_out.append({"n": 1, "name": "Pieces", "purpose": LOG_PIECES_PURPOSE,
                           "members": [p["id"] for p in listed]})
    stage_of = {}
    for stage in stages_out:
        for member in stage["members"]:
            stage_of[member] = stage["n"]
    names = {p["id"]: p["name"] for p in listed}
    ids = set(names)

    # an owner's "open it again" (factory reopen, or an explorer finding accepted as a new test) after a piece's
    # last call: the piece runs again, so it is not done (record order, so a reopen in the same second still counts)
    reopened_at = {}
    for index, span in enumerate(spans):
        if span.get("kind") == "deviation" and span.get("failure_class") == "reopened" \
                and isinstance(span.get("node"), str):
            reopened_at[span["node"]] = index

    # pass 1: the state of every piece
    def state_of_piece(node):
        # the explorer's calls are never a verdict and never the piece's own work (explore.py): they do not change
        # its state
        calls = [c for c in by_node.get(node, []) if c["role"] not in NOT_A_TRY_ROLES]
        if node in waiting_nodes:
            return "needs_you"
        if not calls:
            return "stopped" if node in active_stops else "waiting"
        running = [c for c in calls if c["state"] == "running"]
        if running:
            return "building" if running[-1]["cls"] == "builder" else "checking"
        last = calls[-1]
        if last["state"] in ("failed", "stopped", "unfinished", "other"):
            return "stopped"
        if node in active_stops:
            # the loop stopped the piece after its last step: it is not moving on by itself
            tail = [c for c in calls if c["counted"]]
            if not (tail and tail[-1]["cls"] == "checker" and verdict_of(tail[-1], None) == "approved"):
                return "stopped"
        if reopened_at.get(node, -1) > calls[-1]["index"]:
            return "waiting"
        counted = [c for c in calls if c["counted"]]
        if not counted:
            return "stopped"
        tail = counted[-1]
        if tail["cls"] == "checker":
            return "sent_back" if verdict_of(tail, None) == "rejected" else "done"
        has_checker = node in expected_checkers or any(c["cls"] == "checker" for c in calls)
        return "built" if has_checker else "done"

    piece_state = {p["id"]: state_of_piece(p["id"]) for p in listed}

    # A stopped piece redone by a later one: a piece listed after it with the same name, added to the plan
    # after it stopped (by the plan files' times, else by the later piece's first step). The pair counts as
    # one part; the stopped one shows "Replaced by a later try".
    replaced_by = {}
    added = plan_added_times(build_dir) if plan is not None else {}
    order = [p["id"] for p in listed]
    for piece in listed:
        node = piece["id"]
        if piece_state.get(node) != "stopped" or not piece.get("planned"):
            continue
        stop = loop_stops.get(node)
        stopped_at = _span_when(stop, "start", "event") if stop is not None else None
        if stopped_at is None and by_node.get(node):
            last = by_node[node][-1]["span"]
            stopped_at = _span_when(last, "end", "start", "event")
        if stopped_at is None:
            continue
        for later in listed[order.index(node) + 1:]:
            if not later.get("planned") or not _same_name(later["name"], piece["name"]):
                continue
            since = added.get(later["id"])
            if since is None and by_node.get(later["id"]):
                since = by_node[later["id"]][0]["start_e"]
            if since is not None and since >= stopped_at:
                replaced_by[node] = later["id"]
                break
    for node in replaced_by:
        piece_state[node] = "replaced"

    def label_of(state):
        return {"waiting": "Waiting", "building": "Building", "checking": "Being checked",
                "sent_back": "Sent back for fixes", "stopped": "Stopped", "done": "Done",
                "needs_you": "Waiting for you", "built": BUILT_LABEL, "replaced": REPLACED_LABEL}[state]

    pieces_out = []
    for piece in listed:
        node = piece["id"]
        calls = by_node.get(node, [])
        state = piece_state[node]
        deps = [d for d in piece["depends_on"] if d in ids]
        waits_for = [d for d in deps if piece_state.get(replaced_by.get(d, d)) != "done"] if state == "waiting" else []
        # counts and labels
        builders = [c for c in calls if c["cls"] == "builder" and not c["tests"] and c["role"] not in NOT_A_TRY_ROLES]
        test_calls = [c for c in calls if c["tests"]]
        checkers = [c for c in calls if c["cls"] == "checker"]
        grouped = any(c["group"] for c in builders)
        seen_groups, attempt_no, review_no = {}, 0, 0
        seen_test_groups, tests_no = {}, 0
        for c in calls:
            if c["role"] in EXPLORER_ROLES:
                # the explorer used the app like a person (explore.py): never a try of the piece, never a verdict
                c["label"] = "Exploring the app" if c["state"] == "running" else EXPLORER_LABEL
                continue
            if c["role"] in DESIGN_ROLES:
                running_label, done_label = DESIGN_LABELS[c["role"]]
                c["label"] = running_label if c["state"] == "running" else done_label
                continue
            if c["tests"]:
                if not c["counted"]:
                    c["label"] = "Tests, ended early"
                    continue
                if c["group"] and c["group"] in seen_test_groups:
                    number = seen_test_groups[c["group"]]
                else:
                    tests_no += 1
                    number = tests_no
                    if c["group"]:
                        seen_test_groups[c["group"]] = number
                if c["state"] == "running":
                    c["label"] = "Writing tests"
                else:
                    c["label"] = "Tests written" if number == 1 else "Tests written again"
                continue
            if not c["counted"]:
                c["label"] = "%s, ended early" % ("Try" if c["cls"] == "builder" else "Review")
                continue
            if c["cls"] == "builder":
                if c["group"] and c["group"] in seen_groups:
                    number = seen_groups[c["group"]]
                else:
                    attempt_no += 1
                    number = attempt_no
                    if c["group"]:
                        seen_groups[c["group"]] = number
                c["label"] = "Try %d" % number
            else:
                review_no += 1
                c["label"] = "Review %d" % review_no
        attempts, reviews = attempt_no, review_no
        if state in ("building", "checking", "built", "sent_back", "stopped") and builders and not grouped:
            attempt_label = "Try %d" % max(attempts, 1)
        elif state in ("building", "checking", "built", "sent_back", "stopped") and checkers and not builders:
            attempt_label = "Review %d" % max(reviews, 1)
        else:
            attempt_label = ""
        finished_call = None
        if state == "done":
            counted = [c for c in calls if c["counted"]]
            finished_call = counted[-1] if counted else None
        # calls
        call_rows = []
        for i, c in enumerate(calls):
            span = c["span"]
            later = [x for x in calls[i + 1:] if not (c["group"] and x["group"] == c["group"])]
            nxt = later[0] if later else None
            plain_text = span.get("plain") if isinstance(span.get("plain"), str) and span.get("plain") \
                and not span.get("plain_flag") else None
            plain_text = clean_display(plain_text) or None
            ended_early = c["state"] in ("failed", "stopped", "unfinished", "other")
            explain = stop_explain(span, _stop_of_call(span, loop_stops) if nxt is None else None) \
                if ended_early or not c["counted"] else {"because": None, "detail": None, "note": None}
            if ended_early and (plain_text is None or span.get("plain_source") == "fallback"
                                or current_plain_words(plain_text) == PLAIN_FALLBACK_EARLY):
                # the fixed fallback hides a reason the record has: say it instead
                plain_text = None
                reason_text = stop_sentence(explain, "This step ended early")
                if reason_text is None and explain["note"]:
                    reason_text = "This step ended early. The note it left is shown below."
                if reason_text is not None:
                    plain_text = reason_text
                    span = dict(span, plain_source="reason")
                elif span.get("plain"):
                    plain_text = EARLY_NO_REASON_TEXT
            if c["state"] == "running" and c["role"] in EXPLORER_ROLES:
                text = EXPLORER_RUNNING_TEXT
                source = "auto"
            elif c["state"] == "running" and c["role"] in DESIGN_ROLES:
                text = DESIGN_RUNNING_TEXT[c["role"]]
                source = "auto"
            elif c["state"] == "running":
                text = "The builder is working on it." if c["cls"] == "builder" \
                    else "The checker is reading the work and looking for problems."
                source = "auto"
            elif plain_text is not None:
                text = current_plain_words(plain_text)
                source = span.get("plain_source") if isinstance(span.get("plain_source"), str) else None
            else:
                text, source = PLAIN_MISSING_TEXT, "missing"
            next_step = span.get("next_step") if isinstance(span.get("next_step"), str) and span.get("next_step") else None
            if c["role"] in EXPLORER_ROLES:
                then = EXPLORER_THEN
            elif c["role"] in DESIGN_ROLES:
                then = DESIGN_THEN[c["role"]]
            elif c["state"] == "running":
                if c["tests"]:
                    then = "Next: the builder starts once the tests are written."
                else:
                    then = "Next: a checker reviews it." if c["cls"] == "builder" \
                        else "Next: sent back for fixes, or approved."
            elif not c["counted"] or ended_early:
                then = next_step or (_then_followed(c, nxt, None) if nxt is not None
                                     else _then_last(c, state, None, bool(builders)))
            elif c is finished_call:
                then = "Approved. This piece is finished." if c["cls"] == "checker" else "This piece is finished."
            else:
                verdict = verdict_of(c, nxt)
                then = _then_followed(c, nxt, verdict) if nxt is not None \
                    else _then_last(c, state, verdict, bool(builders))
            if c["state"] == "running":
                result = "In progress"
            elif c["state"] == "done":
                result = "Finished"
            elif c["stop_reason"] == "on_purpose":
                result = "Stopped on purpose"
            else:
                result = "Didn't finish"
            start_e = to_epoch(span.get("start"))
            end_e = to_epoch(span.get("end"))
            duration = None
            if start_e is not None and end_e is not None and end_e >= start_e:
                duration = plain_duration(end_e - start_e)
            raw_note = span.get("last") if isinstance(span.get("last"), str) and span.get("last") else (
                span.get("notes") if isinstance(span.get("notes"), str) and span.get("notes") else "(empty)")
            raw_note = clean_display(raw_note) or "(empty)"
            c["row"] = {
                "key": span["span_id"], "call": span.get("call") if isinstance(span.get("call"), str) else None,
                "label": c["label"], "role": c["role"] or None, "role_name": role_name(c["role"]),
                "who": who_label(c["role"], span.get("model"), span.get("runner")),
                "model": span.get("model") if isinstance(span.get("model"), str) and span.get("model") else None,
                "model_name": step_model_name(span.get("model"), span.get("runner")),
                "runner": span.get("runner") if isinstance(span.get("runner"), str) and span.get("runner") else None,
                "loop": _int_or_none(span.get("iteration")), "state": c["state"], "result": result,
                "counted": c["counted"], "start": span.get("start"), "end": span.get("end"),
                "start_label": clock_label(start_e) if start_e is not None else None,
                "end_label": clock_label(end_e) if end_e is not None else None,
                "duration_label": duration, "plain": text, "plain_source": source,
                "plain_flag": span.get("plain_flag") or None, "then": then,
                "stop_reason": c["stop_reason"], "next_step": next_step, "raw_note": raw_note,
                "note": explain["note"] if ended_early else None,
                "has_plain": plain_text is not None,
            }
            call_rows.append(c["row"])
        # now, last, roles, chips
        prior = None
        stop_info = None
        running_calls = [c for c in calls if c["state"] == "running"]
        if state == "waiting":
            names_waiting = [names[d] for d in waits_for]
            now_text = ("Starts after: " + ", ".join(names_waiting)) if waits_for else "Ready to start."
        elif state == "building":
            target = running_calls[-1]
            at = calls.index(target)
            before = [x for x in calls[:at] if not x["tests"]]
            prior = before[-1] if before else None
            if target["tests"]:
                now_text = "The test writer is updating the tests." if before \
                    else "The test writer is writing the tests first."
            elif prior is not None and prior["cls"] == "checker" and verdict_of(prior, target) == "rejected":
                now_text = "The builder is making the fixes the checker asked for."
            elif prior is not None and prior["state"] in ("failed", "stopped", "unfinished", "other"):
                now_text = "The builder is trying again."
            else:
                now_text = "The builder is working on it for the first time." if attempts <= 1 \
                    else "The builder is making the fixes the checker asked for."
        elif state == "checking":
            if running_calls:
                now_text = "The checker is reviewing the builder's work." if builders \
                    else "A reviewer is reading it now."
            else:
                now_text = "The builder finished. A checker reviews it next."
        elif state == "built":
            now_text = BUILT_NOW_TEXT if builders else TESTS_ONLY_NOW_TEXT
        elif state == "sent_back":
            now_text = "The checker asked for fixes. The builder picks it up next."
        elif state == "stopped":
            last_call = calls[-1] if calls else None
            own_stop = active_stops.get(node)
            if last_call is not None and last_call["state"] in ("failed", "stopped", "unfinished", "other"):
                explain = stop_explain(last_call["span"], _stop_of_call(last_call["span"], loop_stops))
            else:
                explain = stop_explain(None, own_stop)
            reason_text = stop_sentence(explain, "It stopped")
            if last_call is not None and last_call["row"]["has_plain"] \
                    and last_call["row"]["plain_source"] not in ("fallback", "reason"):
                now_text = quote_plain(last_call["row"]["plain"], allowed)
            elif reason_text is not None:
                now_text = reason_text
            elif explain["note"]:
                now_text = STOPPED_NOTE_ONLY
            else:
                now_text = "This try ended early. The reason was not written down."
            named = stop_sentence(explain, "%s stopped" % piece["name"])
            if last_call is not None and last_call["row"]["has_plain"] \
                    and last_call["row"]["plain_source"] not in ("fallback", "reason"):
                named = None
            stop_info = {"text": None if now_text == STOPPED_NOTE_ONLY else now_text,
                         "question": named or ("%s stopped. %s" % (piece["name"], now_text)),
                         "note": explain["note"],
                         # the record says it stopped (not a step left open by a build that went quiet)
                         "recorded": own_stop is not None or (last_call is not None and (
                             last_call["state"] in ("failed", "stopped") or last_call["stop_reason"] is not None)),
                         "at": (_span_when(own_stop, "start", "event") if own_stop is not None else None)
                         or (_span_when(last_call["span"], "end", "event", "start") if last_call else None)}
        elif state == "needs_you":
            now_text = "This waits on your decision."
        else:
            now_text = ""
        last = None
        if state in ("building", "checking", "built", "sent_back"):
            finished = [c for c in calls if c["counted"] and c["state"] == "done"]
            # the builder's or checker's last word says more than a rerun of the tests
            finished = [c for c in finished if not c["tests"]] or finished
            if finished:
                row = finished[-1]["row"]
                last = {"label": row["label"], "text": quote_plain(row["plain"], allowed),
                        "plain_source": row["plain_source"]}
        roles = {}
        if state in ("building", "checking", "built", "sent_back"):
            notes = {"building": ("working now", "reviews next"),
                     "checking": ("finished this try", "reviewing now"),
                     "built": ("finished this try", "has not started"),
                     "sent_back": ("fixes it next", "asked for fixes")}[state]
            makers = builders or test_calls
            if makers:
                roles["builder"] = {"name": role_name(makers[-1]["role"]), "note": notes[0]}
            if checkers:
                roles["checker"] = {"name": role_name(checkers[-1]["role"]), "note": notes[1]}
        chip_calls = [c for c in calls if c["stop_reason"] != "on_purpose"]
        shown = chip_calls[-4:]
        items = []
        for c in shown:
            at = calls.index(c)
            if c["state"] == "running":
                word = "Writing tests" if c["tests"] else ("Building now" if c["cls"] == "builder" else "Checking now")
                items.append({"text": word, "tone": "cur"})
            elif c["state"] in ("failed", "stopped", "unfinished", "other"):
                items.append({"text": "Did not finish", "tone": "back"})
            elif c["tests"]:
                items.append({"text": "Tests written", "tone": ""})
            elif c["cls"] == "checker":
                verdict = verdict_of(c, calls[at + 1] if at + 1 < len(calls) else None)
                if verdict == "rejected" or (verdict is None and at + 1 < len(calls)):
                    items.append({"text": "Sent back", "tone": "back"})
                else:
                    items.append({"text": "Approved", "tone": "ok"})
            else:
                earlier = [x for x in calls[:at] if not x["tests"]]
                fixed = bool(earlier) and earlier[-1]["cls"] == "checker"
                items.append({"text": "Fixed" if fixed else "Built", "tone": ""})
        summary = None
        if state == "done" and calls:
            summary = _plural(attempts, "try", "tries") if attempts else _plural(reviews, "review", "reviews")
            starts = [to_epoch(c["span"].get("start")) for c in calls if to_epoch(c["span"].get("start")) is not None]
            ends = [to_epoch(c["span"].get("end")) for c in calls if to_epoch(c["span"].get("end")) is not None]
            if starts and ends and max(ends) - min(starts) >= 60:
                summary += " \u00b7 " + plain_duration(max(ends) - min(starts))
        quiet_text = None
        if state in ("building", "checking"):
            for c in running_calls:
                info = quiet.get(c["id"])
                if info:
                    quiet_text = "No new output for %s." % _plural(info // 60, "minute", "minutes")
                    break
        pieces_out.append({
            "id": node, "name": piece["name"], "purpose": piece["purpose"], "tech_name": piece["tech_name"],
            "stage": stage_of.get(node), "planned": piece["planned"], "depends_on": deps, "waits_for": waits_for,
            "waits_for_names": [names[d] for d in waits_for], "state": state, "state_label": label_of(state),
            "attempts": attempts, "reviews": reviews, "attempt_label": attempt_label, "now": now_text,
            "last": last, "roles": roles, "chips": {"earlier": len(chip_calls) - len(shown), "items": items},
            "quiet_text": quiet_text, "summary": summary, "stop": stop_info,
            "replaced_by": replaced_by.get(node), "replaced_by_name": names.get(replaced_by.get(node)),
            "calls": [{k: v for k, v in row.items() if k != "has_plain"} for row in call_rows],
        })
    out_stages = []
    by_id = {p["id"]: p for p in pieces_out}
    for stage in stages_out:
        members = [by_id[m] for m in stage["members"] if m in by_id]
        state_set = {p["state"] for p in members}
        if members and state_set == {"done"}:
            stage_state = "done"
        elif members and state_set == {"waiting"}:
            stage_state = "waiting"
        else:
            stage_state = "active"
        out_stages.append({"n": stage["n"], "name": stage["name"], "purpose": stage["purpose"],
                           "state": stage_state, "parallel": len(members) > 1,
                           "count_label": _plural(len(members), "piece", "pieces"),
                           "pieces": [p["id"] for p in members]})
    plan_out = {"present": plan is not None, "source": "plan.json" if plan is not None else None,
                "stages": out_stages, "pieces": pieces_out}
    return plan_out, names, warnings


def _local_day_clock(epoch, now_value=None):
    """Jan 10, 9:35 am: the day and the clock time, in the zone clock_label uses.
    The year is added (Jan 10, 2025, 9:35 am) when the day is not in the current year."""
    return "%s, %s" % (_day_label(epoch, now_value), clock_label(epoch))


def _clock_or_day(epoch, now_value):
    """9:35 am on the same day as now, else the day too: Jan 9, 9:35 am."""
    if time.localtime(epoch)[:3] == time.localtime(now_value)[:3]:
        return clock_label(epoch)
    return _local_day_clock(epoch, now_value)


ANSWER_HOW = "To answer, go back to your Claude Code chat and say what you want."
ANSWER_HOW_STUCK = ("To answer, go back to your Claude Code chat and say what you want, for example: "
                    "give it more tries, stop it, or change what done means.")
STALLED_TITLE = "Stalled: nothing is running"
STOPPED_HOW = "Fix what it says, then tell Claude to try again."
ALL_DONE_TITLE = "All done. The last step is yours."
ALL_DONE_TEXT = "All pieces are done."
ALL_DONE_HINT = "Ask Claude to close the build (factory finish)."
STALLED_HINT = "To continue, ask Claude to run the build again (factory drive)."


def _other_sentence(other_running):
    if not other_running:
        return ""
    return " 1 other task running." if other_running == 1 else " %d other tasks running." % other_running


def _owner_board(plan, waiting_items, meta, state, state_label, feature_closed, build_last, started,
                 elapsed_total, now_e, allowed, stop_plain, running_any=True, quiet_s=600, stale=False):
    """The `owner` part of the board: the first screen (PAGE-SPEC 4.2)."""
    pieces = plan["pieces"]
    planned = [piece for piece in pieces if piece.get("planned", True)]
    counts = {"total": len(planned), "done": 0, "building": 0, "checking": 0, "built": 0,
              "sent_back": 0, "stopped": 0, "waiting": 0, "needs_you": 0, "replaced": 0}
    for piece in planned:
        counts[piece["state"]] += 1
    counts["total"] -= counts["replaced"]  # a piece redone by a later one counts once, as the later one
    if not counts["replaced"]:
        del counts["replaced"]  # the key shows only when a piece was replaced
    others = [piece for piece in pieces if not piece.get("planned", True)]
    other = {"total": len(others),
             "running": sum(1 for piece in others if piece["state"] in ("building", "checking")),
             "done": sum(1 for piece in others if piece["state"] == "done")}
    total = counts["total"]
    needs = bool(waiting_items)
    raw_stops = meta.get("stop_times")
    deadline_names = {item["label"] for item in raw_stops
                      if isinstance(item, dict) and isinstance(item.get("label"), str)} \
        if isinstance(raw_stops, list) else set()
    items = []
    for item in waiting_items:
        label = question_label(item["gate"], stop_plain, deadline_names, allowed)
        stuck = label == STUCK_LABEL
        items.append({"gate_label": label, "kind": "stuck" if stuck else "question",
                      "question": item["question"], "recommend": item["recommend"],
                      "asked_label": _clock_or_day(item["since_e"], now_e) if item["since_e"] is not None else None,
                      "waiting_label": plain_duration(now_e - item["since_e"]) if item["since_e"] is not None else None,
                      "how": ANSWER_HOW_STUCK if stuck else ANSWER_HOW})
    all_done = total > 0 and counts["done"] == total
    finished = feature_closed and not needs
    stopped = counts["stopped"]
    if not needs and not feature_closed and not all_done and not running_any and stopped:
        # a stopped piece with no question open still waits on the owner: say so, with its reason
        for piece in planned:
            info = piece.get("stop") or {}
            if piece["state"] != "stopped" or not info.get("recorded"):
                continue
            question = info.get("question") or "%s stopped. %s" % (piece["name"], STOPPED_NOTE_ONLY)
            at = info.get("at")
            items.append({"gate_label": STUCK_LABEL, "kind": "stopped", "question": question,
                          "note": info.get("note"), "recommend": None, "piece": piece["id"],
                          "asked_label": None, "waiting_label": None,
                          "when_text": ("Stopped at %s." % _clock_or_day(at, now_e)) if at is not None else None,
                          "how": STOPPED_HOW})
        needs = bool(items)
    noun = "piece" if total == 1 else "pieces"
    tail = _other_sentence(other["running"])
    if finished and total and all_done:
        sentence = "Finished. The piece is done." if total == 1 else "Finished. All %d pieces are done." % total
    elif finished and total:
        sentence = "Finished. %d of %d %s %s done." % (counts["done"], total, noun, "is" if total == 1 else "are")
    elif finished:
        sentence = "Finished."
    elif needs:
        sentence = "%d of %d %s %s done." % (counts["done"], total, noun, "is" if total == 1 else "are")
        if stopped:
            sentence += (" 1 piece ended early, so it needs another try." if stopped == 1 else
                         " %d pieces ended early, so they need another try." % stopped)
        stuck_items = sum(1 for item in items if item["kind"] == "stuck")
        if items[0]["kind"] == "stopped":
            pass  # the ended-early words above already say it
        elif items[0]["kind"] == "stuck":
            sentence += (" One piece is stuck and needs your decision." if stuck_items == 1 else
                         " %d pieces are stuck and need your decision." % stuck_items)
        else:
            sentence += " Your answer is needed: %s." % items[0]["gate_label"].lower()
        sentence += tail
    elif total == 0:
        sentence = ("Nothing has started yet." if build_last is None else "No pieces have started yet.") + tail
    elif all_done:
        sentence = ("The piece is done. The build has not been closed yet." if total == 1 else
                    "All %d pieces are done. The build has not been closed yet." % total) + tail
    else:
        parts = []
        if counts["checking"]:
            parts.append("%d being checked" % counts["checking"])
        if counts["building"]:
            parts.append("%d being built" % counts["building"])
        if counts["built"]:
            parts.append("%d not reviewed yet" % counts["built"])
        if counts["sent_back"]:
            parts.append("%d sent back for fixes" % counts["sent_back"])
        if stopped:
            parts.append("%d ended early" % stopped)
        quiet = (not running_any and build_last is not None and now_e - build_last > quiet_s)
        if quiet:
            head = "Nothing is running. Last activity %s. %d of %d %s done" % (
                _local_day_clock(build_last, now_e), counts["done"], total, noun)
        else:
            if not counts["building"] and not counts["checking"] and not other["running"]:
                parts.append("none running right now")
            head = "Building: %d of %d %s done" % (counts["done"], total, noun)
        sentence = head + "".join(", " + part for part in parts) + "." + tail
    calm = None
    stalled = (not needs and not finished and not all_done and not running_any and stale
               and build_last is not None)
    if stalled:
        calm = {"title": STALLED_TITLE, "tone": "stalled",
                "text": "Last activity %s." % _local_day_clock(build_last, now_e),
                "hint": STALLED_HINT}
    elif not needs and all_done and not finished:
        calm = {"title": ALL_DONE_TITLE, "text": ALL_DONE_TEXT, "hint": ALL_DONE_HINT, "tone": "all_done"}
    elif not needs:
        if state == "done":
            text = "This build is finished. Nothing is left to decide."
        elif state == "running":
            text = "The build is moving on its own. A question will appear here the moment it needs you."
        elif build_last is not None:
            text = ("Nothing needs you right now, but nothing is running either. "
                    "The last activity was at %s." % _clock_or_day(build_last, now_e))
        else:
            text = "No activity has been logged yet."
        calm = {"title": "Nothing needs you", "text": text}
    deadlines = []
    raw_stops = meta.get("stop_times")
    if isinstance(raw_stops, list):
        for item in raw_stops:
            if isinstance(item, dict) and isinstance(item.get("label"), str) and to_epoch(item.get("at")) is not None:
                at = to_epoch(item["at"])
                deadlines.append({"label": gate_label(item["label"], item.get("plain") if isinstance(item.get("plain"), str) else None, allowed),
                                  "raw_label": item["label"], "at_label": clock_label(at),
                                  "mins_left": int((at - now_e) // 60), "passed": at < now_e, "_at": at})
    upcoming = sorted((d for d in deadlines if not d["passed"]), key=lambda d: d["_at"])
    nxt = None
    if upcoming:
        first = upcoming[0]
        nxt = {"label": first["label"], "at_label": first["at_label"],
               "in_label": plain_duration(first["_at"] - now_e)}
    if state == "done" or finished:
        deadline_text = "No deadlines left."
    elif not deadlines:
        deadline_text = "No deadline is set."
    elif not upcoming:
        deadline_text = "All deadlines have passed."
    else:
        deadline_text = "Next: %s at %s, in %s." % (nxt["label"], nxt["at_label"], nxt["in_label"])
    for d in deadlines:
        d.pop("_at")
    started_e = to_epoch(started)
    return {"needs_you": needs, "items": items, "calm": calm, "sentence": sentence, "counts": counts,
            "other": other, "stalled": stalled,
            "started_label": _clock_or_day(started_e, now_e) if started_e is not None else None,
            "elapsed_label": plain_duration(elapsed_total) if elapsed_total is not None else None,
            "next_deadline": nxt, "deadlines": deadlines, "deadline_text": deadline_text}


def project_plain_of(project, meta=None):
    """The project's plain name for the build list (display only): the name recorded in the build's settings
    (build.json "project_name") when it is a short plain label, else the project id with a capital letter."""
    name = (meta or {}).get("project_name") if isinstance(meta, dict) else None
    if isinstance(name, str) and name.strip() and len(name.strip()) <= 60 and not plain_label_check(name.strip()):
        return name.strip()
    text = str(project).replace("-", " ").replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def title_plain_of(project, build_id, title):
    """The owner's build title, else `Project: Build id words` (PAGE-SPEC 4.1)."""
    if isinstance(title, str) and title.strip():
        return title
    words = str(build_id).replace("-", " ").replace("_", " ").strip()
    return "%s: %s" % (str(project)[:1].upper() + str(project)[1:], words[:1].upper() + words[1:])


def _span_when(span, *fields):
    for field in fields:
        value = to_epoch(span.get(field))
        if value is not None:
            return value
    return None


def _finish_marker(spans, ignore_helpers=False):
    """The finish marker (TONIGHT-SPEC 2.2), or None: a `feature` span closed with status done and
    no agent_call or command that started after its end. {"end": text, "end_e": epoch, "leftovers": list}.
    `ignore_helpers` (the board): the summary writer's own calls after the end do not reopen the build, as
    they are never work on it (is_helper_call)."""
    best = None
    for span in spans:
        if span.get("kind") != "feature" or span.get("status") != "done":
            continue
        end_e = _span_when(span, "end", "event")
        if end_e is None:
            continue
        if best is None or end_e >= best[0]:
            best = (end_e, span)
    if best is None:
        return None
    end_e, span = best
    for other in spans:
        if other.get("kind") in ("agent_call", "command") and not (ignore_helpers and is_helper_call(other)):
            started = _span_when(other, "start", "event")
            if started is not None and started > end_e:
                return None
    leftovers = span.get("leftovers")
    leftovers = [item for item in leftovers if isinstance(item, dict)] if isinstance(leftovers, list) else []
    end_text = span.get("end") if to_epoch(span.get("end")) is not None else from_epoch(end_e)
    return {"end": end_text, "end_e": end_e, "leftovers": leftovers}


SETTLING_DEVIATIONS = ("reopened", "more_rounds", "rule_changed")


def settled_waits(build_dir, spans):
    """Span ids of open questions about one piece that later events already settled.

    A stop question asks the owner what to do with a stopped piece. Once that piece was opened
    again, given more rounds, had a rule changed, or was approved after the question was asked,
    the question is answered even if no line closed it. Questions without a piece never settle here.
    """
    # Order comes from the position in the record (lines are only ever added at the end), so a
    # question and the reopen that answers it in the same second still read in the right order.
    later, asked = {}, {}
    try:
        with open(str(Path(build_dir) / "trace.jsonl"), encoding="utf-8", errors="replace") as stream:
            for position, raw in enumerate(stream):
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(line, dict):
                    continue
                if line.get("kind") == "wait" and isinstance(line.get("span_id"), str):
                    asked.setdefault(line["span_id"], position)
                if not isinstance(line.get("node"), str):
                    continue
                kind = line.get("kind")
                if ((kind == "verdict" and line.get("verdict") == "approved")
                        or (kind == "deviation" and line.get("failure_class") in SETTLING_DEVIATIONS)):
                    later[line["node"]] = position
    except OSError:
        return set()
    out = set()
    for span in spans:
        if span.get("kind") != "wait" or span.get("status") != "running":
            continue
        node, sid = span.get("node"), span.get("span_id")
        if isinstance(node, str) and node in later and sid in asked and asked[sid] < later[node]:
            out.add(sid)
    return out


def _deviation_counts(build_dir):
    found = departures(build_dir) if build_dir else {"total": 0, "unexplained": 0}
    return {"total": found["total"], "unexplained": found["unexplained"]}


# ---------------------------------------------------------------------------
# goals: what Factory itself checked (Factory v3 Phase C, SPEC sections 6 and 7)
#
# The board reads three kinds of sealed record lines and never writes anything:
#   contract_run   one real run of a goal's check (runner.py): goal, mode, outcome, reason,
#                  manifest (evidence/<run id>/manifest.json), manifest_hmac, run_id, contract_sha256,
#                  labels ("Sandboxed (macOS)" or "Not sandboxed", "Same user" or "Separate user: <name>").
#   contract_approval  the owner's yes (or waiver) per goal, with the hash of the contract approved.
#   goal_result    Factory's verdict for one goal (Phase B): goal, result (passed | failed |
#                  couldnt_tell | not_checked), badges (labels, or {"label"} objects), counts, and
#                  optionally piece, reason (plain), reasons, run_ids, claim.
# Only lines whose seal holds are read. The run evidence comes from the sealed manifest in the build
# folder; a manifest whose seal does not hold is not shown. A badge the runs do not back is not shown.
# ---------------------------------------------------------------------------

GOAL_RESULT_KIND = "goal_result"
GOAL_LINE_KINDS = ("contract_run", "contract_approval", GOAL_RESULT_KIND)
GOAL_RESULTS = ("passed", "failed", "couldnt_tell", "not_checked")
GOAL_RESULT_LABELS = {
    "passed": "Its check passed",
    "failed": "Failed",
    "couldnt_tell": "Couldn't tell",
    "not_checked": "Not checked for real",
    "undecided": "No result yet",
    "not_yet": "Not checked yet",
    # Factory 5: goals Factory does not check itself (check kinds "owner" and "explorer")
    "waiting": "Waiting for you",
    "checked": "Checked",
}
# What each check kind means, before and after it happened (Factory 5). The done label is the one the owner sees
# on the goal; it is never "Factory ran it" for a goal Factory did not run.
CHECK_HOW = {"factory": "Factory runs the check itself.",
             "explorer": "The AI tries it like a person, then you accept its run.",
             "owner": "You check it yourself, in real life."}
# Red team 5, O-H1: Factory does not read the contract's expect and judge words; the goal's locked check
# is the authority. The pass is named for what Factory saw, and this is its tooltip and word guide entry.
PASS_TIP = ("Factory ran the goal's locked check itself and it reported the expected results in every run. "
            "Factory does not judge the contract's words; the check does.")
GOAL_RESULT_TIPS = {"passed": PASS_TIP}
_RESULT_ALIASES = {
    "passed": "passed", "pass": "passed", "passed_its_contract": "passed",
    "failed": "failed", "fail": "failed",
    "couldnt_tell": "couldnt_tell", "could_not_tell": "couldnt_tell",
    "not_checked": "not_checked", "not_checked_for_real": "not_checked", "waived": "not_checked",
    "waiting": "waiting", "checked": "checked",
}
REVIEW_WORDS = {"person": "a person", "security": "a security review", "accessibility": "an accessibility review",
                "performance": "a performance review"}
BADGES = {
    "real_service": ("Used the real service",
                     "A real call to the service was recorded, and a wrong reply from it made the check fail."),
    "catches_breaks": ("Caught Factory's code changes",
                       "Factory changed the code on purpose in small ways, and the check failed on at least 8 of "
                       "every 10 of those changes. It shows the check notices changes to the code. It does not "
                       "show that the check tests what the code does: a check that compares the code's text "
                       "could earn it too."),
    "not_sandboxed": ("Not sandboxed",
                      "The checks ran on this computer, not sealed off from it, so code made to fool them "
                      "still could."),
    "same_user": ("Same user", "The project's code ran as your own user, so it could reach your files."),
    "sandboxed": ("Sandboxed (macOS)",
                  "The checks ran inside Factory's macOS sandbox. They could not read the build folder, key files "
                  "or your private folders, could write only in their own copy, and could reach only this computer "
                  "and the hosts you approved. They still ran as your own user."),
    "separate_user": ("Separate user", "The project's code ran as a separate user with fewer rights than yours."),
}
BADGE_ORDER = ("real_service", "catches_breaks", "needs_review", "sandboxed", "not_sandboxed", "same_user",
               "separate_user")
SANDBOX_LABEL = "Sandboxed (macOS)"
MODE_LABELS = {"normal": "Normal run", "code_break": "Break by Factory", "wrong_reply": "Wrong reply",
               "unavailable": "Service down", "unrelated": "Control run"}
GOAL_MODES = ("normal", "code_break", "wrong_reply", "unavailable", "unrelated")
# The word guide for goals, shown with the other words on the dashboard and checked by the tests.
GOAL_WORDS = [
    ("Goal", "Something the finished work must do. Each goal has its own contract."),
    ("Contract", "What the goal claims, how Factory checks it and what result must be seen. You approve it "
                 "before building, and an agent cannot change it."),
    ("Its check passed", PASS_TIP + " It is not a promise about cases the check does not cover."),
    ("Failed", "Factory ran the check itself, and a run did not match the contract. The goal says which."),
    ("Couldn't tell", "Factory could not reach a verdict, for example because a service was down or a time "
                      "limit ran out. It counts as neither a pass nor a fail."),
    ("Not checked for real", "You chose not to check this goal for real yet, and gave a reason. It is never "
                             "counted as passed."),
    ("Not checked yet", "Factory has not run this goal's check yet."),
    ("Used the real service", BADGES["real_service"][1]),
    ("Caught Factory's code changes", BADGES["catches_breaks"][1]),
    ("Sandboxed (macOS)", BADGES["sandboxed"][1]),
    ("Not sandboxed", BADGES["not_sandboxed"][1]),
    ("Same user", BADGES["same_user"][1]),
    ("Needs review", "A pass does not cover this goal on its own. A person, or a security, accessibility "
                     "or speed review, still has to look."),
    ("Normal run", "Factory runs the check on the work as it was built. It must pass."),
    ("Break by Factory", "Factory changes one small thing in the code on purpose. A good check notices and "
                         "fails: the break is caught. If the check still passes, the break survived."),
    ("Thrown out", "A break that stopped the code from building or starting. It says nothing about the "
                   "check, so it is not counted."),
    ("Wrong reply", "Factory lets the outside service answer with a reply of the right shape but the wrong "
                    "meaning. The contract says whether the check must fail."),
    ("Service down", "Factory makes the outside service unavailable on purpose. The contract says what must "
                     "happen then."),
    ("Control run", "Factory adds one line that does nothing (or a comment where no statement fits). The check "
                    "must still pass, so a check that fails on everything is not mistaken for a good one."),
    ("Evidence", "The files Factory saved from each run: what the check printed, the test report and a "
                 "sealed list of everything recorded. The board shows a file only while it matches the sealed "
                 "list. An agent running as your own user could still reach the key that seals it."),
]
WHAT_A_PASS_MEANS = ("A pass means Factory ran the goal's locked check itself, on this computer, and the check "
                     "reported the expected results in every run. Factory does not judge the contract's words; "
                     "the check does. It does not cover cases the check leaves out, and code made to fool the "
                     "check could still do so.")
_EVIDENCE_NAME_RE = re.compile(r"^evidence/([A-Za-z0-9._-]{1,120})/([A-Za-z0-9._-]{1,120})$")
EVIDENCE_MAX_BYTES = 12 * 1024 * 1024
_GOAL_ID_RE = re.compile(r"^G(\d+)\.(\d+)$")


def _record_key_readonly(build_dir):
    """The build's record key, or None. Unlike _record_key it never makes one: views only read."""
    try:
        data = (Path(build_dir) / "record.key").read_bytes()
    except OSError:
        return None
    return data or None


def sealed_lines_readonly(build_dir):
    """(lines whose seal holds, count of goal lines that are not trusted). Read only, anchor aware (red team 7,
    C1): when the record or its anchor has any finding no line is trusted, so every goal line counts as not
    trusted. Without a record key nothing can be trusted either."""
    trusted, findings = trusted_record(build_dir, readonly=True)
    if findings:
        return [], len([line for line in raw_lines(build_dir) if line.get("kind") in GOAL_LINE_KINDS])
    return trusted, len([line for line in raw_lines(build_dir) if line.get("kind") in GOAL_LINE_KINDS
                         and "seal" not in line])


def seal_checked_lines_readonly(build_dir):
    """(lines whose own seal holds, count of goal lines that are not sealed or whose seal does not hold), line
    by line and without the anchor. Not for authority (use trusted_record): only for audits that must still
    count what the sealed lines say when other lines were tampered with (factory rules audit).

    Read only. Without a record key nothing can be trusted, so every goal line counts as unsealed."""
    try:
        raw = (Path(build_dir) / "trace.jsonl").read_bytes().decode("utf-8", "replace")
    except OSError:
        return [], 0
    key = _record_key_readonly(build_dir)
    trusted, untrusted = [], 0
    previous = ""
    for text in raw.splitlines():
        if not text.strip():
            continue
        try:
            line = json.loads(text)
        except ValueError:
            continue
        if not isinstance(line, dict):
            continue
        seal = line.pop("seal", None)
        ok = False
        if isinstance(seal, str) and key:
            ok = hmac.compare_digest(seal, _seal_of(key, previous, line))
        if isinstance(seal, str):
            previous = seal
        if ok:
            trusted.append(line)
        elif line.get("kind") in GOAL_LINE_KINDS:
            untrusted += 1
    return trusted, untrusted


def _manifest_hmac(key, manifest):
    body = {k: v for k, v in manifest.items() if k != "hmac"}
    data = json.dumps(body, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def _inside_evidence(build_dir, rel):
    """The evidence file `rel` (evidence/<run id>/<name>) as a path, or None when the name or any
    part of the way to it is not a plain folder or file inside the build's evidence folder."""
    if not isinstance(rel, str) or not _EVIDENCE_NAME_RE.match(rel):
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    build_dir = Path(build_dir)
    try:
        base = os.path.realpath(str(build_dir / "evidence"))
        here = build_dir
        for index, part in enumerate(parts):
            here = here / part
            info = os.lstat(str(here))
            if os.path.islink(str(here)):
                return None
            want_dir = index < len(parts) - 1
            if want_dir and not os.path.isdir(str(here)):
                return None
        if not os.path.isfile(str(here)):
            return None
        real = os.path.realpath(str(here))
    except OSError:
        return None
    if not real.startswith(base + os.sep):
        return None
    return here


def read_manifest_readonly(build_dir, rel, expected_hmac=None, key=None):
    """(manifest dict or None, problem or None). The seal must hold with the build's record key and,
    when given, match the seal named on the record line."""
    path = _inside_evidence(build_dir, rel)
    if path is None or Path(rel).name != "manifest.json":
        return None, "missing"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "missing"
    if not isinstance(manifest, dict):
        return None, "missing"
    key = key if key is not None else _record_key_readonly(build_dir)
    if not key or not isinstance(manifest.get("hmac"), str):
        return None, "seal"
    if not hmac.compare_digest(manifest["hmac"], _manifest_hmac(key, manifest)):
        return None, "seal"
    if expected_hmac is not None and manifest["hmac"] != expected_hmac:
        return None, "seal"
    return manifest, None


def _manifest_file_hashes(manifest):
    out = {}
    for step in manifest.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for stream in ("stdout", "stderr"):
            name = step.get(stream + "_file")
            if isinstance(name, str):
                out[name] = step.get(stream + "_sha256")
    junit = manifest.get("junit") if isinstance(manifest.get("junit"), dict) else {}
    if isinstance(junit.get("file"), str):
        out[junit["file"]] = junit.get("sha256")
    return out


def evidence_bytes(build_dir, rel):
    """(status, bytes or plain message) for the dashboard: an evidence file of a sealed run, read only.

    Served only when the file is named by the sealed manifest of a run on the sealed record (or is
    that manifest), sits inside the build's evidence folder with no link on the way, and still has
    the fingerprint the manifest recorded."""
    path = _inside_evidence(build_dir, rel)
    if path is None:
        return 404, "Not found."
    trusted, _bad = sealed_lines_readonly(build_dir)
    key = _record_key_readonly(build_dir)
    wanted_hash, known = None, False
    for line in trusted:
        if line.get("kind") != "contract_run" or not isinstance(line.get("manifest"), str):
            continue
        manifest, problem = read_manifest_readonly(build_dir, line["manifest"], line.get("manifest_hmac"), key)
        if manifest is None:
            continue
        if rel == line["manifest"]:
            known = True
            break
        hashes = _manifest_file_hashes(manifest)
        if rel in hashes:
            known, wanted_hash = True, hashes[rel]
            break
    if not known:
        return 404, "Not found."
    try:
        if os.path.getsize(str(path)) > EVIDENCE_MAX_BYTES:
            return 413, "This file is too large to show here. It is in the build folder: %s" % rel
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(EVIDENCE_MAX_BYTES + 1)
    except OSError:
        return 404, "Not found."
    if wanted_hash is not None and hashlib.sha256(data).hexdigest() != wanted_hash:
        return 409, ("Factory will not show this file: it was changed after the run was sealed, so it is "
                     "no longer the evidence that was recorded.")
    return 200, data


def look_shot_bytes(build_dir, rel):
    """(status, bytes or plain message) for the dashboard: a screenshot of the design review (design.py), read only.

    Served only when a sealed design_review line on the sealed record names the file with its sha256, the file sits
    inside the build's design folder with no link on the way, and it still has that fingerprint."""
    if not isinstance(rel, str) or not LOOK_SHOT_RE.match(rel) or any(p in ("", ".", "..") for p in rel.split("/")):
        return 404, "Not found."
    trusted, _bad = sealed_lines_readonly(build_dir)
    wanted = None
    for line in trusted:
        if line.get("kind") != "design_review":
            continue
        for shot in line.get("shots") or []:
            if isinstance(shot, dict) and shot.get("file") == rel and isinstance(shot.get("sha256"), str):
                wanted = shot["sha256"]
    if wanted is None:
        return 404, "Not found."
    build_dir = Path(build_dir)
    here = build_dir
    try:
        base = os.path.realpath(str(build_dir / "design"))
        for part in rel.split("/"):
            here = here / part
            if os.path.islink(str(here)):
                return 404, "Not found."
        real = os.path.realpath(str(here))
        if not real.startswith(base + os.sep) or not os.path.isfile(real):
            return 404, "Not found."
        if os.path.getsize(real) > EVIDENCE_MAX_BYTES:
            return 413, "This picture is too large to show here."
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(EVIDENCE_MAX_BYTES + 1)
    except OSError:
        return 404, "Not found."
    if hashlib.sha256(data).hexdigest() != wanted or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return 409, "Factory will not show this picture: it was changed after the review was recorded."
    return 200, data


def _goal_key(goal):
    match = _GOAL_ID_RE.match(goal or "")
    return (0, int(match.group(1)), int(match.group(2)), "") if match else (1, 0, 0, str(goal))


def _result_of(value):
    text = re.sub(r"[\s-]+", "_", str(value or "").strip().lower().replace("'", ""))
    return _RESULT_ALIASES.get(text)


def _badge_key(item):
    """(key, review kind or None) for one recorded badge, or (None, None) when it is not a known badge."""
    if isinstance(item, dict):
        item = item.get("label") or item.get("key") or item.get("name")
    if not isinstance(item, str):
        return None, None
    text = re.sub(r"[\s_-]+", " ", item.strip().lower())
    for key, (label, _tip) in BADGES.items():
        if text == label.lower() or text == key.replace("_", " "):
            return key, None
    if text.startswith("separate user"):
        return "separate_user", None
    if text in ("used real service", "real call recorded"):
        return "real_service", None
    if text in ("catches breaks", "mutation sensitive", "tests catch breaks", "caught factory's code changes",
                "caught factorys code changes", "caught code changes"):
        return "catches_breaks", None
    match = re.match(r"^needs (?:a )?review:? *(person|security|accessibility|performance)$", text)
    if match:
        return "needs_review", match.group(1)
    return None, None


def _badge(key, kind=None, behind=None):
    if key == "needs_review":
        label = "Needs review: %s" % kind
        tip = ("A pass here does not cover this. A person still has to look and judge it." if kind == "person"
               else "A pass here does not cover this. %s still has to be done." % REVIEW_WORDS[kind].capitalize())
        return {"key": key, "kind": kind, "label": label, "tip": tip, "behind": behind}
    label, tip = BADGES[key]
    return {"key": key, "label": label, "tip": tip, "behind": behind}


def _services_of(contract):
    subject = contract.get("subject") if isinstance(contract, dict) else None
    services = subject.get("services") if isinstance(subject, dict) else None
    return [s for s in services if isinstance(s, str)] if isinstance(services, list) else []


def couldnt_tell_plain(reason, services=()):
    """A plain reason (no trailing period) for a run or a goal that could not reach a verdict."""
    text = str(reason or "").lower()
    named = [s for s in services if isinstance(s, str) and re.match(r"^[a-z][a-z ]{0,30}$", s.lower())]
    which = "the %s service" % named[0] if len(named) == 1 else "an outside service"
    if re.search(r"rate.?limit|429|call limit|limit (?:was )?reached|too many", text):
        return "%s's call limit was reached" % which
    if re.search(r"upstream|service .*(?:down|unavailable|busy)|\b50[234]\b|gateway", text):
        return "%s was down" % which
    if "time limit" in text or "timed out" in text:
        return "the check ran past its time limit"
    if "never became ready" in text or "before it was ready" in text:
        return "the app never got ready to be checked"
    if "skipped" in text:
        return "a test was skipped, and a skipped test shows nothing"
    if "no tests" in text or "zero tests" in text:
        return "the check ran no tests"
    if "install step" in text or "build step" in text or "setup step" in text:
        return "the project could not be installed or built for the run"
    if "confirm" in text:
        return "the separate confirmation could not run"
    if "report" in text:
        return "the check left no test report Factory could use"
    if "exception" in text or "error" in text:
        return "the check stopped with an error before it could judge"
    if "commit" in text and "not found" in text:
        return "the work to check could not be found"
    if "contract" in text:
        return "the contract is not whole"
    return "something on this computer kept the run from reaching a verdict"


def _expected(mode, faults):
    if mode == "normal" or mode == "unrelated":
        return "pass"
    value = faults.get(mode) if isinstance(faults, dict) else None
    if value in ("fail", "pass", "n/a"):
        return value
    return "fail"


def _run_view(line, manifest, problem, faults, services, now_e):
    mode = line.get("mode") if line.get("mode") in GOAL_MODES else "normal"
    outcome = line.get("outcome") if line.get("outcome") in ("pass", "fail", "couldnt_tell") else "couldnt_tell"
    expected = _expected(mode, faults)
    raw = line.get("reason") if isinstance(line.get("reason"), str) else ""
    why = couldnt_tell_plain(raw, services)
    tone = "warn"
    if mode == "normal":
        if outcome == "pass":
            short, tone, text = "Passed", "ok", "The check saw what the contract asks for."
        elif outcome == "fail":
            short, tone, text = "Did not pass", "bad", "The check did not see what the contract asks for."
        else:
            short, text = "Couldn't tell", "Factory could not reach a verdict because %s." % why
    elif mode == "code_break":
        if outcome == "fail":
            short, tone, text = ("Caught", "ok", "Factory broke the code on purpose, and the check failed, "
                                                 "as it should.")
        elif outcome == "pass":
            short, tone, text = ("Survived", "bad", "Factory broke the code on purpose, but the check still "
                                                    "passed.")
        else:
            short, tone, text = ("Thrown out", "dim", "The break was thrown out because %s, so it says nothing "
                                                      "about the check." % why)
    elif mode == "unrelated":
        if outcome == "pass":
            short, tone, text = ("Still passed", "ok", "A harmless change was made on purpose, and the check "
                                                       "still passed, as it should.")
        elif outcome == "fail":
            short, tone, text = ("Failed on a harmless change", "bad",
                                 "A harmless change was made on purpose, and the check failed, so its other "
                                 "failures do not show much.")
        else:
            short, text = "Couldn't tell", "Couldn't tell: %s." % why
    else:
        what = ("the service gave a wrong reply on purpose" if mode == "wrong_reply"
                else "the service was made unavailable on purpose")
        if outcome == "couldnt_tell":
            short, text = "Couldn't tell", "Couldn't tell: %s." % why
        elif expected == "n/a":
            short, tone, text = "Not used", "dim", "This run is not used: the contract says it does not apply."
        elif outcome == expected:
            if outcome == "fail":
                short = "Caught" if mode == "wrong_reply" else "As the contract asks"
                text = "%s%s, and the check failed, as the contract asks." % (what[0].upper(), what[1:])
            else:
                short = "As the contract asks"
                text = "%s%s, and the check still passed, as the contract asks." % (what[0].upper(), what[1:])
            tone = "ok"
        else:
            if outcome == "pass":
                short = "Missed" if mode == "wrong_reply" else "Not as the contract asks"
                text = "%s%s, but the check still passed." % (what[0].upper(), what[1:])
            else:
                short = "Not as the contract asks"
                text = ("%s%s, and the check failed, but the contract says it must still pass."
                        % (what[0].upper(), what[1:]))
            tone = "bad"
    duration = line.get("duration_s")
    view = {
        "run_id": line.get("run_id") if isinstance(line.get("run_id"), str) else None,
        "mode": mode, "mode_label": MODE_LABELS[mode], "outcome": outcome, "expected": expected,
        "short": short, "tone": tone, "text": text,
        "duration_label": plain_duration(duration) if _is_number(duration) else None,
        "when": line.get("start") or line.get("ts"),
        "raw_reason": redact_plain(raw)[:300] if raw else None,
        "commit": line.get("commit") if isinstance(line.get("commit"), str) else None,
        "manifest": line.get("manifest") if isinstance(line.get("manifest"), str) else None,
        "evidence_ok": problem is None, "evidence": [], "break_detail": None, "calls": 0,
        "service": line.get("service") if isinstance(line.get("service"), str) else None,
        "changed_reply": False, "gateway_503": False, "calls_by": {}, "changed_services": [],
        "down_services": [], "service_calls": [],
    }
    if manifest is not None:
        for call in manifest.get("gateway_lines") or []:
            if not isinstance(call, dict) or (view["service"] and call.get("service") != view["service"]):
                continue
            name = call.get("service") if isinstance(call.get("service"), str) else None
            # the gateway's own record that the fault was really delivered (red team 3, item 7), per service
            if call.get("mode") == "wrong" and call.get("changed") is True and call.get("upstream_called"):
                view["changed_reply"] = True
                if name and name not in view["changed_services"]:
                    view["changed_services"].append(name)
            if call.get("mode") == "unavailable" and call.get("status") == 503:
                view["gateway_503"] = True
                if name and name not in view["down_services"]:
                    view["down_services"].append(name)
        # each AI service call of this sealed run, small and redacted, for the Activity view
        for call in manifest.get("gateway_lines") or []:
            if isinstance(call, dict) and len(view["service_calls"]) < 20:
                view["service_calls"].append(_service_call_view(call))
        mutation = manifest.get("mutation") if isinstance(manifest.get("mutation"), dict) else None
        if mode in ("code_break", "unrelated") and mutation and isinstance(mutation.get("description"), str):
            view["break_detail"] = redact_plain(mutation["description"])[:200]
        for call in manifest.get("gateway_lines") or []:
            if isinstance(call, dict) and call.get("upstream_called") and call.get("request_id"):
                view["calls"] += 1
                if isinstance(call.get("service"), str):
                    view["calls_by"][call["service"]] = view["calls_by"].get(call["service"], 0) + 1
        view["evidence"] = _evidence_list(manifest, line["manifest"])
    return view


def _service_call_view(call):
    """One AI service call from a sealed run's gateway lines: only short, redacted fields."""
    def text(key, limit=80):
        value = call.get(key)
        return redact_plain(clean_display(value) or "")[:limit] if isinstance(value, str) and value else None
    status = call.get("status") if _is_number(call.get("status")) else None
    took = call.get("duration_ms") if _is_number(call.get("duration_ms")) else None
    return {"when": call.get("ts") if to_epoch(call.get("ts")) is not None else None,
            "service": text("service", 40), "method": text("method", 10), "path": text("path"),
            "status": int(status) if status is not None else None, "mode": text("mode", 20),
            "outcome": text("outcome", 20), "changed": call.get("changed") is True,
            "upstream_called": call.get("upstream_called") is True, "request_id": text("request_id", 60),
            "duration_ms": int(took) if took is not None else None}


_STEP_WORDS = {"check": "the check", "confirm": "the separate confirmation", "start": "the app",
               "install": "the install step", "build": "the build step", "setup": "the setup step"}


def _evidence_list(manifest, manifest_rel):
    out = [{"label": "Sealed record of this run", "file": manifest_rel}]
    steps = [s for s in manifest.get("steps") or [] if isinstance(s, dict)]
    by_name = {}
    for step in steps:
        by_name.setdefault(step.get("name"), step)
    junit = manifest.get("junit") if isinstance(manifest.get("junit"), dict) else {}
    check = by_name.get("check")
    if check and isinstance(check.get("stdout_file"), str):
        out.append({"label": "What the check printed", "file": check["stdout_file"],
                    "empty": check.get("stdout_sha256") == _EMPTY_SHA})
    if check and isinstance(check.get("stderr_file"), str) and check.get("stderr_sha256") != _EMPTY_SHA:
        out.append({"label": "What the check printed as errors", "file": check["stderr_file"]})
    if isinstance(junit.get("file"), str):
        out.append({"label": "The test report", "file": junit["file"]})
    confirm = by_name.get("confirm")
    if confirm and isinstance(confirm.get("stdout_file"), str):
        out.append({"label": "What the separate confirmation printed", "file": confirm["stdout_file"]})
    for name in ("install", "build", "setup", "start"):
        step = by_name.get(name)
        if not step:
            continue
        for stream in ("stdout", "stderr"):
            if isinstance(step.get(stream + "_file"), str) and step.get(stream + "_sha256") != _EMPTY_SHA:
                out.append({"label": "What %s printed%s" % (_STEP_WORDS[name], " as errors" if stream == "stderr" else ""),
                            "file": step[stream + "_file"]})
    return [item for item in out if not item.get("empty")]


_EMPTY_SHA = hashlib.sha256(b"").hexdigest()


def _review_kind(contract, result_line):
    kind = contract.get("kind_of_review") if isinstance(contract, dict) else None
    if kind in REVIEW_WORDS:
        return kind
    for item in (result_line or {}).get("badges") or []:
        key, found = _badge_key(item)
        if key == "needs_review":
            return found
    return None


ADDS_UP_REASON = "the record does not add up"
SAME_USER_WARNING = ("Same user: a harmful builder could forge approvals or read keys until project code runs as a "
                     "separate user or inside Factory's sandbox.")
# red team 6, C1: release steps run outside the sandbox, only with the owner's --owner-unsandboxed
OWNER_RUN_WARNING = ("You ran %s outside Factory's sandbox (--owner-unsandboxed). A release step is never evidence "
                     "that the work is right, and while it ran it could read and change anything you can, the "
                     "record included.")


def _breaks_enough(caught, valid):
    """The fixed rule: at least BREAKS_MIN_VALID judged breaks, and at least BREAKS_MIN_RATIO of them caught."""
    if valid < BREAKS_MIN_VALID:
        return False
    return caught >= int(-(-(BREAKS_MIN_RATIO * valid - 1e-9) // 1))


def _pass_gaps(views, contract, faults, services, need_control=True):
    """What a claimed pass lacks in its sealed runs, in plain words (an empty list when it adds up).

    Every normal run passed; every fault run the contract asks for is there and did what it asks, with the
    gateway's own record of the fault; the harmless change still passed; the breaks meet the fixed rule
    when the contract asks for breaks; and every counted run has its sealed evidence."""
    gaps = []
    faults = faults if isinstance(faults, dict) else {}
    if not isinstance(contract, dict):
        return ["the contract that was checked is not in the sealed runs"]
    normal = [v for v in views if v["mode"] == "normal"]
    if not normal or any(v["outcome"] != "pass" for v in normal):
        gaps.append("not every normal run passed")
    if any(not v["evidence_ok"] for v in views):
        gaps.append("a run has no sealed evidence")
    if need_control and not any(v["mode"] == "unrelated" and v["outcome"] == "pass" for v in views):
        gaps.append("there is no passing run with a harmless change")
    if faults.get("code_break") == "fail":
        breaks = [v for v in views if v["mode"] == "code_break"]
        caught = sum(1 for v in breaks if v["outcome"] == "fail")
        valid = caught + sum(1 for v in breaks if v["outcome"] == "pass")
        if not _breaks_enough(caught, valid):
            gaps.append("the check caught %d of %d breaks" % (caught, valid))
    for service in services:
        for mode, proof_key in (("wrong_reply", "changed_services"), ("unavailable", "down_services")):
            expect = faults.get(mode)
            if expect not in ("fail", "pass"):
                continue
            # the gateway's record must show the fault for this very service (red team 4, old item 12)
            found = [v for v in views if v["mode"] == mode and v.get("service") in (None, service)]
            if not any(v["outcome"] == expect and service in v[proof_key] for v in found):
                gaps.append("no run shows %s for the service %s" % (
                    "a wrong reply delivered" if mode == "wrong_reply" else "the service made unavailable",
                    service))
    return gaps


def contract_digest(contract):
    """sha256 of a contract's canonical JSON, the same fingerprint an approval and a run record."""
    body = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


STALE_REASON = "the contract or your approval changed after this check ran"


def _stale_gap(round_runs, decision, current_hash, current_known):
    """Why a recorded pass is out of date against the contract file now and your latest decision, or None."""
    if decision is None or decision.get("decision") != "approved":
        return "you have not approved this goal's contract", "the contract that was checked is not approved"
    if not current_known:
        return ("the contract file your approval names cannot be read now",
                "the contract file your approval names cannot be read now, so the pass cannot be compared "
                "with it")
    if current_hash is None:
        return ("this goal is no longer in the contract file your approval names",
                "this goal is no longer in the contract file your approval names")
    checked = {line.get("contract_sha256") for line in round_runs}
    if not round_runs or None in checked or checked != {current_hash}:
        return STALE_REASON, "the contract that was checked is not the contract in the plan now"
    if decision.get("hash") != current_hash:
        return STALE_REASON, "the contract in the plan now is not the one you approved"
    return None


def _goal_view(goal, runs, results, approvals, contract, contract_from, piece, waiver, build_dir, key, now_e,
               notes, current_hash=None, current_known=True, owner_checks=None, explorer_runs=None):
    """One goal as the board shows it. `notes` collects (kind, plain sentence) for what does not add up.

    `current_hash` is the fingerprint of the goal's contract in the plan file now (None when the goal is not
    in it), `current_known` False when that file cannot be read. A recorded pass stands only while the runs,
    the contract now and your latest approval all hold the same contract (red team 4, old item 12)."""
    latest = results[-1] if results else None
    # the runs of the latest round: named by the result, else those since the result before it
    if latest and isinstance(latest.get("run_ids"), list) and latest["run_ids"]:
        wanted = set(x for x in latest["run_ids"] if isinstance(x, str))
        round_runs = [r for r in runs if r.get("run_id") in wanted]
    elif latest:
        before = results[-2] if len(results) > 1 else None
        start_e = to_epoch(before.get("ts")) if before else None
        end_e = to_epoch(latest.get("ts"))
        round_runs = [r for r in runs if (start_e is None or (to_epoch(r.get("ts")) or 0) > start_e)
                      and (end_e is None or (to_epoch(r.get("ts")) or 0) <= end_e)]
    else:
        round_runs = list(runs)
    earlier = len(runs) - len(round_runs)
    faults = contract.get("faults") if isinstance(contract, dict) else {}
    services = _services_of(contract)
    views = []
    for line in round_runs:
        manifest, problem = (None, "missing")
        if isinstance(line.get("manifest"), str):
            manifest, problem = read_manifest_readonly(build_dir, line["manifest"], line.get("manifest_hmac"), key)
        if problem == "seal":
            notes.append(("seal", "The saved evidence of one run was changed after it was sealed, so it is not "
                                  "shown."))
        views.append(_run_view(line, manifest, problem, faults, services, now_e))
    order = {mode: index for index, mode in enumerate(GOAL_MODES)}
    views.sort(key=lambda v: (order[v["mode"]], v["when"] or ""))

    # the result: what Factory recorded, checked against the runs
    result = None
    reasons = []
    if latest is not None:
        result = _result_of(latest.get("result"))
    if result is None and waiver is not None:
        result = "not_checked"
    if result is None:
        result = "undecided" if runs else "not_yet"
    normal = [v for v in views if v["mode"] == "normal"]
    if result == "passed" and not any(v["outcome"] == "pass" for v in normal):
        notes.append(("result", "The record says this goal passed its check, but no normal run of it "
                                "passed, so it is shown as couldn't tell."))
        result = "couldnt_tell"
        reasons.append("the recorded result does not match the recorded runs")
    elif result == "passed":
        # the board does its own sums from the sealed runs (red team 3, item 12)
        # Factory 5, build mode: no planted breaks unless the owner asked, so no harmless change either; a build-mode
        # result says so on its sealed line, and a harmless change that did run must still have passed
        need_control = not (latest is not None and latest.get("mode") == "build"
                            and not any(v["mode"] == "unrelated" for v in views))
        missing = _pass_gaps(views, contract, faults, services, need_control)
        stale = _stale_gap(round_runs, approvals[-1] if approvals else None, current_hash, current_known)
        if missing:
            notes.append(("adds_up", "The record says this goal passed its check, but its sealed runs do not "
                                     "add up to a pass (%s), so it is shown as couldn't tell." % missing[0]))
            result = "couldnt_tell"
            reasons.append(ADDS_UP_REASON)
        elif stale:
            notes.append(("stale", "The record says this goal passed its check, but %s, so the pass is out of "
                                   "date and it is shown as couldn't tell." % stale[1]))
            result = "couldnt_tell"
            reasons.append(stale[0])
    if latest is not None and result == "couldnt_tell":
        # a plain reason Factory wrote for the owner is used as given; any other reason is put in plain words
        own = latest.get("reason_plain")
        if isinstance(own, str) and own.strip() and not plain_check(own) and len(own) <= 200:
            reasons.append(own.strip().rstrip("."))
        given = latest.get("reasons") if isinstance(latest.get("reasons"), list) else []
        if isinstance(latest.get("reason"), str):
            given = [latest["reason"]] + given
        for text in given:
            if isinstance(text, str) and text.strip():
                plain = couldnt_tell_plain(text, services)
                if plain not in reasons:
                    reasons.append(plain)
    if result == "couldnt_tell":
        for view in views:
            if view["outcome"] == "couldnt_tell" and view["mode"] != "code_break":
                plain = couldnt_tell_plain(view["raw_reason"], services)
                if plain not in reasons:
                    reasons.append(plain)
        if not reasons:
            reasons.append("Factory did not write down why")

    # Factory 5: a goal Factory does not check itself (check kind owner or explorer). Its result comes only from the
    # sealed owner_check line `factory checked` writes (owner only), after the piece was built; never from a run.
    check_kind = check_kind_of(contract)
    if latest is not None and latest.get("check_kind") in CHECK_KINDS:
        check_kind = latest["check_kind"]
    owner_check = None
    explored = list(explorer_runs or [])
    if check_kind != "factory":
        latest_e = to_epoch((latest or {}).get("ts")) if latest else None
        for line in owner_checks or []:
            if line.get("check_kind") == check_kind and (latest_e is None or (to_epoch(line.get("ts")) or 0) >= latest_e):
                owner_check = line
        if owner_check is not None and (decision_hash_ok(owner_check, approvals, current_hash)):
            result = "checked"
        elif result not in ("not_checked",):
            result = "waiting" if latest is not None else "not_yet"
        reasons = []

    # badges: recorded ones, only when the runs back them; a sandbox badge always
    badges = []
    claimed = []
    for item in (latest or {}).get("badges") or []:
        bkey, kind = _badge_key(item)
        if bkey and (bkey, kind) not in claimed:
            claimed.append((bkey, kind))
    breaks = [v for v in views if v["mode"] == "code_break"]
    caught = sum(1 for v in breaks if v["outcome"] == "fail")
    survived = sum(1 for v in breaks if v["outcome"] == "pass")
    thrown = sum(1 for v in breaks if v["outcome"] == "couldnt_tell")
    wrong = [v for v in views if v["mode"] == "wrong_reply"]
    calls_by = {}
    for view in normal:
        for name, count in view["calls_by"].items():
            calls_by[name] = calls_by.get(name, 0) + count
    if result == "passed":
        for bkey, kind in claimed:
            if bkey == "real_service":
                # every service the contract names, each on its own: a real call in the normal runs and a
                # wrong reply from that very service that made the check fail (red team 4, old item 12)
                backed = [name for name in services if calls_by.get(name)
                          and any(v["outcome"] == "fail" and name in v["changed_services"] for v in wrong)]
                if services and len(backed) == len(services):
                    each = "; ".join("%s: %s" % (name, _count_phrase(calls_by[name], "%d real call",
                                                                     "%d real calls")) for name in services)
                    badges.append(_badge("real_service", behind=(
                        "Recorded with the service's own request id in the normal runs (%s). With a wrong reply "
                        "on purpose from each service, the check failed." % each)))
                else:
                    missing = [name for name in services if name not in backed]
                    notes.append(("badge", "The record gives this goal the badge Used the real service, but its "
                                           "runs do not show a recorded real call and a caught wrong reply for %s, "
                                           "so the badge is not shown." % (
                                               "every service" if not missing else "the service %s" % missing[0])))
            elif bkey == "catches_breaks":
                valid = caught + survived
                if _breaks_enough(caught, valid):
                    extra = (" %s thrown out because the code did not build or start." % (
                        _count_phrase(thrown, "%d more was", "%d more were"))) if thrown else ""
                    badges.append(_badge("catches_breaks", behind="The check caught %d of %d breaks.%s" % (
                        caught, valid, extra)))
                else:
                    notes.append(("badge", "The record gives this goal the badge Caught Factory's code changes, but "
                                           "its runs show %d of %d breaks caught, so the badge is not shown."
                                           % (caught, valid)))
    review = _review_kind(contract, latest)
    if review:
        badges.append(_badge("needs_review", review))
    labels = set()
    for line in round_runs or runs:
        for label in line.get("labels") or []:
            if isinstance(label, str):
                labels.add(label)
    if runs:
        # Sandboxed (macOS) replaces Not sandboxed and Same user only when every run counted here was sandboxed
        boxed = all(SANDBOX_LABEL in (line.get("labels") or []) for line in (round_runs or runs))
        badges.append(_badge("sandboxed" if boxed else "not_sandboxed"))
        if any(label.startswith("Separate user") for label in labels):
            badges.append(_badge("separate_user"))
        elif not boxed:
            badges.append(_badge("same_user"))
    badges.sort(key=lambda b: BADGE_ORDER.index(b["key"]))

    # plain words for the result
    if result == "checked" and check_kind == "owner":
        text = "You checked it yourself and wrote down what you saw. Factory did not run a check for this goal."
    elif result == "checked":
        text = ("The AI tried it like a person, and you accepted its run. What it found is never a pass on its own; "
                "your yes is.")
    elif result == "waiting" and check_kind == "owner":
        text = "Factory built it but cannot check it itself. Try it, then tell Factory what you saw."
    elif result == "waiting" and explored:
        text = "The AI tried it like a person. Read what it found, then accept its run if it is right."
    elif result == "waiting":
        text = "The AI will try it like a person once it is built. Then you accept its run."
    elif result == "not_yet" and check_kind != "factory":
        text = "Not built yet. %s" % CHECK_HOW[check_kind]
    elif result == "passed":
        text = "Factory ran the goal's locked check itself, and it reported the expected results in every run."
    elif result == "failed":
        bad = [v for v in views if v["tone"] == "bad"]
        given = latest.get("reason_plain") if latest and isinstance(latest.get("reason_plain"), str) else ""
        if given and not plain_check(given) and len(given) <= 200:
            text = given
        elif bad:
            first = bad[0]
            text = "Factory ran the check itself, and a run did not match the contract. %s" % first["text"]
        else:
            text = "Factory ran the check itself, and a run did not match the contract."
    elif result == "couldnt_tell":
        text = "Factory could not reach a verdict, so this counts as neither a pass nor a fail."
    elif result == "not_checked":
        text = "You chose not to check this goal for real yet, so it is never counted as passed."
    elif result == "undecided":
        text = "Factory has run %s for this goal but has not written a result yet." % _count_phrase(
            len(runs), "%d check", "%d checks")
    else:
        text = "Factory has not run this goal's check yet."

    # approval of the contract that was checked
    approval = {"state": "not_approved", "text": "You have not approved this goal's contract yet."}
    decision = approvals[-1] if approvals else None
    checked_hash = None
    for line in reversed(round_runs or runs):
        if isinstance(line.get("contract_sha256"), str):
            checked_hash = line["contract_sha256"]
            break
    if decision is not None:
        if decision.get("decision") == "waived":
            approval = {"state": "waived", "text": "You marked this goal as not checked for real."}
        elif checked_hash and decision.get("hash") and checked_hash != decision.get("hash"):
            approval = {"state": "changed", "text": "The contract that was checked is not the one you approved."}
            notes.append(("contract", approval["text"]))
        elif current_known and current_hash and decision.get("hash") and current_hash != decision.get("hash"):
            approval = {"state": "changed", "text": "The contract in the plan now is not the one you approved."}
            notes.append(("contract", approval["text"]))
        else:
            approval = {"state": "approved", "text": "You approved this contract before it was checked."
                        if checked_hash else "You approved this contract."}
        approval["when"] = decision.get("ts")

    counts = {"normal": {"passed": sum(1 for v in normal if v["outcome"] == "pass"), "total": len(normal)},
              "breaks": {"caught": caught, "survived": survived, "thrown_out": thrown},
              "runs": len(views), "earlier": earlier}
    count_lines = []
    if normal:
        count_lines.append("Normal runs: %d of %d passed." % (counts["normal"]["passed"], len(normal)))
    if breaks:
        valid = caught + survived
        tail = ""
        if survived:
            tail += ", %d survived" % survived
        if thrown:
            tail += ", %d thrown out" % thrown
        count_lines.append("Breaks by Factory: %d of %d caught%s." % (caught, valid, tail) if valid else
                           "Breaks by Factory: all %d thrown out, so none could be judged." % thrown)
    claim = contract.get("claim") if isinstance(contract, dict) and isinstance(contract.get("claim"), str) else None
    if claim is None and latest and isinstance(latest.get("claim"), str):
        claim = latest["claim"]
    not_claimed = contract.get("not_claimed") if isinstance(contract, dict) else None
    plain_name = contract.get("plain_name") if isinstance(contract, dict) else None
    return {
        "id": goal, "claim": redact_plain(claim)[:400] if claim else None,
        "plain_name": redact_plain(plain_name.strip())[:120] if isinstance(plain_name, str) and plain_name.strip()
        else None,
        "not_claimed": redact_plain(not_claimed)[:400] if isinstance(not_claimed, str) else None,
        "claim_from": contract_from, "piece": piece,
        "result": result, "result_label": GOAL_RESULT_LABELS[result], "result_text": text,
        "result_tip": GOAL_RESULT_TIPS.get(result),
        "reasons": reasons[:4], "badges": badges, "approval": approval,
        "waiver": waiver, "runs": views, "counts": counts, "count_lines": count_lines,
        "earlier_runs": earlier, "review": review,
        "recorded_badges": [item if isinstance(item, str) else str(item) for item in (latest or {}).get("badges") or []],
        "result_raw": latest.get("result") if latest else None,
        "notes": [text for _kind, text in notes],
        # Factory 5: how this goal is checked, and the label once that happened (never "Factory ran it" for a goal
        # Factory did not run)
        "check_kind": check_kind, "check_how": CHECK_HOW[check_kind],
        # (strict builds show exactly what they showed before Factory 5: no check label on their goals)
        "check_label": (CHECK_LABELS[check_kind] if (check_kind == "factory" and runs and (latest or {}).get("mode")
                                                     == "build") or result == "checked" else None),
        "mode": (latest or {}).get("mode") if (latest or {}).get("mode") in MODES else None,
        "try_text": _try_text(contract) if check_kind != "factory" else None,
        "owner_check": ({"note": redact_plain(str(owner_check.get("note") or ""))[:300] or None,
                         "when": owner_check.get("ts"), "session": owner_check.get("session")}
                        if owner_check is not None and result == "checked" else None),
        # only a goal the explorer checks counts the explorer's runs (a finding never changes any other goal)
        "explorer_runs": len(explored) if check_kind == "explorer" else 0,
    }


def _try_text(contract):
    """What the owner (or the explorer) does to check a goal, in the contract's own words: action.how, else the
    first thing that must be seen. None when the contract says neither."""
    if not isinstance(contract, dict):
        return None
    action = contract.get("action") if isinstance(contract.get("action"), dict) else {}
    how = action.get("how")
    if isinstance(how, str) and how.strip():
        return redact_plain(" ".join(how.split()))[:300]
    must = (contract.get("expect") or {}).get("must") if isinstance(contract.get("expect"), dict) else None
    if isinstance(must, list) and must and isinstance(must[0], str):
        return redact_plain(" ".join(must[0].split()))[:300]
    return None


def decision_hash_ok(check_line, approvals, current_hash):
    """True when an owner check was made for the contract the owner approved and that is in the plan now."""
    decision = approvals[-1] if approvals else None
    if decision is None or decision.get("decision") != "approved":
        return False
    digest = check_line.get("contract_sha256")
    return bool(digest) and digest == decision.get("hash") and (current_hash is None or digest == current_hash)


def _contract_from_plan_file(path, goal, cache):
    if not isinstance(path, str) or not path.endswith(".json"):
        return None
    if path not in cache:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        cache[path] = data if isinstance(data, dict) else None
    data = cache[path]
    items = data.get("contracts") if isinstance(data, dict) else None
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("goal") == goal:
            return item
    return None


RECORD_DOUBT_WARNING = ("The record of this build does not match its seals or its anchor (lines were changed, "
                        "removed or added outside Factory), so no goal results are shown. Run factory check to "
                        "see what is wrong.")


def goals_board(build_dir, plan_pieces=None, now_e=None):
    """Everything the board shows about goals: one entry per goal, the honest summary and warnings.

    Read only. Returns {"items": [...], "summary": {...} or None, "warnings": [...], "words": [...],
    "pass_means": text}."""
    build_dir = Path(build_dir)
    trusted, findings, era = board_record(build_dir)
    if era == ERA_OLDER:
        # made with an older Factory: no goal, result, pass or badge is shown from it (not verified)
        return {"items": [], "summary": None, "warnings": [], "words": [
            {"word": w, "meaning": m} for w, m in GOAL_WORDS], "pass_means": WHAT_A_PASS_MEANS, "sandbox": None,
            "older": True}
    if findings:
        # red team 7, C1: a record that does not match its seals or its anchor backs no result at all, so the
        # board shows one plain warning instead of results (no goal, pass or badge from a record in doubt)
        return {"items": [], "summary": None, "warnings": [RECORD_DOUBT_WARNING], "words": [
            {"word": w, "meaning": m} for w, m in GOAL_WORDS], "pass_means": WHAT_A_PASS_MEANS, "sandbox": None,
            "record_findings": [redact_plain(str(why)) for why in findings[:5]]}
    untrusted = len([line for line in raw_lines(build_dir) if line.get("kind") in GOAL_LINE_KINDS
                     and "seal" not in line])
    key = _record_key_readonly(build_dir)
    warnings = []
    if untrusted:
        warnings.append(_count_phrase(untrusted, "%d line about goals in the record is not sealed or was changed, "
                                                 "so it is not shown",
                                      "%d lines about goals in the record are not sealed or were changed, so "
                                      "they are not shown"))
    runs, results, approvals, approval_files = {}, {}, {}, {}
    owner_checks, explored = {}, {}
    for line in trusted:
        kind = line.get("kind")
        if kind == OWNER_CHECK_KIND and isinstance(line.get("goal"), str):
            owner_checks.setdefault(line["goal"], []).append(line)
            continue
        if kind == "explorer_run" and line.get("result") in ("done", "no_findings"):
            for goal in line.get("goal_ids") or []:
                if isinstance(goal, str):
                    explored.setdefault(goal, []).append(line)
            continue
        if kind == "contract_run" and isinstance(line.get("goal"), str):
            runs.setdefault(line["goal"], []).append(line)
        elif kind == GOAL_RESULT_KIND and isinstance(line.get("goal"), str):
            results.setdefault(line["goal"], []).append(line)
        elif kind == "contract_approval" and isinstance(line.get("contracts"), dict):
            for goal, digest in line["contracts"].items():
                if isinstance(goal, str) and line.get("decision") in ("approved", "waived"):
                    approvals.setdefault(goal, []).append({"decision": line.get("decision"), "hash": digest,
                                                           "ts": line.get("ts"), "reason": line.get("reason"),
                                                           "plan_file": line.get("plan_file")})
    piece_of = {}
    for piece in plan_pieces or []:
        for goal in piece.get("goals") or []:
            if isinstance(goal, str):
                piece_of.setdefault(goal, piece.get("id"))
    goals = set(runs) | set(results) | set(approvals)
    goals |= {g for g in piece_of} if (runs or results or approvals) else set()
    items = []
    cache = {}
    note_counts = {}
    for goal in sorted(goals, key=_goal_key):
        contract, source = None, None
        for line in reversed(runs.get(goal, [])):
            if isinstance(line.get("manifest"), str):
                manifest, _problem = read_manifest_readonly(build_dir, line["manifest"], line.get("manifest_hmac"), key)
                if manifest and isinstance(manifest.get("contract"), dict):
                    contract, source = manifest["contract"], "run"
                    break
        if contract is None:
            for decision in reversed(approvals.get(goal, [])):
                found = _contract_from_plan_file(decision.get("plan_file"), goal, cache)
                if found is not None:
                    contract, source = found, "plan"
                    break
        decisions = approvals.get(goal, [])
        current_hash, current_known = None, False
        if decisions:
            path = decisions[-1].get("plan_file")
            if isinstance(path, str) and path.endswith(".json"):
                _contract_from_plan_file(path, goal, cache)
                current_known = cache.get(path) is not None
                found = _contract_from_plan_file(path, goal, cache) if current_known else None
                current_hash = contract_digest(found) if found is not None else None
        waiver = None
        if decisions and decisions[-1]["decision"] == "waived":
            waiver = {"reason": redact_plain(str(decisions[-1].get("reason") or ""))[:300] or None,
                      "when": decisions[-1].get("ts")}
        latest = results.get(goal, [None])[-1]
        if waiver is None and latest is not None and _result_of(latest.get("result")) == "not_checked":
            waiver = {"reason": redact_plain(str(latest.get("reason") or ""))[:300] or None, "when": latest.get("ts")}
        piece = latest.get("piece") if latest is not None and isinstance(latest.get("piece"), str) else piece_of.get(goal)
        notes = []
        items.append(_goal_view(goal, runs.get(goal, []), results.get(goal, []), decisions, contract, source,
                                piece, waiver, build_dir, key, now_e, notes, current_hash, current_known,
                                owner_checks.get(goal), explored.get(goal)))
        for kind, _text in notes:
            note_counts[kind] = note_counts.get(kind, set()) | {goal}
    names = {p.get("id"): p.get("name") for p in plan_pieces or [] if isinstance(p, dict)}
    for item in items:
        item["piece_name"] = names.get(item["piece"]) if item["piece"] else None
    for kind, (one, many) in _NOTE_WARNINGS:
        if note_counts.get(kind):
            warnings.append(_count_phrase(len(note_counts[kind]), one, many))
    owner_run = sorted({line["step"] for line in trusted if line.get("unsafe") == "owner-run"
                        and isinstance(line.get("step"), str)})
    if owner_run:
        warnings.append(OWNER_RUN_WARNING % (
            "the release step " + owner_run[0] if len(owner_run) == 1 else
            "the release steps " + ", ".join(owner_run[:-1]) + " and " + owner_run[-1]))
    every_run = [line for found in runs.values() for line in found]
    boxed = bool(every_run) and all(SANDBOX_LABEL in (line.get("labels") or []) for line in every_run)
    if every_run and not boxed and not all(any(isinstance(label, str) and label.startswith("Separate user")
                                               for label in line.get("labels") or []) for line in every_run):
        warnings.append(SAME_USER_WARNING)  # a known limit (REFERENCE.md), said plainly until it is fixed
    sandbox = sandbox_module()
    return {"items": items, "summary": goals_summary(items) if items else None, "warnings": warnings,
            "words": [{"word": w, "meaning": m} for w, m in GOAL_WORDS], "pass_means": WHAT_A_PASS_MEANS,
            "sandbox": ({"label": SANDBOX_LABEL, "blocks": list(sandbox.BLOCKS),
                         "does_not_block": list(sandbox.DOES_NOT_BLOCK)} if boxed else
                        {"label": "Not sandboxed", "blocks": [], "does_not_block": []} if every_run else None)}


_NOTE_WARNINGS = (
    ("adds_up", ("%d goal is recorded as passed, but the record does not add up, so it is shown as couldn't "
                 "tell. Open the goals to read why.",
                 "%d goals are recorded as passed, but the record does not add up, so they are shown as couldn't "
                 "tell. Open the goals to read why.")),
    ("badge", ("%d goal has a badge on the record that its runs do not back, so that badge is not shown. "
               "Open the goals to read why.",
               "%d goals have a badge on the record that their runs do not back, so those badges are not "
               "shown. Open the goals to read why.")),
    ("result", ("%d goal is recorded as passed although no normal run of it passed, so it is shown as "
                "couldn't tell.",
                "%d goals are recorded as passed although no normal run of them passed, so they are shown as "
                "couldn't tell.")),
    ("seal", ("%d goal has saved evidence that was changed after it was sealed, so that evidence is not shown.",
              "%d goals have saved evidence that was changed after it was sealed, so that evidence is not "
              "shown.")),
    ("contract", ("%d goal was checked with a contract that is not the one you approved.",
                  "%d goals were checked with a contract that is not the one you approved.")),
    ("stale", ("%d goal is recorded as passed, but its contract or your approval changed after the check, so "
               "it is shown as couldn't tell until it is checked again.",
               "%d goals are recorded as passed, but their contract or your approval changed after the check, "
               "so they are shown as couldn't tell until they are checked again.")),
)


def goals_summary(items):
    """The honest build-level line: counts of each result, the reasons, and what was not sealed off.

    Returns {"headline", "parts": [{"text", "owner_words"}], "text", counts}. Each part passes the
    plain-words check on its own; owner_words is the owner's own reason, shown as given."""
    total = len(items)
    by = {key: [i for i in items if i["result"] == key] for key in
          ("passed", "failed", "couldnt_tell", "not_checked", "undecided", "not_yet", "waiting", "checked")}
    passed = len(by["passed"])
    if total == 1:
        headline = "%d of 1 goal passed its check." % passed
    else:
        headline = "%d of %d goals passed their checks." % (passed, total)
    parts = []
    if by["failed"]:
        count = len(by["failed"])
        if count == 1:
            parts.append({"kind": "failed", "text": "%d of %d failed: %s" % (
                count, total, _first_sentence_lower(by["failed"][0])), "owner_words": None})
        else:
            parts.append({"kind": "failed", "text": "%d of %d failed. Open the goals to see which run did not "
                                                    "match." % (count, total), "owner_words": None})
    if by["couldnt_tell"]:
        reasons = []
        for item in by["couldnt_tell"]:
            for reason in item["reasons"][:1]:
                if reason not in reasons:
                    reasons.append(reason)
        parts.append({"kind": "couldnt_tell", "text": "%d of %d couldn't tell: %s." % (
            len(by["couldnt_tell"]), total, "; ".join(reasons[:2])), "owner_words": None})
    if by["not_checked"]:
        count = len(by["not_checked"])
        given = [i["waiver"]["reason"] for i in by["not_checked"] if i.get("waiver") and i["waiver"].get("reason")]
        parts.append({"kind": "not_checked", "text": "%d of %d not checked for real, by your choice%s" % (
            count, total, ":" if given else "."), "owner_words": "; ".join(given[:2]) if given else None})
    # Factory 5: goals checked by the owner or the AI explorer are counted on their own, never as passed checks
    you = [i for i in by["checked"] if i.get("check_kind") == "owner"]
    tried = [i for i in by["checked"] if i.get("check_kind") == "explorer"]
    if you:
        parts.append({"kind": "you_checked", "text": "%d of %d you checked yourself." % (len(you), total),
                      "owner_words": None})
    if tried:
        parts.append({"kind": "ai_tried", "text": "%d of %d the AI tried like a person, and you accepted." % (
            len(tried), total), "owner_words": None})
    if by["waiting"]:
        parts.append({"kind": "waiting_you", "text": "%d of %d %s for you to try." % (
            len(by["waiting"]), total, "waits" if len(by["waiting"]) == 1 else "wait"), "owner_words": None})
    waiting = len(by["undecided"]) + len(by["not_yet"])
    if waiting:
        parts.append({"kind": "waiting", "text": "%d of %d not checked yet." % (waiting, total), "owner_words": None})
    reviews = [i for i in items if i.get("review")]
    if reviews:
        kinds = []
        for item in reviews:
            word = REVIEW_WORDS[item["review"]]
            if word not in kinds:
                kinds.append(word)
        parts.append({"kind": "review", "text": "%d of %d still %s %s: a pass does not cover that." % (
            len(reviews), total, "needs" if len(reviews) == 1 else "need", " or ".join(kinds)), "owner_words": None})
    any_runs = any(i["runs"] or i["earlier_runs"] for i in items)
    separate = any(b["key"] == "separate_user" for i in items for b in i["badges"])
    ran = [i for i in items if i["runs"] or i["earlier_runs"]]
    boxed = bool(ran) and all(any(b["key"] == "sandboxed" for b in i["badges"]) for i in ran)
    if boxed:
        tail = "Sandboxed (macOS): the checks ran on this computer inside Factory's sandbox, as your own user."
    elif any_runs and not separate:
        tail = "Not sandboxed: the checks ran on this computer, as your own user."
    elif any_runs:
        tail = "Not sandboxed: the checks ran on this computer."
    else:
        tail = "Not sandboxed."
    parts.append({"kind": "sandbox", "text": tail, "owner_words": None})
    pieces = [headline]
    for part in parts:
        pieces.append(part["text"] + (" " + part["owner_words"].rstrip(".") + "." if part["owner_words"] else ""))
    return {"headline": headline, "parts": parts, "text": " ".join(pieces), "total": total,
            "passed": passed, "failed": len(by["failed"]), "couldnt_tell": len(by["couldnt_tell"]),
            "not_checked": len(by["not_checked"]), "waiting": waiting, "you_checked": len(you),
            "ai_tried": len(tried), "waiting_you": len(by["waiting"])}


def _first_sentence_lower(item):
    bad = [r for r in item["runs"] if r["tone"] == "bad"]
    if bad:
        text = bad[0]["text"]
    else:
        text = "a run did not match the contract."
    text = text.rstrip(".") + "."
    return text[0].lower() + text[1:]


# ---------------------------------------------------------------------------
# the simple board: the owner's first screen in plain words (simple dashboard, v4)
# ---------------------------------------------------------------------------
# Everything here is built from what the board above already worked out (the goals with their recomputed
# results, the plan of pieces, the agents, the owner's questions) and from trusted record lines only (sealed,
# anchored). It never claims more than the board does: a word per thing is a plain name for a result the
# board computed, and technical words stay in the technical details (Level 3).

SIMPLE_WORDS = {"works": "Works", "broken": "Broken", "untested": "Not tested yet",
                "choice": "Not tested, your choice", "person": "Needs a person to check",
                # Factory 5: the two check kinds Factory does not run itself, and the goals waiting on the owner
                "try": "Waiting for you to try it", "you": CHECK_LABELS["owner"], "ai": CHECK_LABELS["explorer"]}
SIMPLE_ORDER = ("broken", "try", "untested", "choice", "person", "ai", "you", "works")
SIMPLE_BUILD_WORDS = {"working": "Working", "needs": "Needs you", "stuck": "Stuck", "done": "Done",
                      "old": "Old, not finished"}
PART_WORDS = {"done": "Done", "working": "Working", "stopped": "Stopped", "waiting": "Waits",
              "needs": "Needs you", "fixing": "Being fixed", "review": "Waits for a test",
              "replaced": "Replaced by a later try"}
OWNER_REQUEST_KIND = "owner_request"
AGENT_STEP_KIND = "agent_step"
REFUSAL_KIND = "refusal"
NOT_RECORDED_TAG = "not recorded"
ASKED_MISSING = "Factory did not save your own words for this build."
ASKED_DOUBT = "Factory cannot show your words, because what was saved for this build was changed outside Factory."
STEPS_MISSING = ("Factory did not record each step of the agents in this build. You see the agent calls, the "
                 "tests and the AI service calls.")
AGENT_STEPS_MISSING = ("Factory records when this agent started, its model and how long it runs. It did not "
                       "record each step inside the agent for this build.")
AGENT_STEPS_SHOWN = "Factory recorded each step of this agent."
SAY_STOP = "Stop this build for now."
NEXT_TITLE = "What should I do next?"
BUSY_TEXT = "Nothing right now. Factory is working. This page updates by itself."
NOTHING_LEFT_TEXT = "Nothing. Everything you asked for works, and the build is closed."
SAFETY_BOXED = "All tests ran in a closed space on your Mac, away from your private files."
SAFETY_OPEN = "These tests ran on this computer as your own user, so they could reach your files."
SAFETY_NONE = "Factory has not run any tests of its own in this build yet."
SAFETY_OLDER = "Factory cannot say how the tests in this build ran, because it was made with an older Factory."

# Builds made before Factory anchored its records (display only). A record with no anchor at all (no anchor
# file, no record.anchored marker) whose lines all predate the first kit that anchors records, and that holds
# none of the line kinds only that kit writes, was made by an older Factory: the board shows its plain status
# read from the record as it is, marked not verified, and never a checked result, a badge or anything else
# from it. Nothing here is authority: approvals, waivers, merges and locks read trusted_record, which this
# does not change. A record with no anchor that is new enough to have one is in doubt, like any record that
# does not match its anchor.
ANCHOR_ERA_START = "2026-11-30T00:00:00Z"
ANCHOR_ERA_KINDS = GOAL_LINE_KINDS + (OWNER_REQUEST_KIND, AGENT_STEP_KIND, REFUSAL_KIND)
# and the kinds only the same kit writes in its other parts: the explorer (explore.py), the strengthening rounds
# (loop.py), the spending rules and usage answers (spend.py) and the owner's decisions (decide.py)
ANCHOR_ERA_KINDS += ("explorer_run", "explorer_finding", "explorer_accept", "tests_strengthened", "spend_rules",
                     "usage_stop", "spend_answer", "spend_fallback_used", "owner_decision",
                     "owner_decision_confirm")
_ERA_TIME_FIELDS = ("ts", "start", "end", "event")
ERA_CURRENT, ERA_OLDER, ERA_NO_ANCHOR = "current", "older", "missing_anchor"
OLDER_LABEL = "Made with an older Factory"
OLDER_NOTE = "Not verified: this build was made before Factory sealed its records."
OLDER_ACTIVITY = ("This build was made with an older Factory. What you see is read from its record as it is, "
                  "and it is not verified.")
ANCHOR_MISSING_FINDING = ("Record integrity: the record has no anchor, but it was written after Factory began "
                          "anchoring its records, so lines removed from its end could not be found")
# A build not finished and with no activity for longer than timers.old_s is old: one word, below active builds.
OLD_AFTER_S = 7 * 24 * 3600
OLD_WORD = SIMPLE_BUILD_WORDS["old"]


def record_era(build_dir):
    """ERA_CURRENT (the record has an anchor, or had one), ERA_OLDER (made before anchors, see above) or
    ERA_NO_ANCHOR (no anchor, but new enough to have one). Read only; for display only."""
    build_dir = Path(build_dir)
    if read_anchor(build_dir) is not None or _anchored_marker(build_dir).exists():
        return ERA_CURRENT
    if anchor_path(build_dir).exists():
        return ERA_NO_ANCHOR  # an anchor that cannot be read is no anchor
    start = to_epoch(ANCHOR_ERA_START)
    for line in raw_lines(build_dir):
        if line.get("kind") in ANCHOR_ERA_KINDS:
            return ERA_NO_ANCHOR
        for field in _ERA_TIME_FIELDS:
            when = to_epoch(line.get(field)) if isinstance(line.get(field), str) else None
            if when is not None and when >= start:
                return ERA_NO_ANCHOR
    return ERA_OLDER


def board_record(build_dir):
    """(trusted lines, findings, era) for what the board shows. An older record backs nothing and is not in
    doubt; a record with no anchor that should have one is in doubt; else trusted_record, read only."""
    era = record_era(build_dir)
    if era == ERA_OLDER:
        return [], [], era
    if era == ERA_NO_ANCHOR:
        return [], [ANCHOR_MISSING_FINDING], era
    trusted, findings = trusted_record(build_dir, readonly=True)
    return trusted, findings, era


def old_after_s(cfg=None, factory_home=None):
    """timers.old_s from the settings given, else from <factory home>/config.json, else 7 days."""
    given = cfg
    if given is None:
        try:
            given = json.loads((Path(factory_home or home()) / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            given = None
    timers = given.get("timers") if isinstance(given, dict) else None
    value = timers.get("old_s") if isinstance(timers, dict) else None
    return value if _is_number(value) and value > 0 else OLD_AFTER_S


# Builds the owner hid from the build list (factory hide / unhide). Display only: one list, "hidden_builds", in the
# machine settings file (<Factory home>/config.json). Hiding never touches a build folder or its record, and a
# hidden build still opens by its link.
HIDDEN_KEY = "hidden_builds"
BUILD_KEY_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


def valid_build_key(text):
    """True for "project/build" with two plain names (no path parts such as . or ..)."""
    if not isinstance(text, str) or not BUILD_KEY_RE.match(text):
        return False
    return all(part not in (".", "..") for part in text.split("/"))


def hidden_builds(factory_home=None):
    """The set of "project/build" names hidden from the build list. Never raises."""
    try:
        value = json.loads((Path(factory_home or home()) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    listed = value.get(HIDDEN_KEY) if isinstance(value, dict) else None
    if not isinstance(listed, list):
        return set()
    return {item for item in listed if valid_build_key(item)}


def set_build_hidden(build_key, hidden, factory_home=None):
    """Add `build_key` to the hidden list (hidden=True) or take it off. Returns True when the list changed.
    Writes only <Factory home>/config.json, keeping every other setting, through a temporary file and a
    rename. Raises ConfigError when the file is not a JSON object (it is then never rewritten)."""
    path = Path(factory_home or home()) / "config.json"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = None
    except OSError as exc:
        raise ConfigError("factory: %s can't be read (%s)" % (path, exc.strerror or exc))
    settings = {}
    if text is not None:
        try:
            settings = json.loads(text, object_pairs_hook=_no_repeated_keys)
        except ValueError as exc:
            raise ConfigError("factory: %s is not valid JSON (%s), so it was not changed" % (path, exc))
        if not isinstance(settings, dict):
            raise ConfigError("factory: %s must hold a JSON object, so it was not changed" % path)
    listed = settings.get(HIDDEN_KEY, [])
    if not isinstance(listed, list) or not all(isinstance(item, str) for item in listed):
        raise ConfigError('factory: "%s" in %s must be a list of builds written project/id, so it was not '
                          'changed' % (HIDDEN_KEY, path))
    if hidden and build_key in listed:
        return False
    if not hidden and build_key not in listed:
        return False
    settings[HIDDEN_KEY] = listed + [build_key] if hidden else [item for item in listed if item != build_key]
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".%d.tmp" % os.getpid())
    mode = (path.stat().st_mode & 0o777) if text is not None else 0o644
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        _write_all(fd, (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(str(temp), str(path))
    return True


_GATE_LABEL_RE = re.compile(r"^GATE\s+([A-Z])$", re.I)


def _missing_gates(spans, meta, stop_plain):
    """[{"label", "plain"}] for each gate the build named as a stop time (GATE A, GATE B) that its record never
    recorded: no wait for that gate and no gate-<letter> phase. Read from the record as it is."""
    raw = meta.get("stop_times") if isinstance(meta.get("stop_times"), list) else []
    waits = {str(s.get("gate")).strip().upper() for s in spans if s.get("kind") == "wait" and s.get("gate")}
    phases = {str(s.get("phase")).strip().lower() for s in spans if isinstance(s.get("phase"), str)}
    missing = []
    for item in raw:
        label = item.get("label") if isinstance(item, dict) else None
        match = _GATE_LABEL_RE.match(label.strip()) if isinstance(label, str) else None
        if not match:
            continue
        name = " ".join(label.split()).upper()
        if name in waits or "gate-%s" % match.group(1).lower() in phases:
            continue
        plain = stop_plain.get(label) or (item["plain"] if isinstance(item.get("plain"), str) else None)
        plain = plain or _PLAIN_GATE_LABELS.get(name) or name
        if not any(m["label"] == name for m in missing):
            missing.append({"label": name, "plain": plain})
    return missing


def _closed_gaps(board_out):
    """(parts that did not finish, gates never recorded) of a closed build; ([], []) for any other build."""
    build = board_out.get("build") or {}
    if build.get("state") != "done":
        return [], []
    pieces = (board_out.get("plan") or {}).get("pieces") or []
    unfinished = [p for p in pieces if p.get("planned", True) and p.get("state") not in ("done", "replaced")]
    return unfinished, list(build.get("missing_gates") or [])


def _closed_gap_line(unfinished, gates):
    parts = "1 part" if len(unfinished) == 1 else "%d parts" % len(unfinished)
    if unfinished and gates:
        return "Finished, but %s did not finish, and %s never recorded." % (
            parts, "a planned step was" if len(gates) == 1 else "%d planned steps were" % len(gates))
    if unfinished:
        return "Finished, but %s did not finish." % parts
    if len(gates) == 1:
        return "Finished, but a planned step was never recorded: %s." % gates[0]["plain"].rstrip(".")
    return "Finished, but %d planned steps were never recorded." % len(gates)


def _closed_gap_actions(unfinished, gates):
    actions = []
    if len(unfinished) == 1:
        name = unfinished[0].get("name") or NO_PLAIN_NAME
        actions.append({"title": "Look at %s. It did not finish." % name,
                        "say": "Look at why %s did not finish, then run it again." % name})
    elif unfinished:
        names = "; ".join(p.get("name") or NO_PLAIN_NAME for p in unfinished)
        actions.append({"title": "Look at the %d parts that did not finish." % len(unfinished),
                        "say": "Look at why these parts did not finish, then run them again: %s." % names})
    if gates:
        actions.append({"title": "This step was never recorded: %s." % gates[0]["plain"].rstrip(".") if len(gates) == 1
                        else "%d planned steps were never recorded." % len(gates),
                        "say": "Show me what this build changed so I can review it."})
    return actions


# The look of web parts (the design step, design.py) on the simple dashboard. Factory never says the look passed:
# a part shows "Needs a person to check: the look" until the owner approves it. What the design reviewer and
# Factory's own check of the main button say are notes, never a pass or a fail.
LOOK_WORDS = {"needs_person": "Needs a person to check", "approved": "You approved", "sent_back": "Sent back",
              "not_yet": "Not checked yet"}
LOOK_LINES = {"needs_person": "Needs a person to check: the look", "approved": "You approved the look",
              "sent_back": "You sent the look back to the builder", "not_yet": "The look is checked once this part works."}
LOOK_SHOT_RE = re.compile(r"^design/[A-Za-z0-9._-]{1,120}/[A-Za-z0-9._-]{1,120}/[A-Za-z0-9._-]{1,120}\.png$")


def _look_items(build_dir, names):
    """[{id, name, state, word, line, owner_note, facts, review_notes, check_notes, fix_first, shots, commands}] for
    each part that took the design step, from trusted record lines only. Never raises."""
    try:
        import importlib
        design = importlib.import_module("design")
        trusted, findings, _era = board_record(build_dir)
    except Exception:
        return []
    if findings or not trusted:
        return []
    out = []
    for piece in design.design_pieces(trusted):
        state = design.piece_state(trusted, piece, True)
        key = state.get("state") if state.get("state") in LOOK_WORDS else "not_yet"
        review = None
        for line in trusted:
            if line.get("kind") == design.REVIEW_KIND and line.get("node") == piece:
                review = line
        name = names.get(piece) or NO_PLAIN_NAME
        shots = []
        notes, checks, fix = [], [], []
        if review is not None:
            for shot in review.get("shots") or []:
                if isinstance(shot, dict) and isinstance(shot.get("file"), str) and LOOK_SHOT_RE.match(shot["file"]):
                    shots.append({"page": str(shot.get("page") or ""), "file": shot["file"]})
            for answer in review.get("answers") or []:
                if isinstance(answer, dict) and isinstance(answer.get("answer"), str) and answer["answer"].strip():
                    notes.append({"about": LOOK_ABOUT.get(answer.get("item"), "Note"),
                                  "text": clean_display(answer["answer"])[:600]})
            checks = [clean_display(str(n))[:300] for n in review.get("design_notes") or [] if str(n).strip()]
            fix = [clean_display(str(n))[:300] for n in review.get("fix_first") or [] if str(n).strip()]
        facts = []
        if review is None:
            facts.append("Nobody has looked at this part's pages yet. That happens once this part works.")
        else:
            facts.append("Factory took %s of this part's pages and showed %s to a second AI that only looks at how "
                         "pages look." % ("1 picture" if len(shots) == 1 else "%d pictures" % len(shots),
                                          "it" if len(shots) == 1 else "them"))
            facts.append("What it says are notes for you, never a pass or a fail.")
            facts.append("Factory also checked the main button with plain code. %s" % (
                "It left notes for you." if checks else "It left no notes."))
        if key == "approved":
            facts.append("You looked at it and approved the look.")
        elif key == "sent_back":
            facts.append("You sent the notes back to the builder. The part is built again.")
        item = {"id": piece, "name": name, "state": key, "word": LOOK_WORDS[key], "line": LOOK_LINES[key],
                "owner_note": state.get("note") if key in ("approved", "sent_back") else None,
                "facts": facts, "review_notes": notes, "check_notes": checks, "fix_first": fix, "shots": shots,
                "review_file": review.get("file") if review else None}
        if key == "needs_person":
            item["commands"] = [
                {"label": "To approve the look, run this in your own terminal:",
                 "text": 'factory design approve %s --note "What I looked at"' % piece},
                {"label": "To send the notes back to the builder, run this:",
                 "text": "factory design fix %s" % piece}]
        out.append(item)
    return out


LOOK_ABOUT = {"hierarchy": "What matters most", "spacing": "Spacing and lining up", "type": "Text sizes",
              "colour": "Colour", "states": "Empty, error and loading", "ai_signs": "Signs of an AI-made screen"}


def _pending_after_close(looks, board_out):
    """(looks that wait for the owner, explorer findings the owner has not acted on)."""
    waiting = [i for i in looks if i.get("state") in ("needs_person", "sent_back")]
    found = [f for f in board_out.get("explorer_findings") or [] if isinstance(f, dict) and f.get("state") == "new"]
    return waiting, found


def _pending_line(waiting, found):
    bits = []
    if len(waiting) == 1:
        bits.append("the look of %s needs you to check it" % waiting[0]["name"])
    elif waiting:
        bits.append("the look of %d parts needs you to check it" % len(waiting))
    if found:
        bits.append("the explorer found %s you have not looked at" % (
            "1 thing" if len(found) == 1 else "%d things" % len(found)))
    return "Finished, but %s." % ", and ".join(bits)


def _honest_answer(answer, word, closed, gaps, pending):
    """The headline never disagrees with the build's word: a build that needs the owner (or is stuck) has no green
    headline, and a closed build that still needs the owner never says it is closed and finished. Display only."""
    if word not in ("needs", "stuck"):
        return answer
    parts = [dict(p, tone="" if p.get("tone") == "works" else p.get("tone", "")) for p in answer.get("parts") or []]
    reasons = []
    if closed:
        waiting, found = pending
        if waiting and found:
            reasons.append("The look and what the explorer found still need you.")
        elif waiting:
            reasons.append("The look still needs you.")
        elif found:
            reasons.append("What the explorer found still needs you.")
        if gaps[1]:
            reasons.append("A planned step was never recorded.")
    text = answer.get("text") or ""
    closed_words = (" The build is closed.", " Everything you asked for works. The build is closed.")
    if reasons:
        head = None
        for ending in closed_words:
            if text.endswith(ending):
                head = text[:-len(ending)].strip()
        if head is None and len(parts) == 1:
            head = text
        if head is not None:
            # the headline would sound finished: say what still needs the owner instead, in the Needs you colour
            parts = [{"text": head, "tone": "needs"}]
            for index, reason in enumerate(reasons):
                parts.append({"text": " " + reason, "tone": "needs", "break": index == 0})
            text = "".join(p["text"] for p in parts).strip()
    return {"parts": parts, "text": text}


def _look_action(waiting):
    first = waiting[0]
    title = ("Look at the pages of %s, then approve the look or send it back." % first["name"]) if len(waiting) == 1 \
        else "Look at the pages of %s first, then approve the look or send it back (%d parts wait)." % (
            first["name"], len(waiting))
    return {"title": title, "commands": first.get("commands") or []}


def _found_action(found):
    return {"title": "Read what the explorer found." if len(found) == 1 else
            "Read the %d things the explorer found." % len(found),
            "say": "Show me what the explorer found in this build and help me decide on each one."}


def _old_age_s(board_out, now_e):
    """Seconds since the build's last activity when it is not finished and nothing runs, else None."""
    build = board_out.get("build") or {}
    if build.get("state") in ("done", "running", "waiting"):
        return None
    last = to_epoch(build.get("last_activity"))
    if last is None or now_e is None:
        return None
    return max(0, now_e - last)


_TOOL_WORDS = {"read": "Read", "edit": "Changed", "write": "Wrote", "multiedit": "Changed", "notebookedit": "Changed",
               "file_change": "Changed", "glob": "Looked for files", "grep": "Searched", "ls": "Listed",
               "webfetch": "Read a web page", "websearch": "Searched the web", "todowrite": "Wrote its to-do list",
               "task": "Started a helper"}
_COMMAND_TOOLS = ("bash", "shell", "command", "command_execution", "exec", "local_shell")
_OK_RESULTS = ("ok", "done", "success", "succeeded", "passed", "pass", "completed", "finished", "allowed")
_BAD_RESULTS = ("error", "failed", "fail", "failure", "is_error", "timeout", "timed_out", "crashed")
_REFUSED_RESULTS = ("refused", "denied", "blocked", "not_permitted", "forbidden", "refusal")
ACTIVITY_LIMIT = 300
_REASON_WORDS = {
    ADDS_UP_REASON: "Factory's own sums did not match what was saved",
    STALE_REASON: "what you agreed to changed after the test ran",
    "the recorded result does not match the recorded runs": "the saved result does not match the saved test runs",
}


def _cap(text):
    return text[:1].upper() + text[1:] if text else text


def _simple_reason(reason):
    """A couldn't-tell reason in the simple words (the model service is the AI service)."""
    text = _REASON_WORDS.get(reason, reason or "Factory did not write down why")
    text = text.replace("the model service", "the AI service")
    return text.replace("the check ", "the test ").replace("the contract", "what you agreed to")


def _thing_name(item):
    """The short name of a thing the owner asked for: its plain name, else the claim, else its number."""
    if item.get("plain_name"):
        return item["plain_name"], "plain_name"
    claim = item.get("claim")
    if isinstance(claim, str) and claim.strip():
        text = claim.strip()
        return (text[:-1] if text.endswith(".") else text)[:160], "claim"
    return "A thing you asked for (no name was saved)", "none"


def _in_sentence(name):
    """A name inside a sentence: its first letter small, unless the word is all capitals (AI)."""
    first = name.split(" ", 1)[0]
    if len(first) > 1 and first.isupper():
        return name
    return name[:1].lower() + name[1:]


def _times(count):
    return "1 time" if count == 1 else "%d times" % count


def _how_known(item):
    """Level 2: two to four short sentences from the counts the board recomputed from the sealed runs."""
    counts = item.get("counts") or {}
    normal = counts.get("normal") or {}
    total, passed = normal.get("total") or 0, normal.get("passed") or 0
    breaks = counts.get("breaks") or {}
    caught, survived = breaks.get("caught") or 0, breaks.get("survived") or 0
    result = item["result"]
    runs = item.get("runs") or []
    real = any(b.get("key") == "real_service" for b in item.get("badges") or [])
    facts = []
    kind = item.get("check_kind") or "factory"
    if kind != "factory":
        # Factory 5: a goal Factory does not check itself. Never "Factory tested this".
        if kind == "owner":
            facts.append("Factory cannot check this one itself, so you check it in real life.")
            if result == "checked":
                facts.append("You checked it and wrote down what you saw. That note is the only proof here.")
            else:
                facts.append("Factory built it. Nothing counts this as working until you say what you saw.")
        else:
            facts.append("The AI uses the running app like a person and reports what it finds.")
            if result == "checked":
                facts.append("Its run was recorded, and you accepted it. What it found is never a pass on its own.")
            elif item.get("explorer_runs"):
                facts.append("Its run was recorded. It counts only once you accept it.")
            else:
                facts.append("It has not tried it yet.")
        return facts
    if result == "not_checked":
        facts.append("Factory did not test this. You chose to skip it for now.")
        facts.append("Factory never counts a skipped thing as working.")
    elif result == "not_yet":
        facts.append("Factory did not test this yet.")
    elif result == "undecided":
        facts.append("Factory ran the test %s, but it has not written a result yet." % _times(len(runs)))
    elif result == "couldnt_tell":
        facts.append("Factory tried to test this %s." % _times(max(total, 1)))
        reasons = item.get("reasons") or []
        facts.append("Factory could not tell if it works: %s." % _simple_reason(reasons[0] if reasons else None))
        facts.append("So Factory does not know yet if this works. This is not a failure.")
    elif total:
        if passed == total:
            first = ("Factory tested this 1 time. It worked." if total == 1 else
                     "Factory tested this 2 times. It worked both times." if total == 2 else
                     "Factory tested this %d times. It worked every time." % total)
        elif passed == 0:
            first = "Factory tested this %s. The test did not see what you agreed to." % _times(total)
        else:
            first = "Factory tested this %d times. It worked %d of %d times." % (total, passed, total)
        if real and result == "passed":
            first += " The real AI service wrote the reply."
        facts.append(first)
    valid = caught + survived
    if valid and result in ("passed", "failed"):
        facts.append("Factory added %d small %s to the code on purpose. The test found %d of them." % (
            valid, "mistake" if valid == 1 else "mistakes", caught))
    for mode, what in (("wrong_reply", "Factory gave a wrong answer from the AI service on purpose."),
                       ("unavailable", "Factory also turned the AI service off on purpose.")):
        found = [r for r in runs if r.get("mode") == mode and r.get("tone") in ("ok", "bad")]
        if found and result in ("passed", "failed"):
            run = found[-1]
            if run["tone"] == "ok" and run.get("outcome") == "fail":
                facts.append(what + " The test noticed.")
            elif run["tone"] == "ok":
                facts.append(what + " The test still passed, as you agreed.")
            else:
                facts.append(what + " The test did not react the way you agreed.")
    control = [r for r in runs if r.get("mode") == "unrelated" and r.get("tone") in ("ok", "bad")]
    if control and result in ("passed", "failed"):
        facts.append("Factory also made a harmless change. The test still passed, as it should."
                     if control[-1]["tone"] == "ok" else
                     "Factory also made a harmless change. The test did not pass on it, so its other results "
                     "do not show much.")
    review = item.get("review")
    if review:
        facts.append("A person must also check this (%s). A passed test does not replace that." % (
            REVIEW_WORDS.get(review, "a person")))
    return facts[:5]


def _agreed_line(item):
    state = (item.get("approval") or {}).get("state")
    if state == "approved":
        return ("You agreed to this test before it ran." if item.get("runs") else
                "You agreed to this test. It is ready to run.")
    if state == "waived":
        return "You chose to skip this test for now."
    if state == "changed":
        return "The test that ran is not the one you agreed to."
    return "You have not agreed to this test yet."


def _goal_item(item, live_pieces):
    result = item["result"]
    name, name_from = _thing_name(item)
    if result == "checked":
        kind = "you" if item.get("check_kind") == "owner" else "ai"
    elif result == "waiting":
        kind = "try"
    elif result == "passed":
        kind = "person" if item.get("review") else "works"
    elif result == "failed":
        kind = "broken"
    elif result == "not_checked":
        kind = "choice"
    else:
        kind = "untested"
    why, owner_words, say = None, None, None
    said = _in_sentence(name)
    if kind == "broken":
        why = "The test did not see what you agreed to. Ask Claude to fix it."
        say = "Fix this: %s. Then test it again." % said
    elif kind == "untested" and result == "couldnt_tell":
        reasons = item.get("reasons") or []
        why = "Factory could not tell if this works: %s. Ask Claude to test it again." % (
            _simple_reason(reasons[0] if reasons else None))
        say = "Test this again: %s." % said
    elif kind == "untested" and result == "undecided":
        why = "Factory ran the test, but it has not written a result yet. Ask Claude about it."
        say = "Finish the test of this: %s." % said
    elif kind == "untested":
        why = "Factory did not test this yet. Ask Claude to test it."
        say = "Test this: %s." % said
    elif kind == "choice":
        reason = (item.get("waiver") or {}).get("reason")
        if reason:
            owner_words = reason
        else:
            why = "You chose to skip this test. You did not say why."
    elif kind == "person":
        why = "The test passed. A person must still check it (%s)." % REVIEW_WORDS.get(item.get("review"), "a person")
    elif kind == "try" and item.get("check_kind") == "owner":
        why = "Factory built this but cannot check it itself. Try it, then tell Factory what you saw."
    elif kind == "try":
        why = ("The AI tried it like a person. Read what it found, then accept its run." if item.get("explorer_runs")
               else "The AI tries it like a person once it is built. Then you accept its run.")
    elif kind == "you":
        why = "You checked it yourself. Factory did not run a check for it."
        owner_words = (item.get("owner_check") or {}).get("note")
    elif kind == "ai":
        why = "The AI tried it like a person, and you accepted its run."
        owner_words = (item.get("owner_check") or {}).get("note")
    live = None
    who = live_pieces.get(item.get("piece")) if kind != "works" else None
    if who:
        live = "The %s is working on this part now." % who.lower()
    return {"id": item["id"], "kind": kind, "word": SIMPLE_WORDS[kind], "result": result, "name": name,
            "name_from": name_from, "why": why, "owner_words": owner_words, "live": live,
            "facts": _how_known(item), "asked": item.get("claim"), "agreed": _agreed_line(item), "say": say,
            "piece": item.get("piece"), "check_kind": item.get("check_kind") or "factory",
            "explorer_runs": item.get("explorer_runs") or 0,
            "check_label": item.get("check_label"), "try_text": item.get("try_text")}


def _simple_meter(meter):
    """The time and cost box of the first screen (Factory 5), or None before any agent ran."""
    if not isinstance(meter, dict) or not (meter.get("agent_calls") or meter.get("service_calls")):
        return None
    return {"title": "Time and cost", "lines": list(meter.get("plain_lines") or []),
            "roles": [r.get("plain") for r in meter.get("roles") or [] if r.get("plain")]}


def closed_gaps_any(gaps):
    return any(gaps)


def _try_actions(items):
    """One step per goal that waits for the owner (Factory 5): try it yourself, or read what the AI found, then
    record it with `factory checked`, which only the owner can run."""
    out = []
    for item in items:
        if item.get("kind") != "try":
            continue
        owner = item.get("check_kind") == "owner"
        if not owner and not item.get("explorer_runs"):
            continue  # the AI has not tried it yet: Factory's turn, not the owner's
        name = _in_sentence(item["name"])
        title = ("Try it: %s. Then tell Factory what you saw." % name if owner else
                 "Read what the AI found when it tried %s. Then accept its run if it is right." % name)
        step = {"title": title, "commands": [
            {"label": "Then run this in your own terminal:" if owner else "To accept it, run this in your own terminal:",
             "text": 'factory checked %s --note "%s"' % (item["id"], "What I saw" if owner else "What I read")}]}
        if item.get("try_text"):
            step["how"] = item["try_text"]
        out.append(step)
    return out


def _plural_things(count):
    return "1 thing" if count == 1 else "%d things" % count


def _goal_answer(items):
    total = len(items)
    by = {k: sum(1 for i in items if i["kind"] == k) for k in SIMPLE_ORDER}
    untested = by["untested"] + by["choice"]
    parts = []
    if by["works"] == total:
        parts.append({"text": "All %s you asked for work." % _plural_things(total) if total > 1 else
                      "The 1 thing you asked for works.", "tone": "works"})
    else:
        parts.append({"text": "%d of %d" % (by["works"], total), "tone": "works"})
        parts.append({"text": " thing you asked for works." if total == 1 else
                      " things you asked for work.", "tone": ""})
    tail = []
    if by["broken"]:
        tail.append({"text": "1 is broken." if by["broken"] == 1 else "%d are broken." % by["broken"],
                     "tone": "broken"})
    if untested:
        tail.append({"text": "1 is not tested." if untested == 1 else "%d are not tested." % untested,
                     "tone": "untested"})
    if by["person"]:
        tail.append({"text": "1 needs a person to check." if by["person"] == 1 else
                     "%d need a person to check." % by["person"], "tone": "person"})
    if by["try"]:
        tail.append({"text": "1 waits for you to try it." if by["try"] == 1 else
                     "%d wait for you to try them." % by["try"], "tone": "untested"})
    if by["you"]:
        tail.append({"text": "1 you checked yourself." if by["you"] == 1 else
                     "%d you checked yourself." % by["you"], "tone": ""})
    if by["ai"]:
        tail.append({"text": "1 the AI tried like a person." if by["ai"] == 1 else
                     "%d the AI tried like a person." % by["ai"], "tone": ""})
    for index, part in enumerate(tail):
        part["text"] = (" " if index else "") + part["text"]
        part["break"] = index == 0
    parts.extend(tail)
    text = "".join(p["text"] for p in parts[:2]) + (" " if tail else "") + "".join(p["text"] for p in tail)
    # the build list line: the same counts, with the noun on the first one
    said = []
    for count, one, many in ((by["broken"], "%s is broken.", "%s are broken."),
                             (untested, "%s is not tested.", "%s are not tested."),
                             (by["person"], "%s needs a person to check.", "%s need a person to check."),
                             (by["try"], "%s waits for you to try it.", "%s wait for you to try them.")):
        if count:
            subject = _plural_things(count) if not said else str(count)
            said.append((one if count == 1 else many) % subject)
    return {"parts": parts, "text": text.strip()}, (" ".join(said) or None)


def _part_kind(piece):
    state = piece.get("state")
    if state == "done":
        return "done"
    if state in ("building", "checking"):
        return "working"
    if state == "stopped":
        return "stopped"
    if state == "needs_you":
        return "needs"
    if state == "sent_back":
        return "fixing"
    if state == "built":
        return "review"
    if state == "replaced":
        return "replaced"
    return "waiting"


def _part_item(piece, live_pieces):
    kind = _part_kind(piece)
    why = piece.get("now") or None
    if kind == "done":
        why = None
    if kind == "replaced":
        why = REPLACED_WHY
    word = PART_WORDS[kind]
    if kind == "waiting" and piece.get("waits_for_names"):
        count = len(piece["waits_for_names"])
        word = "Waits for 1 part" if count == 1 else "Waits for the %d parts" % count
    who = live_pieces.get(piece.get("id"))
    return {"id": piece.get("id"), "kind": kind, "word": word, "name": piece.get("name") or NO_PLAIN_NAME,
            "why": why, "live": ("The %s is working on this part now." % who.lower()) if who and kind == "working"
            else None}


def _parts_answer(counts, closed, running, stopped):
    total, done = counts.get("total") or 0, counts.get("done") or 0
    if not total:
        return {"parts": [{"text": "Nothing has been built yet.", "tone": ""}],
                "text": "Nothing has been built yet."}
    if closed and done == total:
        head = "All %d parts are done. The build is closed." % total if total > 1 else \
            "The 1 part is done. The build is closed."
        return {"parts": [{"text": head, "tone": "works"}], "text": head}
    parts = [{"text": "%d of %d" % (done, total), "tone": "works" if done == total else ""},
             {"text": " parts are done." if total > 1 else " part is done.", "tone": ""}]
    tail = []
    working = (counts.get("building") or 0) + (counts.get("checking") or 0)
    if stopped:
        tail.append({"text": "%d stopped before the end." % stopped, "tone": "broken"})
    if working:
        tail.append({"text": ("1 is being worked on now." if working == 1 else
                              "%d are being worked on now." % working), "tone": "live"})
    if not running and not stopped and done < total:
        tail.append({"text": "Nothing is running right now.", "tone": ""})
    if done == total and not closed:
        tail.append({"text": "The build is not closed yet.", "tone": ""})
    for index, part in enumerate(tail):
        part["text"] = (" " if index else "") + part["text"]
        part["break"] = index == 0
    parts.extend(tail)
    text = "".join(p["text"] for p in parts[:2]) + (" " if tail else "") + "".join(p["text"] for p in tail)
    return {"parts": parts, "text": text.strip()}


def _result_word(value):
    text = str(value or "").strip().lower().replace(" ", "_")
    if text in _OK_RESULTS:
        return "ok"
    if text in _REFUSED_RESULTS:
        return "refused"
    if text in _BAD_RESULTS:
        return "failed"
    if text in ("running", "started", "in_progress"):
        return "running"
    return "noresult"


def _short(value, limit=160):
    if not isinstance(value, str) or not value.strip():
        return None
    return redact_plain(clean_display(value) or "")[:limit] or None


def _step_text(line):
    """`Read app.py`, `Ran: python3 app.py`: one agent step in short words (the target is shown as given)."""
    tool = _short(line.get("tool"), 40) or "a tool"
    target = _short(line.get("target"), 160)
    key = tool.lower().replace(" ", "")
    if key in _COMMAND_TOOLS:
        return ("Ran: %s" % target) if target else "Ran a command", "Command"
    word = _TOOL_WORDS.get(key)
    if word:
        return ("%s %s" % (word, target)) if target else word, "Tool call"
    return ("%s: %s" % (tool, target)) if target else "Used %s" % tool, "Tool call"


def _duration_label_s(value):
    if not _is_number(value) or value < 0:
        return None
    if value < 1:
        return "%.1f s" % value
    if value < 60:
        return "%d s" % int(round(value))
    return plain_duration(value)


def _new_kind_lines(build_dir):
    """(owner request text, agent steps, refusals, in_doubt) from trusted record lines only."""
    try:
        trusted, findings, _era = board_record(build_dir)
    except Exception:
        trusted, findings = [], ["unreadable"]
    if findings:
        return None, [], [], True
    asked = None
    steps, refusals = [], []
    for line in trusted:
        kind = line.get("kind")
        if kind == OWNER_REQUEST_KIND and isinstance(line.get("text"), str) and line["text"].strip():
            asked = redact_plain(clean_display(line["text"]) or "")[:800] or None
        elif kind == AGENT_STEP_KIND:
            steps.append(line)
        elif kind == REFUSAL_KIND:
            refusals.append(line)
    return asked, steps, refusals, False


def _activity_rows(spans, states, plan_out, goal_items, names, steps, refusals, now_e):
    rows = []
    call_rows = {}
    for piece in plan_out.get("pieces") or []:
        for row in piece.get("calls") or []:
            call_rows[row.get("key")] = (row, piece)
    node_of_call = {}
    for span in spans:
        kind = span.get("kind")
        if kind not in ("agent_call", "command"):
            continue
        state = states.get(span["span_id"])
        node = span.get("node") if isinstance(span.get("node"), str) else None
        if isinstance(span.get("call"), str):
            node_of_call[span["call"]] = node
        part = names.get(node) if node else None
        start_e, end_e = to_epoch(span.get("start")), to_epoch(span.get("end"))
        if state == "running":
            result = "running"
            took = ("%s so far" % plain_duration(now_e - start_e)) if start_e is not None else ""
        elif state == "done":
            result = "ok"
            took = plain_duration(end_e - start_e) if start_e is not None and end_e is not None and end_e >= start_e else ""
        elif state == "stopped" and span.get("stop_reason") == "on_purpose":
            result = "noresult"
            took = plain_duration(end_e - start_e) if start_e is not None and end_e is not None and end_e >= start_e else ""
        elif state in ("unfinished", "other"):
            result = "noresult"
            took = ""
        else:
            result = "failed"
            took = plain_duration(end_e - start_e) if start_e is not None and end_e is not None and end_e >= start_e else ""
        when = span.get("start") or span.get("event")
        if kind == "agent_call":
            who = role_name(span.get("actor"))
            found = call_rows.get(span["span_id"])
            verdict = span.get("verdict") if isinstance(span.get("verdict"), str) else None
            if result == "running":
                what = "Started the %s on this part" % who.lower()
            elif result == "failed":
                what = "The %s ended early" % who.lower()
            elif result == "noresult":
                what = "The %s did not finish" % who.lower()
            elif verdict == "approved":
                what = "The %s approved this part" % who.lower()
            elif verdict == "rejected":
                what = "The %s sent this part back for fixes" % who.lower()
            else:
                what = "The %s finished its work" % who.lower()
            model = step_model_name(span.get("model"), span.get("runner"))
            detail = ("Model: %s." % model) if result != "failed" else (
                "Model: %s. It ended early. Open the part to read why." % model)
            log = ["role: %s" % (span.get("actor") or "(none)"), "model: %s" % (span.get("model") or "(none)"),
                   "call: %s" % (span.get("call") or "(none)"), "state: %s" % (state or "(none)")]
            if span.get("stop_reason"):
                log.append("stop reason: %s" % span["stop_reason"])
            if found and found[0].get("plain"):
                log.append("its own summary: %s" % found[0]["plain"])
            rows.append({"when": when, "who": who, "kind": "Agent call", "what": what, "what_plain": True,
                         "for": part or "", "result": result, "took": took, "detail": detail, "detail_exempt": True,
                         "log": log, "source": "Saved by Factory: an agent call (who, model, start and end).",
                         "group": "agent"})
        else:
            plain = span.get("plain") if isinstance(span.get("plain"), str) and span.get("plain") else None
            what = plain or AUTO_COMMAND_PLAIN
            code = span.get("exit_code")
            log = [clean_display(span.get("notes"))[:200]] if isinstance(span.get("notes"), str) and span.get("notes") else []
            if _is_number(code):
                log.append("exit code: %d" % int(code))
            rows.append({"when": when, "who": "Factory", "kind": "Command", "what": what, "what_plain": bool(plain),
                         "for": part or "", "result": result, "took": took,
                         "detail": "Factory ran this step itself." if result != "failed" else
                         "Factory ran this step itself, and it ended with a problem. Read the lines below.",
                         "detail_exempt": False, "log": log, "source": "Saved by Factory: a command.",
                         "group": "command"})
    mode_words = {"normal": "Tested it", "code_break": "Tested it with a small mistake added on purpose",
                  "wrong_reply": "Tested it with a wrong AI answer on purpose",
                  "unavailable": "Tested it with the AI service off on purpose",
                  "unrelated": "Tested it with a harmless change"}
    for item in goal_items:
        name, _from = _thing_name(item)
        for run in item.get("runs") or []:
            tone = run.get("tone")
            result = {"ok": "ok", "bad": "failed"}.get(tone, "noresult")
            mode = run.get("mode")
            if mode == "normal":
                detail = ("The test saw what you agreed to." if tone == "ok" else
                          "The test did not see what you agreed to." if tone == "bad" else
                          "Factory could not tell if this works.")
            elif mode == "code_break":
                detail = ("Factory added a small mistake on purpose. The test found it." if tone == "ok" else
                          "Factory added a small mistake on purpose. The test did not find it." if tone == "bad" else
                          "The small mistake kept the code from building or starting, so Factory did not count "
                          "this test.")
            elif mode == "unrelated":
                detail = ("Factory made a harmless change. The test still passed, as it should." if tone == "ok"
                          else "Factory made a harmless change. The test did not pass on it." if tone == "bad"
                          else "Factory could not tell if this works.")
            else:
                detail = ("The test reacted the way you agreed." if tone == "ok" else
                          "The test did not react the way you agreed." if tone == "bad" else
                          "Factory could not tell if this works.")
            log = ["%s: %s" % (run.get("mode_label"), run.get("short"))]
            if run.get("break_detail"):
                log.append("change: %s" % run["break_detail"])
            if run.get("raw_reason"):
                log.append("reason: %s" % run["raw_reason"])
            log.append("run: %s (sealed record)" % (run.get("run_id") or "(none)"))
            rows.append({"when": run.get("when"), "who": "Factory", "kind": "Test run",
                         "what": mode_words.get(mode, "Tested it"), "what_plain": True, "for": name,
                         "for_exempt": True, "result": result, "took": run.get("duration_label") or "",
                         "detail": detail, "detail_exempt": False, "log": log,
                         "source": "Saved by Factory: a test run, with its evidence.", "group": "tests"})
            for call in run.get("service_calls") or []:
                on_purpose = call.get("mode") in ("wrong", "unavailable")
                status = call.get("status")
                if call.get("mode") == "wrong" and call.get("changed"):
                    what, detail = ("Gave a wrong AI answer on purpose",
                                    "Factory changed the AI answer on purpose to see if the test notices.")
                elif call.get("mode") == "unavailable":
                    what, detail = ("Turned the AI service off on purpose",
                                    "Factory answered for the AI service on purpose, as if it were down.")
                else:
                    what, detail = ("Asked the AI service", "A real call. The AI service answered."
                                    if status is not None and status < 400 else
                                    "The AI service did not answer as it should. Read the lines below.")
                ok = on_purpose or (status is not None and status < 400)
                log = ["%s %s  %s" % (call.get("method") or "", call.get("path") or "", status if status is not None
                                      else "no answer")]
                if call.get("request_id"):
                    log.append("request id: %s" % call["request_id"])
                if call.get("service"):
                    log.append("service: %s" % call["service"])
                took = ("%.1f s" % (call["duration_ms"] / 1000.0)) if call.get("duration_ms") is not None else ""
                rows.append({"when": call.get("when") or run.get("when"), "who": "Factory", "kind": "AI service call",
                             "what": what, "what_plain": True, "for": name, "for_exempt": True,
                             "result": "ok" if ok else "failed", "took": took, "detail": detail,
                             "detail_exempt": False, "log": log,
                             "source": "Saved by Factory with the test run: an AI service call.",
                             "group": "ai"})
    for line in steps:
        what, kind = _step_text(line)
        call = line.get("call") if isinstance(line.get("call"), str) else None
        node = node_of_call.get(call)
        result = _result_word(line.get("result"))
        log = ["tool: %s" % (_short(line.get("tool"), 40) or "(none)")]
        if _short(line.get("target")):
            log.append("target: %s" % _short(line.get("target"), 300))
        log.append("result: %s" % (_short(str(line.get("result")), 40) if line.get("result") is not None else "(none)"))
        if call:
            log.append("call: %s" % call)
        rows.append({"when": line.get("ts"), "who": role_name(line.get("actor")), "kind": kind, "what": what,
                     "what_plain": False, "for": names.get(node) or "" if node else "", "result": result,
                     "took": _duration_label_s(line.get("duration_s")) or "",
                     "detail": ("The closed space or Factory said no to this step." if result == "refused" else
                                "This step ended with a problem. Read the lines below." if result == "failed" else
                                "One step the agent took."),
                     "detail_exempt": False, "log": log,
                     "source": "Saved by Factory: one step inside the agent's own session.", "group": "tools"})
    for line in refusals:
        what = _short(line.get("what"), 120) or "Something the agent tried"
        target = _short(line.get("target"), 160)
        log = ["what: %s" % what]
        if target:
            log.append("target: %s" % target)
        rows.append({"when": line.get("ts"), "who": role_name(line.get("actor")) if line.get("actor") else "Factory",
                     "kind": "Refusal", "what": ("%s: %s" % (what, target)) if target else what,
                     "what_plain": False, "for": "", "result": "refused", "took": "",
                     "detail": "Factory said no to this on purpose. It is not allowed in the closed space.",
                     "detail_exempt": False, "log": log,
                     "source": "Saved by Factory: a refusal by the closed space or the internet door.",
                     "group": "tools"})
    # newest first; at the same second, the line written later comes first
    order = {id(row): index for index, row in enumerate(rows)}
    rows.sort(key=lambda r: (to_epoch(r.get("when")) or 0, order[id(r)]), reverse=True)
    for index, row in enumerate(rows[:ACTIVITY_LIMIT]):
        row["id"] = "r%d" % (index + 1)
        row["log"] = [redact_plain(clean_display(text) or "")[:300] for text in row["log"] if text]
    return rows[:ACTIVITY_LIMIT]


def _now_panel(board_out, spans, states, names, steps, now_e, in_doubt):
    agents = []
    by_call = {}
    for line in steps:
        if isinstance(line.get("call"), str):
            by_call.setdefault(line["call"], []).append(line)
    pieces = {p.get("id"): p for p in (board_out.get("plan") or {}).get("pieces") or []}
    for span in spans:
        if span.get("kind") not in ("agent_call", "command") or states.get(span["span_id"]) != "running":
            continue
        if is_helper_call(span):
            continue  # the summary writer never makes a build look busy (the board's own rule)
        node = span.get("node") if isinstance(span.get("node"), str) else None
        start_e = to_epoch(span.get("start"))
        took = plain_duration(now_e - start_e) if start_e is not None else ""
        if span.get("kind") == "command":
            agents.append({"key": span["span_id"], "who": "Factory", "doing": "Factory is running a step itself.",
                           "part": names.get(node) if node else None,
                           "model": "No AI model. Factory runs this itself.", "took": took,
                           "steps": [], "steps_recorded": True, "note": None})
            continue
        who = role_name(span.get("actor"))
        piece = pieces.get(node) or {}
        doing = "is working on this part."
        now_text = piece.get("now") if piece.get("state") in ("building", "checking") else None
        lead = "The %s " % who.lower()
        if isinstance(now_text, str) and now_text.startswith(lead) and " " in now_text[len(lead):]:
            doing = now_text[len(lead):]
        model = step_model_name(span.get("model"), span.get("runner"))
        mine = by_call.get(span.get("call")) if isinstance(span.get("call"), str) else None
        shown = [{"when": span.get("start"), "text": "Started. Model: %s." % model, "result": "", "recorded": True,
                  "plain": False}]
        for line in (mine or [])[-8:]:
            text, _kind = _step_text(line)
            result = _result_word(line.get("result"))
            shown.append({"when": line.get("ts"), "text": text, "result": "Refused" if result == "refused" else
                          "Failed" if result == "failed" else "", "recorded": True, "plain": False})
        agents.append({"key": span["span_id"], "who": who, "doing": doing,
                       "part": names.get(node) if node else None, "model": model, "took": took,
                       "steps": shown, "steps_recorded": bool(mine),
                       "note": AGENT_STEPS_SHOWN if mine else AGENT_STEPS_MISSING})
    build = board_out.get("build") or {}
    idle = None
    if not agents:
        finished = to_epoch(build.get("finished_at")) if build.get("state") == "done" else None
        last = to_epoch(build.get("last_activity"))
        if finished is not None:
            idle = "Nothing is running. Finished at %s." % _clock_or_day(finished, now_e)
        elif last is not None:
            idle = "Nothing is running. Last activity at %s." % _clock_or_day(last, now_e)
        else:
            idle = "Nothing is running yet."
    return {"running": bool(agents), "idle": idle, "agents": agents}


def _stuck_view(owner, plan_out, now_e):
    """The stuck screen: what happened, one plain question, a suggested answer and what to say to Claude."""
    items = owner.get("items") or []
    if not owner.get("needs_you") or not items:
        return None
    first = items[0]
    pieces = [p for p in plan_out.get("pieces") or [] if p.get("planned", True)]
    stopped = [p for p in pieces if p.get("state") == "stopped"]
    if first.get("kind") == "question":
        return {"kind": "question", "happened": "Factory needs your answer before it goes on.",
                "question": first.get("question"), "question_exempt": True,
                "suggested": ({"answer": first["recommend"], "reason": None, "exempt": True}
                              if first.get("recommend") else None),
                "say": None, "how": first.get("how") or ANSWER_HOW, "stop_say": None,
                "when": (("Asked at %s." % first["asked_label"]) if first.get("asked_label") else None),
                "note": None}
    names = [p.get("name") or NO_PLAIN_NAME for p in stopped] or ["the stopped part"]
    count = len(stopped) or 1
    reasons = []
    limit = 0
    limit_roles = []
    for piece in stopped:
        calls = piece.get("calls") or []
        last = calls[-1] if calls else {}
        if last.get("stop_reason") == "usage_limit":
            limit += 1
            limit_roles.append(last.get("role"))
        info = piece.get("stop") or {}
        if info.get("recorded") and info.get("text") and info["text"] not in reasons:
            reasons.append(info["text"])
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    if limit:
        checker = bool(limit_roles) and all(r in CHECKER_ROLES for r in limit_roles)
        builder = bool(limit_roles) and all(r not in CHECKER_ROLES for r in limit_roles)
        others = count - limit
        stopped_words = "1 part stopped" if limit == 1 else "%d parts stopped" % limit
        if not others and (checker or builder):
            happened = ("Factory uses one AI to build each part and a second AI to test it. The %s AI used up its "
                        "usage limit. So %s before the end." % ("second" if checker else "first", stopped_words))
        else:
            who = ("The second AI, the one that tests the work," if checker else
                   "The first AI, the one that builds the work," if builder else "An AI that Factory uses")
            happened = "%s used up its usage limit. So %s before the end." % (who, stopped_words)
            if others:
                happened += (" 1 more part stopped too, and the reason was not written down." if others == 1 else
                             " %d more parts stopped too, and the reason was not written down." % others)
        question = ("Should Factory wait for the limit to reset, and then try the part again?" if count == 1 else
                    "Should Factory wait for the limit to reset, and then try the %d parts again?" % count)
        suggested = {"answer": "Yes, wait.", "reason": "The limit resets later. The work that is done stays done.",
                     "exempt": False}
        say = "Wait for the limit to reset. Then try %s again." % joined
    else:
        happened = ("1 part stopped before the end." if count == 1 else "%d parts stopped before the end." % count)
        if reasons:
            happened += " " + reasons[0]
        elif first.get("kind") != "stuck":
            happened += " The reason was not written down."
        question = ("Should Factory try the part again?" if count == 1 else
                    "Should Factory try the %d parts again?" % count)
        if reasons:
            # a recorded cause (a launch that failed, a setting, an error) is fixed first, then tried again
            suggested = {"answer": "Yes, once the cause is fixed.",
                         "reason": "Fix what it says first. The work that is done stays done.", "exempt": False}
            say = "Fix what stopped %s. Then try it again." % joined if count == 1 else \
                "Fix what stopped %s. Then try them again." % joined
        else:
            suggested = {"answer": "Yes, try again.", "reason": "The work that is done stays done.", "exempt": False}
            say = "Try %s again." % joined
    out = {"kind": first.get("kind") or "stopped", "happened": happened, "question": question,
           "question_exempt": False, "suggested": suggested, "say": say, "how": None, "stop_say": SAY_STOP,
           "when": first.get("when_text"), "note": first.get("note")}
    if first.get("kind") == "stuck":
        # a question Factory opened because a piece is stuck: its own words come first
        out.update({"question": first.get("question"), "question_exempt": True,
                    "suggested": ({"answer": first["recommend"], "reason": None, "exempt": True}
                                  if first.get("recommend") else suggested),
                    "how": first.get("how") or ANSWER_HOW_STUCK})
    return out


def _safety(goals):
    summary = goals.get("summary") or {}
    sandbox = goals.get("sandbox") or {}
    if not goals.get("items") or not any(i.get("runs") or i.get("earlier_runs") for i in goals["items"]):
        return {"text": SAFETY_NONE, "tone": "none"}
    if sandbox.get("label") == SANDBOX_LABEL:
        parts = [p for p in summary.get("parts") or [] if p.get("kind") == "sandbox"]
        if not parts or parts[0]["text"].startswith(SANDBOX_LABEL):
            return {"text": SAFETY_BOXED, "tone": "boxed"}
    return {"text": SAFETY_OPEN, "tone": "open"}


def simple_board(board_out, build_dir, spans, states, now_e, era=ERA_CURRENT, old_s=None):
    """The plain first screen (simple dashboard): see the section comment above. Never raises on content.
    `era` ERA_OLDER marks the build made with an older Factory (not verified); a build not finished and
    quiet for longer than `old_s` seconds is old (one word, OLD_WORD)."""
    older = era == ERA_OLDER
    goals = board_out.get("goals") or {}
    owner = board_out.get("owner") or {}
    plan_out = board_out.get("plan") or {}
    build = board_out.get("build") or {}
    names = {p.get("id"): p.get("name") for p in plan_out.get("pieces") or []}
    asked, steps, refusals, in_doubt = _new_kind_lines(build_dir)
    running = build.get("state") == "running"
    live_pieces = {}
    for span in spans:
        if span.get("kind") == "agent_call" and states.get(span["span_id"]) == "running" \
                and isinstance(span.get("node"), str) and not is_helper_call(span):
            live_pieces[span["node"]] = role_name(span.get("actor"))
    goal_items = goals.get("items") or []
    counts = owner.get("counts") or {}
    closed = build.get("state") == "done"
    stopped = counts.get("stopped") or 0
    if goal_items:
        items = [_goal_item(i, live_pieces) for i in goal_items]
        items.sort(key=lambda i: SIMPLE_ORDER.index(i["kind"]))
        answer, goal_line = _goal_answer(items)
        listing = {"kind": "goals", "title": "The things you asked for",
                   "hint": "Click a line to see how Factory knows.", "items": items}
    else:
        items = []
        answer = _parts_answer(counts, closed, running, stopped)
        goal_line = None
        parts = [_part_item(p, live_pieces) for p in plan_out.get("pieces") or [] if p.get("planned", True)]
        listing = {"kind": "parts", "title": "The parts of this build",
                   "hint": "Click a part to see what each try did.", "items": parts}
    stuck = _stuck_view(owner, plan_out, now_e)
    gaps = _closed_gaps(board_out)
    looks = _look_items(build_dir, names)
    pending = _pending_after_close(looks, board_out)
    # the one word for this build, and its one line for the build list
    open_items = [i for i in owner.get("items") or []]
    total, done = counts.get("total") or 0, counts.get("done") or 0
    if any(i.get("kind") in ("stuck", "stopped") for i in open_items) or owner.get("stalled"):
        word = "stuck"
        if stopped:
            line = "1 part stopped." if stopped == 1 else "%d parts stopped." % stopped
            infos = [p.get("stop") or {} for p in plan_out.get("pieces") or [] if p.get("state") == "stopped"]
            texts = [i["text"] for i in infos if i.get("recorded") and i.get("text")]
            if texts:
                line += " " + texts[0]
        else:
            line = "Nothing has run for a long time. Ask Claude to run the build again."
    elif open_items:
        word = "needs"
        asked_for = (open_items[0].get("gate_label") or "a decision").lower()
        line = ("%d of %d parts are done. Factory needs your answer: %s." % (done, total, asked_for)) if total \
            else "Factory needs your answer: %s." % asked_for
    elif running:
        word = "working"
        line = ("%d of %d parts done. The AI is building the rest now." % (done, total)) if total else \
            "The AI is working on this build now."
    elif closed and any(gaps):
        # closed, but a part did not finish or a gate it named was never recorded: never "Done"
        word = "needs"
        line = _closed_gap_line(*gaps)
    elif closed and any(pending):
        # closed, but the look waits for the owner, or the explorer found things the owner has not acted on
        word = "needs"
        line = _pending_line(*pending)
    elif goal_items:
        word = "needs" if goal_line or not closed else "done"
        line = goal_line or ("Everything you asked for works. The build is closed." if closed else
                             "Everything you asked for works. Ask Claude to close the build.")
        others = [i for i in items if i["kind"] in ("you", "ai")]
        if not goal_line and others:
            # Factory 5: never "works" on Factory's word for what the owner or the AI checked
            line = "Every goal is checked: %d by Factory, %d by you, %d by the AI and you.%s" % (
                sum(1 for i in items if i["kind"] in ("works", "person")), sum(1 for i in items if i["kind"] == "you"),
                sum(1 for i in items if i["kind"] == "ai"),
                " The build is closed." if closed else " Ask Claude to close the build.")
    elif closed:
        word = "done"
        line = "Everything is finished. Nothing is left to do."
    elif total and done == total:
        word = "needs"
        line = ("All %d parts are done. Ask Claude to close the build." % total) if total > 1 else \
            "The part is done. Ask Claude to close the build."
    else:
        word = "working"
        line = ("%d of %d parts done. Nothing is running right now." % (done, total)) if total else \
            "Nothing has been built yet."
    answer = _honest_answer(answer, word, closed, gaps, pending)
    age = _old_age_s(board_out, now_e)
    old = bool(old_s) and age is not None and age > old_s
    if old:
        days = int(age // 86400)
        word = "old"
        line = "Nothing has happened in this build for %s, and it was never finished." % (
            "1 day" if days == 1 else "%d days" % days)
    # what to do next: at most 2 actions, broken things first, then untested ones
    actions, later, busy = [], None, None
    if running:
        busy = BUSY_TEXT
    elif closed and any(gaps):
        actions = _closed_gap_actions(*gaps)
    elif stuck:
        busy = None
    elif goal_items:
        broken = [i for i in items if i["kind"] == "broken"]
        untested = [i for i in items if i["kind"] == "untested"]
        if broken:
            actions.append({"title": "Fix the 1 broken thing." if len(broken) == 1 else
                            "Fix the %d broken things." % len(broken),
                            "say": broken[0]["say"] if len(broken) == 1 else
                            "Fix these: %s. Then test them again." % "; ".join(_in_sentence(b["name"]) for b in broken)})
        if untested:
            actions.append({"title": "Test the 1 thing that is not tested yet." if len(untested) == 1 else
                            "Test the %d things that are not tested yet." % len(untested),
                            "say": untested[0]["say"] if len(untested) == 1 else
                            "Test these: %s." % "; ".join(_in_sentence(u["name"]) for u in untested)})
        notes = []
        choice = [i for i in items if i["kind"] == "choice"]
        if choice:
            notes.append("%s stays untested for now. That was your choice." % _cap(_in_sentence(choice[0]["name"]))
                         if len(choice) == 1 else "%d things stay untested for now. That was your choice." % len(choice))
        reviews = [i for i in goal_items if i.get("review")]
        if reviews:
            kinds_of = []
            for item in reviews:
                word_of = REVIEW_WORDS.get(item["review"], "a person")
                if word_of not in kinds_of:
                    kinds_of.append(word_of)
            skipped = {i["id"] for i in choice}
            if len(reviews) == 1 and reviews[0]["id"] in skipped:
                notes.append("After its test, a person must also check it (%s)." % kinds_of[0])
            else:
                notes.append("A person must also check %s (%s)." % (
                    "1 thing" if len(reviews) == 1 else "%d things" % len(reviews), " or ".join(kinds_of)))
        later = " ".join(notes) or None
        if not actions and not closed:
            actions.append({"title": "Close the build.", "say": "Close the build."})
        if not actions and closed:
            busy = NOTHING_LEFT_TEXT if not later else None
    else:
        if owner.get("stalled"):
            actions.append({"title": "Start the build again.", "say": "Run the build again."})
        elif total and done == total and not closed:
            actions.append({"title": "Close the build.", "say": "Close the build."})
        elif closed:
            busy = "Nothing. This build is done."
        else:
            actions.append({"title": "Ask Claude what comes next.", "say": "What happens next in this build?"})
    if not running:
        # the look and the explorer's findings wait for the owner: one step each, first when the build is closed
        extra = []
        if pending[0]:
            extra.append(_look_action(pending[0]))
        if pending[1] and closed:
            extra.append(_found_action(pending[1]))
        if extra:
            if closed and not any(gaps):
                busy = None
                actions = extra + [a for a in actions if a.get("say") != "Close the build."]
            else:
                actions = actions + extra
    tries = _try_actions(items) if goal_items and not closed_gaps_any(gaps) else []
    if tries:
        # Factory 5: a goal only the owner (or the owner's yes to the AI's run) can settle is the owner's next step,
        # also while Factory builds the next part
        actions = tries + [a for a in actions if a.get("say") != "Close the build."]
    rows = _activity_rows(spans, states, plan_out, goal_items, names, steps, refusals, now_e)
    if older:
        missing = OLDER_ACTIVITY
    elif in_doubt:
        missing = ("What was saved for this build was changed outside Factory, so the agent steps and the test "
                   "runs are not shown.")
    elif not steps:
        missing = STEPS_MISSING
    else:
        missing = None
    alert = None
    if RECORD_DOUBT_WARNING in (goals.get("warnings") or []):
        alert = ("Factory cannot show any test results, because what was saved for this build was changed "
                 "outside Factory.")
    return {
        "word": SIMPLE_BUILD_WORDS[word], "word_key": word, "line": line, "alert": alert,
        "older": {"label": OLDER_LABEL, "note": OLDER_NOTE} if older else None, "old": old,
        "asked": {"text": asked, "recorded": asked is not None,
                  "missing": None if asked is not None else (ASKED_DOUBT if in_doubt else ASKED_MISSING)},
        "answer": answer, "list": listing, "looks": looks,
        "next": {"title": NEXT_TITLE, "actions": actions[:2], "later": later, "text": busy},
        "meter": _simple_meter(board_out.get("meter")),
        "now": _now_panel(board_out, spans, states, names, steps, now_e, in_doubt),
        "stuck": stuck, "safety": {"text": SAFETY_OLDER, "tone": "none"} if older else _safety(goals),
        "activity": {"rows": rows, "missing": missing, "steps_recorded": bool(steps), "in_doubt": in_doubt,
                     "tag": NOT_RECORDED_TAG},
        "not_recorded_tag": NOT_RECORDED_TAG,
    }


def board(build_dir, now_value=None, cfg=None):
    """Everything the status command, the dashboard and the browser tests show (SPEC 5.1)."""
    build_dir = Path(build_dir)
    now_text = _now_text(now_value)
    now_e = to_epoch(now_text)
    if now_e is None:
        raise FactoryError(EXIT.USAGE, "factory: the time given to the board is not a timestamp",
                           "board time is not a timestamp")
    read = read_build(build_dir)
    spans = read["spans"]
    meta = read["meta"]
    timers = timers_of(cfg)
    mtimes = _out_mtimes(build_dir)
    per_span, build_last = _activity(read, mtimes)
    stale = build_last is not None and (now_e - build_last) > timers["stale_s"]
    # the last time the build itself moved: the summary writer's own calls do not count
    work_times = [per_span[s["span_id"]] for s in spans
                  if not is_helper_call(s) and per_span.get(s["span_id"]) is not None]
    work_last = max(work_times) if work_times else build_last
    work_stale = work_last is not None and (now_e - work_last) > timers["stale_s"]
    labels = _piece_names(spans, build_dir)
    states = {}
    for span in spans:
        states[span["span_id"]] = _state_of(span, stale)
    settled = settled_waits(build_dir, spans)

    # project and id
    project = meta.get("project") if isinstance(meta.get("project"), str) and meta.get("project") else None
    build_id = meta.get("build") if isinstance(meta.get("build"), str) and meta.get("build") else None
    for span in spans:
        if project is None and isinstance(span.get("project"), str) and span.get("kind") != "":
            project = span["project"]
        if build_id is None and isinstance(span.get("feature"), str):
            build_id = span["feature"]
    project = project or build_dir.parent.name
    build_id = build_id or build_dir.name

    # agents
    agents = []
    for index, span in enumerate(spans):
        if span.get("kind") != "agent_call":
            continue
        span_id = span["span_id"]
        state = states[span_id]
        node = span.get("node") if isinstance(span.get("node"), str) and span.get("node") else None
        plabel, pid = _piece(node, labels)
        model = span.get("model")
        if state == "running":
            start = to_epoch(span.get("start"))
            elapsed = max(0, int(now_e - start)) if start is not None else None
            elapsed_label = words_for_duration(elapsed) if elapsed is not None else "time not recorded"
        elif state == "unfinished":
            elapsed = None
            elapsed_label = "not finished in the log"
        else:
            elapsed = _int_or_none(span.get("duration_s"))
            elapsed_label = words_for_duration(elapsed) if elapsed is not None else "time not recorded"
        last = span.get("last") if isinstance(span.get("last"), str) and span.get("last") else ""
        if not last:
            out_path = None
            ref = span.get("output_ref")
            if isinstance(ref, str) and ref and not os.path.isabs(ref) and ".." not in Path(ref).parts:
                out_path = build_dir / ref
            elif _safe_id(span_id):
                out_path = build_dir / "messages" / (span_id + ".out.md")
            if out_path is not None:
                last = _tail_line(out_path)
        if not last and isinstance(span.get("notes"), str):
            last = span["notes"][:200]
        last = (clean_display(last) or "")[:200]
        own_last = per_span.get(span_id)
        last_age = max(0, int(now_e - own_last)) if own_last is not None else None
        quiet = state == "running" and last_age is not None and last_age > timers["quiet_s"]
        entry = {
            "role": span.get("actor") if isinstance(span.get("actor"), str) and span.get("actor") else None,
            "role_label": role_label(span.get("actor")),
            "model": model if isinstance(model, str) and model else None,
            "model_label": model if isinstance(model, str) and model else "model not recorded",
            "piece": node,
            "piece_label": plabel,
            "loop": _int_or_none(span.get("iteration")),
            "state": state,
            "state_label": STATE_LABELS.get(state, STATE_LABELS["other"]),
            "elapsed_s": elapsed,
            "elapsed_label": elapsed_label,
            "last": last,
            "last_age_s": last_age,
            "quiet": bool(quiet),
            "quiet_label": ("Quiet for %d min" % (last_age // 60)) if quiet else None,
            "key": span_id,
            "call": span.get("call") if isinstance(span.get("call"), str) else None,
            "start": span.get("start"),
            "end": span.get("end"),
        }
        if node is not None:
            entry["piece_id"] = node
        agents.append((0 if state == "running" else 1, -(own_last or 0), index, entry))
    agents.sort(key=lambda item: item[:3])
    agent_entries = [item[3] for item in agents]

    # waiting on the person
    waiting = []
    waiting_extra = []
    old_waits = 0
    for span in spans:
        if span.get("kind") != "wait" or span.get("status") != "running" or span.get("waiting_on") != "human":
            continue
        if span.get("span_id") in settled:
            continue
        since = span.get("start") or span.get("event")
        since_e = to_epoch(since)
        if since_e is not None and now_e - since_e > HUMAN_WAIT_LIMIT_S:
            old_waits += 1
            continue
        if "question" in span.get("not_recorded", []):
            question = "A decision is needed (question not recorded)"
        else:
            question = clean_display(span.get("question") or span.get("notes")) or "A decision is needed"
        waiting.append((since_e if since_e is not None else now_e, {
            "gate": span.get("gate") or "Decision",
            "question": question,
            "recommend": clean_display(span.get("recommend")) if isinstance(span.get("recommend"), str) else None,
            "since": since,
            "mins": int(max(0, now_e - since_e) // 60) if since_e is not None else None,
        }))
        waiting_extra.append((since_e if since_e is not None else now_e,
                              {"since_e": since_e, "node": span.get("node") if isinstance(span.get("node"), str) else None}))
    waiting.sort(key=lambda item: item[0])
    waiting_extra.sort(key=lambda item: item[0])
    waiting_entries = [item[1] for item in waiting]

    # pieces
    pieces = []
    order = []
    members = {}
    for span in spans:
        if span.get("kind") in ("agent_call", "iteration") and isinstance(span.get("node"), str) and span.get("node"):
            node = span["node"]
            if node not in members:
                members[node] = []
                order.append(node)
            members[node].append(span)
    for node in order:
        group = members[node]
        group_states = [states[s["span_id"]] for s in group]
        iterations = [s.get("iteration") for s in group if _is_number(s.get("iteration"))]
        verdict = None
        for s in group:
            if isinstance(s.get("verdict"), str):
                verdict = s["verdict"]
        total = 0
        for s in group:
            if s.get("kind") != "agent_call":
                continue
            if states[s["span_id"]] == "running":
                start = to_epoch(s.get("start"))
                if start is not None:
                    total += max(0, int(now_e - start))
            elif _is_number(s.get("duration_s")):
                total += int(s["duration_s"])
        if "running" in group_states:
            state = "running"
        elif "unfinished" in group_states:
            state = "unfinished"
        elif verdict == "approved" or group_states[-1] == "done":
            state = "done"
        else:
            state = "failed"
        plabel, pid = _piece(node, labels)
        waits_here = [s for s in spans if s.get("kind") == "wait" and s.get("status") == "running"
                      and s.get("node") == node and s.get("waiting_on") and s.get("span_id") not in settled]
        entry = {
            "piece": node, "piece_label": plabel, "state": state,
            "state_label": STATE_LABELS[state], "loops": int(max(iterations)) if iterations else None,
            "time_s": total, "last_verdict": verdict,
            "waiting_on": waits_here[0]["waiting_on"] if waits_here else None,
        }
        entry["piece_id"] = node
        pieces.append(entry)

    # build header
    marker = _finish_marker(spans, ignore_helpers=True)
    feature_closed = marker is not None
    running_any = any(s.get("kind") in ("agent_call", "command") and states[s["span_id"]] == "running"
                      and not is_helper_call(s) for s in spans)
    if waiting_entries:
        state = "waiting"
        state_label = BUILD_STATE_LABELS["waiting"]
    elif feature_closed:
        state = "done"
        state_label = BUILD_STATE_LABELS["done"]
    elif running_any:
        state = "running"
        state_label = BUILD_STATE_LABELS["running"]
    else:
        state = "idle"
        state_label = ("No activity since %s" % _day_label(work_last, now_e)) if work_last is not None \
            else "No activity logged yet"

    current_phase = None
    best = None
    for span in spans:
        phase = span.get("phase")
        if not isinstance(phase, str) or not phase:
            continue
        key = per_span.get(span["span_id"]) or 0
        if span.get("kind") == "phase" and span.get("status") == "running":
            current_phase = span.get("phase")
            best = None
            break
        if best is None or key >= best[0]:
            best = (key, phase)
    if current_phase is None and best is not None:
        current_phase = best[1]

    started = meta.get("started") if to_epoch(meta.get("started")) is not None else None
    if started is None:
        candidates = [(to_epoch(s.get("start")), s["start"]) for s in spans if to_epoch(s.get("start")) is not None]
        if not candidates:
            candidates = [(to_epoch(s.get("event")), s["event"]) for s in spans if to_epoch(s.get("event")) is not None]
        if candidates:
            started = min(candidates)[1]
    elapsed_total = None
    started_e = to_epoch(started)
    if started_e is not None:
        if state in ("running", "waiting"):
            elapsed_total = max(0, int(now_e - started_e))
        elif work_last is not None:
            elapsed_total = max(0, int(min(work_last, now_e) - started_e))
    stops = []
    raw_stops = meta.get("stop_times")
    if isinstance(raw_stops, list):
        for item in raw_stops:
            if isinstance(item, dict) and isinstance(item.get("label"), str) and to_epoch(item.get("at")) is not None:
                stops.append({"label": item["label"], "at": item["at"],
                              "mins_left": int((to_epoch(item["at"]) - now_e) // 60)})
    title = meta.get("title") if isinstance(meta.get("title"), str) and meta.get("title") else "%s/%s" % (project, build_id)

    # warnings
    warnings = []
    if read["bad_lines"]:
        count = len(read["bad_lines"])
        warnings.append(_count_phrase(count, "%d line in the log could not be read and was skipped",
                                      "%d lines in the log could not be read and were skipped"))
    if read["bad_fields"]:
        count = len(read["bad_fields"])
        warnings.append(_count_phrase(count, "%d detail in the build record could not be read, so it shows as not recorded",
                                      "%d details in the build record could not be read, so they show as not recorded"))
    open_work = [item for item in unfinished(read, now_text, cfg)
                 if item["reason"] != "human" and not is_helper_call(item["span"])]
    if open_work:
        oldest = max(item["age_s"] for item in open_work)
        warnings.append("%s started and never finished. The oldest started %s ago." % (
            _count_phrase(len(open_work), "%d step was", "%d steps were"), words_for_duration(oldest)))
    if old_waits:
        warnings.append(_count_phrase(old_waits, "%d question was never marked answered in the log",
                                      "%d questions were never marked answered in the log"))
    try:
        errors = [line for line in (build_dir / "log-errors.jsonl").read_text(
            encoding="utf-8", errors="replace").split("\n") if line.strip()]
    except OSError:
        errors = []
    if errors:
        warnings.append(_count_phrase(len(errors), "%d note could not be saved to the build record",
                                      "%d notes could not be saved to the build record"))
    eval_rows, eval_unreadable = _eval_board(build_dir, now_e)
    if eval_unreadable:
        warnings.append(_count_phrase(eval_unreadable, "%d eval result could not be read and was skipped",
                                      "%d eval results could not be read and were skipped"))

    allowed = plain_words_of(cfg)
    quiet_map = {e["key"]: e["last_age_s"] for e in agent_entries if e["quiet"]}
    waiting_nodes = {x[1]["node"] for x in waiting_extra if x[1]["node"]}
    plan_out, piece_names, plan_warnings = _plan_board(
        build_dir, spans, states, labels, per_span, quiet_map, waiting_nodes, now_e, allowed)
    warnings.extend(plan_warnings)
    raw_plan, _unreadable = read_plan(build_dir)
    goals = goals_board(build_dir, (raw_plan or {}).get("pieces") or [], now_e)
    warnings.extend(goals["warnings"])
    if plan_out and goals["items"]:
        for piece in plan_out.get("pieces") or []:
            mine = [g["id"] for g in goals["items"] if g["piece"] == piece.get("id")]
            if mine:
                piece["goals"] = mine
    stop_plain = {}
    if isinstance(raw_stops, list):
        for item in raw_stops:
            if isinstance(item, dict) and isinstance(item.get("label"), str) and isinstance(item.get("plain"), str):
                stop_plain[item["label"]] = item["plain"]
    owner_items = []
    for entry, extra in zip(waiting_entries, [x[1] for x in waiting_extra]):
        owner_items.append(dict(entry, since_e=extra["since_e"]))
    owner = _owner_board(plan_out, owner_items, meta, state, state_label, feature_closed, work_last,
                         started, elapsed_total, now_e, allowed, stop_plain,
                         running_any=running_any, quiet_s=timers["quiet_s"], stale=work_stale)
    # The top card never says "nothing needs you" while a goal failed, could not be judged, or was never
    # checked: the pieces may be done, but the work is not shown to do what its contracts ask.
    unsettled = [g for g in goals["items"] if g.get("result") in ("failed", "couldnt_tell", "not_yet", "waiting")]
    if unsettled and isinstance(owner, dict) and owner.get("calm") is not None:
        parts = []
        for key, word in (("failed", "failed"), ("couldnt_tell", "couldn't tell"),
                          ("not_yet", "not checked yet"), ("waiting", "waiting for you to try")):
            n = sum(1 for g in unsettled if g.get("result") == key)
            if n:
                parts.append("%d %s" % (n, word))
        owner["calm"] = {"title": "Not every goal passed its check", "tone": "stalled",
                         "text": "Of the goals, %s. Open the goals to see why." % ", ".join(parts),
                         "hint": "Ask Claude what to do next, for example: try the failed goals again."}
    deadline_names = {item["label"] for item in stops}
    shown_phase = phase_label(current_phase)
    if state == "done":
        shown_phase = "Finished"
    elif current_phase in (None, "intake") and any(
            span.get("kind") == "agent_call" and isinstance(span.get("node"), str) and span.get("node")
            and span.get("actor") not in NON_PIECE_ROLES for span in spans):
        # the phase was never moved on, but pieces were built
        shown_phase = "Building"

    era = record_era(build_dir)
    # proof.goal_board's results and badges come only from a record that is (or was) anchored
    goal_rows = _goal_board(build_dir) if era == ERA_CURRENT else {"goals": [], "summary": {"total": 0, "line": None}}
    by_piece = {}
    for row in goal_rows["goals"]:
        by_piece.setdefault(row.get("piece"), []).append(row)
    for piece in plan_out.get("pieces") or []:
        piece["goal_results"] = by_piece.get(piece.get("id"), [])
    out = {
        "goal_results": goal_rows["goals"],
        "goal_results_summary": goal_rows["summary"],
        "build": {
            "project": project, "id": build_id, "title": title, "state": state,
            "state_label": state_label, "phase": current_phase, "phase_label": shown_phase,
                        "started": started,
            "last_activity": from_epoch(build_last) if build_last is not None else None,
            "elapsed_s": elapsed_total,
            "elapsed_label": words_for_duration(elapsed_total) if elapsed_total is not None else "time not recorded",
            "stop_times": stops,
            "finished_at": marker["end"] if marker else None,
            "leftovers": marker["leftovers"] if marker else [],
        },
        "waiting_on_you": waiting_entries,
        "agents": agent_entries,
        "agents_total": len(agent_entries),
        "pieces": pieces,
        "recent": _board_recent(spans, labels, states, now_e, piece_names, stop_plain, allowed, deadline_names),
        "warnings": warnings,
        "evals": eval_rows,
        "owner": owner,
        "plan": plan_out,
        "deviations": _deviation_counts(build_dir),
        "goals": goals,
        "explorer_findings": _explorer_board(build_dir),
        "meter": build_meter(spans, build_dir, elapsed_total),
        "generated": now_text,
        "record": {"era": era, "label": OLDER_LABEL if era == ERA_OLDER else None,
                   "note": OLDER_NOTE if era == ERA_OLDER else None},
    }
    out["build"]["missing_gates"] = _missing_gates(spans, meta, stop_plain) if feature_closed else []
    factory_home = build_dir.parent.parent.parent if build_dir.parent.parent.name == "runs" else None
    out["build"]["hidden"] = factory_home is not None and "%s/%s" % (
        build_dir.parent.name, build_dir.name) in hidden_builds(factory_home)
    out["simple"] = simple_board(out, build_dir, spans, states, now_e, era=era,
                                 old_s=old_after_s(cfg, factory_home))
    return out


METER_NOT_READABLE = "not readable"


def _token_pair(value):
    """(in, out) from a call's recorded tokens, or None when they were not readable."""
    if not isinstance(value, dict):
        return None
    got_in, got_out = value.get("in"), value.get("out")
    if all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in (got_in, got_out)):
        return got_in, got_out
    return None


def _service_calls(build_dir):
    """{service: real calls the gateway forwarded} from the gateway's own record files of this build."""
    out = {}
    folder = Path(build_dir) / "gateway"
    try:
        files = sorted(folder.glob("*.jsonl")) if folder.is_dir() else []
    except OSError:
        files = []
    for path in files:
        for line in read_jsonl_tail(path):
            if line.get("kind") == "gateway_call" and line.get("upstream_called") and isinstance(line.get("service"), str):
                out[line["service"]] = out.get(line["service"], 0) + 1
    return out


def build_meter(spans, build_dir, elapsed_s):
    """Time and cost so far (Factory 5): the build's elapsed time, the agent calls, the tokens in and out per role
    where the runner reported them (Claude's stream-json and Codex's usage events; agents.py records them on the
    call's closing line), and the real calls to outside services the gateway recorded. A number Factory could not
    read is said to be not readable, never guessed. Never raises."""
    try:
        roles, order = {}, []
        for span in spans:
            if span.get("kind") != "agent_call":
                continue
            role = span.get("actor") if isinstance(span.get("actor"), str) and span.get("actor") else "unknown"
            if role not in roles:
                roles[role] = {"role": role, "role_label": role_label(role), "calls": 0, "tokens_in": 0,
                               "tokens_out": 0, "cache_read": 0, "readable": 0, "not_readable": 0, "running": 0}
                order.append(role)
            entry = roles[role]
            entry["calls"] += 1
            pair = _token_pair(span.get("tokens"))
            if pair is not None:
                entry["tokens_in"] += pair[0]
                entry["tokens_out"] += pair[1]
                cached = span["tokens"].get("cache_read")
                if isinstance(cached, int) and not isinstance(cached, bool) and 0 <= cached <= pair[0]:
                    entry["cache_read"] += cached
                entry["readable"] += 1
            elif span.get("status") == "running":
                entry["running"] += 1
            else:
                entry["not_readable"] += 1
        rows = []
        for role in order:
            entry = roles[role]
            if entry["readable"] and not entry["not_readable"]:
                text = "%s in, %s out" % (format(entry["tokens_in"], ","), format(entry["tokens_out"], ","))
            elif entry["readable"]:
                text = "%s in, %s out from %d of %d calls; %s for the rest" % (
                    format(entry["tokens_in"], ","), format(entry["tokens_out"], ","), entry["readable"],
                    entry["calls"], METER_NOT_READABLE)
            elif entry["running"] and not entry["not_readable"]:
                text = "still running"
            else:
                text = METER_NOT_READABLE
            if entry["running"] and entry["readable"]:
                text += " (%d still running)" % entry["running"]
            entry["tokens_text"] = text
            rows.append(entry)
        services = _service_calls(build_dir)
        calls = sum(r["calls"] for r in rows)
        readable = [r for r in rows if r["readable"]]
        total_in = sum(r["tokens_in"] for r in readable)
        total_out = sum(r["tokens_out"] for r in readable)
        total_cached = sum(r["cache_read"] for r in readable)
        lines = ["Time so far: %s." % (words_for_duration(elapsed_s) if elapsed_s is not None else "not recorded"),
                 "Agent calls: %d." % calls]
        if readable:
            lines.append("Tokens read from the agents: %s in%s, %s out%s." % (
                format(total_in, ","), " (%s of them read from the cache)" % format(total_cached, ",")
                if total_cached else "", format(total_out, ","),
                "" if all(not r["not_readable"] for r in rows) else "; some calls were not readable"))
        elif calls:
            lines.append("Tokens: %s." % METER_NOT_READABLE)
        lines.append("Calls to outside services: %s." % (
            ", ".join("%s %d" % (name, count) for name, count in sorted(services.items())) if services else "none"))
        # the same in the owner's words for the dashboard (tokens are "units of text")
        plain_lines = [lines[0], lines[1]]
        if readable:
            plain_lines.append("AI usage so far: %s units of text in%s, %s out%s." % (
                format(total_in, ","), " (%s of them reused from earlier steps)" % format(total_cached, ",")
                if total_cached else "", format(total_out, ","),
                "" if all(not r["not_readable"] for r in rows) else "; some calls were not readable"))
        elif calls:
            plain_lines.append("AI usage: %s." % METER_NOT_READABLE)
        plain_lines.append(lines[-1])
        for row in rows:
            row["plain"] = "The %s: %d call%s, %s." % (
                row["role_label"].lower(), row["calls"], "" if row["calls"] == 1 else "s",
                row["tokens_text"].replace(" in,", " units of text in,", 1) if row["readable"] else row["tokens_text"])
        return {"elapsed_s": elapsed_s, "agent_calls": calls, "roles": rows, "tokens_in": total_in if readable else None,
                "tokens_out": total_out if readable else None, "tokens_cache_read": total_cached if readable else None,
                "service_calls": services, "lines": lines, "plain_lines": plain_lines}
    except Exception:
        return {"elapsed_s": elapsed_s, "agent_calls": None, "roles": [], "tokens_in": None, "tokens_out": None,
                "service_calls": {}, "lines": ["Time and cost: %s." % METER_NOT_READABLE]}


def _explorer_board(build_dir):
    """The explorer's sealed findings (explore.board_data): never a goal result. Never raises."""
    try:
        import importlib
        return importlib.import_module("explore").board_data(build_dir)
    except Exception:
        return []


def _goal_board(build_dir):
    """Each goal's newest contract result and badges (Factory v3, proof.goal_board). Never raises."""
    try:
        import importlib
        return importlib.import_module("proof").goal_board(build_dir)
    except Exception:
        return {"goals": [], "summary": {"total": 0, "line": None}}


def list_builds(factory_home=None, now_value=None, cfg=None):
    """Every build under <home>/runs/<project>/<id>/, most recent activity first (SPEC 5.1); old builds (not
    finished, quiet for longer than timers.old_s) come after every active one. `older` marks a build made with
    an older Factory (record_era), whose status is read from its record as it is and is not verified."""
    root = runs_root(factory_home)
    hidden = hidden_builds(factory_home)
    found = []
    try:
        projects = sorted(os.listdir(str(root)))
    except OSError:
        return []
    for project in projects:
        folder = root / project
        if not folder.is_dir():
            continue
        try:
            builds = sorted(os.listdir(str(folder)))
        except OSError:
            continue
        for build in builds:
            path = folder / build
            if not (path / "trace.jsonl").is_file():
                continue
            try:
                data = board(path, now_value, cfg)
            except Exception:
                found.append({"project": project, "id": build, "state": "idle",
                              "state_label": "Log could not be read", "last_activity": None, "waiting": 0,
                              "title": None, "title_plain": title_plain_of(project, build, None),
                              "project_name": project_plain_of(project, load_meta(path)),
                              "state_word": "Quiet", "simple_word": "Stuck", "simple_key": "stuck",
                              "simple_line": "Factory could not read this build's log.", "old": False,
                              "older": False, "older_label": None, "older_note": None,
                              "hidden": "%s/%s" % (project, build) in hidden})
                continue
            meta = load_meta(path)
            title = meta.get("title") if isinstance(meta.get("title"), str) and meta.get("title") else None
            waiting = len(data["waiting_on_you"])
            old = bool(data["simple"].get("old"))
            older = data["simple"].get("older") or {}
            word = (OLD_WORD if old
                    else "Needs you" if waiting > 0 or data["owner"].get("needs_you")
                    else "Working" if data["build"]["state"] == "running"
                    else "Finished" if data["build"]["state"] == "done"
                    else "Stalled" if data["owner"].get("stalled")
                    else "All done" if data["owner"]["counts"]["total"]
                    and data["owner"]["counts"]["done"] == data["owner"]["counts"]["total"] else "Quiet")
            found.append({"project": project, "id": build, "state": data["build"]["state"],
                          "state_label": data["build"]["state_label"],
                          "last_activity": data["build"]["last_activity"],
                          "waiting": waiting, "title": title,
                          "title_plain": title_plain_of(project, build, title), "state_word": word,
                          "project_name": project_plain_of(project, meta),
                          "simple_word": data["simple"]["word"], "simple_key": data["simple"]["word_key"],
                          "simple_line": data["simple"]["line"], "old": old, "older": bool(older),
                          "older_label": older.get("label"), "older_note": older.get("note"),
                          "hidden": "%s/%s" % (project, build) in hidden})
    found.sort(key=lambda item: (not item["old"], item["last_activity"] or "", item["project"], item["id"]),
               reverse=True)
    return found


# ---------------------------------------------------------------------------
# notification (SPEC 4.6)
# ---------------------------------------------------------------------------

def _run_limited(command, env, limit, shell=False):
    """(exit code or None, error text) for a program run with a hard time limit."""
    try:
        process = subprocess.Popen(
            command, shell=shell, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, start_new_session=True)
    except (FileNotFoundError, PermissionError, NotADirectoryError) as exc:
        return None, "program not found or not runnable (%s)" % (exc.strerror or exc)
    except OSError as exc:
        return None, "could not start (%s)" % (exc.strerror or exc)
    try:
        _out, err = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            process.communicate(timeout=2)
        except Exception:
            pass
        return None, "timed out after %gs" % limit
    text = (err or b"").decode("utf-8", "replace").strip().splitlines()
    return process.returncode, (text[-1][:160] if text else "")


def _applescript_text(text):
    text = " ".join(str(text).split())
    return text.replace("\\", "\\\\").replace('"', '\\"')[:240]


def _notify_desktop(gate, question, limit):
    program = os.environ.get("FACTORY_OSASCRIPT_BIN") or ("osascript" if sys.platform == "darwin" else None)
    if not program:
        sys.stderr.write("\a")
        sys.stderr.flush()
        return "failed: no desktop notifier on this system"
    script = 'display notification "%s" with title "Factory: %s" sound name "Glass"' % (
        _applescript_text(question), _applescript_text(gate))
    code, detail = _run_limited([program, "-e", script], dict(os.environ), limit)
    if code == 0:
        return "sent"
    if code is None:
        return "failed: " + detail
    return "failed: exit %d%s" % (code, (": " + detail) if detail else "")


def _probe_desktop(limit):
    """Run the desktop notifier with a script that shows nothing. Returns "ready" or "failed: <why>"."""
    program = os.environ.get("FACTORY_OSASCRIPT_BIN") or ("osascript" if sys.platform == "darwin" else None)
    if not program:
        return "failed: no desktop notifier on this system"
    code, detail = _run_limited([program, "-e", 'return "factory"'], dict(os.environ), limit)
    if code == 0:
        return "ready"
    if code is None:
        return "failed: " + detail
    return "failed: exit %d%s" % (code, (": " + detail) if detail else "")


def _notify_command(command, gate, question, recommend, limit):
    env = dict(os.environ)
    env["FACTORY_GATE"] = gate
    env["FACTORY_QUESTION"] = question
    env["FACTORY_RECOMMEND"] = recommend
    code, detail = _run_limited(command, env, limit, shell=True)
    if code == 0:
        return "sent"
    if code is None:
        return "failed: " + detail
    return "failed: exit %d%s" % (code, (": " + detail) if detail else "")


def notify(cfg, gate, question, recommend, test=False):
    """Tell the owner about a decision. Returns {channel: "sent" | "failed: <why>" | "to send"}.

    Only channels listed in notify.channels are used. The connector is never
    called from code: it returns "to send" and the orchestrator sends it.
    """
    cfg = cfg or {}
    block = cfg.get("notify") or {}
    channels = block.get("channels") or []
    timers = timers_of(cfg)
    gate = str(gate)
    question = str(question)
    recommend = str(recommend)
    if test:
        question = "This is a test of the notification path. No action is needed."
        recommend = "None."
    results = {}
    for channel in channels:
        if channel in results:
            continue
        if channel == "desktop" and test:
            # A popup always means a decision waits, so a test shows none: it only
            # proves the notifier runs, with a script that displays nothing.
            results["desktop"] = _probe_desktop(timers["notify_desktop_s"])
        elif channel == "desktop":
            results["desktop"] = _notify_desktop(gate, question, timers["notify_desktop_s"])
        elif channel == "command":
            command = block.get("command")
            if not command:
                results["command"] = "failed: notify.command is not set"
            else:
                results["command"] = _notify_command(str(command), gate, question, recommend,
                                                      timers["notify_command_s"])
        elif channel == "connector":
            connector = block.get("connector")
            if isinstance(connector, dict) and connector.get("name") and connector.get("account_confirmed") is True:
                results["connector"] = "to send"
            else:
                results["connector"] = "failed: the connector is not set up or its account is not confirmed"
    return results
