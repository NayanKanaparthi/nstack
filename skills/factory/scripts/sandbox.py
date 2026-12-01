#!/usr/bin/env python3
"""Factory's sandbox: Apple's Seatbelt on macOS (`/usr/bin/sandbox-exec -p <profile> <command>`).

It is the same mechanism Claude Code's and Codex's own sandboxes use on macOS. Every project command
(installs, builds, piece checks, fast tests, contract runs, setup, start, ready and confirm commands)
and every agent run (test writer, builder, checker, reviewers, researcher, summaries) is started inside
a profile Factory writes for that one command. Everything it starts inherits the profile.

What a project command's profile does:
  - no reading and no writing of the Factory home (every build folder, the record and its key, the
    seals, the outbox, the machine settings), the gateway's key files, and the owner's private folders
    (the `sandbox.private` setting, DEFAULT_PRIVATE when it is not set);
  - writing only in the run's own folders (its copy, its HOME, its TMPDIR and its results folder);
  - no outbound network except this computer (127.0.0.1, so the Factory gateway works), never Factory's
    own ports 4242 and 7878, and the hosts the contract (`subject.hosts`) or the machine settings
    (`sandbox.hosts`) approve, reached over https through a small proxy Factory runs (HTTPS_PROXY);
  - no signals to processes outside the sandbox.

What an agent's profile does:
  - the same denials of the Factory home, build folders, key files and private folders, except the
    exact files its own program needs to sign in (AGENT_PROGRAMS, checked on this Mac on 2026-11-30);
  - writing only in the folder it works in (its piece's copy), its own temporary folder and what its
    own program needs (codex: its ~/.codex folder, but never the files that hold its settings or
    instructions);
  - network open (it must reach its model provider), but never Factory's own ports 4242 and 7878;
  - no signals to processes outside the sandbox.

The setting `sandbox` (machine settings file <factory home>/config.json only, never the project's
factory.json): "on" (the default on macOS), or {"mode": "off", "reason": "..."}. When it is on and the
sandbox cannot be used (sandbox-exec is missing, or a profile does not apply), Factory refuses to run the
command and says why; there is no quiet fallback. On Linux the equivalent is bubblewrap, which is not built
yet: there the setting defaults to off and the board says "Not sandboxed".

Python 3.9 standard library only.
"""

import hashlib
import json
import os
import select
import socket
import subprocess
import sys
import threading
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
LABEL_ON = "Sandboxed (macOS)"
LABEL_OFF = "Not sandboxed"
NEVER_PORTS = (4242, 7878)
MODES = ("on", "off")

# The owner's private folders: no project command and no agent may read or write them (an agent's own
# sign-in files are the only exception, AGENT_PROGRAMS). The `sandbox.private` setting replaces the list.
DEFAULT_PRIVATE = (
    "~/.ssh", "~/.gnupg", "~/.aws", "~/.config", "~/.claude", "~/.claude.json", "~/.codex",
    "~/.netrc", "~/.git-credentials", "~/.docker", "~/.kube", "~/.npmrc", "~/.pypirc",
    "~/Library/Keychains", "~/Library/Cookies", "~/Library/Safari", "~/Library/Mail", "~/Library/Messages",
    "~/Library/Application Support/Google/Chrome", "~/Library/Application Support/BraveSoftware",
    "~/Library/Application Support/Microsoft Edge", "~/Library/Application Support/Firefox",
    "~/Library/Application Support/Arc",
)

