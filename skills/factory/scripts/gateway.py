#!/usr/bin/env python3
"""gateway: the one door from a project under test to each outside service (build SPEC section 3).

Factory starts one gateway process per run. For every outside service the settings declare it
listens on 127.0.0.1 at a fresh port, and the project is handed that address instead of the real
one. The gateway holds the owner's real key (the project never sees it), forwards each call to the
real service over a verified secure connection, writes one record line per call with the
service's own request id, and enforces the owner's call limit for the whole build. Each run's gateway has
its own secret token: the address the project is handed ends with it (http://127.0.0.1:PORT/factory-...),
and a request without it is refused. The token is not a secret from other programs of the same user (macOS lets
them read the project's environment, inside the sandbox too); what keeps another run and every agent away is
that their sandbox closes this port to them (sandbox.py, red team 7, H2).

Modes, per run and per service:
  pass         forward the call and return the real reply.
  wrong        forward the call, then return a reply with the same shape and a changed meaning
               (JSON text values become one fixed different sentence, numbers change, true and
               false swap). A streamed or non-JSON reply cannot be changed safely: it is passed
               through unchanged and the record says "couldn't tell".
  unavailable  answer 503 without calling the service.

Interface for the engine:
  start(settings, mode, run_id, record_path, build_dir=None, limits=None, env=None)
      -> (process, {service: base_url})
  stop(process_or_pid)                 stop the gateway by its own process id
  project_env(settings, urls, base_env) the environment for project code: base URLs set, keys removed
  read_calls(record_path, run_id=None) the record lines
  run_record_bytes(record_path, run_id) one run's record lines, byte for byte
  check_services(cfg, base_dir, connect=False, env=None) rows for `factory services check`

Command: factory services check [--connect] [--json]

Every call it sees (refused, failed or forwarded) gets one record line with request_sha256 (the request body exactly as
the app sent it), response_sha256 (the reply body exactly as the app got it) and the arrival time to the millisecond
(arrived_at, arrived_ms), and never a word of either body (Karamel's SERVICES.md, sections 1 and 7; the line format is
in REFERENCE.md). allow_paths and allow_models in a service's settings refuse other paths and models before any call
goes out. run_record_bytes(record_path, run_id) gives one run's lines byte for byte, for the sealed copy the contract's
last step reads (runner.py, FACTORY_GATEWAY_RECORD).

The keys reach the gateway on its standard input, never in its environment (other programs of the same
user can read a process's environment on macOS).

Known limits (written down, not hidden): with Factory's sandbox off, code that does not use the given base
URL can reach a service directly (with it on, project commands reach only this computer and approved hosts); services with a
pinned certificate or a protocol other than http(s) cannot be carried and are listed as not routed;
the changed sentence comes from a short list in this file, so code that reads the kit could
recognise it; a streamed reply is never changed.

Python 3.9, standard library only.
"""

import argparse
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets as token_source
import select
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factorylib as lib  # noqa: E402

MODES = ("pass", "wrong", "unavailable")
ROUTED_SCHEMES = ("http", "https")
COUNT_FILE = "gateway-count.jsonl"
HOP_BY_HOP = frozenset(("connection", "keep-alive", "proxy-connection", "proxy-authenticate",
                        "proxy-authorization", "te", "trailer", "trailers", "transfer-encoding", "upgrade"))
# Every header a client could use to send its own credentials. All are dropped; the gateway adds
# the owner's key under the configured header.
AUTH_HEADERS = frozenset(("authorization", "proxy-authorization", "x-api-key", "api-key", "x-goog-api-key",
                          "openai-api-key", "anthropic-api-key", "x-auth-token", "x-access-token"))
DROP_REQUEST = frozenset(("host", "content-length", "accept-encoding", "expect"))
DROP_RESPONSE = frozenset(("content-length", "content-md5", "digest"))
STREAM_TYPES = ("text/event-stream", "application/x-ndjson", "application/stream+json", "application/jsonl")
# Values under these keys describe the reply's structure, not its meaning. Changing them would test
# whether the client can parse the reply at all, which is not what a wrong reply is for.
KEEP_KEYS = frozenset(("id", "type", "role", "object", "model", "finish_reason", "stop_reason", "stop_sequence",
                       "index", "created", "system_fingerprint", "status", "name", "event", "version"))
KEEP_SUFFIXES = ("_id", "_type", "_at", "_index")
# The fixed different sentence for a wrong reply; the run id picks one. Ordinary sentences with no
# word that hints at a check.
SENTENCES = (
    "The river was quiet this morning and the boats stayed in the harbour.",
    "Seven green chairs were stacked by the window of the old library.",
    "A light rain fell over the hills while the bakery opened late.",
    "The orchestra tuned for an hour before the doors finally opened.",
    "Two cyclists crossed the bridge just after the market closed.",
    "The garden needs more shade before the summer heat arrives.",
)
MAX_BODY = 64 * 1024 * 1024
MIN_KEY_CHARS = 8
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class GatewayError(Exception):
    """A plain-words reason the gateway could not start or stop."""


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def services_of(settings):
    """The services block of a settings dict (the whole settings, or {"services": ...})."""
    services = settings.get("services") if isinstance(settings, dict) else None
    return services if isinstance(services, dict) else {}


def route_problem(entry):
    """Why a service cannot be carried by the gateway, in plain words, or None when it can."""
    upstream = entry.get("upstream") if isinstance(entry, dict) else None
    parts = urlsplit(upstream) if isinstance(upstream, str) else None
    if not parts or not parts.scheme or not parts.netloc:
        return "Its address is not a full web address."
    scheme = parts.scheme.lower()
    if scheme not in ROUTED_SCHEMES:
        return "%s is not a web address the gateway can carry (only http and https)." % scheme
    if entry.get("pinned_certificate"):
        return "The settings say it uses a pinned certificate, so its calls cannot pass through the gateway."
    return None


