#!/usr/bin/env python3
"""mutate: Factory's own small, deliberate breaks (SPEC section 5), as a library plus `factory breaks preview`.

Why: a check an agent wrote can pass without testing anything. Factory makes small breaks in the code a
piece owns (flip a comparison, change a number, remove a line, return an empty value, change a piece of
text or a regex, remove one call from a chain, swap two arguments, move an index), runs the goal's check
against each one, and counts how many the check notices. A check that misses most breaks does not test
the behaviour.

Kinds of break (the `operator` of a mutant): comparison, boolean, logic, arithmetic (+ and -, * and /),
number, negate-if, delete-line, return-value, string, regex, chain-call, argument-swap, index, slice.

Python 3.9, standard library only. Text level, no parsers: Python, JavaScript, TypeScript, Go, Ruby, Java.

The interface Phase B calls
---------------------------
    survey(files, root, exclude=(), keep_print=False) -> {"candidates", "skipped", "files"}
    generate(files, root, seed, limit=8, exclude=(), keep_print=False) -> [mutant, ...]
    make_control(files, root, seed, exclude=()) -> mutant (a harmless no-op line) or None
    custom_mutant(root, file, line, after, description, operator="custom") -> mutant
    make_copy(root) -> Path      mark_copy(path)      remove_copy(path)
    apply(mutant, copy_root) -> {"file", "sha256_before", "sha256_after", "needs_rebuild": True}
    revert(mutant, copy_root)
    classify(outcomes) -> {"caught": [...], "survived": [...], "discarded": [...]}
    badge(results, min_ratio=0.8, min_valid=3, control=None) -> {"status", counts, "survivors", "message"}
    run_mutants(mutants, root, run_check, seed=None, control=None, ...) -> report
    run_breaks(files, root, run_check, seed, limit=8, ...) -> report   (generate + run_mutants)

A mutant is a plain dict: id, file (posix, relative to root), line and column (1-based), operator,
before (the whole original line), after (its replacement; may hold a newline for the control),
description (one plain line), language, sha256 (of the file when the break was planned).

An outcome (what Phase B's runner reports for one run) is a dict: mutant, build_ok (bool), ready_ok
(bool or None when there is no app), result ("pass", "fail" or "couldnt_tell"), and optionally
reason_matches (False when the check failed for a reason other than the one the contract names) and note.

What it cannot do (written down on purpose)
-------------------------------------------
- Text level only. The string and comment finder is a small tokenizer per language. It does not
  understand: code inside f-strings and template-literal ${...} parts (left alone, never changed);
  Ruby %-literals with unusual delimiters, `?a` character literals and heredocs with odd terminators;
  JavaScript regex literals after `)` or `]` (taken as division); JSX text.
- It cannot see dead or unreachable code, or breaks that change nothing (equivalent breaks). Those
  survive and count against the check, which errs on the safe side: the badge is harder to get, never easier.
- Line removal uses heuristics (first assignment of a name counts as a declaration, a line is a whole
  statement only when its brackets balance and the lines around it end a statement). Nested scopes
  are not tracked. In Go, removing a line can leave a variable unused, which stops the build; such
  breaks are thrown out by classify(), not counted.
- `<`, `>`, `+`, `-`, `*` and `/` are changed with a space on both sides, or with an operand directly on
  both sides (`a<b`). In TypeScript and Java an unspaced `<` or `>` is left alone when the line also has
  the other one or a capital letter follows (generics); lines that look like markup (JSX) are left alone;
  arrows, `++`, `--`, `**`, `//`, shifts and Go's `<-` are never changed. Ranges, `is`, `in`, `??`, `%`
  and bit operators are not changed.
- Return values: `return x` becomes an empty value of the same kind, guessed from the text in Python,
  JavaScript and Ruby (text, number, true/false, list; else None, null or nil), taken from the declared
  return type in Go, Java and TypeScript (Go and Java returns of unknown type are left alone). Returns of
  several values in Python, Ruby and JavaScript, and returns that are already empty, are left alone.
  Implicit returns (Ruby's last line, arrow functions without braces) are not changed.
- Text: a non-empty literal on one line gets its first character changed (or `_` put in front when it
  starts with a format or escape character). Never changed: import, require and module paths, Go import
  blocks, keys (`{"k": v}`, `x["k"]`, `.get("k")`, `getattr(o, "k")`, `"k" in d`, Ruby `"k" =>`), file
  paths given to open and path calls, text that is a URL, a path, a MIME type, an HTTP method or an
  encoding name, settings such as encoding, log, print and error messages, docstrings and other strings
  standing alone on a line, triple-quoted strings, Java text blocks, Go raw strings, TypeScript literal
  types. Keys are found by these patterns only: a key built in another way may change.
- Regexes: JavaScript and Ruby regex literals, and strings passed straight to a regex call (Python re,
  RegExp, Go regexp, Java Pattern, matches, replaceAll and split, Ruby Regexp.new). `+` becomes `{2,}`,
  `*` becomes `+`, `?` and counts are dropped, a character class is turned around, the digit, word and
  space classes swap with their opposites, an anchor or one alternative is dropped, the g or i flag is
  dropped. Strings with backslashes are only changed when they are raw (Python r"", Go backquotes). Each
  change is checked with Python's regex engine when it can read the pattern; other flavours rely on the
  edit rules.
- A chain call is removed only when it keeps the kind of value (trim, lower, replace, filter, ...) or is
  the last call of the chain, never from a module or class name (`re.sub`, `Math.max`), and never when it
  is a conversion (encode, decode, toString, to_s).
- Argument swaps: two simple arguments (names, numbers, strings), never for declarations, comparisons
  such as max and min, lookups, type names or class names.
- Index moves (`x[i]` to `x[i + 1]`) only for names that look like positions (i, j, n, idx, pos, start,
  ...); slice bounds and slice, substring and subList arguments for any name.
- Equivalent breaks still exist (removing `.trim()` before a regex that drops spaces anyway changes
  nothing); they survive and count against the check.
- Stale builds: apply() moves the file's modified time forward so Python's compiled files and
  make-style tools see the change; other build caches are the runner's job, so apply() always
  answers needs_rebuild=True and Phase B must run the build command after it.
- Whether a failing check failed "for the reason the contract names" cannot be judged here; the
  runner may pass reason_matches=False and the break is then thrown out.
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_LIMIT = 8
DEFAULT_MIN_RATIO = 0.8
DEFAULT_MIN_VALID = 3
CAUGHT = "caught"
TOO_FEW = "too few valid breaks"
MISSED = "missed"
COPY_MARK = ".factory-break-copy"
COPY_PREFIX = "factory-break-"

LANGUAGES = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".go": "go", ".rb": "ruby", ".java": "java",
}
LANGUAGE_NAMES = "Python, JavaScript, TypeScript, Go, Ruby, Java"
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "vendor", "dist", "build", "target", "__pycache__",
             ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".next", "coverage"}
TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testdata", "e2e", "__mocks__"}
TEST_NAMES = [re.compile(p) for p in (
    r"^test_.*\.py$", r".*_tests?\.py$", r"^conftest\.py$",
    r".*\.(test|spec)\.[cm]?[jt]sx?$",
    r".*_test\.go$",
    r".*_(spec|test)\.rb$", r"^test_.*\.rb$",
    r".*(Test|Tests|IT)\.java$",
)]

CODE, STRING, COMMENT = 1, 2, 3


class BreakError(Exception):
    """A break could not be planned, applied or reverted. The message is one plain sentence."""


# ---------------------------------------------------------------------------
# strings and comments: one small tokenizer per language
# ---------------------------------------------------------------------------

def _ident(ch):
    return ch.isalnum() or ch == "_"


def _end_of_string(text, i, quote, escapes=True, multiline=False):
    """Index just after the closing `quote`, scanning from i (just after the opening quote)."""
    n = len(text)
    while i < n:
        ch = text[i]
        if escapes and ch == "\\":
            i += 2
            continue
        if text.startswith(quote, i):
            return i + len(quote)
        if ch == "\n" and not multiline:
            return i
        i += 1
    return n


_PY_STR = re.compile(r"(?i)(rb|br|fr|rf|r|b|u|f)?('''|\"\"\"|'|\")")


def _mask_python(text, mask):
    n, i = len(text), 0
    while i < n:
        ch = text[i]
        if ch == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            mask[i:j] = bytes([COMMENT]) * (j - i)
            i = j
            continue
        if ch in "'\"" or (ch.isalpha() and (i == 0 or not _ident(text[i - 1]))):
            m = _PY_STR.match(text, i)
            if m:
                quote = m.group(2)
                j = _end_of_string(text, m.end(), quote, True, len(quote) == 3)
                mask[i:j] = bytes([STRING]) * (j - i)
                i = j
                continue
        i += 1


_REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "void", "yield", "await", "delete",
                "throw", "new", "instanceof", "if", "unless", "when", "and", "or", "not", "puts", "elsif",
                "while", "until"}


def _regex_allowed(text, i, last_code):
    """True when a `/` at i starts a regex literal (JavaScript, Ruby), judged by the code before it."""
    if last_code < 0:
        return True
    ch = text[last_code]
    if ch in _REGEX_BEFORE:
        return True
    if _ident(ch) or ch == "$":
        start = last_code
        while start > 0 and (_ident(text[start - 1]) or text[start - 1] == "$"):
            start -= 1
        return text[start:last_code + 1] in _REGEX_WORDS
    return False


def _end_of_regex(text, i):
    """Index after a regex literal starting at i, or None when it does not close on this line."""
    n, j, in_class = len(text), i + 1, False
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "\n":
            return None
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            j += 1
            while j < n and text[j].isalpha():
                j += 1
            return j
        j += 1
    return None


def _end_of_braced(text, i, interpolation):
    """Index after the `}` closing an interpolation that started just before i (depth 1)."""
    n, depth = len(text), 1
    while i < n:
        ch = text[i]
        if ch in "\"'":
            i = _end_of_string(text, i + 1, ch, True, False)
            continue
        if ch == "`" and interpolation == "js":
            i = _end_of_template(text, i + 1)
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _end_of_template(text, i):
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "`":
            return i + 1
        if ch == "$" and i + 1 < n and text[i + 1] == "{":
            i = _end_of_braced(text, i + 2, "js")
            continue
        i += 1
    return n


def _end_of_ruby_dq(text, i, quote):
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if ch == "#" and i + 1 < n and text[i + 1] == "{":
            i = _end_of_braced(text, i + 2, "ruby")
            continue
        i += 1
    return n


def _mask_clike(text, mask, language):
    n, i, last_code = len(text), 0, -1
    js = language in ("javascript", "typescript")
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        j = None
        kind = STRING
        if ch == "/" and nxt == "/":
            j = text.find("\n", i)
            j = n if j < 0 else j
            kind = COMMENT
        elif ch == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            kind = COMMENT
        elif language == "java" and text.startswith('"""', i):
            j = _end_of_string(text, i + 3, '"""', True, True)
        elif ch in "\"'":
            j = _end_of_string(text, i + 1, ch, True, False)
        elif ch == "`" and js:
            j = _end_of_template(text, i + 1)
        elif ch == "`" and language == "go":
            j = text.find("`", i + 1)
            j = n if j < 0 else j + 1
        elif ch == "/" and js and _regex_allowed(text, i, last_code):
            j = _end_of_regex(text, i)
        if j is not None:
            mask[i:j] = bytes([kind]) * (j - i)
            i = j
            continue
        if not ch.isspace():
            last_code = i
        i += 1


_RUBY_PERCENT = re.compile(r"%([qQwWiIrsx]?)([\(\[\{<\|!/])")
_RUBY_HEREDOC = re.compile(r"<<([~-]?)(['\"`]?)([A-Za-z_][A-Za-z_0-9]*)\2")
_PAIRS = {"(": ")", "[": "]", "{": "}", "<": ">"}