# What each agent program needs to sign in and run, found on this Mac (macOS 26.5.1, claude 2.1.331,
# codex 0.144.1) by running each one under a profile that denied the folder, then allowing only what it
# needed:
#   claude reads its sign-in from the login keychain: it needs to read the two keychain files, nothing in
#          ~/.claude and not ~/.claude.json (it runs and answers with both unreadable; it prints a warning
#          that ~/.claude/settings.json cannot be read, which `--setting-sources project,local` silences).
#   codex  keeps its sign-in in ~/.codex/auth.json and must write its state there (sqlite files, logs,
#          caches); it fails to start without writing ~/.codex. It does not need the keychain. The files
#          that hold its settings and standing instructions stay unwritable ("protect").
# "*" at the end of a protect entry means every name that starts with it.
AGENT_PROGRAMS = {
    "claude": {"read": ["~/Library/Keychains/login.keychain-db", "~/Library/Keychains/metadata.keychain-db"],
               "write": [], "protect": []},
    "codex": {"read": ["~/.codex"], "write": ["~/.codex"],
              "protect": ["~/.codex/config.toml", "~/.codex/AGENTS*", "~/.codex/rules", "~/.codex/prompts",
                          "~/.codex/skills", "~/.codex/plugins", "~/.codex/memories", "~/.codex/memories_*",
                          "~/.codex/automations", "~/.codex/hooks*"]},
}

# Files every process may write: the terminal and the null devices, and xcrun's cache (git and python3
# from Xcode's tools write it in the system temporary folder).
DEVICE_WRITES = ('(literal "/dev/null")', '(literal "/dev/zero")', '(literal "/dev/dtracehelper")',
                 '(regex #"^/dev/tty")', '(regex #"^/dev/fd/")',
                 '(regex #"^/private/var/folders/[^/]+/[^/]+/T/xcrun_db")')


class SandboxError(Exception):
    """The sandbox is on but cannot be used. The message says so in plain words."""


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def is_macos():
    return sys.platform == "darwin"


def settings_problems(value, label="the machine settings"):
    """Plain problems with a `sandbox` setting value (empty when it is fine)."""
    if value is None:
        return []
    if isinstance(value, str):
        if value == "on":
            return []
        if value == "off":
            return ['%s: "sandbox": "off" needs a reason: {"mode": "off", "reason": "..."}' % label]
        return ['%s: "sandbox" must be "on" or {"mode": "off", "reason": "..."}' % label]
    if not isinstance(value, dict):
        return ['%s: "sandbox" must be "on" or an object' % label]
    out = []
    mode = value.get("mode", "on")
    if mode not in MODES:
        out.append('%s: "sandbox.mode" must be "on" or "off"' % label)
    if mode == "off" and not (isinstance(value.get("reason"), str) and value["reason"].strip()):
        out.append('%s: "sandbox.mode" is "off", which needs a "reason" saying why' % label)
    for key in ("private", "hosts", "write"):
        if key in value and (not isinstance(value[key], list) or not all(isinstance(x, str) and x.strip()
                                                                       for x in value[key])):
            out.append('%s: "sandbox.%s" must be a list of texts' % (label, key))
    for host in value.get("hosts") or []:
        if isinstance(host, str) and not host_ok(host):
            out.append('%s: "sandbox.hosts" lists %s, which is not a host name such as registry.npmjs.org'
                       % (label, json.dumps(host)))
    programs = value.get("agent_paths")
    if programs is not None:
        if not isinstance(programs, dict):
            out.append('%s: "sandbox.agent_paths" must be an object such as {"opencode": {"read": [...], '
                       '"write": [...]}}' % label)
        else:
            for name, entry in programs.items():
                if not isinstance(entry, dict) or any(
                        k not in ("read", "write", "protect") or not isinstance(v, list)
                        or not all(isinstance(x, str) for x in v) for k, v in entry.items()):
                    out.append('%s: "sandbox.agent_paths.%s" must be {"read": [...], "write": [...], '
                               '"protect": [...]}' % (label, name))
    known = ("mode", "reason", "private", "hosts", "write", "agent_paths")
    for key in value:
        if key not in known:
            out.append('%s: "sandbox.%s" is not known (use %s)' % (label, key, ", ".join(known)))
    return out


def host_ok(host):
    if not isinstance(host, str) or not host or len(host) > 253:
        return False
    name = host[2:] if host.startswith("*.") else host
    parts = name.split(".")
    return len(parts) >= 2 and all(p and len(p) <= 63 and all(c.isalnum() or c == "-" for c in p) for p in parts)