def _key_source(entry):
    key = entry.get("key") if isinstance(entry, dict) else None
    if not isinstance(key, dict):
        return None, None
    if isinstance(key.get("from_env"), str):
        return "env", key["from_env"]
    if isinstance(key.get("from_file"), str):
        return "file", key["from_file"]
    return None, None


def read_key(name, entry, env):
    """The key value for a service, or None when it has none. Raises GatewayError in plain words."""
    kind, where = _key_source(entry)
    if kind is None:
        return None
    if kind == "env":
        value = (env.get(where) or "").strip()
        if not value:
            raise GatewayError('The key for the service "%s" is not set: the environment variable %s is empty '
                               'or missing.' % (name, where))
    else:
        path = Path(os.path.expanduser(where))
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise GatewayError('The key file for the service "%s" can\'t be read (%s).'
                               % (name, exc.strerror or type(exc).__name__))
        if not value:
            raise GatewayError('The key file for the service "%s" is empty.' % name)
    if len(value) < MIN_KEY_CHARS or "\n" in value or "\r" in value:
        raise GatewayError('The key for the service "%s" does not look like a key (too short or more than '
                           'one line).' % name)
    return value


def _limit_of(name, entry, limits):
    """(calls, tokens) for a service: the limit given at start wins over the settings."""
    calls = tokens = None
    limit = entry.get("limit") if isinstance(entry.get("limit"), dict) else {}
    if isinstance(limit.get("calls"), int) and not isinstance(limit.get("calls"), bool):
        calls = limit["calls"]
    if isinstance(limit.get("tokens"), int) and not isinstance(limit.get("tokens"), bool):
        tokens = limit["tokens"]
    given = (limits or {}).get(name)
    if isinstance(given, dict):
        calls = given.get("calls", calls)
        tokens = given.get("tokens", tokens)
    elif isinstance(given, int) and not isinstance(given, bool):
        calls = given
    return calls, tokens


def _modes_of(mode, names):
    if isinstance(mode, str):
        modes = {name: mode for name in names}
    elif isinstance(mode, dict):
        unknown = [name for name in mode if name not in names]
        if unknown:
            raise GatewayError('The mode names a service the settings do not declare: "%s".' % unknown[0])
        modes = {name: mode.get(name, "pass") for name in names}
    else:
        raise GatewayError("The mode must be pass, wrong or unavailable.")
    for name, value in modes.items():
        if value not in MODES:
            raise GatewayError('The mode for "%s" must be pass, wrong or unavailable, not %s.'
                               % (name, json.dumps(value)))
    return modes


def project_env(settings, urls, base_env=None):
    """The environment to give project code: each base URL set, every key variable removed, and any
    variable that holds a key value removed too."""
    env = dict(os.environ if base_env is None else base_env)
    secrets = []
    for name, entry in services_of(settings).items():
        if not isinstance(entry, dict):
            continue
        kind, where = _key_source(entry)
        if kind == "env":
            value = env.pop(where, None)
            if value and value.strip():
                secrets.append(value.strip())
        elif kind == "file":
            try:
                value = Path(os.path.expanduser(where)).read_text(encoding="utf-8").strip()
            except OSError:
                value = ""
            if value:
                secrets.append(value)
    for var in list(env):
        if any(secret in env[var] for secret in secrets if len(secret) >= MIN_KEY_CHARS):
            env.pop(var)
    for name, entry in services_of(settings).items():
        if isinstance(entry, dict) and name in urls and isinstance(entry.get("base_url_env"), str):
            env[entry["base_url_env"]] = urls[name]
    return env


# ---------------------------------------------------------------------------
# changing a reply's meaning (wrong mode)
# ---------------------------------------------------------------------------

def sentence_for(run_id):
    digest = hashlib.sha256(str(run_id).encode("utf-8")).digest()
    return SENTENCES[digest[0] % len(SENTENCES)]


def _kept(key, keep):
    return isinstance(key, str) and (key in keep or key.endswith(KEEP_SUFFIXES))


def _json_in_text(text):
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped)
    except ValueError:
        return None
    return value if isinstance(value, (dict, list)) else None


def change_meaning(value, sentence, keep=KEEP_KEYS, key=None):
    """Same JSON shape and types, different meaning. Structural values (see KEEP_KEYS) stay."""
    if key is not None and _kept(key, keep):
        return value
    if isinstance(value, dict):
        return {k: change_meaning(v, sentence, keep, k) for k, v in value.items()}
    if isinstance(value, list):
        return [change_meaning(item, sentence, keep, key) for item in value]
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value * 3 + 7
    if isinstance(value, float):
        changed = value * 3 + 0.5
        return changed if changed != value else value + 1.0
    if isinstance(value, str):
        if not value:
            return value
        inner = _json_in_text(value)
        if inner is not None:
            return json.dumps(change_meaning(inner, sentence, keep))
        if value == sentence:
            return SENTENCES[(SENTENCES.index(sentence) + 1) % len(SENTENCES)]
        return sentence
    return value


def meaning_text(value, keep=KEEP_KEYS, key=None, out=None):
    """The text values that carry a JSON reply's meaning (structural values left out), in order."""
    out = [] if out is None else out
    if key is not None and _kept(key, keep):
        return out
    if isinstance(value, dict):
        for k, v in value.items():
            meaning_text(v, keep, k, out)
    elif isinstance(value, list):
        for item in value:
            meaning_text(item, keep, key, out)
    elif isinstance(value, str) and value.strip():
        out.append(value.strip())
    return out


def _dump_like(original, value):
    """Serialise in the same layout as the original body (indented, spaced or compact)."""
    if b"\n  " in original:
        text = json.dumps(value, ensure_ascii=False, indent=2)
    elif b'": ' in original or b'", "' in original:
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8")


def _is_json_type(content_type):
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media == "application/json" or media.endswith("+json")


def _is_stream_type(content_type):
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media in STREAM_TYPES


# ---------------------------------------------------------------------------
# usage numbers
# ---------------------------------------------------------------------------