def _mask_ruby(text, mask):
    n, i, last_code = len(text), 0, -1
    pending = []  # heredoc bodies to mask once the current line ends: list of terminators
    while i < n:
        ch = text[i]
        at_line_start = i == 0 or text[i - 1] == "\n"
        if ch == "\n" and pending:
            j = i + 1
            while pending and j < n:
                term = pending[0]
                end = text.find("\n", j)
                end = n if end < 0 else end
                if text[j:end].strip() == term:
                    pending.pop(0)
                mask[j:end] = bytes([STRING]) * (end - j)
                j = end + 1
            pending = []
            i = min(j, n)
            continue
        j, kind = None, STRING
        if at_line_start and text.startswith("=begin", i):
            end = text.find("\n=end", i)
            if end < 0:
                j = n
            else:
                j = text.find("\n", end + 1)
                j = n if j < 0 else j
            kind = COMMENT
        elif ch == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            kind = COMMENT
        elif ch == "'":
            j = _end_of_string(text, i + 1, "'", True, True)
        elif ch in "\"`":
            j = _end_of_ruby_dq(text, i + 1, ch)
        elif ch == "%":
            m = _RUBY_PERCENT.match(text, i)
            prev = text[last_code] if last_code >= 0 else ""
            if m and (m.group(1) or prev == "" or prev in "(,=[{:;!&|?") and not (i > 0 and _ident(text[i - 1])):
                opener = m.group(2)
                closer = _PAIRS.get(opener, opener)
                k, depth = m.end(), 1
                while k < n:
                    c = text[k]
                    if c == "\\":
                        k += 2
                        continue
                    if c == opener and closer != opener:
                        depth += 1
                    elif c == closer:
                        depth -= 1
                        if depth == 0:
                            k += 1
                            break
                    k += 1
                j = min(k, n)
        elif ch == "<" and text.startswith("<<", i):
            m = _RUBY_HEREDOC.match(text, i)
            if m and (m.group(1) or m.group(2) or m.group(3).isupper()):
                pending.append(m.group(3))
                j = m.end()
        elif ch == "/" and _regex_allowed(text, i, last_code):
            j = _end_of_regex(text, i)
        if j is not None and j > i:
            mask[i:j] = bytes([kind]) * (j - i)
            i = j
            continue
        if not ch.isspace():
            last_code = i
        i += 1


def code_mask(text, language):
    """One byte per character: 1 code, 2 inside a string, 3 inside a comment."""
    mask = bytearray([CODE]) * len(text)
    if language == "python":
        _mask_python(text, mask)
    elif language == "ruby":
        _mask_ruby(text, mask)
    else:
        _mask_clike(text, mask, language)
    return mask


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

_CMP_FLIP = {"==": "!=", "!=": "==", "===": "!==", "!==": "===", "<": ">=", ">": "<=", "<=": ">", ">=": "<"}
_CMP_PATTERNS = (  # (pattern, JavaScript and TypeScript only)
    (re.compile(r"(?<![=!<>])(===|!==)(?!=)"), True),
    (re.compile(r"(?<![=!<>])(==|!=)(?![=~])"), False),
    (re.compile(r"(?<![<>=!])(<=|>=)(?![=>])"), False),
    (re.compile(r"(?<=\s)(<|>)(?=\s)"), False),
)
_LOGIC_SYMBOL = re.compile(r"(?<![&|])(&&|\|\|)(?![&|=])")
_LOGIC_WORD = re.compile(r"\b(and|or)\b")
_ARITH = re.compile(r"(?<=\s)([+-]=?)(?=\s)")
_NUMBER = re.compile(r"(?<![\w.$])(\d+)(?![\w.])")
_KEYWORDS_BEFORE_UNARY = {"return", "yield", "await", "case", "in", "not", "and", "or", "if", "else", "elif",
                          "while", "when", "unless", "typeof", "throw", "puts", "print", "of", "then", "do"}
_IMPORT_LINE = re.compile(r"^\s*(import|from|package|require|require_relative|#include|using)\b")
_FIRST_WORD = re.compile(r"^\s*([A-Za-z_$][\w$]*)")


def _prev_operand(san, pos):
    """True when the code just before `pos` (skipping spaces) ends an operand, so +/- there is binary."""
    k = pos - 1
    while k >= 0 and san[k] in " \t":
        k -= 1
    if k < 0:
        return False
    ch = san[k]
    if ch in ")]}\0":
        return True
    if _ident(ch) or ch == "$":
        start = k
        while start > 0 and (_ident(san[start - 1]) or san[start - 1] == "$"):
            start -= 1
        return san[start:k + 1] not in _KEYWORDS_BEFORE_UNARY
    return False


def _replace(line, start, end, new):
    return line[:start] + new + line[end:]


def _ops_on_line(line, san, language):
    """Every operator break for one line: list of (column0, operator, after, what)."""
    out = []
    if _IMPORT_LINE.match(san):
        return out
    if language == "python" and "__name__" in san:
        return out
    for pattern, js_only in _CMP_PATTERNS:
        if js_only and language not in ("javascript", "typescript"):
            continue
        for m in pattern.finditer(san):
            old = m.group(1)
            if language == "ruby" and old == "<=" and san[m.end():m.end() + 1] == ">":
                continue
            new = _CMP_FLIP[old]
            out.append((m.start(1), "comparison", _replace(line, m.start(1), m.end(1), new),
                        "flip the comparison `%s` to `%s`" % (old, new)))
    words = ("True", "False") if language == "python" else ("true", "false")
    for m in re.finditer(r"\b(%s|%s)\b" % words, san):
        old = m.group(1)
        new = words[1] if old == words[0] else words[0]
        out.append((m.start(1), "boolean", _replace(line, m.start(1), m.end(1), new),
                    "change `%s` to `%s`" % (old, new)))
    if language != "python":
        for m in _LOGIC_SYMBOL.finditer(san):
            old = m.group(1)
            new = "||" if old == "&&" else "&&"
            out.append((m.start(1), "logic", _replace(line, m.start(1), m.end(1), new),
                        "swap `%s` for `%s`" % (old, new)))
    if language in ("python", "ruby"):
        for m in _LOGIC_WORD.finditer(san):
            old = m.group(1)
            new = "or" if old == "and" else "and"
            out.append((m.start(1), "logic", _replace(line, m.start(1), m.end(1), new),
                        "swap `%s` for `%s`" % (old, new)))
    for m in _ARITH.finditer(san):
        old = m.group(1)
        if not _prev_operand(san, m.start(1)):
            continue
        new = ("-" if old[0] == "+" else "+") + old[1:]
        out.append((m.start(1), "arithmetic", _replace(line, m.start(1), m.end(1), new),
                    "swap `%s` for `%s`" % (old, new)))
    out.extend(_tight_ops(line, san, language))
    for m in _NUMBER.finditer(san):
        old = m.group(1)
        if len(old) > 1 and old.startswith("0"):
            continue
        new = str(int(old) + 1)
        out.append((m.start(1), "number", _replace(line, m.start(1), m.end(1), new),
                    "change the number %s to %s" % (old, new)))
    negated = _negate_if(line, san, language)
    if negated:
        out.append(negated)
    return out


def _match_close(san, open_index, opener="(", closer=")"):
    depth = 0
    for k in range(open_index, len(san)):
        if san[k] == opener:
            depth += 1
        elif san[k] == closer:
            depth -= 1
            if depth == 0:
                return k
    return None


def _negate_if(line, san, language):
    what = "turn the if condition around"
    if language == "python":
        m = re.match(r"^(\s*)(if|elif)\s+", san)
        if not m:
            return None
        depth, colon = 0, None
        for k in range(m.end(), len(san)):
            ch = san[k]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == ":" and depth == 0 and san[k + 1:k + 2] != "=":
                colon = k
                break
        if colon is None:
            return None
        cond = line[m.end():colon].rstrip()
        if not cond:
            return None
        return (m.end(), "negate-if", line[:m.end()] + "not (" + cond + ")" + line[m.end() + len(cond):], what)
    if language in ("javascript", "typescript", "java"):
        m = re.match(r"^(\s*(?:\}\s*)?(?:else\s+)?)if\s*\(", san)
        if not m:
            return None
        opened = m.end() - 1
        closed = _match_close(san, opened)
        if closed is None or closed == opened + 1:
            return None
        cond = line[opened + 1:closed]
        return (opened + 1, "negate-if", line[:opened + 1] + "!(" + cond + ")" + line[closed:], what)
    if language == "go":
        m = re.match(r"^(\s*(?:\}\s*)?(?:else\s+)?)if\s+", san)
        if not m:
            return None
        depth, brace, semi = 0, None, None
        for k in range(m.end(), len(san)):
            ch = san[k]
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            elif ch == ";" and depth == 0:
                semi = k
            elif ch == "{" and depth == 0:
                brace = k
                break
        if brace is None:
            return None
        start = m.end() if semi is None else semi + 1
        while start < brace and line[start] in " \t":
            start += 1
        cond = line[start:brace].rstrip()
        if not cond:
            return None
        return (start, "negate-if", line[:start] + "!(" + cond + ")" + line[start + len(cond):], what)
    if language == "ruby":
        m = re.match(r"^(\s*)(if|elsif)\s+", san)
        if not m:
            return None
        body = san.rstrip(" \t\r\x01")
        end = len(body)
        then = re.search(r"\s+then$", body)
        if then:
            end = then.start()
        cond = line[m.end():end].rstrip()
        if not cond:
            return None
        return (m.end(), "negate-if", line[:m.end()] + "!(" + cond + ")" + line[m.end() + len(cond):], what)
    return None


# ---------------------------------------------------------------------------
# operators written without spaces, and * with /
# ---------------------------------------------------------------------------

_TIGHT_CMP = re.compile(r"(?<=[\w)\]])(<|>)(?=[\w(])")
_TIGHT_ARITH = re.compile(r"(?<=[\w)\]])([+-]=?)(?=[\w(])")
_MULDIV = re.compile(r"(?<=[\w)\]])([ \t]*)([*/])([ \t]*)(?=[\w(])")
_NUMBER_TAIL = re.compile(r"(?:^|[^\w.$])\d[\d_]*(?:\.\d*)?[eE]$")


def _looks_like_markup(san):
    return "</" in san or "/>" in san


def _tight_ops(line, san, language):
    """`a<b`, `a+b`, `a*b` and `a / b`: operators between two operands, never generics, arrows or `++`."""
    out = []
    first = _FIRST_WORD.match(san)
    first = first.group(1) if first else ""
    generic = language in ("typescript", "java")
    if not _looks_like_markup(san) and not (language == "ruby" and first == "class"):
        for m in _TIGHT_CMP.finditer(san):
            old, pos = m.group(1), m.start(1)
            if generic and old == "<" and (">" in san[pos + 1:] or san[pos + 1:pos + 2].isupper()):
                continue
            if generic and old == ">" and "<" in san[:pos]:
                continue
            new = _CMP_FLIP[old]
            out.append((pos, "comparison", _replace(line, pos, pos + 1, new),
                        "flip the comparison `%s` to `%s`" % (old, new)))
    for m in _TIGHT_ARITH.finditer(san):
        old, pos = m.group(1), m.start(1)
        if not _prev_operand(san, pos) or _NUMBER_TAIL.search(san[:pos]):
            continue
        new = ("-" if old[0] == "+" else "+") + old[1:]
        out.append((pos, "arithmetic", _replace(line, pos, pos + len(old), new),
                    "swap `%s` for `%s`" % (old, new)))
    for m in _MULDIV.finditer(san):
        if bool(m.group(1)) != bool(m.group(3)):
            continue
        old, pos = m.group(2), m.start(2)
        if not _prev_operand(san, m.start(1)):
            continue
        new = "/" if old == "*" else "*"
        out.append((pos, "arithmetic", _replace(line, pos, pos + 1, new), "swap `%s` for `%s`" % (old, new)))
    return out


# ---------------------------------------------------------------------------
# what a file knows about itself: imported names, Go import blocks, declared return types
# ---------------------------------------------------------------------------

_KNOWN_MODULES = {
    "Math", "JSON", "Object", "Array", "Number", "String", "Date", "Promise", "Reflect", "Symbol", "console",
    "process", "window", "document", "path", "fs", "os", "re", "sys", "json", "math", "time", "datetime",
    "random", "itertools", "functools", "collections", "shutil", "subprocess", "logging", "strings", "fmt",
    "regexp", "strconv", "errors", "bytes", "sort", "filepath", "http", "url", "util", "crypto",
}
_GO_NUMBERS = {"int", "int8", "int16", "int32", "int64", "uint", "uint8", "uint16", "uint32", "uint64", "uintptr",
               "float32", "float64", "byte", "rune", "complex64", "complex128"}
_JAVA_NUMBERS = {"int", "long", "short", "byte", "double", "float"}
_JAVA_NOT_TYPES = {"return", "new", "else", "throw", "case", "if", "while", "for", "switch", "catch", "try", "do",
                   "yield", "assert", "await", "package", "import"}
