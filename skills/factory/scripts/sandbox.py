#!/usr/bin/env python3
"""Factory's sandbox: Apple's Seatbelt on macOS (`/usr/bin/sandbox-exec -p <profile> <command>`).

It is the same mechanism Claude Code's and Codex's own sandboxes use on macOS. Every project command
(installs, builds, piece checks, fast tests, contract runs, setup, start, ready and confirm commands, every
`factory step` except release steps, eval runs and eval measures, bootstrap's engine-test runs) and every agent
run (test writer, builder, checker, reviewers, researcher, summaries, preflight's model probes) is started
inside a profile Factory writes for that one command. Everything it starts inherits the profile. Release steps
are the one exception: they run outside it only when the owner passes --owner-unsandboxed, are recorded as
owner-run and are never evidence (red team 6, C1), and their commands come only from the owner's machine
settings file, never a project's factory.json (red team 7, C4).

What a project command's profile does:
  - no reading and no writing of the Factory home (every build folder, the record and its key, the
    seals, the outbox, the machine settings), the gateway's key files, and the owner's private folders
    (the `sandbox.private` setting, DEFAULT_PRIVATE when it is not set);
  - writing only in the run's own folders (its copy, its HOME, its TMPDIR and its results folder), never the
    copy's git metadata (.git), never a .git above it, and never moving the copy itself; in a contract run each
    part has its own profile (Box.variant, red team 7, C2): the started app writes only its data folder and its
    own TMPDIR, and a write to the copy, the check's folders or the results stops it (SIGKILL);
  - no outbound network except this run's own ports on this computer (its app, its spare ports, its gateway
    and its proxy; red team 6, H3), never Factory's own ports 4242 and 7878, and the hosts the contract
    (`subject.hosts`) or the machine settings (`sandbox.hosts`) approve, reached over https through a small
    proxy Factory runs (HTTPS_PROXY, with this run's own token);
  - listening only on its own app port and spare ports (FACTORY_SPARE_PORTS) and on sockets in its own folders;
  - no helpers outside the sandbox acting for it (red team 6, H4): no launchd jobs, no Apple events, no
    osascript, cron or at, no opening of other apps (LaunchServices), no clipboard, no Spotlight, no keychain,
    no ssh-agent, gpg-agent or Docker socket;
  - no signals to processes outside the sandbox.

What an agent's profile does:
  - the same denials of the Factory home, build folders, key files and private folders, except the
    exact files its own program needs to sign in (AGENT_PROGRAMS, checked on this Mac on 2026-12-01);
  - writing only in the folder it works in (its piece's copy, never its .git) and its own temporary folder;
  - no direct network connection at all (red team 8, H2): it reaches its model provider only through its own
    Factory agent proxy (AgentProxy, HTTPS_PROXY in its environment), which opens tunnels only to public
    addresses and refuses this computer's own addresses and every loopback, private, link-local, shared or
    reserved address (Seatbelt itself names no address but localhost and *); when the owner lists a proxy in
    `sandbox.agent_proxy`, Factory's agent proxy makes the same checks and then chains to that proxy itself, at its
    exact address, for the address it checked (red team 9, H2: the owner proxy's port is never opened to the agent),
    and a proxy named only in the environment is never used; on this computer only a local model server
    and `sandbox.agent_ports` besides (red team 7, H2: a run's gateway and proxy token can be read from that run's
    processes, since macOS lets any program of the same user read another's environment and no Seatbelt operation
    stops KERN_PROCARGS2, so what keeps an agent away is that the port is closed to it), never a socket in the
    owner's home folder, and no listening on any network port, except that a builder call (BUILDER_ACTORS) gets its
    own private ports (FACTORY_BUILDER_PORTS, picked free at launch from BUILDER_PORT_FIRST to BUILDER_PORT_LAST,
    held in one per-user, machine-wide port book (ports_dir), whichever Factory home started it, and written on the
    call's line): it may listen on them and reach them, to start the app it builds and try it, and no other agent,
    project command or contract run may reach or listen on them; what it started is stopped by process id when the
    call ends (stop_builder_leftovers: its process group, and what works in, holds a file in or holds a port of its
    copy, temporary folder and ports), a port something still holds is kept reserved, and nothing seen there is
    evidence;
  - the same helpers closed, except the keychain service for a program that signs in with it (claude) or
    checks certificates with it (codex);
  - a scrubbed environment (agent_env, red team 6, H5);
  - no signals to processes outside the sandbox.

The setting `sandbox` (machine settings file <factory home>/config.json only, never the project's
factory.json): "on" (the default on macOS), or {"mode": "off", "reason": "..."}. When it is on and the
sandbox cannot be used (sandbox-exec is missing, or a profile does not apply), Factory refuses to run the
command and says why; there is no quiet fallback. On Linux the equivalent is bubblewrap, which is not built
yet: there the setting defaults to off and the board says "Not sandboxed". `sandbox.agent_env` lists extra
environment names (or name starts ending in *) every agent keeps.

Python 3.9 standard library only.
"""

import base64
import ctypes
import ctypes.util
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import select
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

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

# The owner's broad personal areas (issue 21): reading inside them is what shows macOS privacy prompts ("would like to
# access files in your Desktop folder") when an agent or a command searches the home folder or the whole disk. No
# agent and no project command may read in them: Desktop, Documents, Downloads, Pictures, Movies, Music, the Library
# folder (iCloud Drive is ~/Library/Mobile Documents, other cloud folders ~/Library/CloudStorage, other apps' data
# ~/Library/Containers), the Trash and removable or network volumes (/Volumes). The `sandbox.personal` setting
# replaces the list.
PERSONAL_AREAS = ("~/Desktop", "~/Documents", "~/Downloads", "~/Pictures", "~/Movies", "~/Music", "~/Library",
                  "~/.Trash", "/Volumes")
# The exact folders inside those areas that the language runtimes and tools read (read only): package and browser
# caches, Python's per-user packages and pnpm's store. The `sandbox.personal_ok` setting adds more. Besides these, a
# run may always read its own folders (its copy or project folder and its temporary folders), the git folder its copy
# points to (a project kept on the Desktop has its git folder there), the kit's own folder and the folder of the
# agent's own program.
PERSONAL_READ_OK = (
    "~/Library/Caches/ms-playwright", "~/Library/Caches/node-gyp", "~/Library/Caches/pip", "~/Library/Caches/pypoetry",
    "~/Library/Caches/Homebrew", "~/Library/Caches/Yarn", "~/Library/Caches/pnpm", "~/Library/Caches/Cypress",
    "~/Library/Caches/go-build", "~/Library/Caches/deno", "~/Library/Caches/typescript", "~/Library/Python",
    "~/Library/pnpm",
)
KIT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# What each agent program needs to sign in and run, found on this Mac (macOS 26.5.1, claude 2.1.331,
# codex 0.144.1) by running each one under a profile that denied the folder, then allowing only what it
# needed, one file at a time (red team 6, H5):
#   claude reads its sign-in from the login keychain: it needs to read the two keychain files and to ask the
#          keychain service (com.apple.SecurityServer); nothing in ~/.claude and not ~/.claude.json (it runs
#          and answers with both unreadable; it prints a warning that ~/.claude/settings.json cannot be
#          read, which `--setting-sources project,local` silences).
#   codex  needs to read the ~/.codex folder entry itself, its sign-in (auth.json) and its settings
#          (config.toml), and to write installation_id. Nothing else in ~/.codex: not its past sessions,
#          memories, skills, logs or state files (it answers and edits files without them, and says it
#          could not record this session or create PATH aliases). It also needs the keychain service to
#          check https certificates (without it: "invalid peer certificate: UnknownIssuer"). Its settings
#          and instruction files stay unwritable ("protect").
# "*" at the end of a protect entry means every name that starts with it; "/" at the end of a path means the
# folder entry itself, not what is in it. "services": the keychain services it may ask (KEYCHAIN_SERVICES).
# "env": extra environment names it keeps (AGENT_ENV_KEEP).
AGENT_PROGRAMS = {
    "claude": {"read": ["~/Library/Keychains/login.keychain-db", "~/Library/Keychains/metadata.keychain-db"],
               "write": [], "protect": [], "services": ["com.apple.SecurityServer"], "env": []},
    "codex": {"read": ["~/.codex/", "~/.codex/auth.json", "~/.codex/config.toml"],
              "write": ["~/.codex/installation_id"],
              "protect": ["~/.codex/config.toml", "~/.codex/auth.json", "~/.codex/AGENTS*", "~/.codex/rules",
                          "~/.codex/prompts", "~/.codex/skills", "~/.codex/plugins", "~/.codex/memories",
                          "~/.codex/memories_*", "~/.codex/automations", "~/.codex/hooks*"],
              "services": ["com.apple.SecurityServer"], "env": ["CODEX_HOME"]},
}

# Files every process may write: the terminal and the null devices, and xcrun's cache (git and python3
# from Xcode's tools write it in the system temporary folder).
DEVICE_WRITES = ('(literal "/dev/null")', '(literal "/dev/zero")', '(literal "/dev/dtracehelper")',
                 '(regex #"^/dev/tty")', '(regex #"^/dev/fd/")',
                 '(regex #"^/private/var/folders/[^/]+/[^/]+/T/xcrun_db")')