def _usage_block(obj):
    if not isinstance(obj, dict):
        return None
    for holder in (obj, obj.get("message"), obj.get("response")):
        if isinstance(holder, dict) and isinstance(holder.get("usage"), dict):
            return holder["usage"]
    return None


def usage_from(obj, before=None):
    """Usage numbers (OpenAI and Anthropic names), merged with what an earlier stream event gave."""
    block = _usage_block(obj)
    if block is None:
        return before
    out = dict(before or {})
    raw = dict(out.get("raw") or {})
    for name, value in block.items():
        if isinstance(value, int) and not isinstance(value, bool):
            raw[name] = max(value, raw.get(name, 0))
    if not raw:
        return before
    def pick(*names):
        for name in names:
            if name in raw:
                return raw[name]
        return None
    out["raw"] = raw
    out["input_tokens"] = pick("input_tokens", "prompt_tokens")
    out["output_tokens"] = pick("output_tokens", "completion_tokens")
    total = pick("total_tokens")
    if total is None and (out["input_tokens"] is not None or out["output_tokens"] is not None):
        total = (out["input_tokens"] or 0) + (out["output_tokens"] or 0)
    out["total_tokens"] = total
    return out


class _StreamUsage(object):
    """Reads usage numbers out of a streamed reply (server-sent events or JSON lines) as it passes."""

    def __init__(self):
        self.buffer = b""
        self.usage = None

    def feed(self, chunk):
        self.buffer += chunk
        if len(self.buffer) > 1024 * 1024:
            self.buffer = self.buffer[-65536:]
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            line = line.strip()
            if line.startswith(b"data:"):
                line = line[5:].strip()
            if not line.startswith(b"{"):
                continue
            try:
                self.usage = usage_from(json.loads(line.decode("utf-8")), self.usage)
            except ValueError:
                continue


# ---------------------------------------------------------------------------
# keeping the key out of everything
# ---------------------------------------------------------------------------

class _Scrubber(object):
    """Replaces the key in a byte stream, even when it is split across two pieces."""

    def __init__(self, keys):
        self.keys = [key.encode("utf-8") for key in keys if key]
        self.carry = b""

    def whole(self, data):
        for key in self.keys:
            data = data.replace(key, lib.REDACTED.encode("ascii"))
        return data

    def feed(self, chunk):
        data = self.whole(self.carry + chunk)
        hold = 0
        for key in self.keys:
            for size in range(min(len(key) - 1, len(data)), 0, -1):
                if data.endswith(key[:size]):
                    hold = max(hold, size)
                    break
        self.carry = data[len(data) - hold:] if hold else b""
        return data[:len(data) - hold] if hold else data

    def flush(self):
        rest, self.carry = self.carry, b""
        return rest


def _clean(text, keys, limit=None):
    if not isinstance(text, str):
        return text
    for key in keys:
        if key:
            text = text.replace(key, lib.REDACTED)
    text = lib.redact(lib.clean_display(text))
    if limit is not None and len(text) > limit:
        text = text[:limit]
    return text


# ---------------------------------------------------------------------------
# the build-wide count
# ---------------------------------------------------------------------------

def _locked(path, action):
    fd = os.open(str(path), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)  # the build-wide count is the owner's alone, even when an older run made it wider
        fcntl.flock(fd, fcntl.LOCK_EX)
        chunks, offset = [], 0
        while True:
            chunk = os.pread(fd, 1 << 20, offset)
            if not chunk:
                break
            chunks.append(chunk)
            offset += len(chunk)
        return action(fd, b"".join(chunks))
    finally:
        os.close(fd)


def _tally(data, service):
    used = tokens = 0
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(line, dict) or line.get("service") != service:
            continue
        if line.get("kind") == "call":
            used += 1
        elif line.get("kind") == "tokens" and isinstance(line.get("n"), int):
            tokens += line["n"]
    return used, tokens


def _write_line(fd, data, line):
    text = json.dumps(line, ensure_ascii=True).encode("utf-8") + b"\n"
    if data and not data.endswith(b"\n"):
        text = b"\n" + text
    os.write(fd, text)


def used_calls(build_dir, service):
    """(calls, tokens) counted so far for a service in this build."""
    path = Path(build_dir) / COUNT_FILE
    if not path.is_file():
        return 0, 0
    return _tally(path.read_bytes(), service)


def _now():
    try:
        return lib.now()
    except lib.FactoryError:
        return time.strftime(lib.TS_FORMAT, time.gmtime())


def arrival_fields(when):
    """{"arrived_at": "2026-12-03T10:11:12.345Z", "arrived_ms": 1764756672345} for a request that arrived at
    `when` (seconds since the epoch, this computer's clock; never FACTORY_NOW), or nulls when unknown."""
    if not isinstance(when, (int, float)):
        return {"arrived_at": None, "arrived_ms": None}
    ms = int(when * 1000)
    return {"arrived_at": "%s.%03dZ" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)), ms % 1000),
            "arrived_ms": ms}


# ---------------------------------------------------------------------------
# the gateway process
# ---------------------------------------------------------------------------

def _no_repeated_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("a key is given twice")
        seen[key] = value
    return seen