_JAVA_SIGNATURE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|final|synchronized|abstract|native|default|strictfp)\s+)*"
    r"(?:<[^>]*>\s+)?([\w.$]+(?:<.*>)?(?:\[\])*)\s+([A-Za-z_$][\w$]*)\s*\(")
_TS_RETURN = re.compile(r"\)\s*:\s*([^{};]+?)\s*(?:\{|=>)\s*$")


def _go_zero(kind):
    kind = kind.strip()
    if kind == "string":
        return '""'
    if kind in _GO_NUMBERS:
        return "0"
    if kind == "bool":
        return "false"
    if kind in ("error", "any") or kind.startswith(("*", "[]", "map[", "chan ", "func", "interface")):
        return "nil"
    return None


def _go_result(san):
    """The zero values a Go func on this line returns ('"", nil'), "" for none, None when unknown."""
    m = re.match(r"^\s*(?:\}\s*)?(?:[\w.]+\s*(?::=|=)\s*)?(?:go\s+|defer\s+)?func\b\s*", san)
    if not m:
        m = re.search(r"\bfunc\s*(?=\()", san)
        if not m:
            return False
    starts = [m.end()]
    receiver = _match_close(san, m.end()) if san[m.end():m.end() + 1] == "(" else None
    if receiver is not None and re.match(r"\(\s*\w+\s+\*?[\w.]+\s*\)\s*[A-Za-z_]", san[m.end():]):
        starts.insert(0, receiver + 1)  # after a method's receiver, else an anonymous func
    for pos in starts:
        found = _go_signature(san, pos)
        if found is not False:
            return found
    return False


def _go_signature(san, pos):
    name = re.match(r"\s*[A-Za-z_]\w*", san[pos:])
    if name:
        pos += name.end()
    if san[pos:pos + 1] == "[":
        close = _match_close(san, pos, "[", "]")
        if close is None:
            return None
        pos = close + 1
    while pos < len(san) and san[pos] in " \t":
        pos += 1
    if san[pos:pos + 1] != "(":
        return False
    close = _match_close(san, pos)
    brace = san.rfind("{")
    if close is None or brace < close:
        return None
    result = san[close + 1:brace].strip()
    if not result:
        return ""
    if result.startswith("("):
        parts = _split_top(result[1:-1])
    else:
        parts = [result]
    zeros = []
    for part in parts:
        words = part.strip().split(None, 1)
        if not words:
            return None
        named = len(words) == 2 and _go_zero(words[0]) is None and not words[0].startswith(("chan", "map", "func"))
        zero = _go_zero(words[-1] if named else part)
        if zero is None:
            return None
        zeros.append(zero)
    return ", ".join(zeros)


def _java_result(san):
    m = _JAVA_SIGNATURE.match(san)
    if not m or m.group(1) in _JAVA_NOT_TYPES or m.group(2) in _JAVA_NOT_TYPES or "=" in san[:m.start(2)]:
        return False
    kind = m.group(1)
    if kind == "void":
        return ""
    if kind == "String":
        return '""'
    if kind in _JAVA_NUMBERS:
        return "0"
    if kind == "boolean":
        return "false"
    if kind == "char":
        return None
    return "null"


def _ts_result(san):
    m = _TS_RETURN.search(san)
    if not m:
        if re.search(r"\bfunction\b|=>\s*\{?\s*$", san):
            return None
        return False
    kind = m.group(1).strip()
    if kind == "string":
        return '""'
    if kind == "number":
        return "0"
    if kind == "boolean":
        return "false"
    if kind.endswith("[]") or kind.startswith(("Array<", "ReadonlyArray<")):
        return "[]"
    if kind in ("void", "never", "undefined") or kind.startswith("Promise<"):
        return None
    return "null"


def _split_top(text, sep=","):
    """Split at `sep` outside brackets; offsets kept by returning the raw parts."""
    parts, depth, last = [], 0, 0
    for k, ch in enumerate(text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[last:k])
            last = k + 1
    parts.append(text[last:])
    return parts


def _names_in(text):
    return {w for w in re.findall(r"[A-Za-z_$][\w$]*", text) if w not in ("as", "type", "from", "import")}