def config(cfg):
    """The effective sandbox setting: {"mode", "reason", "private", "hosts", "write", "agent_paths"}."""
    raw = (cfg or {}).get("sandbox") if isinstance(cfg, dict) else None
    if isinstance(raw, str):
        raw = {"mode": raw}
    raw = raw if isinstance(raw, dict) else {}
    mode = raw.get("mode")
    reason = raw.get("reason") if isinstance(raw.get("reason"), str) else None
    if mode not in MODES:
        if is_macos():
            mode = "on"
        else:
            mode, reason = "off", ("Factory's sandbox is built for macOS only. On Linux the equivalent is "
                                   "bubblewrap, which is not built yet.")
    if mode == "off" and not (reason and reason.strip()):
        mode = "on"  # an off without a reason is not honoured (the settings check refuses it too)
    out = {"mode": mode, "reason": reason,
           "private": list(raw["private"]) if isinstance(raw.get("private"), list) else list(DEFAULT_PRIVATE),
           "hosts": [h for h in raw.get("hosts") or [] if host_ok(h)],
           "write": [w for w in raw.get("write") or [] if isinstance(w, str) and w.strip()],
           "agent_paths": raw.get("agent_paths") if isinstance(raw.get("agent_paths"), dict) else {}}
    return out


def is_on(cfg):
    return config(cfg)["mode"] == "on"


def label(cfg):
    return LABEL_ON if is_on(cfg) else LABEL_OFF


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------

def owner_home():
    """The owner's real home folder (never a project command's fresh HOME)."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return os.path.expanduser("~")


def expand(path):
    text = str(path)
    if text == "~" or text.startswith("~/"):
        text = owner_home() + text[1:]
    return text


def real(path):
    """The path as the kernel sees it: links followed (/tmp is /private/tmp), even when it does not exist."""
    return os.path.realpath(expand(path))


def factory_home_of(build_dir):
    """The Factory home that holds a build folder (<home>/runs/<project>/<build>), or None."""
    path = Path(os.path.abspath(str(build_dir)))
    if path.parent.parent.name == "runs":
        return path.parent.parent.parent
    return None


def guarded(cfg, build_dir=None, factory_home=None):
    """Every folder and file the sandbox never lets a project command or an agent read or write:
    the Factory home, the build folder, and the gateway's key files. (The private folders are apart.)"""
    found = []
    homes = [factory_home] if factory_home else []
    if build_dir is not None:
        homes.append(factory_home_of(build_dir))
    if not factory_home:
        chosen = os.environ.get("FACTORY_HOME")
        homes.append(Path(chosen) if chosen else Path(owner_home()) / ".factory")
    for item in homes + [build_dir]:
        if item:
            found.append(real(item))
    services = (cfg or {}).get("services") if isinstance(cfg, dict) else None
    for entry in (services or {}).values() if isinstance(services, dict) else []:
        key = entry.get("key") if isinstance(entry, dict) else None
        if isinstance(key, dict) and isinstance(key.get("from_file"), str):
            found.append(real(key["from_file"]))
    out = []
    for path in found:
        if path not in out and path != "/":
            out.append(path)
    return out


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

def _q(path):
    return '"%s"' % str(path).replace("\\", "\\\\").replace('"', '\\"')


def _rx_escape(text):
    return "".join("\\" + c if c in ".^$*+?()[]{}|\\\"" else c for c in text)


def _filters(paths, prefix_ok=False):
    out = []
    for path in paths:
        text = str(path)
        if prefix_ok and text.endswith("*"):
            out.append('(regex #"^%s")' % _rx_escape(_prefix_real(text[:-1])))
        else:
            out.append("(subpath %s)" % _q(real(text)))
    return out


def _prefix_real(prefix):
    """A name prefix with its folder resolved: ~/.codex/AGENTS -> /Users/me/.codex/AGENTS."""
    folder, name = os.path.split(expand(prefix))
    return os.path.join(os.path.realpath(folder), name)


def _rule(action, ops, filters):
    if not filters:
        return ""
    return "(%s %s\n  %s)\n" % (action, ops, "\n  ".join(filters))