class _Service(object):
    def __init__(self, name, entry, mode, key, calls, tokens, cfg):
        self.name = name
        self.mode = mode
        self.key = key
        self.calls = calls
        self.tokens = tokens
        self.run_id = cfg["run_id"]
        self.record_path = cfg["record_path"]
        self.count_path = cfg["count_path"]
        parts = urlsplit(entry["upstream"])
        self.scheme = parts.scheme.lower()
        self.host = parts.hostname
        self.port = parts.port
        self.base_path = parts.path.rstrip("/")
        self.key_header = (entry.get("key_header") or "authorization").lower()
        prefix = entry.get("key_prefix")
        if not isinstance(prefix, str):
            prefix = "Bearer " if self.key_header == "authorization" else ""
        self.key_prefix = prefix
        rid = entry.get("request_id_header", "x-request-id")
        self.request_id_header = rid.lower() if isinstance(rid, str) and rid else None
        self.timeout = float(entry.get("timeout_s") or 120)
        self.ca_file = entry.get("ca_file")
        self.keep = KEEP_KEYS | frozenset(entry.get("wrong_keep") or ())
        # the paths and models the owner allows (Karamel's SERVICES.md, section 1); None allows any
        paths, models = entry.get("allow_paths"), entry.get("allow_models")
        self.allow_paths = [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else None
        self.allow_models = [m for m in models if isinstance(m, str)] if isinstance(models, list) else None
        self.sentence = sentence_for(self.run_id)
        self.seen_ids = set()
        self.lock = threading.Lock()
        self.active = set()  # the connections to the service of the calls in flight
        self.stopping = threading.Event()
        self.keys = [key] if key else []

    def refusal(self, path, body):
        """(outcome, plain note) when the owner's allow lists refuse this call, else None. A call that names no
        model, or whose body is not JSON, is refused when allow_models is set: the gateway cannot tell the model."""
        if self.allow_paths is not None and path not in self.allow_paths:
            return "refused_path", "The path is not one the settings allow for this service (allow_paths)."
        if self.allow_models is not None:
            model = None
            try:
                # a key given twice is refused: the service might read the other one (outside review)
                parsed = json.loads(body.decode("utf-8"), object_pairs_hook=_no_repeated_keys) if body else None
                model = parsed.get("model") if isinstance(parsed, dict) else None
            except ValueError:
                model = None
            if not isinstance(model, str) or model not in self.allow_models:
                return "refused_model", "The model is not one the settings allow for this service (allow_models)."
        return None

    def track(self, sock):
        if sock is None:
            return
        with self.lock:
            self.active.add(sock)
        if self.stopping.is_set():
            self.cut(sock)

    def untrack(self, sock):
        with self.lock:
            self.active.discard(sock)

    @staticmethod
    def cut(sock):
        try:
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish_calls(self):
        """Factory is stopping the gateway: every call still waiting on the service is cut off now, so its handler
        writes its line (with the fingerprint of what the app got) and ends, and the gateway stops by itself."""
        self.stopping.set()
        with self.lock:
            active = list(self.active)
        for sock in active:
            self.cut(sock)

    def reserve(self):
        """(allowed, limit info) under the build's lock; an allowed call is counted at once."""
        def action(fd, data):
            used, tokens = _tally(data, self.name)
            info = {"calls": self.calls, "used": used}
            if self.tokens is not None:
                info.update({"tokens": self.tokens, "tokens_used": tokens})
            if (self.calls is not None and used >= self.calls) or (self.tokens is not None and tokens >= self.tokens):
                return False, info
            _write_line(fd, data, {"ts": _now(), "service": self.name, "run_id": self.run_id, "kind": "call"})
            info["used"] = used + 1
            return True, info
        return _locked(self.count_path, action)

    def add_tokens(self, usage):
        total = (usage or {}).get("total_tokens")
        if isinstance(total, int) and total > 0:
            lib.append_jsonl_locked(self.count_path, {"ts": _now(), "service": self.name, "run_id": self.run_id,
                                                      "kind": "tokens", "n": total})

    def connection(self):
        if self.scheme == "https":
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            if self.ca_file:
                context.load_verify_locations(cafile=os.path.expanduser(self.ca_file))
            return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=context)
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def record(self, line):
        base = {"kind": "gateway_call", "ts": _now(), "run_id": self.run_id, "service": self.name,
                "mode": self.mode, "method": None, "path": None, "status": None, "upstream_called": False,
                "request_id": None, "request_id_from": None, "request_id_repeated": False, "usage": None,
                "duration_ms": 0, "excerpt": "", "streamed": False, "changed": False, "couldnt_tell": False,
                "note": None, "outcome": None, "limit_reached": False, "limit": None, "tls_refused": False,
                "arrived_at": None, "arrived_ms": None, "request_sha256": None, "response_sha256": None}
        base.update(line)
        base["excerpt"] = ""  # kept for older readers; no word of a request or reply is ever written
        for field in ("note", "path", "request_id"):
            base[field] = _clean(base[field], self.keys)
        lib.append_jsonl_locked(self.record_path, base, mkdir=True)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *_args):
        pass

    # -- small helpers --------------------------------------------------

    @staticmethod
    def _plain_body(text):
        return (text + "\n").encode("utf-8")

    def _plain(self, status, text):
        data = self._plain_body(text)
        self.send_response_only(status)
        self.send_header("Date", self.date_time_string())
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _read_body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            parts, total = [], 0
            while True:
                size_line = self.rfile.readline(65537)
                try:
                    size = int(size_line.split(b";", 1)[0].strip() or b"0", 16)
                except ValueError:
                    raise ValueError("bad chunk size")
                if size == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    return b"".join(parts)
                total += size
                if total > MAX_BODY:
                    raise OverflowError()
                parts.append(self.rfile.read(size))
                self.rfile.readline(65537)
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        size = int(length)
        if size < 0:
            raise ValueError("bad length")
        if size > MAX_BODY:
            raise OverflowError()
        return self.rfile.read(size)

    def _forward_headers(self, service):
        listed = set()
        for value in self.headers.get_all("Connection") or []:
            listed.update(part.strip().lower() for part in value.split(",") if part.strip())
        out = []
        for name, value in self.headers.items():
            low = name.lower()
            if (low in HOP_BY_HOP or low in listed or low in DROP_REQUEST or low in AUTH_HEADERS
                    or low == service.key_header or low == service.request_id_header):
                continue
            out.append((name, value))
        return out

    def _reply_headers(self, headers, scrub, keep_length=False):
        listed = set()
        for name, value in headers:
            if name.lower() == "connection":
                listed.update(part.strip().lower() for part in value.split(",") if part.strip())
        out = []
        for name, value in headers:
            low = name.lower()
            if low in HOP_BY_HOP or low in listed:
                continue
            if low in DROP_RESPONSE and not (keep_length and low == "content-length"):
                continue
            out.append((name, scrub.whole(value.encode("latin-1", "replace")).decode("latin-1")))
        return out

    # -- one call -------------------------------------------------------

    def _token_path(self):
        """The request's path without this run's token prefix, or None when the request does not carry it
        (red team 6, H3: another run's code or an agent cannot use this run's gateway). Refused requests are
        not written in this run's record."""
        token = getattr(self.server, "token", None)
        if not token:
            return self.path
        prefix = "/" + token
        head = (self.path or "")[:len(prefix)]
        rest = (self.path or "")[len(prefix):]
        if not hmac.compare_digest(head.encode("latin-1", "replace"), prefix.encode("ascii")):
            return None
        if rest and rest[0] not in "/?":
            return None
        return rest if rest.startswith("/") else "/" + rest

    def _handle(self):
        service = self.server.service
        path = self._token_path()
        if path is None:
            self.close_connection = True
            return self._plain(403, "Forbidden: this gateway serves one Factory run only, and the request did "
                                    "not carry its token")
        self.path = path
        started = time.monotonic()
        line = {"method": self.command, "path": self.path.split("?", 1)[0][:300]}
        line.update(arrival_fields(self.arrived))

        def done(**fields):
            line.update(fields)
            line["duration_ms"] = int((time.monotonic() - started) * 1000)
            self.recorded = True  # one line per call: a later write error adds none (_safe)
            service.record(line)

        def refuse(status, text, **fields):
            # Recorded first, then answered: the record is complete when the client has the reply. The reply
            # body is the gateway's own plain text, fingerprinted like any other (HEAD gets no body).
            if self.command != "HEAD":
                fields["response_sha256"] = hashlib.sha256(self._plain_body(text)).hexdigest()
            done(status=status, **fields)
            self._plain(status, text)

        try:
            body = self._read_body()
        except OverflowError:
            self.close_connection = True
            return refuse(413, "Payload Too Large", outcome="bad_request",
                          note="The request body was too large to carry.")
        except ValueError:
            self.close_connection = True
            return refuse(400, "Bad Request", outcome="bad_request", note="The request body could not be read.")
        # the body exactly as the app sent it (after the chunks of a chunked request are joined), before the key
        # is added or anything changes; its words are never kept, only this fingerprint
        line["request_sha256"] = hashlib.sha256(body).hexdigest()
        if not self.path.startswith("/"):
            return refuse(400, "Bad Request", outcome="bad_request", note="The request did not name a path.")
        refused = service.refusal(self.path.split("?", 1)[0], body)  # the whole path, never the shortened one
        if refused:
            outcome, note = refused
            return refuse(403, "Forbidden: %s" % note, outcome=outcome, note=note)

        if service.mode == "unavailable":
            return refuse(503, "Service Unavailable", outcome="unavailable")

        allowed, info = service.reserve()
        if not allowed:
            text = ("The call limit for this build has been reached (%d of %d calls used). No more calls go to "
                    "this service until the owner raises the limit." % (info["used"], info["calls"])
                    if info.get("calls") is not None and info["used"] >= info["calls"] else
                    "The token limit for this build has been reached. No more calls go to this service until "
                    "the owner raises the limit.")
            return refuse(429, text, outcome="limit_reached", limit_reached=True, limit=info,
                          note="The build's limit for this service was reached, so the call was not sent.")

        wants_stream = False
        if body and _is_json_type(self.headers.get("Content-Type")) and len(body) < 5 * 1024 * 1024:
            try:
                parsed = json.loads(body.decode("utf-8"))
                wants_stream = isinstance(parsed, dict) and parsed.get("stream") is True
            except ValueError:
                pass

        conn = None
        try:
            conn = service.connection()
            conn.putrequest(self.command, service.base_path + self.path, skip_accept_encoding=True)
            for name, value in self._forward_headers(service):
                conn.putheader(name, value)
            if service.key:
                conn.putheader(service.key_header, service.key_prefix + service.key)
            if body or self.command in ("POST", "PUT", "PATCH"):
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body or None)
            # the socket itself: http.client lets go of conn.sock once a reply says it will close
            self.upstream_sock = conn.sock
            service.track(self.upstream_sock)
            resp = conn.getresponse()
        except ssl.SSLCertVerificationError:
            self._close(conn)
            return refuse(502, "Bad Gateway", outcome="upstream_error", tls_refused=True, couldnt_tell=True,
                          note="The outside service's certificate could not be verified, so nothing was sent.")
        except ssl.SSLError as exc:
            self._close(conn)
            return refuse(502, "Bad Gateway", outcome="upstream_error", tls_refused=True, couldnt_tell=True,
                          note="The secure connection to the outside service failed (%s)." % type(exc).__name__)
        except (OSError, http.client.HTTPException) as exc:
            self._close(conn)
            return refuse(502, "Bad Gateway", outcome="upstream_error", couldnt_tell=True,
                          note="The outside service could not be reached (%s)." % (
                              "it took too long" if isinstance(exc, socket.timeout) else type(exc).__name__))

        try:
            self._relay(service, resp, wants_stream, done)
        finally:
            self._close(conn)

    def _close(self, conn):
        self.server.service.untrack(getattr(self, "upstream_sock", None))
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass

    def _relay(self, service, resp, wants_stream, done):
        scrub = _Scrubber(service.keys)
        status, reason = resp.status, resp.reason
        headers = resp.getheaders()
        content_type = resp.getheader("Content-Type") or ""
        request_id = None
        if service.request_id_header:
            value = resp.getheader(service.request_id_header)
            if isinstance(value, str) and value.strip() and not any(k in value for k in service.keys):
                request_id = value.strip()[:200]
        repeated = False
        if request_id:
            with service.lock:
                repeated = request_id in service.seen_ids
                service.seen_ids.add(request_id)
        common = {"status": status, "upstream_called": True, "request_id": request_id,
                  "request_id_from": "upstream" if request_id else None, "request_id_repeated": repeated}
        trouble = status == 429 or status >= 500
        if trouble:
            common.update(couldnt_tell=True, note="The outside service was busy or down (status %d)." % status)
        streamed = _is_stream_type(content_type) or (
            wants_stream and resp.getheader("Content-Length") is None)
        if streamed and self.command != "HEAD":
            return self._relay_stream(service, resp, status, reason, headers, scrub, common, done)

        try:
            data = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            done(status=502, upstream_called=True, outcome="upstream_error", couldnt_tell=True,
                 request_id=request_id, request_id_from="upstream" if request_id else None,
                 response_sha256=hashlib.sha256(self._plain_body("Bad Gateway")).hexdigest(),
                 note="The outside service's reply broke off (%s)." % type(exc).__name__)
            return self._plain(502, "Bad Gateway")
        data = scrub.whole(data)
        usage = None
        is_json = _is_json_type(content_type)
        parsed = None
        if is_json and data:
            try:
                parsed = json.loads(data.decode("utf-8"))
                usage = usage_from(parsed)
            except ValueError:
                parsed = None
        out, changed, note = data, False, None
        if service.mode == "wrong":
            if not 200 <= status < 300:
                note = "The outside service answered with status %d, so there was no reply to change." % status
            elif not is_json:
                note = "The reply was not JSON, so its meaning could not be changed safely."
            elif parsed is None:
                note = "The reply could not be read as JSON, so its meaning could not be changed safely."
            else:
                out = _dump_like(data, change_meaning(parsed, service.sentence, service.keep))
                changed = out != data
                if not changed:
                    note = "The reply held nothing that could be changed."
        if service.mode == "wrong" and not changed:
            common["couldnt_tell"] = True
            common["note"] = common.get("note") or note
        service.add_tokens(usage)
        outcome = "changed" if changed else ("unchanged" if service.mode == "wrong" else "forwarded")
        # The line is written before the reply goes out, so whoever reads the record after the
        # call finished always finds it. It holds the fingerprint of the exact bytes the app gets (after the
        # key is scrubbed and, in a wrong reply run, the meaning changed; a packed reply stays packed), never
        # its words: the excerpt stays empty (Karamel's SERVICES.md: the record may keep no text).
        done(usage=usage, changed=changed, outcome=outcome,
             response_sha256=None if self.command == "HEAD" else hashlib.sha256(out).hexdigest(), **common)
        self.send_response_only(status, reason)
        for name, value in self._reply_headers(headers, scrub, keep_length=self.command == "HEAD"):
            self.send_header(name, value)
        if self.command != "HEAD":
            self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        try:
            if self.command != "HEAD":
                self.wfile.write(out)
        except OSError:
            pass

    def _relay_stream(self, service, resp, status, reason, headers, scrub, common, done):
        reader = _StreamUsage()
        digest = hashlib.sha256()  # of every byte written to the app, in order
        note = None
        self.send_response_only(status, reason)
        for name, value in self._reply_headers(headers, scrub):
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.flush()
            while True:
                chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(4096)
                if not chunk:
                    break
                reader.feed(chunk)
                piece = scrub.feed(chunk)
                if piece:
                    self.wfile.write(piece)
                    digest.update(piece)
                    self.wfile.flush()
            rest = scrub.flush()
            if rest:
                self.wfile.write(rest)
                digest.update(rest)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            note = "The client closed the connection before the reply finished."
        except Exception as exc:  # any trouble mid-stream: the line still says what the app got (outside review)
            note = "The outside service's streamed reply broke off (%s)." % type(exc).__name__
        if service.stopping.is_set():
            note = "Factory stopped the gateway before the reply finished, so the app got only part of it."
        reader.feed(b"\n")
        service.add_tokens(reader.usage)
        fields = dict(common)
        if service.mode == "wrong":
            fields["couldnt_tell"] = True
            fields["note"] = fields.get("note") or "The reply was streamed, so its meaning could not be changed safely."
        elif note:
            fields["note"] = note
        done(usage=reader.usage, streamed=True, outcome="unchanged" if service.mode == "wrong" else "forwarded",
             response_sha256=digest.hexdigest(), **fields)

    def _safe(self):
        self.arrived = time.time()  # the request's arrival: its first line and headers were just read
        self.recorded = False
        self.upstream_sock = None
        try:
            self._handle()
        except Exception as exc:  # the gateway keeps serving; the call is recorded as couldn't tell
            if self.recorded:
                return  # its line is written; an error while answering (the app went away) adds no second line
            try:
                self._plain(502, "Bad Gateway")
            except Exception:
                pass
            try:
                fields = {"method": self.command, "path": (self.path or "").split("?", 1)[0][:300],
                          "status": 502, "outcome": "gateway_error", "couldnt_tell": True,
                          "response_sha256": None if self.command == "HEAD" else
                          hashlib.sha256(self._plain_body("Bad Gateway")).hexdigest(),
                          "note": "The gateway hit a problem (%s)." % type(exc).__name__}
                fields.update(arrival_fields(getattr(self, "arrived", None)))
                self.server.service.record(fields)
            except Exception:
                pass

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _safe