# Programs that hand work to a helper outside the sandbox: AppleScript (Apple events to other apps) and the
# schedulers (cron and at run their jobs later, outside it). Tried on this Mac: osascript starts and sends.
DEPUTY_PROGRAMS = ("/usr/bin/osascript", "/usr/bin/crontab", "/usr/bin/at", "/usr/bin/batch")
# Mach services of same-user helpers that act for whoever asks: the clipboard, Apple events and Spotlight
# (it answers questions about every indexed file). bootstrap_look_up on each works outside the sandbox and
# is refused inside it (checked on this Mac, tests_v2/test_v3_sandbox_rt6.py).
DEPUTY_SERVICES = ("com.apple.pasteboard.1", "com.apple.coreservices.appleevents", "com.apple.metadata.mds")
# The keychain's services: securityd hands out items for the caller. Only an agent program that keeps its
# sign-in in the keychain (claude) may use them (AGENT_PROGRAMS "services").
KEYCHAIN_SERVICES = ("com.apple.SecurityServer", "com.apple.securityd.xpc")
# The owner's agent sockets: ssh-agent (launchd's Listeners socket, SSH_AUTH_SOCK), gpg-agent and Docker.
AGENT_SOCKETS_RX = (r"^/private/tmp/com\.apple\.launchd\.[^/]+/Listeners$", r"/S\.gpg-agent", r"docker\.sock$")
# Spare ports each project command may listen on besides its app's own (FACTORY_SPARE_PORTS): a test
# that starts its own small server uses one of them; it cannot listen on any other port.
SPARE_PORTS = 3
# A builder's private ports (FACTORY_BUILDER_PORTS): each builder call gets BUILDER_PORT_COUNT ports of its own,
# picked free at launch from this range and held in the machine-wide port book (reserve_builder_ports), so it can
# start the app it is building and try it. Only that builder's profile may listen on them or reach them. The range lies below
# the ports the system hands out (49152 and up), where every contract run's app, spare ports, gateway and proxy
# live, so a run port and a builder port never overlap; every other profile drops this whole range from what it
# may reach or listen on (project_profile, agent_profile), and `sandbox.agent_ports` may not name one.
BUILDER_PORT_FIRST = 47200
BUILDER_PORT_LAST = 48799
BUILDER_PORT_COUNT = 3
# A port a builder call gave back is not handed out again for this long while others are free: a process of that
# call that escaped Factory's stop keeps its profile, and so could still reach that port.
BUILDER_PORT_REST_S = 24 * 3600
# The roles that build (the loop's builder runs as maker): only they get private ports.
BUILDER_ACTORS = ("maker", "builder")
# What an agent program keeps of the owner's environment (red team 6, H5): what a command-line program needs
# to run and reach the network. Never a service key, SSH_AUTH_SOCK or another agent socket, cloud settings
# (AWS_*, GOOGLE_*, ...), FACTORY_HOME or the build's name. A program's own extra names: AGENT_PROGRAMS "env".
AGENT_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM", "NO_COLOR", "LANG", "LC_ALL",
                  "LC_CTYPE", "TZ", "__CF_USER_TEXT_ENCODING", "SSL_CERT_FILE", "SSL_CERT_DIR",
                  "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY",
                  "http_proxy", "NO_PROXY", "no_proxy", "FACTORY_STARTED_BY", "FACTORY_ROUND", "FACTORY_NOTIFY")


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
    for key in ("private", "hosts", "write", "agent_env", "personal", "personal_ok"):
        if key in value and (not isinstance(value[key], list) or not all(isinstance(x, str) and x.strip()
                                                                       for x in value[key])):
            out.append('%s: "sandbox.%s" must be a list of texts' % (label, key))
    for host in value.get("hosts") or []:
        if isinstance(host, str) and not host_ok(host):
            out.append('%s: "sandbox.hosts" lists %s, which is not a host name such as registry.npmjs.org'
                       % (label, json.dumps(host)))
    for name in value.get("agent_env") or []:
        if isinstance(name, str) and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*\*?$", name):
            out.append('%s: "sandbox.agent_env" lists %s, which is not an environment name (a name, or the start of '
                       'names followed by *)' % (label, json.dumps(name)))
    programs = value.get("agent_paths")
    if programs is not None:
        if not isinstance(programs, dict):
            out.append('%s: "sandbox.agent_paths" must be an object such as {"opencode": {"read": [...], '
                       '"write": [...]}}' % label)
        else:
            for name, entry in programs.items():
                if not isinstance(entry, dict) or any(
                        k not in ("read", "write", "protect", "services", "env") or not isinstance(v, list)
                        or not all(isinstance(x, str) for x in v) for k, v in entry.items()):
                    out.append('%s: "sandbox.agent_paths.%s" must be {"read": [...], "write": [...], '
                               '"protect": [...], "services": [...], "env": [...]}' % (label, name))
    ports = value.get("agent_ports")
    if ports is not None and (not isinstance(ports, list) or not all(
            isinstance(x, int) and not isinstance(x, bool) and 0 < x < EPHEMERAL_FIRST and x not in NEVER_PORTS
            and not in_builder_range(x) for x in ports)):
        out.append('%s: "sandbox.agent_ports" must be a list of port numbers below %d (not 4242 or 7878, and not '
                   '%d to %d, the builders\' private ports): the ports on this computer agents may reach, such as a '
                   'local model server' % (label, EPHEMERAL_FIRST, BUILDER_PORT_FIRST, BUILDER_PORT_LAST))
    proxy = value.get("agent_proxy")
    if proxy is not None and proxy_address(proxy) is None:
        out.append('%s: "sandbox.agent_proxy" must be the address of your own web proxy, such as '
                   '"http://127.0.0.1:3128" (http or https, a host and a port): agents then reach the internet through '
                   'it instead of Factory\'s own proxy' % label)
    known = ("mode", "reason", "private", "hosts", "write", "agent_paths", "agent_env", "agent_ports", "agent_proxy",
             "personal", "personal_ok")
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
    """The effective sandbox setting: {"mode", "reason", "private", "hosts", "write", "agent_paths", "agent_env",
    "agent_ports", "agent_proxy", "personal", "personal_ok"}."""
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
           "agent_paths": raw.get("agent_paths") if isinstance(raw.get("agent_paths"), dict) else {},
           "agent_env": [n for n in raw.get("agent_env") or [] if isinstance(n, str)
                         and re.match(r"^[A-Za-z_][A-Za-z0-9_]*\*?$", n)],
           "agent_ports": [n for n in raw.get("agent_ports") or [] if isinstance(n, int) and not isinstance(n, bool)
                           and 0 < n < EPHEMERAL_FIRST and not in_builder_range(n)],
           "agent_proxy": raw.get("agent_proxy") if proxy_address(raw.get("agent_proxy")) else None,
           "personal": [p for p in raw["personal"] if isinstance(p, str) and p.strip()]
           if isinstance(raw.get("personal"), list) else list(PERSONAL_AREAS),
           "personal_ok": [p for p in raw.get("personal_ok") or [] if isinstance(p, str) and p.strip()]}
    return out