def project_profile(write, guard, private, extra_write=()):
    """The Seatbelt profile for one project command."""
    text = "(version 1)\n(allow default)\n"
    text += "; files: written only in the run's own folders\n(deny file-write*)\n"
    text += _rule("allow", "file-write*", _filters(list(write) + list(extra_write)) + list(DEVICE_WRITES))
    text += "; the owner's private folders: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(private))
    text += "; network: this computer only, never Factory's own ports\n(deny network-outbound)\n"
    text += _rule("allow", "network-outbound", ['(remote ip "localhost:*")'] + _filters(write))
    text += _rule("deny", "network-outbound", ['(remote ip "localhost:%d")' % p for p in NEVER_PORTS])
    text += "; other processes: no signals\n(deny signal)\n(allow signal (target same-sandbox))\n"
    text += "; the Factory home, the build folders and the gateway's key files: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(guard))
    return text


def agent_profile(write, guard, private, program_paths, extra_write=()):
    """The Seatbelt profile for one agent run. program_paths: {"read", "write", "protect"} of its program."""
    text = "(version 1)\n(allow default)\n"
    text += "; files: written only in its own folder and its temporary folder\n(deny file-write*)\n"
    text += _rule("allow", "file-write*", _filters(list(write) + list(extra_write)) + list(DEVICE_WRITES))
    text += "; the owner's private folders: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(private))
    text += "; what its own program needs to sign in and run, and nothing more\n"
    text += _rule("allow", "file-read*", _filters(program_paths.get("read") or []))
    text += _rule("allow", "file-read* file-write*", _filters(program_paths.get("write") or []))
    text += _rule("deny", "file-write*", _filters(program_paths.get("protect") or [], prefix_ok=True))
    text += "; network: open (its model provider), never Factory's own ports\n"
    text += _rule("deny", "network-outbound", ['(remote ip "localhost:%d")' % p for p in NEVER_PORTS])
    text += "; other processes: no signals\n(deny signal)\n(allow signal (target same-sandbox))\n"
    text += "; the Factory home, the build folders and the gateway's key files: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(guard))
    return text


_APPLIES = {}
_APPLIES_LOCK = threading.Lock()


def sandbox_exec():
    """The sandbox-exec program (never taken from the environment, so nothing can swap in a fake one)."""
    return SANDBOX_EXEC


def applies(profile):
    """None when the profile applies on this computer, else the plain reason it does not."""
    program = sandbox_exec()
    key = hashlib.sha256((program + "\n" + profile).encode("utf-8")).hexdigest()
    with _APPLIES_LOCK:
        if key in _APPLIES:
            return _APPLIES[key]
    if not (os.path.isfile(program) and os.access(program, os.X_OK)):
        why = "%s is missing on this computer" % program
    else:
        try:
            done = subprocess.run([program, "-p", profile, "/usr/bin/true"], capture_output=True, text=True,
                                  timeout=20, stdin=subprocess.DEVNULL)
            said = (done.stderr or done.stdout or "").strip().splitlines()
            why = None if done.returncode == 0 else "the sandbox profile did not apply (%s)" % (
                said[0] if said else "exit %d" % done.returncode)
        except (OSError, subprocess.SubprocessError) as exc:
            why = "sandbox-exec could not be started (%s)" % exc
    with _APPLIES_LOCK:
        _APPLIES[key] = why
    return why


def refusal(what, why):
    return ("Factory's sandbox is on, but %s, so Factory will not run %s. Fix it, or turn the sandbox off in "
            "your machine settings (<factory home>/config.json) with "
            "{\"sandbox\": {\"mode\": \"off\", \"reason\": \"...\"}}." % (why, what))


class Box(object):
    """One command's sandbox: wrap(argv) or wrap_shell(text) gives the command to start."""

    def __init__(self, profile, kind, proxy=None):
        self.profile = profile
        self.kind = kind
        self.proxy = proxy
        self.label = LABEL_ON

    def wrap(self, argv):
        return [sandbox_exec(), "-p", self.profile] + [str(a) for a in argv]

    def wrap_command(self, cmd):
        """A command as Factory runs it (a text through /bin/sh -c, or a list), inside the sandbox."""
        return self.wrap(["/bin/sh", "-c", cmd] if isinstance(cmd, str) else list(cmd))

    def env(self):
        """Extra environment for the command: the proxy to the approved hosts, when there are any."""
        if self.proxy is None:
            return {}
        url = "http://127.0.0.1:%d" % self.proxy.port
        return {"HTTPS_PROXY": url, "https_proxy": url, "HTTP_PROXY": url, "http_proxy": url,
                "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1"}

    def close(self):
        if self.proxy is not None:
            self.proxy.stop()
            self.proxy = None