def _file_context(infos, language):
    """Per file: names that are modules (never a chain's receiver), Go import blocks, return types."""
    modules = set(_KNOWN_MODULES)
    import_block = [False] * len(infos)
    ret = [None] * len(infos)
    in_import = False
    current = None
    for index, info in enumerate(infos):
        san, line = info["san"], info["line"]
        if language == "python":
            m = re.match(r"^\s*import\s+(.+)$", san)
            if m:
                for part in m.group(1).split(","):
                    words = part.split()
                    if words:
                        modules.add(words[-1] if "as" in words else words[0].split(".")[0])
            m = re.match(r"^\s*from\s+\S+\s+import\s+(.+)$", san)
            if m:
                modules |= _names_in(m.group(1))
        elif language in ("javascript", "typescript"):
            m = re.match(r"^\s*import\s+(.*?)\s+from\b", san)
            if m:
                modules |= _names_in(m.group(1))
            m = re.match(r"^\s*(?:const|let|var)\s+(.+?)\s*=\s*require\s*\(", san)
            if m:
                modules |= _names_in(m.group(1))
        elif language == "go":
            stripped = san.strip()
            if re.match(r"^import\s*\($", stripped):
                in_import = True
                import_block[index] = True
                continue
            if in_import:
                import_block[index] = True
                if stripped.startswith(")"):
                    in_import = False
            if in_import or stripped.startswith("import"):
                import_block[index] = True
                m = re.search(r"(?:([A-Za-z_]\w*)\s+)?\"([^\"]+)\"", line)
                if m:
                    modules.add(m.group(1) or m.group(2).rsplit("/", 1)[-1])
        elif language == "java":
            m = re.match(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", san)
            if m:
                modules.add(m.group(1).rsplit(".", 1)[-1])
        found = False
        if language == "go":
            found = _go_result(san)
        elif language == "java":
            found = _java_result(san)
        elif language == "typescript":
            found = _ts_result(san)
        if found is not False:
            current = found
        ret[index] = current
    return {"modules": modules, "import_block": import_block, "ret": ret}


# ---------------------------------------------------------------------------
# return values
# ---------------------------------------------------------------------------

_EMPTY_VALUES = {"None", "null", "undefined", "nil", '""', "''", "``", "0", "0.0", "[]", "{}", "()", "false",
                 "False", "b''", 'b""', "new ArrayList<>()", "List.of()", "Collections.emptyList()",
                 "Optional.empty()", "void 0"}
_STRING_CALLS = {
    "strip", "lstrip", "rstrip", "lower", "upper", "title", "capitalize", "casefold", "swapcase", "join", "replace",
    "format", "ljust", "rjust", "center", "zfill", "trim", "trimStart", "trimEnd", "toLowerCase", "toUpperCase",
    "toLocaleLowerCase", "toLocaleUpperCase", "replaceAll", "padStart", "padEnd", "toString", "toFixed", "repeat",
    "normalize", "substring", "substr", "charAt", "toISOString", "stringify", "encodeURIComponent",
    "decodeURIComponent", "downcase", "upcase", "gsub", "sub", "squeeze", "chomp", "chop", "to_s", "str", "String",
    "dumps", "Sprintf", "sprintf",
}
_NUMBER_CALLS = {"len", "length", "size", "count", "indexOf", "lastIndexOf", "findIndex", "int", "float", "round",
                 "abs", "sum", "floor", "ceil", "parseInt", "parseFloat", "Number", "to_i", "to_f", "trunc"}
_LIST_CALLS = {"split", "map", "filter", "sorted", "list", "keys", "values", "entries", "flatMap", "splitlines",
               "findall", "to_a", "select", "reject", "sort_by", "uniq", "compact", "flatten", "from", "tolist"}
_BOOL_CALLS = {"startswith", "endswith", "isdigit", "isalpha", "isalnum", "isspace", "islower", "isupper",
               "includes", "startsWith", "endsWith", "has", "test", "some", "every", "isinstance", "hasattr",
               "callable", "any", "all", "isArray", "isNaN", "isFinite", "exists", "contains", "matches",
               "equals", "isEmpty"}
_COMPARE_TOP = re.compile(r"===|!==|==|!=|<=|>=|(?<![<>=\-])[<>](?![<>=])|\bnot\b|\bin\b|\bis\b|^!")


def _last_name(s):
    """The name of the call or property an expression ends with (`a.b(c)` gives `b`), or ""."""
    s = s.rstrip().rstrip("!")
    if s.endswith(")"):
        depth = 0
        for k in range(len(s) - 1, -1, -1):
            if s[k] == ")":
                depth += 1
            elif s[k] == "(":
                depth -= 1
                if depth == 0:
                    s = s[:k].rstrip()
                    break
        else:
            return ""
    m = re.search(r"([A-Za-z_$][\w$]*)[!?]?$", s)
    return m.group(1) if m else ""


def _top_level(s):
    """The expression with everything inside brackets blanked, to look for operators at the top."""
    out, depth = [], 0
    for ch in s:
        if ch in "([{":
            depth += 1
            out.append(" ")
        elif ch in ")]}":
            depth -= 1
            out.append(" ")
        else:
            out.append(ch if depth == 0 else " ")
    return "".join(out)


def _expr_kind(expr, san):
    """string, bytes, number, bool, list, dict or None: a guess at what a returned expression is."""
    top = _top_level(san)
    if _COMPARE_TOP.search(top.strip()):
        return "bool"
    if san.startswith("\0"):
        return "bytes" if re.match(r"^(?:[rR]?[bB]|[bB][rR])['\"]", expr) else "string"
    if re.fullmatch(r"-?\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?[lLfFdD]?", expr):
        return "number"
    if "\0" in top and re.search(r"\+|%", top):
        return "string"
    name = _last_name(san)
    if name in _BOOL_CALLS:
        return "bool"
    if name in _STRING_CALLS or san.startswith(("re.sub(", "str(", "String(", "f\0")):
        return "string"
    if name in _NUMBER_CALLS:
        return "number"
    if re.search(r"(?<=[\w)\]\s])(?:-|\*|/|%)(?=[\w(\s])", top) and not top.lstrip().startswith("-"):
        return "number"
    if expr.startswith("[") or name in _LIST_CALLS:
        return "list"
    if expr.startswith("{"):
        return "dict"
    return None


def _empty_for(expr, san, language, declared):
    if language in ("go", "java"):
        return declared or None
    if language == "typescript" and declared:
        return declared
    kind = _expr_kind(expr, san)
    null = {"python": "None", "ruby": "nil"}.get(language, "null")
    if kind == "string":
        return '""'
    if kind == "bytes":
        return 'b""'
    if kind == "number":
        return "0"
    if kind == "bool":
        return "False" if language == "python" else "false"
    if kind == "list":
        return "[]"
    if kind == "dict" and language in ("python", "ruby"):
        return "{}"
    return null


def _expr_end(san, start, language):
    depth, i, n = 0, start, len(san)
    while i < n:
        ch = san[i]
        if ch == "\x01":
            break
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif ch == ";" and depth == 0:
            break
        elif ch in " \t" and depth == 0 and language == "ruby" and \
                re.match(r"[ \t]+(if|unless|while|until|rescue)\b", san[i:]):
            break
        i += 1
    if depth != 0:
        return None
    end = i
    while end > start and san[end - 1] in " \t":
        end -= 1
    if end == start:
        return None
    body = san[start:end]
    if body.endswith(_ENDS_CONTINUED) or body.endswith(("and", "or", "not")) and language in ("python", "ruby"):
        return None
    return end


def _return_ops(line, san, language, declared, continues):
    out = []
    for m in re.finditer(r"(?<![\w$.])return\b", san):
        k = m.end()
        while k < len(san) and san[k] in " \t":
            k += 1
        if k == m.end() and san[k:k + 1] not in ("(", "\0", "[", "{"):
            continue
        if k >= len(san) or san[k] in ";}\x01":
            continue
        end = _expr_end(san, k, language)
        if end is None or (continues and end == len(san.rstrip(" \t\x01"))):
            continue
        expr = line[k:end]
        if re.sub(r"\s+", "", expr) in _EMPTY_VALUES:
            continue
        if language in ("python", "ruby", "javascript", "typescript") and "," in _top_level(san[k:end]):
            continue  # several values (a tuple): one empty value would only break the unpacking
        empty = _empty_for(expr, san[k:end], language, declared)
        if not empty or re.sub(r"\s+", "", empty) == re.sub(r"\s+", "", expr):
            continue
        out.append((k, "return-value", line[:k] + empty + line[end:],
                    "return %s instead of `%s`" % (empty, _short(expr))))
    return out


def _short(text, size=40):
    text = text.strip()
    return text if len(text) <= size else text[:size - 3] + "..."


# ---------------------------------------------------------------------------
# removing one call from a chain, swapping two arguments, indexes and slices
# ---------------------------------------------------------------------------

_NOT_CALLS = {"if", "elif", "for", "while", "switch", "catch", "return", "function", "def", "func", "class", "typeof",
              "sizeof", "and", "or", "not", "in", "with", "assert", "super", "until", "unless", "when", "case", "lambda",
              "await", "yield", "throw", "raise", "new", "print", "puts", "else", "do", "try", "match", "fn"}
_COMMUTATIVE = {"max", "min", "Max", "Min", "hypot", "gcd", "lcm", "isEqual", "equal", "equals", "deepEqual",
                "strictEqual", "notEqual", "assertEqual", "assertEquals", "assertNotEqual", "eq", "is", "Equal",
                "DeepEqual", "union", "intersection", "fmax", "fmin", "isclose", "same"}
_BUILTIN_TYPES = {"list", "dict", "tuple", "set", "frozenset", "float", "int", "type", "Exception", "None", "nil",
                  "null", "undefined"}
_SAME_KIND_CALLS = {  # calls that give back the same kind of value, so removing one keeps the chain working
    "strip", "lstrip", "rstrip", "lower", "upper", "title", "capitalize", "casefold", "swapcase", "replace", "trim",
    "trimStart", "trimEnd", "trimLeft", "trimRight", "toLowerCase", "toUpperCase", "toLocaleLowerCase",
    "toLocaleUpperCase", "replaceAll", "normalize", "padStart", "padEnd", "downcase", "upcase", "gsub", "sub",
    "squeeze", "chomp", "chop", "reverse", "sort", "filter", "map", "slice", "concat", "uniq", "compact", "flatten",
    "select", "reject", "sort_by", "distinct", "copy", "ljust", "rjust", "center", "zfill", "expandtabs",
    "toSorted", "toReversed", "with", "repeat", "substring", "substr", "TrimSpace", "ToLower", "ToUpper",
}
_INDEX_NAMES = re.compile(
    r"^(?:[ijkmnxyz]|ix|idx|index|pos|position|offset|at|start|end|stop|lo|hi|low|high|mid|left|right|cur|"
    r"count|first|last|num\w*|n_\w+|\w+_(?:i|ix|idx|index|pos|count|n|at|offset|start|end|no|num))$|"
    r"^\w*(?:Index|Idx|Pos|Offset|Count)$")
_TYPE_WORDS = {"int", "long", "byte", "char", "short", "float", "double", "boolean", "bool", "String", "string",
               "number", "str", "bytes", "object", "any", "map", "chan", "func", "rune", "uint", "error"}
_SLICE_CALL = re.compile(r"\.(slice|substring|substr|subList|subarray)\s*\(")


def _ident_before(san, k):
    """(word, start) for the identifier ending at index k, or (None, None)."""
    if k < 0 or not (_ident(san[k]) or san[k] == "$"):
        return None, None
    start = k
    while start > 0 and (_ident(san[start - 1]) or san[start - 1] == "$"):
        start -= 1
    return san[start:k + 1], start


def _chain_ops(line, san, language, modules):
    out = []
    for m in re.finditer(r"\.([A-Za-z_$][\w$]*[!?]?)", san):
        dot, name_end = m.start(), m.end()
        rec = dot - 1
        if rec >= 0 and san[rec] in "!?" and language != "ruby":
            rec -= 1
        if rec < 0:
            continue
        if san[rec] in ")]":
            after_call = True
        else:
            word, start = _ident_before(san, rec)
            if not word or word[0].isdigit():
                continue
            member = start > 0 and san[start - 1] == "."
            if not member and (word in modules or word[0].isupper() or word in ("super", "self", "this")):
                continue
            after_call = member and language == "ruby"
        if san[name_end:name_end + 1] == "(":
            close = _match_close(san, name_end)
            if close is None:
                continue
            end = close + 1
        elif language == "ruby" and m.group(1)[-1] not in "!?" and \
                re.match(r"\s*$|\s*[.)\],;}]|\s+(?:if|unless|and|or|then)\b|\s*(?:[-+*/<>&|?:]|==|!=)",
                         san[name_end:]):
            end = name_end  # a call without brackets, not followed by a block, arguments or `=`
        else:
            continue
        chained = re.match(r"[!?]?\s*\.\s*[A-Za-z_$]", san[end:])
        if not (after_call or chained):
            continue
        if m.group(1).rstrip("!?") in _NO_CHAIN_REMOVE:
            continue  # a conversion: removing it usually crashes or changes nothing
        if chained and m.group(1).rstrip("!?") not in _SAME_KIND_CALLS:
            continue  # a call in the middle that changes the kind of value: removing it only crashes
        out.append((dot, "chain-call", line[:dot] + line[end:],
                    "remove the call `%s` from the chain" % _short(line[dot:end])))
    return out


def _simple_arg(text, san):
    text = text.strip()
    if not text:
        return False
    if re.fullmatch(r"[A-Za-z_$][\w$]*", text):
        return text not in _NOT_CALLS and text not in ("function", "void")
    if re.fullmatch(r"-?\d[\d_]*(?:\.\d+)?", text):
        return True
    core = san.strip()
    if core and set(core) == {"\0"}:
        return not text.startswith(('"""', "'''")) and text[0] in "'\"`/"
    return False


def _swap_ops(line, san, language):
    out = []
    for m in re.finditer(r"([A-Za-z_$][\w$]*)[!?]?\(", san):
        name, open_ = m.group(1), m.end() - 1
        if name in _NOT_CALLS or name in _COMMUTATIVE or name in _LOOKUPS or name in _QUIET_CALLS:
            continue
        before = san[:m.start(1)].rstrip()
        prev = re.search(r"([A-Za-z_$][\w$]*)$", before)
        if prev and prev.group(1) in ("def", "function", "func", "fn", "class", "fun"):
            continue
        close = _match_close(san, open_)
        if close is None:
            continue
        rest = san[close + 1:].lstrip()
        if rest.startswith(("{", "=>")) or (language == "python" and rest.startswith(":") and "lambda" not in before):
            continue
        inner = san[open_ + 1:close]
        parts = _split_top(inner)
        if len(parts) != 2:
            continue
        a_start = open_ + 1
        b_start = a_start + len(parts[0]) + 1
        spans = []
        for start, part in ((a_start, parts[0]), (b_start, parts[1])):
            lead = len(part) - len(part.lstrip())
            text = part.strip()
            spans.append((start + lead, start + lead + len(text)))
        a, b = (line[s:e] for s, e in spans)
        if any(t in _TYPE_WORDS or t in _BUILTIN_TYPES or t[:1].isupper() for t in (a, b)):
            continue  # a type or a class name: swapping only crashes
        if a == b or not _simple_arg(a, san[spans[0][0]:spans[0][1]]) or \
                not _simple_arg(b, san[spans[1][0]:spans[1][1]]):
            continue
        after = line[:spans[0][0]] + b + line[spans[0][1]:spans[1][0]] + a + line[spans[1][1]:]
        out.append((open_ + 1, "argument-swap", after, "swap the arguments of `%s(%s, %s)`" % (name, _short(a, 20),
                                                                                             _short(b, 20))))
    return out


def _plus_one(line, start, end):
    text = line[start:end]
    return line[:start] + text + " + 1" + line[end:]


def _bound_name(text):
    text = text.strip()
    return bool(re.fullmatch(r"[A-Za-z_][\w]*", text)) and text not in _TYPE_WORDS and not text[0].isupper() \
        and text not in _NOT_CALLS and text not in ("None", "nil", "null", "true", "false", "True", "False")


def _index_ops(line, san, language):
    out = []
    for p, ch in enumerate(san):
        if ch != "[" or p == 0:
            continue
        c = san[p - 1]
        if _ident(c) or c == "$":
            word, _start = _ident_before(san, p - 1)
            if word[0].isdigit() or word in _TYPE_WORDS or word[0].isupper():
                continue
        elif c not in ")]":
            continue
        close = _match_close(san, p, "[", "]")
        if close is None or close == p + 1:
            continue
        inner = san[p + 1:close]
        if language in ("python", "go") and ":" in _top_level(inner):
            parts = _split_top(inner, ":")
            if len(parts) not in (2, 3) or (language == "go" and len(parts) != 2):
                continue
            starts = [p + 1, p + 1 + len(parts[0]) + 1]
            for which, (start, part) in enumerate(zip(starts, parts[:2])):
                lead = len(part) - len(part.lstrip())
                text = part.strip()
                if not text:
                    if which == 0:
                        new = line[:start] + "1" + line[start:]
                        out.append((start, "slice", new, "start the slice at 1 instead of the beginning"))
                    elif language == "python":
                        new = line[:start] + "-1" + line[start + len(part):]
                        out.append((start, "slice", new, "end the slice one before the end"))
                elif _bound_name(text):
                    s = start + lead
                    out.append((s, "slice", _plus_one(line, s, s + len(text)),
                                "move the slice bound `%s` to `%s + 1`" % (text, text)))
            continue
        if language == "ruby" and ".." in inner:
            continue
        text = line[p + 1:close]
        if _bound_name(text) and _INDEX_NAMES.match(text.strip()):
            s = p + 1 + len(text) - len(text.lstrip())
            out.append((s, "index", _plus_one(line, s, s + len(text.strip())),
                        "look one place further: `[%s]` to `[%s + 1]`" % (text.strip(), text.strip())))
    if language != "python":
        for m in _SLICE_CALL.finditer(san):
            open_ = m.end() - 1
            close = _match_close(san, open_)
            if close is None:
                continue
            parts = _split_top(san[open_ + 1:close])
            start = open_ + 1
            for part in parts[:2]:
                lead = len(part) - len(part.lstrip())
                text = line[start + lead:start + lead + len(part.strip())]
                if _bound_name(text):
                    s = start + lead
                    out.append((s, "slice", _plus_one(line, s, s + len(text)),
                                "move the `%s` bound `%s` to `%s + 1`" % (m.group(1), text, text)))
                start += len(part) + 1
    return out


# ---------------------------------------------------------------------------
# string literals and regexes
# ---------------------------------------------------------------------------

# calls whose arguments name a key, a module, a file or a setting: (name -> argument positions, None for all)
_LOOKUPS = {
    "get": {0}, "pop": {0}, "setdefault": {0}, "has": {0}, "getattr": {1}, "hasattr": {1}, "setattr": {1},
    "delattr": {1}, "getenv": {0}, "Getenv": {0}, "LookupEnv": {0}, "Setenv": {0}, "putenv": {0},
    "import_module": None, "__import__": None, "require": None, "import": None, "require_relative": None,
    "load": None, "autoload": None, "getItem": {0}, "setItem": {0}, "removeItem": {0}, "getAttribute": {0},
    "setAttribute": {0}, "hasAttribute": {0}, "removeAttribute": {0}, "querySelector": None,
    "querySelectorAll": None, "getElementById": None, "getElementsByClassName": None, "getElementsByTagName": None,
    "closest": None, "hasOwnProperty": {0}, "addEventListener": {0}, "removeEventListener": {0}, "on": {0},
    "once": {0}, "off": {0}, "emit": {0}, "fetch": None, "getOrDefault": {0}, "containsKey": {0}, "put": {0},
    "getProperty": {0}, "getString": {0}, "getInt": {0}, "getLong": {0}, "getBoolean": {0}, "getDouble": {0},
    "getParameter": {0}, "getHeader": {0}, "forName": None, "getResource": None, "getResourceAsStream": None,
    "getMethod": {0}, "getField": {0}, "getDeclaredField": {0}, "getDeclaredMethod": {0}, "dig": None,
    "send": {0}, "public_send": {0}, "respond_to": {0}, "instance_variable_get": {0}, "const_get": {0},
    "key": {0}, "FormValue": {0}, "PostFormValue": {0}, "Get": {0}, "Set": {0}, "Del": {0}, "FieldByName": {0},
    "MethodByName": {0}, "Lookup": {0}, "Value": {0}, "getLogger": None, "encode": None, "decode": None,
    "open": None, "Open": None, "OpenFile": None, "Create": None, "ReadFile": None, "WriteFile": None,
    "readFile": None, "readFileSync": None, "writeFile": None, "writeFileSync": None, "existsSync": None,
    "Path": None, "resolve": None, "Join": None, "environ": None,
}
# calls whose text is a message (logs, output, errors): never changed
_QUIET_CALLS = {"print", "println", "printf", "Println", "Printf", "Print", "Fprintf", "Fprintln", "Fprint", "puts",
                "p", "pp", "log", "info", "debug", "warn", "warning", "error", "critical", "exception", "trace",
                "fatal", "Errorf", "Fatalf", "Fatal", "Panicf", "panic", "raise", "fail", "write", "Logf"}
_REGEX_CALLS = {
    "python": re.compile(r"^(?:re|regex)\.(?:compile|match|search|fullmatch|sub|subn|split|findall|finditer)$"),
    "javascript": re.compile(r"^(?:new\s+)?RegExp$"),
    "go": re.compile(r"^regexp\.(?:MustCompile|Compile|MatchString|MustCompilePOSIX|CompilePOSIX|Match)$"),
    "java": re.compile(r"^(?:Pattern\.(?:compile|matches)|.*\.(?:matches|replaceAll|replaceFirst|split))$"),
    "ruby": re.compile(r"^Regexp\.(?:new|compile)$"),
}
_REGEX_CALLS["typescript"] = _REGEX_CALLS["javascript"]
# text that is an address or a protocol word, not behaviour: URLs, paths, MIME types, HTTP methods, encodings
_ADDRESS_TEXT = re.compile(
    r"^(?:[A-Za-z][\w+.-]*://|/|\./|\.\./|~/)|"
    r"^(?:application|text|image|audio|video|multipart|font)/[\w.+-]+(?:;.*)?$|"
    r"^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|TRACE)$|"
    r"^(?i:utf-?8|utf-?16|ascii|latin-?1|iso-8859-1)$")
_NO_CHAIN_REMOVE = {"encode", "decode", "toString", "to_s", "to_str", "valueOf", "toJSON"}
_SKIP_KEYWORD_ARGS = {"encoding", "errors", "mode", "newline", "level", "stacklevel", "dtype", "file", "path"}


def _enclosing_call(san, pos):
    """(callee text, argument position) of the innermost call around `pos` on this line, else (None, None)."""
    stack = []
    for k in range(pos):
        ch = san[k]
        if ch in "([{":
            stack.append(k)
        elif ch in ")]}" and stack:
            stack.pop()
    if not stack or san[stack[-1]] != "(":
        return None, None
    open_ = stack[-1]
    index = 0
    depth = 0
    for k in range(open_ + 1, pos):
        ch = san[k]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            index += 1
    m = re.search(r"(?:\b(new)\s+)?([A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*)\s*[!?]?\s*$", san[:open_])
    if not m:
        return "", index
    callee = re.sub(r"\s+", "", m.group(2))
    return ("new " + callee if m.group(1) else callee), index


def _quiet_callee(callee):
    last = callee.rsplit(".", 1)[-1].replace("new ", "")
    return last in _QUIET_CALLS or last.endswith(("Error", "Exception")) or callee in ("errors.New",) or \
        callee.startswith(("console.", "logging.", "logger.", "log.", "LOG.", "System.out.", "System.err."))


def _lookup_callee(callee, index):
    last = callee.rsplit(".", 1)[-1]
    if callee.endswith(("path.join", "Path.join", "filepath.Join", "path.resolve")):
        return True
    if last == "join" or last == "resolve":
        return False
    if last not in _LOOKUPS:
        return False
    where = _LOOKUPS[last]
    return where is None or index in where


def _neighbours(san, start, end):
    k = start - 1
    while k >= 0 and san[k] in " \t":
        k -= 1
    prev = san[k] if k >= 0 else ""
    prev_word = re.search(r"([A-Za-z_$][\w$]*)\s*$", san[:start])
    j = end
    while j < len(san) and san[j] in " \t":
        j += 1
    nxt = san[j:j + 2]
    next_word = re.match(r"\s*([A-Za-z_$][\w$]*)", san[end:])
    return prev, k, (prev_word.group(1) if prev_word else ""), nxt, (next_word.group(1) if next_word else "")


def _string_change(body, char_literal=False):
    """A different value of the same kind for a non-empty literal body, or None."""
    if not body:
        return None
    if len(body) == 1:
        return None if body == "\\" else ("-" if body == "_" else "_")
    if char_literal:
        return None
    if body[0] in "%{}\\$#@<>":
        return "_" + body
    return ("-" if body[0] == "_" else "_") + body[1:]


def _regex_variants(body, shorthand=True):
    """Behaviour-changing edits that keep a regex valid: [(new body, what)]. Empty when unsure."""
    out = []
    n, i, atom, depth, bars = len(body), 0, False, 0, []
    while i < n:
        ch = body[i]
        if ch == "\\":
            if i + 1 >= n:
                return []
            nxt = body[i + 1]
            if shorthand and nxt in "dDwWsS":
                out.append((body[:i + 1] + nxt.swapcase() + body[i + 2:],
                            "change the class `\\%s` to `\\%s`" % (nxt, nxt.swapcase())))
            if shorthand and nxt == "b":
                out.append((body[:i] + body[i + 2:], "drop the word edge `\\b`"))
                atom = False
                i += 2
                continue
            atom = True
            i += 2
            continue
        if ch == "[":
            j = i + 1
            negated = body[j:j + 1] == "^"
            if negated:
                j += 1
            k = j + 1 if body[j:j + 1] == "]" else j
            while k < n and body[k] != "]":
                if body[k] == "\\":
                    k += 1
                elif body[k] == "[":
                    return []
                k += 1
            if k >= n:
                return []
            content = body[j:k]
            if content and not content.startswith("]"):
                if negated:
                    out.append((body[:i + 1] + body[i + 2:], "match the opposite characters: `[^%s]` to `[%s]`"
                                % (content, content)))
                else:
                    out.append((body[:i + 1] + "^" + body[i + 1:], "match the opposite characters: `[%s]` to "
                                                                       "`[^%s]`" % (content, content)))
            atom = True
            i = k + 1
            continue
        if ch == "(":
            depth += 1
            atom = False
            i += 2 if body.startswith("(?", i) else 1
            continue
        if ch == ")":
            depth -= 1
            atom = True
        elif ch == "|":
            if depth == 0:
                bars.append(i)
            atom = False
        elif ch in "^$":
            out.append((body[:i] + body[i + 1:], "drop the anchor `%s`" % ch))
            atom = False
        elif ch in "+*?" and atom:
            new, what = {"+": ("{2,}", "need two or more: `+` to `{2,}`"), "*": ("+", "need one or more: `*` to `+`"),
                         "?": ("", "make the optional part required (drop `?`)")}[ch]
            out.append((body[:i] + new + body[i + 1:], what))
            atom = False
        elif ch == "{" and atom and re.match(r"\{\d+(?:,\d*)?\}", body[i:]):
            count = re.match(r"\{\d+(?:,\d*)?\}", body[i:]).group(0)
            out.append((body[:i] + body[i + len(count):], "drop the count `%s`" % count))
            atom = False
            i += len(count)
            continue
        else:
            atom = True
        i += 1
    if depth != 0:
        return []
    if bars:
        edges = [-1] + bars + [n]
        parts = [body[edges[k] + 1:edges[k + 1]] for k in range(len(edges) - 1)]
        if all(parts):
            for k, part in enumerate(parts):
                rest = "|".join(parts[:k] + parts[k + 1:])
                out.append((rest, "drop the alternative `%s`" % _short(part, 20)))
    seen, kept = set(), []
    for new, what in out:
        if new and new != body and new not in seen and not new.startswith(("*", "/")) and \
                _regex_still_valid(body, new):
            seen.add(new)
            kept.append((new, what))
    return kept


def _regex_still_valid(old, new):
    """False only when Python's regex engine reads the old pattern but not the new one."""
    try:
        re.compile(old)
    except (re.error, OverflowError, RecursionError):
        return True
    try:
        re.compile(new)
    except (re.error, OverflowError, RecursionError):
        return False
    return True


def _literal(tok, language):
    """(open, body, close, kind) for one literal token; kind: string, char, regex, or None to leave it."""
    if language == "python":
        m = _PY_STR.match(tok)
        if not m or len(m.group(2)) == 3 or not tok.endswith(m.group(2)) or len(tok) < m.end() + 1:
            return None
        head = m.end()
        return tok[:head], tok[head:-1], tok[-1], ("raw" if "r" in (m.group(1) or "").lower() else "string")
    q = tok[:1]
    if len(tok) < 2:
        return None
    if q == "/" and language in ("javascript", "typescript", "ruby"):
        last = tok.rfind("/")
        if last <= 0:
            return None
        return "/", tok[1:last], tok[last:], "regex"
    if language == "java" and tok.startswith('"""'):
        return None
    if language == "ruby" and q not in "'\"":
        return None
    if q not in "'\"`" or not tok.endswith(q):
        return None
    if q == "`" and language == "go":
        return q, tok[1:-1], q, "raw"
    if q == "'" and language in ("go", "java"):
        return q, tok[1:-1], q, "char"
    return q, tok[1:-1], q, "string"


def _literal_ops(line, san, info, language, keep_print):
    out = []
    n = len(san)
    i = 0
    spans = []
    while i < n:
        if san[i] == "\0":
            j = i
            while j < n and san[j] == "\0":
                j += 1
            spans.append((i, j))
            i = j
        else:
            i += 1
    for start, end in spans:
        if (start == 0 and info["starts_inside"]) or (end == len(line) and info["ends_inside"]):
            continue
        found = _literal(line[start:end], language)
        if not found:
            continue
        opener, body, closer, kind = found
        if "\n" in body:
            continue
        if not san[:start].strip() and not san[end:].strip(" \t;,\x01)"):
            continue  # a string standing alone (a docstring, 'use strict', one item of a longer list)
        prev, prev_at, prev_word, nxt, next_word = _neighbours(san, start, end)
        if nxt.startswith(":") and not nxt.startswith("::") and prev in ("", "{", ",", "("):
            continue  # an object or dict key
        if nxt.startswith("=>") or (language == "ruby" and prev == ":"):
            continue  # a Ruby hash key or symbol
        if prev == "[" and nxt.startswith("]") and prev_at > 0 and \
                (_ident(san[prev_at - 1]) or san[prev_at - 1] in ")]$\0"):
            continue  # a lookup: x["key"]
        if prev_word == "from" or (language == "python" and next_word in ("in", "not")):
            continue  # a module path, or a key tested with `in`
        if language == "typescript" and ((prev == "|" and san[prev_at - 1:prev_at] != "|") or
                                         (nxt.startswith("|") and not nxt.startswith("||"))):
            continue  # a literal type
        if language == "python" and re.search(r"\b(%s)\s*=\s*$" % "|".join(sorted(_SKIP_KEYWORD_ARGS)),
                                               san[:start]):
            continue
        callee, index = _enclosing_call(san, start)
        if callee:
            if _quiet_callee(callee):
                last = callee.rsplit(".", 1)[-1]
                if not (keep_print and last in ("print", "println", "Println", "Printf", "Print", "puts", "printf")):
                    continue
            if _lookup_callee(callee, index):
                continue
        regex_call = bool(callee) and index == 0 and bool(_REGEX_CALLS[language].match(callee))
        what_kind = "regex" if kind == "regex" or regex_call else kind
        changed = False
        if what_kind == "regex":
            plain = kind in ("raw", "regex") or "\\" not in body
            flags = closer[1:] if kind == "regex" else ""
            for new, what in (_regex_variants(body, shorthand=kind in ("raw", "regex")) if plain else []):
                after = line[:start] + opener + new + closer + line[end:]
                out.append((start, "regex", after, "regex `%s`: %s" % (_short(body, 30), what)))
                changed = True
            for flag in flags:
                if flag in "gi":
                    new_closer = closer.replace(flag, "", 1)
                    after = line[:start] + opener + body + new_closer + line[end:]
                    out.append((start, "regex", after, "regex `%s`: drop the `%s` flag" % (_short(body, 30), flag)))
                    changed = True
            if kind == "regex" or changed:
                continue
        if kind == "raw" and language == "go":
            continue  # Go raw strings: struct tags and long text
        if _ADDRESS_TEXT.match(body):
            continue  # an address, a path or a protocol word
        new = _string_change(body, char_literal=kind == "char")
        if new is None:
            continue
        after = line[:start] + opener + new + closer + line[end:]
        out.append((start, "string", after, "change the text %s to %s" % (_short(opener + body + closer, 30),
                                                                        _short(opener + new + closer, 30))))
    return out


_NEXT_LINE_CONTINUES = (".", "?.", "&&", "||", "+ ", "- ", "* ", "/ ", ": ")


def _more_ops(index, infos, language, ctx, keep_print):
    """The breaks for small real code: return values, strings, regexes, chains, arguments, indexes."""
    info = infos[index]
    line, san = info["line"], info["san"]
    if _IMPORT_LINE.match(san) or ctx["import_block"][index]:
        return []
    if language == "python" and ("__name__" in san or "__all__" in san):
        return []
    stripped = info["body"].strip()
    first = _FIRST_WORD.match(stripped)
    first = first.group(1) if first else ""
    if (stripped.startswith("@") and language != "ruby") or first in ("raise", "throw", "assert"):
        return []  # a decorator or annotation (in Ruby, @ starts an instance variable)
    if language == "typescript" and first in ("type", "interface", "declare"):
        return []
    if language == "ruby" and first in ("require", "require_relative", "load", "include", "extend"):
        return []
    log, output = _LOG[language].match(stripped), _OUTPUT[language].match(stripped)
    if log or (output and not keep_print):
        return []
    out = []
    following = next((other for other in infos[index + 1:] if other["has_code"]), None)
    continues = following is not None and language != "python" and \
        following["body"].strip().startswith(_NEXT_LINE_CONTINUES)
    out.extend(_return_ops(line, san, language, ctx["ret"][index], continues))
    out.extend(_chain_ops(line, san, language, ctx["modules"]))
    out.extend(_swap_ops(line, san, language))
    out.extend(_index_ops(line, san, language))
    if not _looks_like_markup(san):
        out.extend(_literal_ops(line, san, info, language, keep_print))
    return out


# ---------------------------------------------------------------------------
# removing a whole statement line
# ---------------------------------------------------------------------------

_NO_DELETE = {
    "python": {"def", "class", "import", "from", "if", "elif", "else", "for", "while", "try", "except",
               "finally", "with", "async", "global", "nonlocal", "lambda", "match", "case"},
    "javascript": {"const", "let", "var", "function", "class", "import", "export", "interface", "type", "enum",
                   "declare", "namespace", "if", "else", "for", "while", "do", "switch", "case", "default",
                   "try", "catch", "finally", "async", "abstract", "public", "private", "protected",
                   "readonly", "static", "module"},
    "go": {"package", "import", "func", "type", "var", "const", "if", "for", "switch", "select", "case",
           "default", "else", "goto", "fallthrough"},
    "ruby": {"def", "class", "module", "if", "elsif", "else", "unless", "while", "until", "for", "case",
             "when", "in", "begin", "rescue", "ensure", "end", "require", "require_relative", "include",
             "extend", "prepend", "attr_reader", "attr_writer", "attr_accessor", "private", "protected",
             "public", "module_function", "then", "do", "alias", "undef", "BEGIN", "END", "__END__"},
    "java": {"package", "import", "public", "private", "protected", "static", "final", "abstract", "class",
             "interface", "enum", "record", "if", "else", "for", "while", "do", "switch", "case", "default",
             "try", "catch", "finally", "throw", "var", "synchronized", "assert"},
}
_NO_DELETE["typescript"] = _NO_DELETE["javascript"]
_ENDS_CONTINUED = tuple("{([,.+-*/%&|^<>=?:\\")
_STARTS_CONTINUED = tuple("})].?:+-*/%&|^<>=!,")
_JAVA_DECL = re.compile(r"^\s*(?:final\s+)?[A-Za-z_][\w.]*(?:<[^;=]*>)?(?:\[\])*\s+[A-Za-z_]\w*\s*(?:=|;)")
_OUTPUT = {
    "python": re.compile(r"^(print\s*\(|sys\.stdout\.write\s*\()"),
    "javascript": re.compile(r"^(console\.log\s*\(|process\.stdout\.write\s*\()"),
    "go": re.compile(r"^fmt\.(Print|Println|Printf|Fprint|Fprintln|Fprintf)\s*\("),
    "ruby": re.compile(r"^(puts|print|p|pp)\b|^\$stdout\."),
    "java": re.compile(r"^System\.out\."),
}
_LOG = {
    "python": re.compile(r"^((logging|logger|log|_log|LOG|_logger|LOGGER|self\.log|self\.logger)\.\w+\s*\(|"
                         r"warnings\.warn\s*\(|sys\.stderr\.write\s*\()"),
    "javascript": re.compile(r"^(console\.(error|warn|info|debug|trace)\s*\(|(logger|log)\.\w+\s*\()"),
    "go": re.compile(r"^(log|logger|slog)\.\w+\s*\("),
    "ruby": re.compile(r"^((logger|log|Rails\.logger)\.|\$stderr\.|warn\b)"),
    "java": re.compile(r"^(System\.err\.|(logger|log|LOG|LOGGER)\.\w+\s*\()"),
}
_OUTPUT["typescript"] = _OUTPUT["javascript"]
_LOG["typescript"] = _LOG["javascript"]
_ASSIGN_TARGETS = re.compile(r"^\s*((?:[A-Za-z_]\w*\s*,\s*)*[A-Za-z_]\w*)\s*(?::\s*[^=]+)?=(?![=~])")


def _new_names(san, language):
    """Names this line binds (Python and Ruby), for the first-assignment-is-a-declaration rule."""
    names = set()
    m = _ASSIGN_TARGETS.match(san)
    if m:
        names.update(part.strip() for part in m.group(1).split(","))
    m = re.match(r"^\s*(?:async\s+)?def\s+(?:self\.)?\w+[!?]?\s*\(?([^)]*)\)?", san)
    if m:
        for part in m.group(1).split(","):
            name = re.match(r"\s*[*&]{0,2}([A-Za-z_]\w*)", part)
            if name:
                names.add(name.group(1))
    for m in re.finditer(r"\bfor\s+([\w\s,()]+?)\s+in\b", san):
        names.update(re.findall(r"[A-Za-z_]\w*", m.group(1)))
    for m in re.finditer(r"\bas\s+([A-Za-z_]\w*)", san):
        names.add(m.group(1))
    m = re.match(r"^\s*import\s+(.+)$", san)
    if m:
        names.update(re.findall(r"([A-Za-z_]\w*)\s*(?:,|$)", m.group(1)))
    m = re.match(r"^\s*from\s+\S+\s+import\s+(.+)$", san)
    if m:
        names.update(re.findall(r"([A-Za-z_]\w*)\s*(?:,|\)|$)", m.group(1)))
    if language == "ruby":
        for m in re.finditer(r"\|([^|]*)\|", san):
            names.update(re.findall(r"[A-Za-z_]\w*", m.group(1)))
    return names


def _delete_check(info, prev, language, bound, keep_print):
    """None when the line may be removed, else (skip, reason) where skip says whether to record it."""
    san, body = info["san"], info["body"]
    code_only = re.sub(r"[\0\x01]", "", body).strip()
    if not code_only or not re.search(r"[A-Za-z_0-9]", code_only):
        return (False, "no code to remove")
    if info["starts_inside"] or info["ends_inside"]:
        return (False, "part of a longer string or comment")
    stack_start, stack_end = info["stack_start"], info["stack_end"]
    if stack_start != stack_end:
        return (False, "brackets do not balance on this line")
    if language == "python":
        if stack_start or info["continued"] or body.endswith("\\"):
            return (False, "part of a longer statement")
    elif stack_start and stack_start[-1] != "{":
        return (False, "part of a longer statement")
    stripped = body.strip()
    first = _FIRST_WORD.match(stripped)
    first = first.group(1) if first else ""
    if first in _NO_DELETE[language] or stripped.startswith("@"):
        return (False, "a declaration, import or block line")
    if language == "python" and "__name__" in san:
        return (False, "the main guard")
    if stripped in ("pass", "...", "pass;"):
        return (True, "the line is only `pass`; removing it changes nothing")
    if re.match(r"^return\s*;?$", stripped) or (language == "ruby" and stripped in ("return nil",)):
        return (True, "an empty return; removing it usually changes nothing")
    if first == "return" and language in ("go", "java"):
        return (True, "removing a return in Go or Java usually stops the code compiling")
    plain = stripped.replace("\0", "")
    output, log = _OUTPUT[language].match(stripped), _LOG[language].match(stripped)
    if log or (output and not keep_print):
        return (True, "the line only prints or logs (print or log line); removing it rarely changes "
                      "tested behaviour")
    if stripped.endswith(_ENDS_CONTINUED) and not stripped.endswith(("++", "--")):
        return (False, "the statement goes on to the next line")
    if stripped.startswith(_STARTS_CONTINUED) and not stripped.startswith(("++", "--", "!")):
        return (False, "continues the line before")
    if language == "python" and stripped.endswith(":"):
        return (False, "a block line")
    if language in ("python", "ruby"):
        m = _ASSIGN_TARGETS.match(san)
        if m:
            targets = {part.strip() for part in m.group(1).split(",")}
            if not targets <= bound:
                return (True, "it gives a name its first value (a declaration); removing it would only "
                              "crash the code")
    if language == "ruby" and (re.search(r"\bdo\s*(\|[^|]*\|)?$", plain) or stripped.endswith("then")):
        return (False, "a block line")
    if language in ("javascript", "typescript"):
        if re.match(r"^[A-Za-z_$][\w$]*\s*:(?!:)", stripped) or stripped.startswith("<"):
            return (False, "a label, object property or markup")
    if language == "java":
        if not stripped.endswith(";"):
            return (False, "not a whole statement")
        if _JAVA_DECL.match(san):
            return (True, "a declaration; removing it would only stop the code compiling")
    if language == "go" and ":=" in san:
        return (True, "a declaration (:=); removing it would only stop the code compiling")
    if prev is not None and language != "python":
        prev_body = prev["body"].strip()
        prev_first = _FIRST_WORD.match(prev_body)
        prev_first = prev_first.group(1) if prev_first else ""
        if prev_body.endswith(_ENDS_CONTINUED) and not prev_body.endswith(("{", "++", "--")):
            return (False, "continues the line before")
        if language in ("javascript", "typescript", "java") and prev_first in ("if", "for", "while", "else") \
                and not prev_body.endswith(("{", "}", ";")):
            return (False, "the only line of a block without braces")
        if language == "ruby" and prev_body.endswith(("\\",)):
            return (False, "continues the line before")
    return None


def _line_infos(text, mask, language):
    """Per line: the line, its code-only view, bracket stacks, and whether strings cross its ends."""
    infos = []
    stack = []
    pos = 0
    continued = False
    for raw in text.split("\n"):
        start, end = pos, pos + len(raw)
        san_chars = []
        stack_start = tuple(stack)
        for k in range(start, end):
            kind = mask[k]
            ch = text[k]
            if kind == CODE:
                san_chars.append(ch)
                if ch in "([{":
                    stack.append(ch)
                elif ch in ")]}":
                    pairs = {")": "(", "]": "[", "}": "{"}
                    if stack and stack[-1] == pairs[ch]:
                        stack.pop()
            elif kind == STRING:
                san_chars.append("\0")
            else:
                san_chars.append("\x01")
        san = "".join(san_chars)
        body = san.rstrip(" \t\r\x01")
        infos.append({
            "line": raw, "san": san, "body": body, "stack_start": stack_start, "stack_end": tuple(stack),
            "starts_inside": start > 0 and mask[start - 1] != CODE,
            "ends_inside": end < len(text) and mask[end] != CODE,
            "continued": continued, "has_code": bool(body.replace("\0", "").strip()),
        })
        continued = language == "python" and body.endswith("\\")
        pos = end + 1
    return infos


# ---------------------------------------------------------------------------
# files: which ones may be broken
# ---------------------------------------------------------------------------

def _posix(path):
    return str(path).replace("\\", "/")


def is_test_path(rel):
    """True for files that look like tests in any of the six languages (never broken)."""
    parts = _posix(rel).split("/")
    if any(part.lower() in TEST_DIRS for part in parts[:-1]):
        return True
    return any(p.match(parts[-1]) for p in TEST_NAMES)


def _covers(entries, rel):
    for entry in entries:
        entry = _posix(entry)
        if entry.startswith("./"):
            entry = entry[2:]
        folder = entry.rstrip("/")
        if rel == folder or rel.startswith(folder + "/"):
            return True
    return False


def _within(path, root_real):
    try:
        real = os.path.realpath(str(path))
    except OSError:
        return False
    return real == root_real or real.startswith(root_real.rstrip(os.sep) + os.sep)


def _owned_files(files, root, exclude):
    """[(rel, abs_path or None, status, reason)] in a stable order, never reading unowned files."""
    root = Path(root)
    root_real = os.path.realpath(str(root))
    exclude = [os.path.normpath(_posix(e)).replace(os.sep, "/") for e in (exclude or ())]
    seen, rows = set(), []

    def add(rel, path, status, reason):
        if rel in seen:
            return
        seen.add(rel)
        rows.append((rel, path, status, reason))

    for entry in files or ():
        entry = str(entry)
        given = Path(entry)
        full = given if given.is_absolute() else root / given
        rel = os.path.relpath(os.path.normpath(str(full)), os.path.normpath(str(root))).replace(os.sep, "/")
        if rel.startswith("../") or rel == ".." or not _within(full, root_real) and os.path.exists(str(full)):
            add(_posix(entry), None, "skipped", "outside the project folder (outside the project)")
            continue
        if not os.path.exists(str(full)):
            add(rel, None, "missing", "not found")
            continue
        if full.is_dir():
            found = []
            for dirpath, dirnames, filenames in os.walk(str(full)):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
                for name in sorted(filenames):
                    found.append(Path(dirpath) / name)
            for path in found:
                sub = os.path.relpath(str(path), str(root)).replace(os.sep, "/")
                add(sub, path, None, None)
        else:
            add(rel, full, None, None)

    out = []
    for rel, path, status, reason in rows:
        if status is None:
            if not _within(path, root_real):
                status, reason = "skipped", "a link to somewhere outside the project (outside the project)"
            elif exclude and _covers(exclude, rel):
                status, reason = "skipped", "excluded by the caller"
            elif is_test_path(rel):
                status, reason = "skipped", "a test file (Factory never breaks tests)"
            elif Path(rel).suffix.lower() not in LANGUAGES:
                status, reason = "skipped", "language not supported (only %s)" % LANGUAGE_NAMES
            else:
                status, reason = "used", ""
        out.append((rel, path, status, reason))
    return out


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _mutant_id(file, line, column, operator, after):
    key = "%s:%d:%d:%s:%s" % (file, line, column, operator, after)
    return "b" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def equivalent_text(before, after):
    """True when two lines differ only in spaces (such a break changes nothing)."""
    return re.sub(r"\s+", "", before) == re.sub(r"\s+", "", after)


def _file_candidates(rel, text, language, sha, keep_print):
    mask = code_mask(text, language)
    infos = _line_infos(text, mask, language)
    context = _file_context(infos, language)
    candidates, skipped, seen = [], [], set()
    bound = set()
    prev = None
    for index, info in enumerate(infos):
        number = index + 1
        line = info["line"]
        if not info["has_code"]:
            continue
        found = _ops_on_line(line, info["san"], language)
        found.extend(_more_ops(index, infos, language, context, keep_print))
        verdict = _delete_check(info, prev, language, bound, keep_print)
        if verdict is None:
            indent = re.match(r"^\s*", line).group(0)
            after = indent + "pass" if language == "python" else ""
            found.append((len(indent), "delete-line", after,
                          "remove the line `%s`" % line.strip()[:70]))
        elif verdict[0]:
            skipped.append({"file": rel, "line": number, "operator": "delete-line", "reason": verdict[1]})
        for column0, operator, after, what in found:
            if equivalent_text(line, after) and operator != "delete-line":
                skipped.append({"file": rel, "line": number, "operator": operator,
                                "reason": "the change only touched spaces"})
                continue
            key = (number, after)
            if key in seen:
                skipped.append({"file": rel, "line": number, "operator": operator,
                                "reason": "the same change was already listed"})
                continue
            seen.add(key)
            candidates.append({
                "id": _mutant_id(rel, number, column0 + 1, operator, after),
                "file": rel, "line": number, "column": column0 + 1, "operator": operator,
                "before": line, "after": after,
                "description": "%s line %d: %s" % (rel, number, what),
                "language": language, "sha256": sha,
            })
        if language in ("python", "ruby"):
            bound |= _new_names(info["san"], language)
        prev = info
    return candidates, skipped


def survey(files, root, exclude=(), keep_print=False):
    """Every possible break in the owned files, plus what was skipped and why. Changes nothing.

    files: the piece's owned files or folders, relative to root (folders are walked). Test files,
    excluded paths (the piece's test files, the contract) and anything outside root are never read.
    keep_print: offer removing print lines too (for a command-line tool, output is the behaviour).
    """
    root = Path(root)
    report = {"candidates": [], "skipped": [], "files": []}
    for rel, path, status, reason in _owned_files(files, root, exclude):
        row = {"file": rel, "language": LANGUAGES.get(Path(rel).suffix.lower()), "status": status,
               "reason": reason, "candidates": 0}
        if status == "used":
            try:
                data = path.read_bytes()
                text = data.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                row.update(status="skipped", reason="not readable as text")
                report["files"].append(row)
                continue
            found, skipped = _file_candidates(rel, text, row["language"], _sha256(data), keep_print)
            row["candidates"] = len(found)
            report["candidates"].extend(found)
            report["skipped"].extend(skipped)
        report["files"].append(row)
    return report


def _rng(seed):
    return random.Random(int(hashlib.sha256(str(seed).encode("utf-8")).hexdigest(), 16))


def select(candidates, seed, limit=DEFAULT_LIMIT):
    """Pick at most `limit` breaks, spread across files and kinds of break, the same for the same seed."""
    rng = _rng(seed)
    by_file = {}
    for c in candidates:
        by_file.setdefault(c["file"], []).append(c)
    queues = []
    for file in sorted(by_file):
        by_op = {}
        for c in by_file[file]:
            by_op.setdefault(c["operator"], []).append(c)
        ops = sorted(by_op)
        rng.shuffle(ops)
        for op in ops:
            rng.shuffle(by_op[op])
        queue = []
        while any(by_op[op] for op in ops):
            for op in ops:
                if by_op[op]:
                    queue.append(by_op[op].pop(0))
        lines_used, first, later = set(), [], []
        for c in queue:  # one break per line before a second one on the same line
            (later if c["line"] in lines_used else first).append(c)
            lines_used.add(c["line"])
        queues.append(first + later)
    rng.shuffle(queues)
    picked = []
    while any(queues) and (limit is None or len(picked) < limit):
        for queue in queues:
            if queue and (limit is None or len(picked) < limit):
                picked.append(queue.pop(0))
    return sorted(picked, key=lambda c: (c["file"], c["line"], c["column"], c["operator"]))


def generate(files, root, seed, limit=DEFAULT_LIMIT, exclude=(), keep_print=False):
    """The breaks Factory will make for a piece: at most `limit` (None for all), chosen by `seed`."""
    if limit is not None and limit < 1:
        limit = None
    return select(survey(files, root, exclude, keep_print)["candidates"], seed, limit)


def custom_mutant(root, file, line, after, description, operator="custom"):
    """A break written by hand (for example one a contract names), in the same shape as generate()'s."""
    rel = _posix(file)
    if is_test_path(rel):
        raise BreakError("%s is a test file; Factory never breaks tests" % rel)
    path = _inside(Path(root), rel)
    data = path.read_bytes()
    lines = data.decode("utf-8").split("\n")
    if not 1 <= line <= len(lines):
        raise BreakError("%s has no line %d" % (rel, line))
    return {"id": _mutant_id(rel, line, 1, operator, after), "file": rel, "line": line, "column": 1,
            "operator": operator, "before": lines[line - 1], "after": after,
            "description": "%s line %d: %s" % (rel, line, description),
            "language": LANGUAGES.get(Path(rel).suffix.lower()), "sha256": _sha256(data)}


# Red team 4, item 8: the control changes an executable statement area, not only a comment, so a check that
# compares the source text (with comments and blank lines taken out) fails the control. Each is a statement
# that does nothing: a module-level name nobody uses, an expression with no effect, or a stray semicolon.
_NO_OP = {
    "python": "_factory_control_%s = None",
    "javascript": "void 0;",
    "typescript": "void 0;",
    "go": "var _ = 0",
    "ruby": "nil",
    "java": ";",
}


def _ends_cleanly(text, language):
    """True when a new statement can follow the end of the file: every bracket closed outside strings and
    comments, the last line not continued, and (Ruby) no __END__ data section."""
    mask = code_mask(text, language)
    depth = 0
    for ch, kind in zip(text, mask):
        if kind != CODE:
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                return False
    if depth:
        return False
    if mask and mask[-1] == STRING:
        return False  # the file ends inside a string
    code_lines = [ln for ln in text.split("\n") if ln.strip()]
    if code_lines and code_lines[-1].rstrip().endswith("\\"):
        return False
    if language == "ruby" and re.search(r"^__END__\s*$", text, re.M):
        return False
    return True


def make_control(files, root, seed, exclude=()):
    """The unrelated control: one line added at the end of an owned file, which the check must still pass.

    The line is a statement that does nothing (_NO_OP) with a comment after it, so the code itself changes
    and a check that only compares the source text fails the control (red team 4, item 8). When the end of
    the file is not a safe place for a statement (an open bracket, a continued line, a Ruby __END__), the
    control is a comment line only, and says so ("comment_only")."""
    usable = [(rel, path) for rel, path, status, _ in _owned_files(files, root, exclude) if status == "used"]
    if not usable:
        return None
    rng = _rng("control:%s" % seed)
    rel, path = usable[rng.randrange(len(usable))]
    data = path.read_bytes()
    text = data.decode("utf-8", errors="strict")
    lines = text.split("\n")
    index = len(lines) - 1
    if index > 0 and lines[index] == "":
        index -= 1
    language = LANGUAGES[Path(rel).suffix.lower()]
    mark = "#" if language in ("python", "ruby") else "//"
    tag = "%08x" % rng.getrandbits(32)
    comment = "%s factory control: a harmless change %s" % (mark, tag)
    statement = _NO_OP.get(language) if _ends_cleanly(text, language) else None
    if statement:
        line = (statement % tag if "%s" in statement else statement) + "  " + comment
        what = "add one line that does nothing (%s) at the end" % (statement % tag if "%s" in statement else statement)
    else:
        line = comment
        what = "add one comment line at the end (the end of this file is no place for a statement)"
    before = lines[index]
    after = before + "\n" + line
    out = {"id": _mutant_id(rel, index + 1, 1, "control", after), "file": rel, "line": index + 1, "column": 1,
           "operator": "control", "before": before, "after": after,
           "description": "%s: %s (a harmless change the check must still pass)" % (rel, what),
           "language": language, "sha256": _sha256(data)}
    if not statement:
        out["comment_only"] = True
    return out


# ---------------------------------------------------------------------------
# copies, apply and revert
# ---------------------------------------------------------------------------

def mark_copy(path):
    """Mark a folder as a Factory copy (for example the runner's fresh git worktree) so breaks may go in."""
    marker = Path(path) / COPY_MARK
    marker.write_text(json.dumps({"made_by": "factory breaks", "time": time.time()}) + "\n", encoding="utf-8")
    return marker


def make_copy(root, ignore=(".git", "__pycache__", ".pytest_cache", COPY_MARK)):
    """A fresh copy of root in a new temporary folder, marked as a copy. Returns its path."""
    holder = tempfile.mkdtemp(prefix=COPY_PREFIX)
    dest = Path(holder) / "copy"
    shutil.copytree(str(root), str(dest), symlinks=True, ignore=shutil.ignore_patterns(*ignore))
    mark_copy(dest)
    return dest


def remove_copy(path):
    """Remove a copy made by make_copy (and only such a copy)."""
    path = Path(path)
    holder = path.parent
    if (path / COPY_MARK).is_file() and holder.name.startswith(COPY_PREFIX) and path.name == "copy":
        shutil.rmtree(str(holder), ignore_errors=True)


def _inside(root, rel):
    rel = _posix(rel)
    if os.path.isabs(rel) or rel.startswith("../") or "/../" in rel or rel == "..":
        raise BreakError("%s is outside the project; Factory only breaks the piece's own files" % rel)
    path = Path(root) / rel
    if not _within(path, os.path.realpath(str(root))):
        raise BreakError("%s leads outside the project; Factory only breaks the piece's own files" % rel)
    if not path.is_file():
        raise BreakError("%s was not found in %s" % (rel, root))
    return path


def _require_copy(root):
    if not (Path(root) / COPY_MARK).is_file():
        raise BreakError("refusing to change %s: it is not a Factory copy (breaks only go into a copy; "
                         "use make_copy or mark_copy)" % root)


def _write_fresh(path, data):
    """Write and move the modified time clearly forward, so compiled caches see the change."""
    old = path.stat()
    path.write_bytes(data)
    mtime = max(time.time(), old.st_mtime + 2.0)
    os.utime(str(path), (old.st_atime, mtime))


def apply(mutant, root):
    """Put one break into the copy at root. Never the owner's folder: root must be a marked copy."""
    root = Path(root)
    _require_copy(root)
    if is_test_path(mutant["file"]):
        raise BreakError("%s is a test file; Factory never breaks tests" % mutant["file"])
    path = _inside(root, mutant["file"])
    data = path.read_bytes()
    if mutant.get("sha256") and _sha256(data) != mutant["sha256"]:
        raise BreakError("%s changed since the break was planned; plan the breaks again" % mutant["file"])
    lines = data.decode("utf-8").split("\n")
    index = mutant["line"] - 1
    if not 0 <= index < len(lines) or lines[index] != mutant["before"]:
        raise BreakError("%s line %d changed since the break was planned" % (mutant["file"], mutant["line"]))
    lines[index:index + 1] = mutant["after"].split("\n")
    new = "\n".join(lines).encode("utf-8")
    _write_fresh(path, new)
    return {"file": mutant["file"], "sha256_before": _sha256(data), "sha256_after": _sha256(new),
            "needs_rebuild": True}


def revert(mutant, root):
    """Take one break back out of the copy at root, restoring the file byte for byte."""
    root = Path(root)
    _require_copy(root)
    path = _inside(root, mutant["file"])
    lines = path.read_bytes().decode("utf-8").split("\n")
    index = mutant["line"] - 1
    after = mutant["after"].split("\n")
    if lines[index:index + len(after)] != after:
        raise BreakError("%s line %d does not hold this break" % (mutant["file"], mutant["line"]))
    lines[index:index + len(after)] = [mutant["before"]]
    new = "\n".join(lines).encode("utf-8")
    if mutant.get("sha256") and _sha256(new) != mutant["sha256"]:
        raise BreakError("%s did not come back exactly as it was" % mutant["file"])
    _write_fresh(path, new)


# ---------------------------------------------------------------------------
# results and the badge
# ---------------------------------------------------------------------------

def _result(value):
    text = str(value or "").strip().lower().replace("'", "").replace(" ", "_")
    if text in ("pass", "passed", "ok"):
        return "pass"
    if text in ("fail", "failed"):
        return "fail"
    return "couldnt_tell"


def classify(outcomes):
    """Sort run outcomes into caught, survived and discarded. Only a clean fail counts as caught."""
    results = {"caught": [], "survived": [], "discarded": []}
    for outcome in outcomes:
        mutant = outcome.get("mutant")
        result = _result(outcome.get("result"))
        if outcome.get("build_ok") is False:
            bucket, why = "discarded", "the code did not build with this break, so it says nothing about the check"
        elif outcome.get("ready_ok") is False:
            bucket, why = "discarded", "the app never became ready with this break"
        elif result == "couldnt_tell":
            bucket, why = "discarded", "the check could not tell (it did not reach a pass or a fail)"
        elif result == "fail" and outcome.get("reason_matches") is False:
            bucket, why = "discarded", "the check failed, but not for the reason the contract names"
        elif result == "fail":
            bucket, why = "caught", "the check noticed the break and failed"
        else:
            bucket, why = "survived", "the check still passed with this break in place"
        entry = {"mutant": mutant, "why": why}
        if outcome.get("note"):
            entry["note"] = outcome["note"]
        results[bucket].append(entry)
    return results


def _describe(entry):
    mutant = entry.get("mutant") or {}
    return mutant.get("description") or mutant.get("id") or "a break"


def badge(results, min_ratio=DEFAULT_MIN_RATIO, min_valid=DEFAULT_MIN_VALID, control=None):
    """The "Caught Factory's code changes" badge: caught, too few valid breaks, or missed, with counts in plain words.

    control: the outcome of the harmless control change, when it was run. A check that fails on it
    does not get the badge (it fails on everything); one Factory could not judge gives "too few".
    """
    caught, survived = len(results.get("caught", [])), len(results.get("survived", []))
    discarded = len(results.get("discarded", []))
    valid = caught + survived
    ratio = (float(caught) / valid) if valid else None
    needed = int(math.ceil(min_ratio * valid - 1e-9)) if valid else 0
    survivors = ["%s (the check still passed)" % _describe(e) for e in results.get("survived", [])]
    thrown = ["%s: %s" % (_describe(e), e.get("why", "")) for e in results.get("discarded", [])]
    min_pct = int(round(min_ratio * 100))
    pct = int(round(ratio * 100)) if ratio is not None else 0
    control_result = None
    if control is not None:
        control_result = "couldnt_tell" if control.get("build_ok") is False else _result(control.get("result"))
    if control_result == "fail":
        status = MISSED
        message = ("The check also failed on a harmless change (one line that does nothing), so its failures on "
                   "the breaks do not show that it tests the behaviour.")
    elif control_result == "couldnt_tell":
        status = TOO_FEW
        message = ("Factory could not judge the harmless control change, so it can't tell whether the check "
                   "catches breaks.")
    elif valid < min_valid:
        status = TOO_FEW
        message = ("Only %d of the breaks could be judged (at least %d needed), so Factory can't tell whether "
                   "the check catches breaks. %d were thrown out because the code did not build, did not "
                   "start, or the check did not reach a result." % (valid, min_valid, discarded))
    elif caught >= needed:
        status = CAUGHT
        message = ("The check caught %d of %d deliberate breaks (%d percent; at least %d percent needed)."
                   % (caught, valid, pct, min_pct))
    else:
        status = MISSED
        message = ("The check caught only %d of %d deliberate breaks (%d percent; at least %d percent needed), "
                   "so it does not test the behaviour well enough. It missed %d: %s."
                   % (caught, valid, pct, min_pct, survived, "; ".join(survivors)))
    return {"status": status, "label": "Caught Factory's code changes" if status == CAUGHT else None,
            "caught": caught, "survived": survived, "discarded": discarded, "valid": valid,
            "ratio": ratio, "min_ratio": min_ratio, "min_valid": min_valid,
            "survivors": survivors, "discarded_why": thrown, "message": message}


# ---------------------------------------------------------------------------
# running breaks against a check
# ---------------------------------------------------------------------------

def _run_one(root, mutant, run_check, keep_copies):
    copy = make_copy(root)
    try:
        applied = None
        if mutant is not None:
            try:
                applied = apply(mutant, copy)
            except BreakError as exc:
                return {"mutant": mutant, "build_ok": None, "ready_ok": None, "result": "couldnt_tell",
                        "note": "the break could not be put in: %s" % exc}
        outcome = run_check(copy)
        if not isinstance(outcome, dict):
            outcome = {"result": outcome}
        outcome = dict(outcome)
        outcome["mutant"] = mutant
        if applied:
            outcome["applied"] = applied
        if keep_copies:
            outcome["copy"] = str(copy)
        return outcome
    finally:
        if not keep_copies:
            remove_copy(copy)


def run_mutants(mutants, root, run_check, seed=None, control=None, min_ratio=DEFAULT_MIN_RATIO,
                min_valid=DEFAULT_MIN_VALID, keep_copies=False):
    """Run the check on the unchanged code, on each break and on the control, each in a fresh copy.

    run_check(copy_path) -> {"build_ok", "ready_ok", "result"} (or just the result word). It runs the
    build, starts the app if any, and runs the check inside the copy. The owner's folder is never changed.
    """
    mutants = list(mutants)
    if control is None and mutants:
        control = make_control(sorted({m["file"] for m in mutants}), root, seed)
    report = {"seed": seed, "mutants": mutants, "baseline": None, "control": None, "outcomes": []}
    baseline = _run_one(root, None, run_check, keep_copies)
    report["baseline"] = baseline
    if _result(baseline.get("result")) != "pass" or baseline.get("build_ok") is False:
        report["results"] = {"caught": [], "survived": [], "discarded": []}
        result = badge(report["results"], min_ratio, min_valid)
        result.update(status=TOO_FEW, label=None,
                      message="The check did not pass on the unchanged code, so the breaks were not run.")
        report["badge"] = result
        return report
    order = list(range(len(mutants)))
    _rng("order:%s" % seed).shuffle(order)
    found = {}
    for index in order:
        found[index] = _run_one(root, mutants[index], run_check, keep_copies)
    report["outcomes"] = [found[i] for i in range(len(mutants))]
    if control is not None:
        report["control"] = _run_one(root, control, run_check, keep_copies)
    report["results"] = classify(report["outcomes"])
    report["badge"] = badge(report["results"], min_ratio, min_valid, control=report["control"])
    return report


def run_breaks(files, root, run_check, seed, limit=DEFAULT_LIMIT, exclude=(), keep_print=False,
               min_ratio=DEFAULT_MIN_RATIO, min_valid=DEFAULT_MIN_VALID, keep_copies=False):
    """generate() then run_mutants(): the whole "Caught Factory's code changes" measurement for one check."""
    mutants = generate(files, root, seed, limit, exclude, keep_print)
    control = make_control(files, root, seed, exclude)
    return run_mutants(mutants, root, run_check, seed, control, min_ratio, min_valid, keep_copies)


# ---------------------------------------------------------------------------
# factory breaks preview <file>...
# ---------------------------------------------------------------------------

USAGE = "factory breaks preview <file>... [--root DIR] [--seed S] [--limit N] [--exclude PATH] [--keep-print] [--json]"


def _fail(code, message, reason):
    lib = __import__("factorylib")
    raise lib.FactoryError(code, "factory: " + message, reason)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        _fail(2, "%s (try: factory breaks --help)" % message, "invalid arguments")


def _preview_text(report, mutants, control, seed, limit):
    lines = ["Breaks Factory would make (seed %s, at most %s). This only lists them: it changes nothing."
             % (seed, limit if limit else "all"), ""]
    if not mutants:
        lines.append("  No breaks found in these files.")
    for number, m in enumerate(mutants, 1):
        lines.append("  %d. %s" % (number, m["description"]))
        lines.append("     before: %s" % m["before"].strip())
        lines.append("     after:  %s" % (m["after"].strip() or "(line removed)"))
    used = [f for f in report["files"] if f["status"] == "used"]
    lines.append("")
    lines.append("Possible breaks: %d in %d file%s, %d shown." % (
        len(report["candidates"]), len(used), "" if len(used) == 1 else "s", len(mutants)))
    if control:
        lines.append("Control change: %s." % control["description"])
    if report["skipped"]:
        lines.append("Left alone on purpose (%d):" % len(report["skipped"]))
        for s in report["skipped"][:20]:
            lines.append("  %s line %d: %s" % (s["file"], s["line"], s["reason"]))
        if len(report["skipped"]) > 20:
            lines.append("  and %d more." % (len(report["skipped"]) - 20))
    others = [f for f in report["files"] if f["status"] != "used"]
    if others:
        lines.append("Files not used:")
        for f in others:
            lines.append("  %s: %s" % (f["file"], f["reason"]))
    return "\n".join(lines) + "\n"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write("usage: %s\n" % USAGE)
        return 0 if argv else 2
    action, rest = argv[0], argv[1:]
    if action != "preview":
        _fail(2, "unknown action '%s' for breaks (only: preview)" % action, "unknown action")
    parser = _Parser(prog="factory breaks preview", add_help=False, allow_abbrev=False)
    parser.add_argument("files", nargs="+")
    parser.add_argument("--root", default=None)
    parser.add_argument("--seed", default="preview")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--keep-print", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(rest)
    root = Path(args.root or os.getcwd())
    if not root.is_dir():
        _fail(3, "project folder not found: %s" % root, "project folder not found")
    for name in args.files:
        full = Path(name) if Path(name).is_absolute() else root / name
        if not full.exists():
            _fail(3, "file not found: %s (looked in %s)" % (name, root), "file not found")
    report = survey(args.files, root, args.exclude, args.keep_print)
    limit = args.limit if args.limit and args.limit > 0 else None
    mutants = select(report["candidates"], args.seed, limit)
    control = make_control(args.files, root, args.seed, args.exclude)
    if args.json:
        sys.stdout.write(json.dumps({"seed": args.seed, "limit": limit, "mutants": mutants,
                                     "possible": len(report["candidates"]), "control": control,
                                     "skipped": report["skipped"], "files": report["files"]},
                                    indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(_preview_text(report, mutants, control, args.seed, limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