class _Server(ThreadingHTTPServer):
    # Calls still in flight finish (and write their record line) before the process ends.
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = False


def _serve():
    """The gateway process: read the run's settings from stdin, listen, report the addresses, serve."""
    try:
        cfg = json.loads(sys.stdin.read())
    except ValueError:
        sys.stdout.write(json.dumps({"ready": False, "error": "The gateway got unreadable settings."}) + "\n")
        return lib.EXIT.USAGE
    servers = []
    try:
        services = []
        for name, entry in sorted(cfg["services"].items()):
            mode = cfg["modes"][name]
            problem = route_problem(entry)
            if problem:
                raise GatewayError('The service "%s" cannot go through the gateway. %s' % (name, problem))
            # the key comes on standard input (a pipe only this process reads), never from the environment,
            # which other programs of the same user can read (see gateway_env)
            key = None if mode == "unavailable" else (cfg.get("keys") or {}).get(name)
            if mode != "unavailable" and _key_source(entry)[0] is not None and not key:
                raise GatewayError('The key for the service "%s" did not reach the gateway.' % name)
            calls, tokens = _limit_of(name, entry, cfg.get("limits"))
            if mode != "unavailable" and calls is None:
                raise GatewayError('No call limit is set for the service "%s". Set "limit": {"calls": N} in its '
                                   'settings or give one when the run starts.' % name)
            services.append(_Service(name, entry, mode, key, calls, tokens, cfg))
        urls = {}
        for service in services:
            server = _Server(("127.0.0.1", 0), _Handler)
            server.service = service
            server.token = cfg.get("token")
            servers.append(server)
            urls[service.name] = "http://127.0.0.1:%d" % server.server_address[1] + (
                "/" + server.token if server.token else "")
    except (GatewayError, OSError) as exc:
        sys.stdout.write(json.dumps({"ready": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
        return lib.EXIT.NO
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_a: stop.set())
    signal.signal(signal.SIGINT, lambda *_a: stop.set())
    for server in servers:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    sys.stdout.write(json.dumps({"ready": True, "pid": os.getpid(), "urls": urls}) + "\n")
    sys.stdout.flush()
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    parent = cfg.get("parent_pid")
    deadline = time.monotonic() + float(cfg.get("max_life_s") or 6 * 3600)
    while not stop.wait(0.5):
        if parent and os.getppid() != parent:
            break
        if time.monotonic() > deadline:
            break
    for server in servers:
        server.shutdown()  # no new call is taken
    for server in servers:
        server.service.finish_calls()
    for server in servers:
        server.server_close()  # waits for every call in flight to write its line
    return lib.EXIT.OK


GATEWAY_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR")


def gateway_env(settings, env=None):
    """The gateway's own environment: only what it needs to run and reach the services (red team 3,
    item 10). Never a key and never the owner's whole environment: any program of the same user can read
    another's environment on macOS (checked on this Mac, also from inside the sandbox), so the keys reach the
    gateway on its standard input instead (start)."""
    env = os.environ if env is None else env
    out = {name: env[name] for name in GATEWAY_ENV_KEEP if name in env}
    out.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    return out


def keys_for(settings, modes, env=None):
    """{service: key} read by Factory (the parent) for every service that calls out in this run. Raises
    GatewayError in plain words when a key is missing or unreadable."""
    env = os.environ if env is None else env
    keys = {}
    for name, entry in sorted(services_of(settings).items()):
        if modes.get(name) == "unavailable":
            continue
        value = read_key(name, entry, env)
        if value is not None:
            keys[name] = value
    return keys


def start(settings, mode, run_id, record_path, build_dir=None, limits=None, env=None, timeout_s=20,
          max_life_s=6 * 3600):
    """Start the gateway for one run. Returns (process, {service: base_url}); each base_url carries this
    run's token as its first path part, and the gateway refuses requests without it.

    settings: the Factory settings (their "services" block is used). mode: pass, wrong or
    unavailable, or a dict {service: mode}. record_path: the JSON lines file for this run's calls.
    build_dir: the build folder holding the build-wide count (default: the record's folder).
    limits: {service: calls} or {service: {"calls": N, "tokens": M}} set at plan approval; wins over
    the settings. env: the owner's environment the keys are read from (default: this process's); the
    gateway gets only gateway_env() of it.
    With no services declared, returns (None, {}).
    """
    services = services_of(settings)
    if not services:
        return None, {}
    if not isinstance(run_id, str) or not run_id or len(run_id) > 200:
        raise GatewayError("The run id must be a short text.")
    modes = _modes_of(mode, list(services))
    record_path = Path(record_path)
    count_dir = Path(build_dir) if build_dir else record_path.parent
    count_dir.mkdir(parents=True, exist_ok=True)
    record_path.parent.mkdir(parents=True, exist_ok=True)
    for name, entry in sorted(services.items()):
        problem = route_problem(entry)
        if problem:
            raise GatewayError('The service "%s" cannot go through the gateway. %s' % (name, problem))
    keys = keys_for(settings, modes, env)
    cfg = {"services": services, "modes": modes, "run_id": run_id, "record_path": str(record_path),
           "count_path": str(count_dir / COUNT_FILE), "limits": limits or {}, "parent_pid": os.getpid(),
           "max_life_s": max_life_s, "keys": keys,
           # each run's own token: the project's base URL starts with it, and the gateway refuses every
           # request without it (red team 6, H3)
           "token": "factory-" + token_source.token_urlsafe(24)}
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--serve"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=gateway_env(settings, env), close_fds=True, start_new_session=True)
    try:
        proc.stdin.write(json.dumps(cfg).encode("utf-8"))
        proc.stdin.close()
        line = b""
        deadline = time.monotonic() + timeout_s
        while not line.endswith(b"\n"):
            left = deadline - time.monotonic()
            if left <= 0:
                raise GatewayError("The gateway did not start within %d seconds." % timeout_s)
            ready, _w, _x = select.select([proc.stdout], [], [], left)
            if not ready:
                continue
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            line += chunk
        proc.stdout.close()
        try:
            answer = json.loads(line.decode("utf-8"))
        except ValueError:
            raise GatewayError("The gateway stopped before it was ready.")
        if not answer.get("ready"):
            raise GatewayError(answer.get("error") or "The gateway stopped before it was ready.")
        return proc, answer["urls"]
    except BaseException:
        stop(proc)
        raise


def stop(proc, grace_s=5):
    """Stop the gateway by its own process id (a Popen from start, or the number). True once it is gone."""
    if proc is None:
        return True
    pid = proc.pid if hasattr(proc, "pid") else int(proc)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if _gone(proc, pid):
            return True
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if _gone(proc, pid):
            return True
        time.sleep(0.05)
    return False


def stopped_cleanly(proc):
    """True when a gateway started by start() has ended by itself after stop(): every call in flight wrote its line.
    A gateway that had to be killed may have lost a line, so its record is never sealed for a last step."""
    return proc is not None and getattr(proc, "returncode", None) == 0


def _gone(proc, pid):
    if hasattr(proc, "poll"):
        return proc.poll() is not None
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
        if done:
            return True
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def run_record_bytes(record_path, run_id):
    """The exact bytes of one run's record lines (kind gateway_call with that run_id), in the order the gateway
    wrote them, each ending in a newline. Factory seals these into the run's evidence and hands them to the
    contract's last step (FACTORY_GATEWAY_RECORD) once the app and the gateway have stopped (runner.py)."""
    try:
        data = Path(record_path).read_bytes()
    except FileNotFoundError:
        return b""
    out = []
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw.decode("utf-8"))
        except ValueError:
            if run_id.encode("utf-8") in raw:
                raise ValueError("a record line of this run is broken")
            continue
        if isinstance(line, dict) and line.get("kind") == "gateway_call" and line.get("run_id") == run_id:
            out.append(raw + b"\n")
    return b"".join(out)


def read_calls(record_path, run_id=None):
    """The gateway's record lines for a run (all runs when run_id is None)."""
    lines = [line for line in lib.read_jsonl_tail(record_path) if line.get("kind") == "gateway_call"]
    return [line for line in lines if run_id is None or line.get("run_id") == run_id]


# ---------------------------------------------------------------------------
# factory services check
# ---------------------------------------------------------------------------

def _connect_test(entry, timeout=10):
    """A real connection to the upstream: a plain GET of its address, without the key."""
    parts = urlsplit(entry["upstream"])
    scheme = parts.scheme.lower()
    path = parts.path or "/"
    try:
        if scheme == "https":
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            if entry.get("ca_file"):
                context.load_verify_locations(cafile=os.path.expanduser(entry["ca_file"]))
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout, context=context)
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
        try:
            conn.request("GET", path, headers={"Accept-Encoding": "identity"})
            resp = conn.getresponse()
            resp.read(65536)
            return {"reached": True, "status": resp.status, "secure": scheme == "https", "note": None}
        finally:
            conn.close()
    except ssl.SSLCertVerificationError:
        return {"reached": False, "status": None, "secure": False,
                "note": "its certificate could not be verified"}
    except (OSError, http.client.HTTPException) as exc:
        reason = "it took too long" if isinstance(exc, socket.timeout) else (
            "connection refused" if isinstance(exc, ConnectionRefusedError) else type(exc).__name__)
        return {"reached": False, "status": None, "secure": False, "note": reason}