def for_project(cfg, build_dir, write, hosts=(), what="the project's command"):
    """The Box for one project command, or None when the sandbox is off. Raises SandboxError when it is
    on and cannot be used. write: the run's own folders (its copy, HOME, TMPDIR, results)."""
    conf = config(cfg)
    if conf["mode"] != "on":
        return None
    guard = guarded(cfg, build_dir)
    for folder in write:
        if any(real(folder) == g or real(folder).startswith(g.rstrip("/") + "/") for g in guard):
            raise SandboxError(refusal(what, "its folder %s is inside the Factory home or the build folder" % folder))
    profile = project_profile(write, guard, conf["private"], conf["write"])
    why = applies(profile)
    if why:
        raise SandboxError(refusal(what, why))
    approved = []
    for host in list(conf["hosts"]) + list(hosts or ()):
        if host_ok(host) and host not in approved:
            approved.append(host)
    proxy = HostProxy(approved).start() if approved else None
    return Box(profile, "project", proxy)


def program_name(argv, runner=None):
    """The agent program's short name (claude, codex, ...) from the runner or the command."""
    if isinstance(runner, str) and runner:
        return runner.lower()
    first = os.path.basename(str((argv or [""])[0])).lower()
    return first


def program_paths(cfg, name):
    """What an agent's program may read and write beyond its own folders: the built-in AGENT_PROGRAMS
    entry and the owner's `sandbox.agent_paths` entry for it."""
    conf = config(cfg)
    base = AGENT_PROGRAMS.get(name) or {}
    more = conf["agent_paths"].get(name) if isinstance(conf["agent_paths"].get(name), dict) else {}
    out = {}
    for key in ("read", "write", "protect"):
        out[key] = list(base.get(key) or []) + [p for p in more.get(key) or [] if isinstance(p, str)]
    return out


def for_agent(cfg, build_dir, folder, tmp, program, what="the agent"):
    """The Box for one agent run, or None when the sandbox is off. folder: the folder it works in (its
    piece's copy); tmp: its own temporary folder. Raises SandboxError when it is on and cannot be used."""
    conf = config(cfg)
    if conf["mode"] != "on":
        return None
    guard = guarded(cfg, build_dir)
    for item in (folder, tmp):
        if item and any(real(item) == g or real(item).startswith(g.rstrip("/") + "/") for g in guard):
            raise SandboxError(refusal(what, "its folder %s is inside the Factory home or the build folder" % item))
    paths = program_paths(cfg, program)
    profile = agent_profile([p for p in (folder, tmp) if p], guard, conf["private"], paths, conf["write"])
    why = applies(profile)
    if why:
        raise SandboxError(refusal(what, why))
    return Box(profile, "agent")


def codex_own_sandbox(argv):
    """Codex's own sandbox (`-s`/`--sandbox` other than danger-full-access) cannot start inside Factory's:
    macOS refuses a second Seatbelt profile (sandbox_apply: Operation not permitted, checked on this Mac).
    Returns (argv with codex's own sandbox set to danger-full-access, the mode it had, or None)."""
    argv = list(argv)
    if not argv or os.path.basename(str(argv[0])).lower() != "codex":
        return argv, None
    for index, part in enumerate(argv):
        if part in ("-s", "--sandbox") and index + 1 < len(argv) and argv[index + 1] != "danger-full-access":
            had = argv[index + 1]
            argv[index + 1] = "danger-full-access"
            return argv, had
        if part.startswith("--sandbox=") and part.split("=", 1)[1] != "danger-full-access":
            had = part.split("=", 1)[1]
            argv[index] = "--sandbox=danger-full-access"
            return argv, had
    return argv, None