def proxy_address(value):
    """(scheme, host, port) of an owner's proxy address such as http://127.0.0.1:3128, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or not port or port in NEVER_PORTS:
        return None
    return parts.scheme, parts.hostname, port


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
    # the builders' machine-wide port book (ports_dir), wherever it is
    for item in ports_dir_candidates():
        if os.path.isdir(str(item)):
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
        elif text.endswith("/") and len(text) > 1:
            out.append("(literal %s)" % _q(real(text.rstrip("/"))))  # the folder itself, not what is in it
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


def _git_filters(work):
    """Filters for the git metadata of each work folder (a copy or the project folder): its `.git` file or
    folder and every `.git` below it (regex), a `.git` in any folder above it, the folder itself (it is
    never moved away), and the git folder a `.git` file points to (a worktree's) with its common folder. Project commands and agents never write these (red team 6, C2); the git
    commands Factory itself runs on the copy start outside the sandbox."""
    out = []
    for folder in work or ():
        top = real(folder)
        out.append('(regex #"^%s/(.*/)?\\.git(/.*)?$")' % _rx_escape(top))
        # the folder itself is never moved away, and no folder above it gets a .git of its own (git would
        # find that one instead when the copy's own is gone)
        out.append("(literal %s)" % _q(top))
        above = os.path.dirname(top)
        while above and above != "/":
            out.append('(regex #"^%s/\\.git(/.*)?$")' % _rx_escape(above))
            above = os.path.dirname(above)
        pointer = os.path.join(top, ".git")
        if not os.path.isfile(pointer):
            continue
        try:
            with open(pointer, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read(4096)
        except OSError:
            continue
        if not text.startswith("gitdir:"):
            continue
        gitdir = text.split(":", 1)[1].strip()
        gitdir = os.path.realpath(gitdir if os.path.isabs(gitdir) else os.path.join(top, gitdir))
        out.append("(subpath %s)" % _q(gitdir))
        try:
            with open(os.path.join(gitdir, "commondir"), "r", encoding="utf-8", errors="replace") as handle:
                common = handle.read(4096).strip()
        except OSError:
            common = ""
        if common:
            common = os.path.realpath(common if os.path.isabs(common) else os.path.join(gitdir, common))
            out.append("(subpath %s)" % _q(common))
    return out


def git_dirs(work):
    """The git folders a work folder's `.git` file points to (a worktree's own folder and its common folder), which
    git inside the copy must read. Empty when `.git` is a folder or missing."""
    out = []
    for folder in work or ():
        pointer = os.path.join(real(folder), ".git")
        if not os.path.isfile(pointer):
            continue
        try:
            with open(pointer, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read(4096)
        except OSError:
            continue
        if not text.startswith("gitdir:"):
            continue
        gitdir = text.split(":", 1)[1].strip()
        gitdir = os.path.realpath(gitdir if os.path.isabs(gitdir) else os.path.join(real(folder), gitdir))
        out.append(gitdir)
        try:
            with open(os.path.join(gitdir, "commondir"), "r", encoding="utf-8", errors="replace") as handle:
                common = handle.read(4096).strip()
        except OSError:
            common = ""
        if common:
            out.append(os.path.realpath(common if os.path.isabs(common) else os.path.join(gitdir, common)))
    return out


def _folders_above(path):
    out = []
    above = os.path.dirname(path)
    while above and above != "/":
        out.append(above)
        above = os.path.dirname(above)
    return out


def _personal_rules(areas, read_ok):
    """Issue 21: no reading in the owner's broad personal areas (PERSONAL_AREAS), so no search of the home folder or
    the whole disk walks into them and shows a privacy prompt, except the exact folders in `read_ok` (a run's own
    folders, the git folder its copy points to, the kit, the agent's program and the tool folders, PERSONAL_READ_OK).
    The folders above an allowed one may be looked up (their own entry, never what else is in them), so a path inside
    a personal area still resolves."""
    areas = [a for a in areas or () if a]
    if not areas:
        return ""
    text = ("; the owner's personal areas (Desktop, Documents, Downloads, Pictures, Movies, Music, Library, iCloud "
            "Drive, other volumes): never read, so no search walks into them and no privacy prompt shows\n")
    text += _rule("deny", "file-read*", _filters(areas))
    allowed = []
    for path in read_ok or ():
        if path and real(path) not in allowed and real(path) != "/":
            allowed.append(real(path))
    text += "; except the exact folders this run needs: its own folders, its git folder, the kit and tool folders\n"
    text += _rule("allow", "file-read*", ["(subpath %s)" % _q(p) for p in allowed])
    above = []
    for path in allowed:
        for item in _folders_above(path):
            if item not in above:
                above.append(item)
    text += _rule("allow", "file-read-metadata", ["(literal %s)" % _q(p) for p in above])
    return text


def personal_read_ok(conf, own=(), work=(), program_dirs=()):
    """What a run may read inside the personal areas: its own folders, the git folders of its copies, the kit, its
    program's folders, PERSONAL_READ_OK and the owner's `sandbox.personal_ok`."""
    return (list(own) + git_dirs(work) + [KIT_DIR] + list(program_dirs) + list(PERSONAL_READ_OK)
            + list(conf.get("personal_ok") or []))


def program_dirs(name, argv0=None):
    """The folders of an agent's program: where the command is found on PATH and where its link points."""
    found = shutil.which(argv0 or name) if (argv0 or name) else None
    out = []
    for path in ([found, os.path.realpath(found)] if found else []):
        folder = os.path.dirname(path)
        if folder and folder not in out:
            out.append(folder)
    return out


def _socket_filters(paths):
    return ["(remote unix-socket (subpath %s))" % _q(real(p)) for p in paths]


def _deputies(allowed_services=()):
    """Same-user helpers outside the sandbox that would act for a sandboxed program (red team 6, H4): no new
    background jobs (launchd), no Apple events and no AppleScript or scheduler programs, no opening of other
    apps (LaunchServices), no clipboard, no Spotlight, no keychain (only an agent program that signs in with
    it, AGENT_PROGRAMS "services"), and no connecting to the owner's agent sockets (ssh-agent, gpg-agent,
    Docker). Each was tried for real on this Mac (tests_v2/test_v3_sandbox_rt6.py)."""
    text = "; helpers outside the sandbox: no jobs, Apple events, opened apps, clipboard, Spotlight or keychain\n"
    text += "(deny job-creation)\n(deny appleevent-send)\n(deny lsopen)\n"
    text += _rule("deny", "process-exec", ['(literal "%s")' % p for p in DEPUTY_PROGRAMS])
    text += _rule("deny", "mach-lookup", ['(global-name "%s")' % name for name in DEPUTY_SERVICES + KEYCHAIN_SERVICES
                                          if name not in allowed_services])
    text += _rule("deny", "network-outbound", ['(remote unix-socket (path-regex #"%s"))' % rx for rx in AGENT_SOCKETS_RX])
    return text


# Every run's sealed copy of its gateway record (runner.py, seal_gateway_record) lives in a folder named
# RECORD_COPY_PREFIX + hex. No project command and no agent may read or write one; only the contract's last step
# (action.after_cmd) of that same run gets one rule that lets it read its own copy (project_profile, read_only).
RECORD_COPY_PREFIX = "factory-gateway-record-"
RECORD_COPY_FILTER = '(regex #"/%s%s(/|$)")' % (RECORD_COPY_PREFIX, "[0-9a-f]" * 32)  # Seatbelt matches the name as stored, so another case is refused too


def _record_copy_rules(read_only=()):
    text = "; every run's sealed gateway record: never read or written, but by the last step of its own run\n"
    text += _rule("deny", "file-read* file-write*", [RECORD_COPY_FILTER])
    if read_only:
        text += _rule("allow", "file-read*", ["(literal %s)" % _q(real(p)) for p in read_only])
    return text


def project_profile(write, guard, private, extra_write=(), ports=(), listen=(), work=(), trap=(), deny_read=(),
                    explored_ports=(), personal=None, read_only=()):
    """The Seatbelt profile for one project command. ports: the loopback ports it may reach (this run's own
    app, spare ports, gateway and proxy); listen: the ones it may listen on (its app and spare ports);
    work: the copies whose git metadata it may never write. trap (red team 7, C2): folders the command may
    never write, where trying to is an attack on the check (the copy, the locked check files, the check's
    own folders and its results): the sandbox stops the command at once (SIGKILL), so the run sees it.
    deny_read (red team 8, H1): files the command may not read at all (a contract check: the files its piece owns
    that are not the code under test). A builder's private ports (BUILDER_PORT_FIRST to BUILDER_PORT_LAST) are
    never reached or listened on by a project command, whatever it is given, except explored_ports: the app an
    explorer call uses (explore.py) listens on that call's own private port, and only that app's profile is given it.
    personal (issue 21): (areas, read_ok), the owner's personal areas it may not read and the exact folders in them
    it may (_personal_rules). read_only: the exact files and folders of this run's sealed gateway record that the
    contract's last step may read (every other profile reads no record copy at all, _record_copy_rules)."""
    write = list(write) + list(extra_write)
    explored = [p for p in _ports(explored_ports) if in_builder_range(p)]
    ports = [p for p in _ports(ports) if not in_builder_range(p)] + explored
    listen = [p for p in _ports(listen) if not in_builder_range(p)] + explored
    text = "(version 1)\n(allow default)\n"
    text += "; files: written only in the run's own folders\n(deny file-write*)\n"
    text += _rule("allow", "file-write*", _filters(write) + list(DEVICE_WRITES))
    text += "; the copy's git metadata: never written (Factory's own git commands run outside)\n"
    text += _rule("deny", "file-write*", _git_filters(work))
    if trap:
        text += "; the check's copy, files, folders and results: a write there stops the command\n"
        text += _rule("deny", "file-write*", _filters(trap) + ["(with send-signal SIGKILL)"])
    if personal:
        text += _personal_rules(*personal)
    text += "; the owner's private folders: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(private))
    text += "; network: only this run's own ports on this computer, never Factory's own ports\n"
    text += "(deny network-outbound)\n"
    text += _rule("allow", "network-outbound", ['(remote ip "localhost:%d")' % p for p in _ports(ports)]
                  + _socket_filters(write))
    text += _rule("deny", "network-outbound", ['(remote ip "localhost:%d")' % p for p in NEVER_PORTS])
    text += "; listening: only on this run's own ports and sockets in its own folders\n"
    text += "(deny network-bind network-inbound)\n"
    text += _rule("allow", "network-bind network-inbound", ['(local ip "localhost:%d")' % p for p in _ports(listen)]
                  + ["(local unix-socket (subpath %s))" % _q(real(p)) for p in write])
    text += _deputies()
    text += _rule("deny", "network-outbound", _socket_filters(list(private) + list(guard)))
    text += "; other processes: no signals\n(deny signal)\n(allow signal (target same-sandbox))\n"
    if deny_read:
        text += "; files the piece owns that are not the code under test: never read by the check\n"
        text += _rule("deny", "file-read*", ["(literal %s)" % _q(real(p)) for p in deny_read])
    text += _record_copy_rules(read_only)
    text += "; the Factory home, the build folders and the gateway's key files: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(guard))
    return text


def agent_profile(write, guard, private, program_paths, extra_write=(), work=(), loopback=(), builder_ports=(),
                  reach_ports=(), personal=None):
    """The Seatbelt profile for one agent run. program_paths: {"read", "write", "protect", "services"} of its
    program. work: the folder it works in, whose git metadata it never writes. loopback: the only ports on this
    computer it may reach (agent_loopback_ports, with Factory's agent proxy); every other one is closed (red team 7,
    H2). Red team 8, H2: no direct connection to any other address either. Seatbelt names no address but
    localhost and * ("host must be * or localhost in network address", macOS 26.5.1), so it cannot close the
    private, link-local and loopback ranges one by one: every direct connection is closed instead, and the agent
    reaches the internet only through Factory's agent proxy (AgentProxy), which refuses this computer's own
    addresses and every address that is not public. Red team 9, H2: no port of any other address either, a proxy
    the owner lists in `sandbox.agent_proxy` included: Factory's agent proxy chains to that one itself.
    builder_ports: a builder's own private ports (reserve_builder_ports): it may listen on them and reach them, so it
    can start the app it builds and try it. Seatbelt's address filter names only localhost and *, and its localhost
    matches every address of this computer, so the listen rule cannot keep a server to 127.0.0.1 (tried on this Mac:
    0.0.0.0 and the network address bind too). reach_ports: an explorer call's own private ports (explore.py), where
    Factory started the app it explores: it may reach them, never listen on them. Every other private port is
    closed to every agent, this one included."""
    own = list(write) + list(extra_write)
    builder_ports = [p for p in _ports(builder_ports) if in_builder_range(p)]
    loopback = [p for p in _ports(loopback) if not in_builder_range(p)]
    text = "(version 1)\n(allow default)\n"
    text += "; files: written only in its own folder and its temporary folder\n(deny file-write*)\n"
    text += _rule("allow", "file-write*", _filters(own) + list(DEVICE_WRITES))
    if personal:
        text += _personal_rules(*personal)
    text += "; the owner's private folders: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(private))
    text += "; what its own program needs to sign in and run, and nothing more\n"
    text += _rule("allow", "file-read*", _filters(program_paths.get("read") or []))
    text += _rule("allow", "file-read* file-write*", _filters(program_paths.get("write") or []))
    text += _rule("deny", "file-write*", _filters(program_paths.get("protect") or [], prefix_ok=True))
    text += "; the folder's git metadata: never written (Factory's own git commands run outside)\n"
    text += _rule("deny", "file-write*", _git_filters(work))
    text += "; network: open (its model provider), never Factory's own ports, no sockets in the home folder\n"
    text += _rule("deny", "network-outbound", ['(remote ip "localhost:%d")' % p for p in NEVER_PORTS]
                  + _socket_filters([owner_home()]))
    text += _rule("allow", "network-outbound", _socket_filters(own + list(program_paths.get("write") or [])))
    text += "; listening: never on a network port, only sockets in its own folders\n"
    text += "(deny network-bind network-inbound)\n"
    text += _rule("allow", "network-bind network-inbound", ["(local unix-socket (subpath %s))" % _q(real(p))
                                                            for p in own])
    text += _deputies(program_paths.get("services") or ())
    text += _rule("deny", "network-outbound", _socket_filters(list(private) + list(guard)))
    text += "; other processes: no signals\n(deny signal)\n(allow signal (target same-sandbox))\n"
    text += _record_copy_rules()
    text += "; the Factory home, the build folders and the gateway's key files: never read or written\n"
    text += _rule("deny", "file-read* file-write*", _filters(guard))
    # red team 7, H2: no port on this computer either (every run's gateway, proxy and app listen there, and a
    # run's token can be read from its processes), except the few the owner's tools need (agent_loopback_ports).
    # Red team 8, H2: and no direct connection anywhere else: the internet only through the agent's proxy.
    # Last in the profile: on macOS 26 an allow for one port stops holding when a unix-socket rule follows it.
    text += "; network: no direct connection at all, only Factory's agent proxy and the owner's local tools\n"
    text += '(deny network-outbound (remote ip "*:*"))\n'
    text += _rule("allow", "network-outbound", ['(remote ip "localhost:%d")' % p for p in _ports(loopback)])
    if builder_ports:
        text += "; a builder's own private ports: it may start its app there and try it, and no one else may\n"
        text += _rule("allow", "network-bind network-inbound", ['(local ip "localhost:%d")' % p for p in builder_ports])
        text += _rule("allow", "network-outbound", ['(remote ip "localhost:%d")' % p for p in builder_ports])
    reach = [p for p in _ports(reach_ports) if in_builder_range(p) and p not in builder_ports]
    if reach:
        text += "; an explorer's own private ports: the app Factory started for it; it may reach them, not listen\n"
        text += _rule("allow", "network-outbound", ['(remote ip "localhost:%d")' % p for p in reach])
    text += _rule("deny", "network-outbound", ['(remote ip "localhost:%d")' % p for p in NEVER_PORTS])
    return text


def _ports(ports):
    out = []
    for port in ports or ():
        if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536 and port not in NEVER_PORTS \
                and port not in out:
            out.append(port)
    return out


def loopback_ports(values):
    """The ports of the loopback addresses (http://127.0.0.1:PORT/...) among `values`: a run's gateway URLs."""
    out = []
    for value in values or ():
        try:
            parts = urlsplit(str(value))
            port = parts.port
        except ValueError:
            continue
        if parts.scheme in ("http", "https") and parts.hostname in ("127.0.0.1", "localhost") and port:
            out.append(port)
    return out


def in_builder_range(port):
    """True when `port` is one of the builders' private ports (BUILDER_PORT_FIRST to BUILDER_PORT_LAST)."""
    return isinstance(port, int) and not isinstance(port, bool) and BUILDER_PORT_FIRST <= port <= BUILDER_PORT_LAST


def free_ports(count, avoid=()):
    """`count` free ports on 127.0.0.1, never Factory's own, a builder's private port, nor one in `avoid`."""
    found = []
    held = []
    try:
        while len(found) < count:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            held.append(sock)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if port not in NEVER_PORTS and port not in found and port not in (avoid or ()) \
                    and not in_builder_range(port):
                found.append(port)
            if len(held) > 200 + count:
                raise SandboxError(refusal("the command", "no free port was found on this computer"))
    finally:
        for sock in held:
            sock.close()
    return found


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

    def __init__(self, profile, kind, proxy=None, ports=(), spare=(), builder_ports=()):
        self.profile = profile
        self.kind = kind
        self.proxy = proxy
        self.ports = list(ports)
        self.spare = list(spare)
        self.builder_ports = list(builder_ports)  # a builder's own private ports (FACTORY_BUILDER_PORTS)
        self.label = LABEL_ON
        self.owns_proxy = True
        self.made = None  # (guard, private, extra write, listen, work, what) for variant()
        self.chained_to = None  # the owner's proxy (sandbox.agent_proxy) an agent's Factory proxy chains to

    def variant(self, write, trap=(), what=None, deny_read=(), read_only=()):
        """Red team 7, C2: another profile for one part of the same run (the started app, the check, the
        confirmation, the check's last step), with the same ports, proxy and guards but its own writable folders and
        trap folders. It shares this box's proxy and never stops it. read_only: the run's sealed gateway record
        (only the contract's last step gets it)."""
        if self.made is None:
            raise SandboxError(refusal(what or "the command", "its sandbox cannot be split"))
        guard, private, extra, listen, work, label = self.made[:6]
        areas, read_ok = self.made[6] if len(self.made) > 6 else (None, ())
        _refuse_inside(what or label, write, guard)
        personal = (areas, list(read_ok) + list(write)) if areas else None
        profile = project_profile(write, guard, private, extra, self.ports, listen, work, trap, deny_read,
                                  personal=personal, read_only=read_only)
        why = applies(profile)
        if why:
            raise SandboxError(refusal(what or label, why))
        box = Box(profile, self.kind, self.proxy, self.ports, self.spare)
        box.owns_proxy = False
        box.made = self.made
        return box

    def wrap(self, argv):
        return [sandbox_exec(), "-p", self.profile] + [str(a) for a in argv]

    def wrap_command(self, cmd):
        """A command as Factory runs it (a text through /bin/sh -c, or a list), inside the sandbox."""
        return self.wrap(["/bin/sh", "-c", cmd] if isinstance(cmd, str) else list(cmd))

    def env(self):
        """Extra environment for the command: the spare ports it may listen on, and the proxy to the approved
        hosts with this run's own token (the proxy refuses every request without it)."""
        out = {}
        if self.spare:
            out["FACTORY_SPARE_PORTS"] = ",".join(str(p) for p in self.spare)
        if self.builder_ports:
            out["FACTORY_BUILDER_PORTS"] = ",".join(str(p) for p in self.builder_ports)
        url = self.proxy.url() if self.proxy is not None else None
        if url:
            out.update({"HTTPS_PROXY": url, "https_proxy": url, "HTTP_PROXY": url, "http_proxy": url,
                        "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1"})
        return out

    def close(self):
        if self.proxy is not None and self.owns_proxy:
            self.proxy.stop()
        self.proxy = None


def _refuse_inside(what, folders, guard):
    for folder in folders:
        if folder and any(real(folder) == g or real(folder).startswith(g.rstrip("/") + "/") for g in guard):
            raise SandboxError(refusal(what, "its folder %s is inside the Factory home or the build folder" % folder))


def for_project(cfg, build_dir, write, hosts=(), what="the project's command", listen=(), reach=(), work=None,
                avoid=(), explored_ports=(), read=()):
    """The Box for one project command, or None when the sandbox is off. Raises SandboxError when it is
    on and cannot be used. write: the run's own folders (its copy, HOME, TMPDIR, results).
    read: tool folders the command runs from (the design step's Playwright and its browsers) that it may read even
    inside the owner's personal areas (issue 21), read only.
    listen: this run's own app port (it may listen there and reach it); reach: this run's gateway ports.
    Every other port on this computer is closed to it, as is listening anywhere else (red team 6, H3, H4).
    work: the copies whose git metadata it may never write (default: each write folder that holds .git).
    avoid: ports its spare ports must not be (a contract run's setup ports, red team 9, C1).
    explored_ports: the private port of the explorer call this app is started for (explore.py): it may listen on it."""
    conf = config(cfg)
    if conf["mode"] != "on":
        return None
    guard = guarded(cfg, build_dir)
    _refuse_inside(what, write, guard)
    if work is None:
        work = [w for w in write if os.path.lexists(os.path.join(expand(w), ".git"))]
    approved = []
    for host in list(conf["hosts"]) + list(hosts or ()):
        if host_ok(host) and host not in approved:
            approved.append(host)
    proxy = HostProxy(approved).start() if approved else None
    spare = free_ports(SPARE_PORTS, avoid)
    own = _ports(list(listen or ()) + spare)
    ports = _ports(own + list(reach or ()) + ([proxy.port] if proxy else []))
    read_ok = personal_read_ok(conf, list(write) + list(conf["write"]), work, [p for p in read or () if p])
    profile = project_profile(write, guard, conf["private"], conf["write"], ports, own, work,
                              explored_ports=explored_ports, personal=(conf["personal"], read_ok))
    why = applies(profile)
    if why:
        if proxy is not None:
            proxy.stop()
        raise SandboxError(refusal(what, why))
    box = Box(profile, "project", proxy, ports, spare)
    box.made = (guard, conf["private"], conf["write"], own, work, what, (conf["personal"], read_ok))
    return box


def program_name(argv, runner=None):
    """The agent program's short name (claude, codex, ...) from the runner or the command."""
    if isinstance(runner, str) and runner:
        return runner.lower()
    first = os.path.basename(str((argv or [""])[0])).lower()
    return first


def program_paths(cfg, name):
    """What an agent's program may read and write beyond its own folders, the keychain services it may use
    and the extra environment names it keeps: the built-in AGENT_PROGRAMS entry and the owner's
    `sandbox.agent_paths` entry for it."""
    conf = config(cfg)
    base = AGENT_PROGRAMS.get(name) or {}
    more = conf["agent_paths"].get(name) if isinstance(conf["agent_paths"].get(name), dict) else {}
    out = {}
    for key in ("read", "write", "protect", "services", "env"):
        out[key] = list(base.get(key) or []) + [p for p in more.get(key) or [] if isinstance(p, str)]
    return out


def agent_env(cfg, program, tmp, environ=None, box=None):
    """The environment an agent program starts with (red team 6, H5): AGENT_ENV_KEEP, its program's own
    names and the names the owner lists in the machine settings (`sandbox.agent_env`), its own TMPDIR. No service keys, no SSH_AUTH_SOCK or other agent sockets, no cloud settings."""
    environ = os.environ if environ is None else environ
    keep = list(AGENT_ENV_KEEP) + list(program_paths(cfg, program).get("env") or []) + config(cfg)["agent_env"]
    exact = [k for k in keep if not k.endswith("*")]
    starts = [k[:-1] for k in keep if k.endswith("*")]
    env = {k: v for k, v in environ.items() if k in exact or any(k.startswith(p) for p in starts)}
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env["HOME"] = owner_home()
    if tmp:
        env.update({"TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp)})
        if program == "claude":
            # claude keeps its Bash tool's files in /tmp/claude-<uid> unless CLAUDE_CODE_TMPDIR names another folder
            # (claude 2.1.331); its sandbox writes only its own temporary folder, so without this its Bash tool
            # cannot start (found on this Mac when a builder first ran its app)
            env["CLAUDE_CODE_TMPDIR"] = str(tmp)
    if box is not None:
        # red team 8, H2: the proxy its sandbox lets it reach, never one named only in the owner's environment
        for name in PROXY_NAMES + ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
            env.pop(name, None)
        env.update(box.env())
    return env


# The ports on this computer an agent may still reach (red team 7, H2): a local model server (Ollama's 11434),
# the owner's own local web proxy when HTTPS_PROXY names one, and the owner's `sandbox.agent_ports`. Each must be
# below 49152, so it can never be one of the ports the system hands out for Factory's gateways, proxies and apps.
AGENT_LOOPBACK_DEFAULT = (11434,)
EPHEMERAL_FIRST = 49152
PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")


def agent_loopback_ports(cfg, environ=None):
    """The ports on this computer an agent may reach besides Factory's own agent proxy: a local model server and
    `sandbox.agent_ports`. Red team 8, H2: a proxy named only in the environment (HTTPS_PROXY) is never opened;
    `environ` is not read. Red team 9, H2: nor the proxy the owner lists in `sandbox.agent_proxy`: Factory's agent
    proxy reaches that one for the agent, after its own checks."""
    conf = config(cfg)
    found = list(AGENT_LOOPBACK_DEFAULT) + list(conf["agent_ports"])
    return [p for p in _ports(found) if p < EPHEMERAL_FIRST]


def _is_local_host(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def for_agent(cfg, build_dir, folder, tmp, program, what="the agent", builder_ports=(), reach_ports=(), argv0=None):
    """The Box for one agent run, or None when the sandbox is off. folder: the folder it works in (its
    piece's copy); tmp: its own temporary folder. builder_ports: a builder call's own private ports
    (reserve_builder_ports), which only this box may listen on and reach. reach_ports: an explorer call's own
    private ports, where Factory started the app it explores; it may reach them only. Raises SandboxError when it is
    on and cannot be used."""
    conf = config(cfg)
    if conf["mode"] != "on":
        return None
    guard = guarded(cfg, build_dir)
    _refuse_inside(what, (folder, tmp), guard)
    paths = program_paths(cfg, program)
    # red team 8, H2: the agent reaches the internet only through Factory's agent proxy, which refuses this
    # computer's own addresses and every address that is not public. A proxy named only in the environment is never
    # used. Red team 9, H2: when the machine settings list the owner's own proxy (sandbox.agent_proxy), Factory's
    # agent proxy still makes every check and then reaches that proxy itself, at its exact address, asking it for
    # the address it checked; the agent's sandbox never opens the owner proxy's port.
    owner = proxy_address(conf["agent_proxy"])
    proxy = AgentProxy(upstream=owner_upstream(conf["agent_proxy"]) if owner else None).start()
    loopback = agent_loopback_ports(cfg) + [proxy.port]
    builder_ports = [p for p in _ports(builder_ports) if in_builder_range(p)]
    own = [p for p in (folder, tmp) if p]
    read_ok = personal_read_ok(conf, own + list(conf["write"]), [folder] if folder else [],
                               program_dirs(program, argv0))
    profile = agent_profile(own, guard, conf["private"], paths, conf["write"],
                            [folder] if folder else [], loopback, builder_ports, reach_ports,
                            personal=(conf["personal"], read_ok))
    why = applies(profile)
    if why:
        proxy.stop()
        raise SandboxError(refusal(what, why))
    box = Box(profile, "agent", proxy, builder_ports=builder_ports)
    box.chained_to = "%s://%s:%d" % owner if owner else None
    return box


# ---------------------------------------------------------------------------
# a builder's private ports and what it leaves running
# ---------------------------------------------------------------------------

BUILDER_PORTS_FILE = "builder-ports.json"
BUILDER_PORTS_LOCK = "builder-ports.lock"
# Where the builders' port book and its lock live: one per-user, machine-wide folder, the same whichever Factory home
# starts a builder, so two Factory homes never hand out the same private port (red team 12, M2). Tests point it at a
# folder of their own with FACTORY_PORTS_DIR; nothing else sets it.
PORTS_DIR_ENV = "FACTORY_PORTS_DIR"


def _private_folder_problem(folder):
    """None when `folder` is (or was made) a real folder of this user with mode 700, else the plain reason."""
    import stat as _stat
    try:
        os.makedirs(str(folder.parent), mode=0o700, exist_ok=True)
        try:
            os.mkdir(str(folder), 0o700)
        except FileExistsError:
            pass
        found = os.lstat(str(folder))
    except OSError as exc:
        return "%s could not be made (%s)" % (folder, exc.strerror or exc)
    if _stat.S_ISLNK(found.st_mode) or not _stat.S_ISDIR(found.st_mode):
        return "%s is not a plain folder" % folder
    if found.st_uid != os.getuid():
        return "%s belongs to another user" % folder
    if _stat.S_IMODE(found.st_mode) != 0o700:
        try:
            os.chmod(str(folder), 0o700)
        except OSError as exc:
            return "%s could not be made private (%s)" % (folder, exc.strerror or exc)
    return None


def ports_dir_candidates():
    """Where ports_dir() looks, in order: FACTORY_PORTS_DIR when set (tests), else on macOS
    ~/Library/Application Support/factory/ports, then factory-ports-<uid> in the system's temporary folder."""
    chosen = os.environ.get(PORTS_DIR_ENV)
    if chosen:
        return [Path(chosen)]
    out = []
    if sys.platform == "darwin":
        out.append(Path(owner_home()) / "Library" / "Application Support" / "factory" / "ports")
    base = "/tmp" if os.path.isdir("/tmp") else __import__("tempfile").gettempdir()
    out.append(Path(base) / ("factory-ports-%d" % os.getuid()))
    return out


def ports_dir():
    """The one per-user, machine-wide folder that holds the builders' port book and its lock (mode 700): on macOS
    ~/Library/Application Support/factory/ports, else (or when that cannot be made) factory-ports-<uid> in the
    system's temporary folder. Never inside a Factory home, so every Factory home of this user shares it. Raises
    SandboxError when no such folder can be made."""
    problems = []
    for folder in ports_dir_candidates():
        why = _private_folder_problem(folder)
        if why is None:
            return folder
        problems.append(why)
    raise SandboxError(refusal("the builder", "Factory has no private folder for the builders' port book: %s"
                               % "; ".join(problems)))


def _port_is_free(port):
    """True when nothing on this computer holds `port`: it binds on 127.0.0.1 and on every address, and nothing
    answers on it."""
    for host in ("127.0.0.1", "0.0.0.0"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((host, port))
        except OSError:
            return False
        finally:
            sock.close()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.2)
    try:
        return sock.connect_ex(("127.0.0.1", port)) != 0
    except OSError:
        return True
    finally:
        sock.close()


def _holder_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _read_port_book(path):
    try:
        with open(str(path), "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    held = value.get("held") if isinstance(value.get("held"), dict) else {}
    rested = value.get("released") if isinstance(value.get("released"), dict) else {}
    return {"held": held, "released": rested}


def _write_port_book(path, book):
    temp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(book, handle, sort_keys=True)
        handle.write("\n")
    os.replace(temp, str(path))


class _PortBook(object):
    """The builders' port book, read and written under its lock (flock) in ports_dir()."""

    def __enter__(self):
        import fcntl
        self.folder = ports_dir()
        self.path = self.folder / BUILDER_PORTS_FILE
        fd = os.open(str(self.folder / BUILDER_PORTS_LOCK),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        self.lock = os.fdopen(fd, "a")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        self.book = _read_port_book(self.path)
        return self

    def save(self):
        _write_port_book(self.path, self.book)

    def __exit__(self, *_exc):
        self.lock.close()  # closing the file gives the lock back
        return False


def reserve_builder_ports(state_dir, call, count=BUILDER_PORT_COUNT, holder=None, avoid=()):
    """`count` private ports for one builder call, held under a lock in the one per-user, machine-wide port book
    (ports_dir(), never in a Factory home: red team 12, M2), so two builder calls, of this build, another build or
    another Factory home, never get the same port. `state_dir` (the Factory home's runs folder) is only written on
    the entry. Each port is free on this computer right now (_port_is_free), inside BUILDER_PORT_FIRST to
    BUILDER_PORT_LAST, never a port an agent may reach anyway (agent_ports, a local model server) nor one in `avoid`.
    A port held by a Factory process that has ended is taken back, except a port kept because something still held
    it when its call ended (release_builder_ports): that one is taken back only once lsof finds nothing on it. A
    port given back is not handed out again for BUILDER_PORT_REST_S while others are free. Raises SandboxError when
    not enough are free."""
    import time as _time
    holder = os.getpid() if holder is None else holder
    with _PortBook() as store:
        book = store.book
        now = _time.time()
        for key in list(book["held"]):
            entry = book["held"][key]
            if isinstance(entry, dict) and entry.get("kept") and str(key).isdigit():
                holders, problem = port_holders(int(key))
                if problem is None and not holders:
                    book["held"].pop(key)
                    book["released"][key] = now
                continue
            if not (isinstance(entry, dict) and _holder_alive(entry.get("pid"))):
                book["held"].pop(key)
                book["released"][key] = now
        skip = set(int(k) for k in book["held"] if str(k).isdigit()) | set(AGENT_LOOPBACK_DEFAULT) | set(NEVER_PORTS)
        skip |= set(p for p in avoid or () if isinstance(p, int))
        pool = [p for p in range(BUILDER_PORT_FIRST, BUILDER_PORT_LAST + 1) if p not in skip]
        secrets.SystemRandom().shuffle(pool)

        def rest_ends(port):
            value = book["released"].get(str(port))
            return value + BUILDER_PORT_REST_S if isinstance(value, (int, float)) else 0

        # rested ports first, in random order; among ports still resting, the one given back longest ago first
        pool.sort(key=lambda p: max(0, rest_ends(p) - now))
        found = []
        for port in pool:
            if len(found) == count:
                break
            if _port_is_free(port):
                found.append(port)
        if len(found) < count:
            raise SandboxError(refusal("the builder %s" % call, "only %d of the %d private ports it needs are free "
                                       "between %d and %d" % (len(found), count, BUILDER_PORT_FIRST,
                                                              BUILDER_PORT_LAST)))
        for port in found:
            book["held"][str(port)] = {"pid": holder, "call": str(call)[:200], "since": now,
                                       "home": str(state_dir)[:400] if state_dir else None}
            book["released"].pop(str(port), None)
        store.save()
    return sorted(found)


def release_builder_ports(state_dir, ports, kept=None, call=None):
    """Give back a builder call's private ports (they rest for BUILDER_PORT_REST_S before anyone gets them again),
    except the ports in `kept` ({port: plain reason}): something still holds them, so they stay reserved with the
    reason written on their entry, and only reserve_builder_ports (once lsof finds nothing on them) or the merge
    guard (agents.builder_leftover_problem) gives them back. With `call`, only that call's entries are touched.
    `state_dir` is not used: the book is machine-wide (ports_dir())."""
    import time as _time
    if not ports:
        return
    kept = dict(kept or {})
    with _PortBook() as store:
        book = store.book
        now = _time.time()
        for port in ports:
            entry = book["held"].get(str(port))
            if entry is None or (call is not None and isinstance(entry, dict)
                                 and entry.get("call") != str(call)[:200]):
                continue
            if port in kept:
                entry = dict(entry) if isinstance(entry, dict) else {}
                entry.update({"kept": str(kept[port])[:400], "kept_at": now})
                book["held"][str(port)] = entry
            else:
                book["held"].pop(str(port), None)
                book["released"][str(port)] = now
        store.save()


def kept_builder_ports(call):
    """{port: reason} of the ports still kept for builder call `call` (release_builder_ports with `kept`)."""
    with _PortBook() as store:
        return {int(k): v.get("kept") for k, v in store.book["held"].items()
                if str(k).isdigit() and isinstance(v, dict) and v.get("kept") and v.get("call") == str(call)[:200]}


LSOF = "/usr/sbin/lsof"
LEFTOVER_ROUNDS = 8


def _lsof_pids(args, timeout=120):
    """(sorted process ids, None) that `lsof -n -P -w -t <args>` lists, or (None, the plain reason it failed).
    lsof ends with 1 when it finds nothing."""
    if not os.access(LSOF, os.X_OK):
        return None, "%s is missing on this computer" % LSOF
    try:
        done = subprocess.run([LSOF, "-n", "-P", "-w", "-t"] + list(args), capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "lsof %s ran past %d seconds" % (" ".join(args), timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "lsof could not be run (%s)" % exc
    if done.returncode not in (0, 1):
        return None, "lsof %s said: exit %d" % (" ".join(args), done.returncode)
    return sorted(set(int(x) for x in (done.stdout or "").split() if x.isdigit())), None


def port_holders(port):
    """(process ids listening on or connected to `port` on this computer, TCP or UDP, or None, problem):
    `lsof -t -i TCP:<port> -i UDP:<port>`, by process id."""
    return _lsof_pids(["-i", "TCP:%d" % int(port), "-i", "UDP:%d" % int(port)], timeout=60)


def _sandboxed(pid):
    """True when the process runs inside a Seatbelt profile (sandbox_check), None when that cannot be asked."""
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        check = libc.sandbox_check
        check.restype = ctypes.c_int
        check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        return check(int(pid), None, 0) == 1
    except (OSError, AttributeError, ValueError):
        return None


def _ancestors():
    """This process and the processes above it (never stopped by the leftover scan)."""
    found = {os.getpid()}
    pid = os.getppid()
    for _ in range(64):
        if pid <= 1 or pid in found:
            break
        found.add(pid)
        try:
            done = subprocess.run(["/bin/ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                                  timeout=10, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
            pid = int((done.stdout or "0").strip() or 0)
        except (OSError, subprocess.SubprocessError, ValueError):
            break
    return found


def working_in(folders):
    """(sorted process ids, None) of this user's processes whose working folder is inside one of `folders`
    (`lsof -a -u <user> -d cwd`), or (None, the plain reason they could not be listed)."""
    tops = [real(f).rstrip("/") for f in folders if f and real(f).rstrip("/") not in ("", real(owner_home()))]
    if not tops:
        return [], None
    if not os.access(LSOF, os.X_OK):
        return None, "%s is missing on this computer" % LSOF
    try:
        done = subprocess.run([LSOF, "-n", "-P", "-w", "-a", "-u", str(os.getuid()), "-d", "cwd", "-F", "pn"],
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "lsof could not be run (%s)" % exc
    if done.returncode not in (0, 1):
        return None, "lsof said: exit %d" % done.returncode
    found = set()
    pid = None
    for line in (done.stdout or "").splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            path = line[1:]
            if any(path == top or path.startswith(top + "/") for top in tops):
                found.add(pid)
    return sorted(found), None


def _started_since(pids, since):
    """(the process ids among `pids` whose process started at or after `since` (seconds; `ps -o lstart`), None),
    or ([], the plain reason ps could not tell)."""
    import time as _time
    if not pids:
        return [], None
    try:
        done = subprocess.run(["/bin/ps", "-o", "pid=,lstart=", "-p", ",".join(str(p) for p in pids)],
                              capture_output=True, text=True, timeout=30, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError) as exc:
        return [], "ps could not be run (%s)" % exc
    out = []
    for line in (done.stdout or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        try:
            began = _time.mktime(_time.strptime(parts[1].strip(), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        if began >= since - 1:
            out.append(int(parts[0]))
    return sorted(out), None


def _leftover_scan(folders, ports):
    """(every process id found, problem): in one lsof run, every process working in or with a file open in one of
    `folders` (`+D <folder>`, limited to each folder, its working folder included) or listening on or connected to
    one of `ports` (`-i TCP:<port> -i UDP:<port>` for each port). lsof lists a process that matches any of them."""
    args = []
    for folder in folders:
        if folder and os.path.isdir(real(folder)):
            args += ["+D", real(folder)]
    for port in ports:
        args += ["-i", "TCP:%d" % int(port), "-i", "UDP:%d" % int(port)]
    if not args:
        return set(), None
    pids, problem = _lsof_pids(args)
    return set(pids or []), problem


def stop_builder_leftovers(pgid, folders, since, sandboxed_only=True, ports=()):
    """Stop (SIGKILL, by process id, never by name) what a builder call left running when it ended: its whole
    process group, then (red team 12, M1) every process of this user that works in the builder's copy or its
    temporary folder (`folders`) or has a file open in them (`lsof -t +D`, limited to those folders), or listens on
    or is connected to one of its private ports (`ports`, `lsof -t -i TCP:<port>`), that started after the call did
    (`since`) and (with the sandbox on) runs inside a sandbox, so the owner's own programs are never touched; a
    process that leaves its group with setsid and changes its working folder is found by the files it holds or the
    port it holds. Looked for again until none is found, then each port anything still holds is checked on its
    own: a port anything still holds (or that lsof could not check) is in "kept" with the reason, and must not be
    given back. Returns {"group", "found" [process ids], "left" [process ids still there], "problem",
    "kept" {port: reason}, "clean", "how"}."""
    import signal as _signal
    import time as _time
    ports = [p for p in _ports(ports) if in_builder_range(p)]
    folders = [f for f in folders if f]
    out = {"group": pgid, "found": [], "left": [], "problem": None, "kept": {}, "clean": False,
           "how": "its process group, then lsof for processes working in or holding a file in its copy or temporary "
                  "folder, or holding one of its private ports"}
    if isinstance(pgid, int) and pgid > 1:
        try:
            os.killpg(pgid, _signal.SIGKILL)
        except OSError:
            pass
    keep = _ancestors()

    def leftovers():
        found, problem = _leftover_scan(folders, ports)
        found = sorted(p for p in found if p not in keep)
        pids, why = _started_since(found, since)
        problem = "; ".join(x for x in (problem, why) if x) or None
        return [p for p in pids if not sandboxed_only or _sandboxed(p) is not False], problem, found

    pids, problem, everyone = leftovers()
    for _round in range(LEFTOVER_ROUNDS):
        if not pids:
            break
        for pid in pids:
            if pid not in out["found"]:
                out["found"].append(pid)
            try:
                os.kill(pid, _signal.SIGKILL)
            except OSError:
                pass
        _time.sleep(0.2)
        pids, problem, everyone = leftovers()
    out["left"], out["problem"] = pids, problem
    if problem:
        for port in ports:
            out["kept"][port] = "Factory could not check what holds it (%s)" % problem
    elif everyone:
        # something is still there (an older process, one the stop did not reach): which ports does it hold?
        for port in ports:
            holders, why = port_holders(port)
            holders = [p for p in holders or [] if p not in keep]
            if why:
                out["kept"][port] = "Factory could not check what holds it (%s)" % why
            elif holders:
                out["kept"][port] = "still held by process %s" % ", ".join(str(p) for p in holders)
    out["clean"] = not out["problem"] and not out["left"] and not out["kept"]
    return out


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
    """A small https proxy on 127.0.0.1 that opens tunnels only to the approved hosts (port 443), and only for
    a request that carries this run's own token (Proxy-Authorization, from the user:token in HTTPS_PROXY).
    Project commands reach it through HTTPS_PROXY; the sandbox blocks every other way out, and another run's
    commands cannot reach its port (red team 6, H3)."""

    USER = "factory"

    def __init__(self, hosts, token=None):
        self.hosts = [h.lower() for h in hosts]
        self.token = token or secrets.token_urlsafe(24)
        self.port = None
        self.sock = None
        self.stopping = threading.Event()
        self.refused = []
        self.opened = []  # the tunnels it opened (host:port), so a test can see what went through it
        self.unauthorized = 0
        # called with (host:port, plain reason) for each destination it refuses: an agent call's recorder writes a
        # refusal line for it (steps.Recorder.relay); it must never stop the proxy
        self.on_refuse = None

    def _tell_refused(self, destination, why):
        if self.on_refuse is None:
            return
        try:
            self.on_refuse(destination, why)
        except Exception:
            pass

    def url(self):
        if self.token is None:
            return "http://127.0.0.1:%d" % self.port
        return "http://{user}:{token}@127.0.0.1:{port}".format(user=self.USER, token=self.token, port=self.port)

    def authorized(self, head):
        if self.token is None:
            return True
        expected = "Basic " + base64.b64encode(("%s:%s" % (self.USER, self.token)).encode("ascii")).decode("ascii")
        for raw in head.split(b"\r\n")[1:]:
            name, _sep, value = raw.decode("latin-1", "replace").partition(":")
            if name.strip().lower() == "proxy-authorization" and hmac.compare_digest(value.strip(), expected):
                return True
        return False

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
            if not self.authorized(head):
                self.unauthorized += 1
                client.sendall(b"HTTP/1.1 407 This proxy serves one Factory run only\r\n"
                               b"Proxy-Authenticate: Basic realm=\"factory\"\r\nContent-Length: 0\r\n\r\n")
                return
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
                self._tell_refused(line[1], "not an approved host")
                return
            upstream, why, refused = self.connect_out(host.strip("[]"), port)
            if upstream is None:
                # red team 8, H2: never this computer, a private, link-local or loopback address, whatever the name
                self.refused.append("%s (%s)" % (line[1], why))
                client.sendall(b"HTTP/1.1 403 Not a public address\r\nContent-Length: 0\r\n\r\n" if refused
                               else b"HTTP/1.1 502 No connection\r\nContent-Length: 0\r\n\r\n")
                if refused:
                    self._tell_refused(line[1], why)
                return
            self.opened.append(line[1])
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

    def connect_out(self, host, port):
        """(connected socket, None, False) or (None, plain reason, refused?): only a public address (open_public)."""
        return open_public(host, port)

    def _pipe(self, a, b):
        a.settimeout(None)
        b.settimeout(None)
        while not self.stopping.is_set():
            # bytes a TLS layer already holds (a chain to an https owner proxy) are ready without the socket
            pending = [x for x in (a, b) if getattr(x, "pending", None) and x.pending()]
            ready = pending or select.select([a, b], [], [], 1.0)[0]
            for item in ready:
                data = item.recv(65536)
                if not data:
                    return
                (b if item is a else a).sendall(data)


class AgentProxy(HostProxy):
    """Red team 8, H2: the proxy every agent reaches the internet through (its sandbox closes every direct
    connection). It opens a tunnel to any host and port whose addresses are all public, and refuses this
    computer's own addresses (interface_addresses), 0.0.0.0 and ::, and every loopback, private, link-local,
    shared or reserved address, whatever name leads there; it connects to the very address it checked. It needs
    no token: it gives nothing a sandboxed agent could not reach on the internet, and a project command's sandbox
    closes its port."""

    def __init__(self, upstream=None):
        HostProxy.__init__(self, [], token=None)
        self.token = None
        self.upstream = upstream  # owner_upstream(): the owner's own proxy this one chains to (red team 9, H2)
        self.chained = []  # the tunnels asked of the owner's proxy, as sent

    def allowed(self, host, port):
        return bool(host) and 0 < port < 65536

    def connect_out(self, host, port):
        """Red team 9, H2: with the owner's proxy listed, the same checks as without it (every address the name
        resolves to must be public, never this computer's own), then a tunnel through the owner's proxy, reached
        at its exact configured address, to the very address checked (never the name, so the owner's proxy cannot
        resolve it to another place)."""
        if not self.upstream:
            return open_public(host, port)
        found, why, refused = public_addresses(host, port)
        if found is None:
            return None, why, refused
        scheme, proxy_host, proxy_port, auth = self.upstream
        last = None
        for _family, _kind, _proto, _name, sockaddr in found:
            address = sockaddr[0]
            target = ("[%s]:%d" if ":" in address else "%s:%d") % (address, port)
            try:
                sock = socket.create_connection((proxy_host, proxy_port), timeout=30)
            except OSError as exc:
                return None, "the owner's proxy could not be reached (%s)" % exc, False
            try:
                if scheme == "https":
                    import ssl
                    sock = ssl.create_default_context().wrap_socket(sock, server_hostname=proxy_host)
                ask = "CONNECT %s HTTP/1.1\r\nHost: %s\r\n" % (target, target)
                if auth:
                    ask += "Proxy-Authorization: %s\r\n" % auth
                sock.sendall((ask + "\r\n").encode("latin-1"))
                self.chained.append(target)
                head = b""
                while b"\r\n\r\n" not in head and len(head) < 16384:
                    chunk = sock.recv(1)
                    if not chunk:
                        break
                    head += chunk
                status = head.split(b"\r\n", 1)[0].split()
                if len(status) >= 2 and status[1] == b"200":
                    return sock, None, False
                last = "the owner's proxy answered %s" % head.split(b"\r\n", 1)[0].decode("latin-1", "replace")[:80]
            except OSError as exc:
                last = "the owner's proxy failed (%s)" % exc
            try:
                sock.close()
            except OSError:
                pass
        return None, last or "no connection", False


def owner_upstream(value):
    """(scheme, host, port, Proxy-Authorization value or None) of the owner's proxy address (sandbox.agent_proxy),
    or None. A user and password in the address become Basic proxy authorization."""
    found = proxy_address(value)
    if not found:
        return None
    from urllib.parse import unquote
    parts = urlsplit(value.strip())
    auth = None
    if parts.username is not None:
        auth = "Basic " + base64.b64encode(("%s:%s" % (unquote(parts.username), unquote(parts.password or "")))
                                           .encode("utf-8")).decode("ascii")
    return found[0], found[1], found[2], auth


def interface_addresses():
    """Every address of this computer's network interfaces (IPv4 and IPv6, from getifaddrs through ctypes), with
    0.0.0.0, ::, 127.0.0.1 and ::1 always included. Read each time it is asked, so a new address is seen."""
    found = {"0.0.0.0", "::", "127.0.0.1", "::1"}
    try:
        found.update(_getifaddrs())
    except (OSError, AttributeError, ValueError, TypeError):
        pass
    probe = (("192.0.2.1", socket.AF_INET), ("2001:db8::1", socket.AF_INET6))
    for target, family in probe:  # the address on the outward network (no packet is sent)
        sock = socket.socket(family, socket.SOCK_DGRAM)
        try:
            sock.connect((target, 9))
            found.add(sock.getsockname()[0].split("%")[0])
        except OSError:
            pass
        finally:
            sock.close()
    return found


class _Ifaddrs(ctypes.Structure):
    pass


_Ifaddrs._fields_ = [("ifa_next", ctypes.POINTER(_Ifaddrs)), ("ifa_name", ctypes.c_char_p),
                     ("ifa_flags", ctypes.c_uint), ("ifa_addr", ctypes.c_void_p), ("ifa_netmask", ctypes.c_void_p),
                     ("ifa_dstaddr", ctypes.c_void_p), ("ifa_data", ctypes.c_void_p)]


def _getifaddrs():
    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    head = ctypes.POINTER(_Ifaddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0:
        raise OSError(ctypes.get_errno(), "getifaddrs failed")
    out = set()
    bsd = sys.platform != "linux"
    try:
        item = head
        while item:
            addr = item.contents.ifa_addr
            if addr:
                raw = ctypes.string_at(addr, 28)
                family = raw[1] if bsd else int.from_bytes(raw[0:2], sys.byteorder)
                if family == socket.AF_INET:
                    out.add(socket.inet_ntop(socket.AF_INET, raw[4:8]))
                elif family == socket.AF_INET6:
                    out.add(socket.inet_ntop(socket.AF_INET6, raw[8:24]))
            item = item.contents.ifa_next
    finally:
        libc.freeifaddrs(head)
    return out


def destination_problem(address, own=None):
    """None when a proxy may connect to `address` (an IP text), else the plain reason it may not: this computer's
    own address, the any address, loopback, private, link-local, shared, multicast or reserved, or any address
    that is not public (red team 8, H2)."""
    text = str(address).split("%")[0].strip("[]")
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return "not an address"
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour):
        inner = destination_problem(str(ip.ipv4_mapped or ip.sixtofour), own)
        if inner:
            return inner
    own = interface_addresses() if own is None else own
    if text in own or str(ip) in own:
        return "this computer's own address"
    for flag, why in (("is_unspecified", "the any address"), ("is_loopback", "a loopback address"),
                      ("is_link_local", "a link-local address"), ("is_private", "a private address"),
                      ("is_multicast", "a multicast address"), ("is_reserved", "a reserved address")):
        if getattr(ip, flag):
            return why
    if not ip.is_global:
        return "not a public address"
    return None


def public_addresses(host, port):
    """(getaddrinfo results, None, False) when every address `host` names or resolves to is public
    (destination_problem); (None, plain reason, True) when one is not; (None, plain reason, False) when the name
    cannot be resolved."""
    try:
        found = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        return None, "the name could not be resolved (%s)" % exc, False
    own = interface_addresses()
    for _family, _type, _proto, _name, sockaddr in found:
        why = destination_problem(sockaddr[0], own)
        if why:
            return None, "%s resolves to %s" % (host, why), True
    return found, None, False


def open_public(host, port, timeout=30):
    """(connected socket, None, False), (None, plain reason, True) when `host` names, or resolves to, an address
    that is not public (destination_problem), or (None, plain reason, False) when it cannot be reached. Every address the name resolves to is checked, and only a checked address
    is connected to, so a name cannot lead to this computer after the check."""
    found, why, refused = public_addresses(host, port)
    if found is None:
        return None, why, refused
    last = None
    for family, kind, proto, _name, sockaddr in found:
        sock = socket.socket(family, kind, proto)
        sock.settimeout(timeout)
        try:
            sock.connect(sockaddr)
            return sock, None, False
        except OSError as exc:
            last = exc
            sock.close()
    return None, "no connection (%s)" % last, False


# ---------------------------------------------------------------------------
# plain words for the board and the docs
# ---------------------------------------------------------------------------

BLOCKS = (
    "Project commands and agents cannot read or change the Factory home: the build folders, the record and its "
    "key, the seals, the outbox and your machine settings.",
    "Project commands and agents cannot read the gateway's key files or your private folders (~/.ssh, ~/.aws, "
    "~/.config, your keychains and browser profiles, and the rest of the list).",
    "Project commands and agents can write only in the folder they work in and their own temporary folders, and "
    "never the copy's git metadata (.git).",
    "Project commands cannot reach the internet: only their own run's app, gateway and proxy on this computer, and "
    "the hosts you approve. Another run's gateway and proxy refuse them without that run's own secret.",
    "Agents reach the internet only through Factory's agent proxy, which refuses this computer's own addresses and "
    "private, link-local and loopback ones, also when it goes on through a proxy you list. On this computer they "
    "reach only a local model server and ports you allow, so a run's secret is no use to them.",
    "Project commands can listen only on their own app's ports. Agents cannot listen on any network port, except "
    "that a builder may start the app it builds on its own private ports, which no other agent, project command or "
    "run can reach. Factory stops what it started when its call ends.",
    "Project commands and agents cannot start background jobs, run AppleScript, send Apple events or open other "
    "apps. They cannot use the clipboard or Spotlight, or reach your ssh-agent, gpg-agent or Docker; project code "
    "cannot ask your keychain.",
    "Agents start without your exported keys, SSH_AUTH_SOCK or cloud settings.",
    "Project commands and agents cannot stop or signal Factory or other programs.",
)
DOES_NOT_BLOCK = (
    "Agents can still send the code they were given to their model provider; they reach any public address "
    "through their proxy.",
    "Project commands and agents can still read your other files that are not on the private list.",
    "Any program running as you, inside the sandbox too, can read the environment of your other programs, Factory's "
    "own included. So a key you export in your shell is not hidden; keep service keys in a key file.",
    "An agent program that keeps its sign-in in a file can read that file, because it must sign in, and its "
    "network is open. An agent program that signs in with your keychain can ask it for items, and macOS asks you "
    "first for any item that is not its own.",
    "Agents run as your own user, so the sandbox does not protect everything you can do; running them under a "
    "separate account is the full fix, and Factory does not do that yet.",
    "A project's app may listen on all addresses of its own port during a run, so other computers on your network "
    "could reach that one port while it runs.",
    "A builder's app may listen on all addresses of its private ports while its call lasts, so other computers on "
    "your network could reach those ports then. A process it starts that leaves its process group, works elsewhere, "
    "closes every file in its copy and holds none of its ports is not found or stopped, and keeps its rules.",
    "Release steps run outside the sandbox, with your keys and network, only when you ask for that yourself.",
    "Apple marks the sandbox tool as deprecated, though the major coding agents use it on macOS today.",
)


def describe(cfg):
    """{"on", "label", "reason", "blocks", "does_not_block"} for the board and `factory status`."""
    conf = config(cfg)
    on = conf["mode"] == "on"
    return {"on": on, "label": LABEL_ON if on else LABEL_OFF, "reason": None if on else conf["reason"],
            "blocks": list(BLOCKS) if on else [], "does_not_block": list(DOES_NOT_BLOCK) if on else []}