def check_services(cfg, connect=False, env=None):
    """One row per declared service: routed or not, where its key comes from and whether it is there,
    its limit, and with connect=True a real connection test. Never holds a key value."""
    env = os.environ if env is None else env
    rows = []
    for name, entry in sorted(services_of(cfg).items()):
        problem = route_problem(entry)
        kind, where = _key_source(entry)
        found = None
        if kind is not None:
            try:
                found = read_key(name, entry, env) is not None
            except GatewayError:
                found = False
        calls, tokens = _limit_of(name, entry, None)
        row = {"service": name, "upstream": entry.get("upstream"), "routed": problem is None,
               "not_routed_reason": problem, "base_url_env": entry.get("base_url_env"),
               "key_source": kind, "key_from": where if kind == "env" else ("a file" if kind else None),
               "key_found": found, "limit": {"calls": calls, "tokens": tokens}, "connect": None}
        if connect and problem is None:
            row["connect"] = _connect_test(entry)
        rows.append(row)
    return rows


def _row_text(row):
    parts = []
    if not row["routed"]:
        parts.append("not routed. %s Goals that depend on it can never get the badge \"Used the real service\"."
                     % row["not_routed_reason"])
    else:
        parts.append("routed through the gateway; the project gets its address in %s." % row["base_url_env"])
    if row["key_source"] == "env":
        parts.append("Key: from the environment variable %s, %s." % (
            row["key_from"], "which is set" if row["key_found"] else "which is not set"))
    elif row["key_source"] == "file":
        parts.append("Key: from a file outside the project, %s." % (
            "which can be read" if row["key_found"] else "which is not set or can't be read"))
    else:
        parts.append("Key: none.")
    limit = row["limit"]
    if limit["calls"] is not None:
        text = "Limit: %d calls" % limit["calls"]
        if limit["tokens"] is not None:
            text += " and %d tokens" % limit["tokens"]
        parts.append(text + " for the whole build.")
    else:
        parts.append("Limit: none in the settings; one must be given when a run starts.")
    probe = row["connect"]
    if probe is not None:
        if probe["reached"]:
            parts.append("Connection: reached it over %s; it answered with status %d." % (
                "a verified secure connection" if probe["secure"] else "plain http on this computer",
                probe["status"]))
        else:
            parts.append("Connection: could not reach it (%s)." % probe["note"])
    return "%s: %s" % (row["service"], " ".join(parts))


def _check_command(argv):
    parser = argparse.ArgumentParser(prog="factory services check", allow_abbrev=False)
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: services check takes --connect and --json only",
                               "invalid arguments")
    cfg, _sources, _warnings = lib.load_config_full(Path(os.getcwd()))
    rows = check_services(cfg, connect=args.connect)
    bad = [row for row in rows if not row["routed"] or row["key_found"] is False
           or (row["connect"] is not None and not row["connect"]["reached"])]
    if args.json:
        print(json.dumps({"services": rows, "ok": not bad}, indent=2))
    elif not rows:
        print("No outside services are declared in the settings (\"services\" in factory.json).")
    else:
        for row in rows:
            print(_row_text(row))
    return lib.EXIT.NO if bad else lib.EXIT.OK


USAGE = "usage: factory services check [--connect] [--json]"


def main(argv):
    argv = list(argv)
    if argv[:1] == ["--serve"]:
        return _serve()
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return lib.EXIT.OK if argv else lib.EXIT.USAGE
    if argv[0] != "check":
        raise lib.FactoryError(lib.EXIT.USAGE, "factory: services knows one action: check (try: factory services "
                               "--help)", "invalid arguments")
    return _check_command(argv[1:])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        sys.exit(exc.code)