# ---------------------------------------------------------------------------
# the proxy to approved hosts (https CONNECT only)
# ---------------------------------------------------------------------------

class HostProxy(object):
    """A small https proxy on 127.0.0.1 that opens tunnels only to the approved hosts (port 443).
    Project commands reach it through HTTPS_PROXY; the sandbox blocks every other way out."""

    def __init__(self, hosts):
        self.hosts = [h.lower() for h in hosts]
        self.port = None
        self.sock = None
        self.stopping = threading.Event()
        self.refused = []

    def allowed(self, host, port):
        host = host.lower().rstrip(".")
        if port != 443:
            return False
        for item in self.hosts:
            if item.startswith("*.") and host.endswith(item[1:]) and host != item[2:]:
                return True
            if host == item:
                return True
        return False

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(32)
        self.port = self.sock.getsockname()[1]
        thread = threading.Thread(target=self._serve, daemon=True)
        thread.start()
        return self

    def stop(self):
        self.stopping.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def _serve(self):
        while not self.stopping.is_set():
            try:
                client, _addr = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(client,), daemon=True).start()

    def _one(self, client):
        upstream = None
        try:
            client.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 16384:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace").split()
            if len(line) < 2 or line[0].upper() != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Only https through Factory's proxy\r\nContent-Length: 0\r\n\r\n")
                return
            host, _, port = line[1].rpartition(":")
            try:
                port = int(port)
            except ValueError:
                port = -1
            if not self.allowed(host.strip("[]"), port):
                self.refused.append(line[1])
                client.sendall(b"HTTP/1.1 403 Not an approved host\r\nContent-Length: 0\r\n\r\n")
                return
            upstream = socket.create_connection((host, port), timeout=30)
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            rest = head.split(b"\r\n\r\n", 1)[1]
            if rest:
                upstream.sendall(rest)
            self._pipe(client, upstream)
        except OSError:
            return
        finally:
            for item in (client, upstream):
                if item is not None:
                    try:
                        item.close()
                    except OSError:
                        pass

    def _pipe(self, a, b):
        a.settimeout(None)
        b.settimeout(None)
        while not self.stopping.is_set():
            ready, _w, _x = select.select([a, b], [], [], 1.0)
            for item in ready:
                data = item.recv(65536)
                if not data:
                    return
                (b if item is a else a).sendall(data)


# ---------------------------------------------------------------------------
# plain words for the board and the docs
# ---------------------------------------------------------------------------

BLOCKS = (
    "Project commands and agents cannot read or change the Factory home: the build folders, the record and its "
    "key, the seals, the outbox and your machine settings.",
    "Project commands and agents cannot read the gateway's key files or your private folders (~/.ssh, ~/.aws, "
    "~/.config, your keychains and browser profiles, and the rest of the list).",
    "Project commands and agents can write only in the folder they work in and their own temporary folders.",
    "Project commands cannot reach the internet: only this computer, and the hosts you approve.",
    "Project commands and agents cannot stop or signal Factory or other programs.",
)
DOES_NOT_BLOCK = (
    "Agents can still send the code they were given to their model provider; their network stays open.",
    "Project commands and agents can still read your other files that are not on the private list.",
    "Any program you run can read the environment of your other programs, so a key you export in your shell "
    "is not hidden from them; keep service keys in a key file.",
    "An agent can read and replace its own program's sign-in file when the program keeps one in a file. It can "
    "also ask your keychain for items, and macOS asks you first for any item that is not its program's own.",
    "Apple marks the sandbox tool as deprecated, though the major coding agents use it on macOS today.",
)


def describe(cfg):
    """{"on", "label", "reason", "blocks", "does_not_block"} for the board and `factory status`."""
    conf = config(cfg)
    on = conf["mode"] == "on"
    return {"on": on, "label": LABEL_ON if on else LABEL_OFF, "reason": None if on else conf["reason"],
            "blocks": list(BLOCKS) if on else [], "does_not_block": list(DOES_NOT_BLOCK) if on else []}
