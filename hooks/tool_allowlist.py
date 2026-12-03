"""Tool allow-list: a PreToolUse hook that fences a host-operator agent into one job.

Why
---
Some work is "run a prepared script on a particular machine and post the output back". Machines do
not accept remote shells from each other, but every machine already runs the platform daemon, which
pulls work and runs an agent locally. What was missing was an agent identity that can do exactly
that and nothing else.

Why the harness enforces it instead of the instructions
-------------------------------------------------------
Written rules did not hold. In a leak test with random fake values, an agent told to print only the
*number* of secrets wrote its own analysis script and printed part of one value. A host-operator
agent sits on a machine that holds production credentials, so the fence is enforced by the harness
before every tool call.

Fail closed
-----------
A budget reminder fails open (a broken reminder must not stop research). This guard fails closed:
unparsable input, an internal error, or a missing guard file all deny. The operator's job is small
enough that a wrongful denial costs one retry. The settings block printed by ``settings-json`` wraps
the guard so that a missing guard file or a crash exits 2, which blocks the call. It also sets
``"onFailure": "block"`` so that a hook that cannot start or times out blocks too; that field is
honoured by Claude Code 2.1.295 and later, and older versions ignore it, leaving only the ``exit 2``
wrapper. The timeout is 30 seconds: the guard is pure string work that finishes well under one
second, so a hang is a fault, and blocking that one call is the cheaper outcome.

What is allowed (everything else is denied)
-------------------------------------------
* Tools: Bash, Read, Grep, Glob, LS, TodoWrite. Path tools must point inside ``ROOT`` and never at a
  file on the deny list (``.env`` files, ``.git/config``, keys). Glob patterns and Grep globs must
  have the shape ``[dir/]name*.ext`` (letters, digits, ``-``, ``_``, ``*``, ``**`` directories) and
  may not select a denied file; the guard lists the files under ``ROOT`` a glob would select.
* ``bash <SCRIPTS>/<name>.sh [args...]``: the script exists, its name does not start with ``_``
  (those are internal libraries), and every argument matches ``[A-Za-z0-9._:/=@+,-]``.
* ``<TRACKER> issue get | comment list | comment add | status <id> done|in_progress|blocked``, each
  with its own flag allow-list. Flags that upload a local file or point the CLI at another server are
  not on it.
* ``git -C <ROOT> pull --ff-only [-q]``, so the scripts are current.
* ``hostname``, ``date``, ``pwd``, ``uname [-a|-s|-m|-r]``.
* Anywhere in a command: ``$`` (except ``$HOME/``) or backticks deny. Outside quotes, a newline,
  any of ``; & | < > ( )`` and the expansion characters ``{ } * ? [`` deny.

What it does not check, by design: what a script does with its arguments (``/`` is allowed, so a
script that takes a path could read outside ``ROOT``; scripts under ``SCRIPTS`` must not accept
arbitrary paths), the text of ``comment add --content``, and who wrote the scripts. Pulling and then
running them means that anyone who can push to the ``ROOT`` repository can run code on the host, so
push access to it is the real permission and has to be granted as such.

The deny list works on names and on symlink targets. It cannot see a hard link to a denied file
under an allowed name, and the file can change between the check and the tool reading it. Both need
something that writes inside ``ROOT``: the tools allowed here have no write tool, and ``git pull``
cannot create a hard link (git does not store them); a script under ``SCRIPTS`` could, which is the
same trust in the scripts as above.

Settings (environment variables or flags)
-----------------------------------------
``TOOL_ALLOWLIST_ROOT``     the checkout the agent may read (required; unset denies everything)
``TOOL_ALLOWLIST_SCRIPTS``  the allowed script directory (default ``<ROOT>/scripts/ops``)
``TRACKER_CLI``             the work-tracker command name (default ``multica``, as in ``patrol/``)
``TOOL_ALLOWLIST_DENY``     comma-separated globs never readable inside ROOT (default
                            ``.env*,.git/config,*.pem,*.key,.netrc,id_*`` plus credential files:
                            ``.pgpass``, ``.npmrc``, ``.pypirc``, ``*credential*``, ``*secret*``,
                            key stores, ``.aws/*``, ``.ssh/*``; ``.env.example`` and similar
                            templates stay readable)

Usage
-----
    python -m hooks.tool_allowlist guard                  # hook entry point (stdin = hook JSON)
    python -m hooks.tool_allowlist check '<command>'      # try a command: prints allow or the reason
    python -m hooks.tool_allowlist settings-json --script PATH

Install the settings only for the operator agent (for example with ``claude --settings``), not in the
machine-wide settings, or every agent on the machine is fenced in.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

HOOK_TIMEOUT_SEC = 30
ALLOWED_TOOLS = frozenset({"Bash", "Read", "Grep", "Glob", "LS", "TodoWrite"})
PATH_FIELDS = {"Read": "file_path", "Grep": "path", "Glob": "path", "LS": "path"}
SCRIPT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.sh$")
SAFE_ARG_RE = re.compile(r"^[A-Za-z0-9._:/=@+,-]+$")
OPERATOR_CHARS = frozenset("();<>|&")
# Files the operator may never read, by name or by path inside ROOT. Templates such as `.env.example`
# hold no values and stay readable.
DEFAULT_DENY = tuple(
    ".env*,.git/config,*.pem,*.key,.netrc,id_*,.pgpass,.npmrc,.pypirc,*credential*,*secret*,"
    "*.p12,*.pfx,*.jks,*.kdbx,.aws/*,.ssh/*".split(",")
)
TEMPLATE_RE = re.compile(r"^\.env\.(?:example|sample|template|dist)$", re.IGNORECASE)


def _fnmatch(name: str, pattern: str) -> bool:
    """Case-insensitive on purpose: on a case-insensitive file system (the macOS default) ``.ENV`` opens
    ``.env``, so a case-sensitive deny list would let it through. Over-blocking ``.ENV`` on Linux is
    the cheaper mistake."""
    return fnmatch.fnmatchcase(name.casefold(), pattern.casefold())


def parse_deny(raw: str | None) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_DENY
    return tuple(p.strip() for p in raw.split(",") if p.strip())


def denied(relpath: str, deny: tuple[str, ...]) -> str | None:
    """The deny pattern that matches a path relative to ROOT, if any. Patterns with a ``/`` match the
    whole relative path (or its tail); the others match the file name."""
    name = relpath.rsplit("/", 1)[-1]
    if TEMPLATE_RE.match(name):
        return None
    for pattern in deny:
        if "/" in pattern:
            # Match the whole path or any tail of it, so `.ssh/*` also covers `home/.ssh/config`.
            parts = relpath.split("/")
            if any(_fnmatch("/".join(parts[i:]), pattern) for i in range(len(parts))):
                return pattern
        elif _fnmatch(name, pattern):
            return pattern
    return None


def deny_probes(deny: tuple[str, ...]) -> tuple[str, ...]:
    """Concrete file names that each deny pattern stands for, to test what a glob could match."""
    probes: list[str] = [".env", ".env.local", ".env.prod"]
    for pattern in deny:
        last = pattern.rsplit("/", 1)[-1]
        probes += [last.replace("*", ""), last.replace("*", "x")]
    return tuple(dict.fromkeys(p for p in probes if p))


INTROSPECTION: dict[str, frozenset[str]] = {
    "hostname": frozenset(),
    "date": frozenset(),
    "pwd": frozenset(),
    "uname": frozenset({"-a", "-s", "-m", "-r"}),
}
ISSUE_STATUSES = frozenset({"done", "in_progress", "blocked"})
# sub-command -> allowed flags (value: whether the flag takes the next token as its value).
# `--parent` on `comment add` only chooses which thread a reply goes under; without it an operator
# woken by a comment cannot answer in that thread.
ISSUE_FLAGS: dict[str, dict[str, bool]] = {
    "get": {"--output": True},
    "comment list": {"--output": True, "--tail": True, "--thread": True, "--roots-only": False},
    "comment add": {"--content": True, "--output": True, "--parent": True},
    "status": {"--output": True},
}


@dataclass(frozen=True)
class Policy:
    home: Path
    root: Path
    scripts: Path
    tracker: str = "multica"
    deny: tuple[str, ...] = DEFAULT_DENY

    @staticmethod
    def from_env(env: Mapping[str, str], home: Path | None = None) -> Policy | None:
        root = env.get("TOOL_ALLOWLIST_ROOT")
        if not root:
            return None
        root_path = Path(os.path.expanduser(root)).resolve()
        scripts = env.get("TOOL_ALLOWLIST_SCRIPTS")
        return Policy(
            home=home or Path.home(),
            root=root_path,
            scripts=Path(os.path.expanduser(scripts)).resolve() if scripts else root_path / "scripts" / "ops",
            tracker=env.get("TRACKER_CLI") or "multica",
            deny=parse_deny(env.get("TOOL_ALLOWLIST_DENY")),
        )

    def hint(self) -> str:
        return (
            f"allowed: bash {self.scripts}/<name>.sh <args>, {self.tracker} issue "
            f"get|comment list|comment add|status, git -C {self.root} pull --ff-only"
        )


# ── decision (pure) ──────────────────────────────────────────────────────────
def decide(tool: str, tool_input: Mapping[str, object], policy: Policy) -> str | None:
    """Return the reason to deny, or None to allow."""
    if tool not in ALLOWED_TOOLS:
        return f"tool {tool} is not allowed (only {', '.join(sorted(ALLOWED_TOOLS))})"
    if tool == "Bash":
        return bash_reason(str(tool_input.get("command", "")), policy)
    if tool in PATH_FIELDS:
        return (
            path_reason(tool_input.get(PATH_FIELDS[tool]), policy)
            or pattern_reason(tool, tool_input, policy)
            or grep_scope_reason(tool, tool_input, policy)
        )
    return None


def grep_scope_reason(tool: str, tool_input: Mapping[str, object], policy: Policy) -> str | None:
    """Grep over a whole directory needs a ``glob``. ``.env`` files are hidden, and whether a directory
    search reads hidden files depends on the search tool's flags; a glob such as ``*.sh`` cannot
    match ``.env``, so the guard does not have to rely on that default."""
    if tool != "Grep" or tool_input.get("glob"):
        return None
    raw = tool_input.get("path")
    path = expand(raw, policy.home) if isinstance(raw, str) else None
    if path is not None and path.resolve(strict=False).is_dir():
        return "Grep over a directory needs a glob (for example *.sh), so .env files cannot match"
    return None


# Fields that name files by themselves. Grep's `pattern` is a regex over contents, so it is not here.
FILE_PATTERN_FIELDS = {"Glob": "pattern", "Grep": "glob"}


def brace_alternatives(glob: str) -> list[str]:
    match = re.search(r"\{([^{}]*)\}", glob)
    if not match:
        return [glob]
    head, tail = glob[: match.start()], glob[match.end() :]
    return [alt for part in match.group(1).split(",") for alt in brace_alternatives(head + part + tail)]


def can_match_denied(glob: str, deny: tuple[str, ...] = DEFAULT_DENY) -> bool:
    """``*``, ``**`` and ``.*`` match ``.env``: an explicit glob overrides ripgrep's hidden-file
    default, so a broad glob is less safe than none. The same holds for every deny-listed name."""
    last = glob.rsplit("/", 1)[-1]
    alternatives = brace_alternatives(last)
    # Both directions: a literal glob such as ``id_rsa`` or ``server.pem`` names a denied file
    # itself, and no probe would be matched by it.
    if any(denied(alt, deny) for alt in alternatives):
        return True
    probes = deny_probes(deny)
    return any(
        _fnmatch(probe, alt) and not TEMPLATE_RE.match(probe) for alt in alternatives for probe in probes
    )


# Globs are accepted by shape, not reasoned about: a deny list over glob syntax was bypassed four
# times (case, ``.*``, braces, character classes). Directory segments are letters, digits, ``-``,
# ``_`` or ``**``; the file name is letters, digits, ``-``, ``_`` and ``*`` with a literal extension.
GLOB_DIR_RE = re.compile(r"^(?:\*\*|[A-Za-z0-9_-]+)$")
GLOB_NAME_RE = re.compile(r"^[A-Za-z0-9_*-]+\.[A-Za-z0-9]+$")
# Upper bound on the files walked to list what a glob would select. Past it the guard denies: an
# operator checkout this large is not what the guard was written for.
MAX_WALK_FILES = 20_000


def glob_shape_ok(glob: str) -> bool:
    *dirs, name = glob.split("/")
    return all(GLOB_DIR_RE.match(d) for d in dirs) and bool(GLOB_NAME_RE.match(name))


def denied_matches(glob: str, root: Path, deny: tuple[str, ...]) -> str | None:
    """A denied file under ROOT whose name the glob's last segment matches, or None.

    This lists real files instead of predicting what the syntax could match. Only the last segment is
    compared, so a glob is refused if any denied file anywhere under ROOT has a matching name; that
    over-blocks ``docs/*.pem`` when the only key is elsewhere, which is the cheaper mistake. A file
    that is a symbolic link counts by its target too, so ``notes.txt -> ../.env`` is caught, and a
    directory link that leaves ROOT refuses every glob, since what is behind it is not listed."""
    name_glob = glob.rsplit("/", 1)[-1]
    seen = 0
    for dirpath, dirs, files in os.walk(root):
        for dname in dirs:
            link = Path(dirpath, dname)
            if link.is_symlink() and not link.resolve(strict=False).is_relative_to(root):
                # os.walk does not follow directory links, but a search tool might.
                return f"{link.relative_to(root).as_posix()} (directory link out of ROOT)"
        for fname in files:
            seen += 1
            if seen > MAX_WALK_FILES:
                return f"more than {MAX_WALK_FILES} files under ROOT (.venv, node_modules and .git count too)"
            if not _fnmatch(fname, name_glob):
                continue
            full = Path(dirpath, fname)
            rel = full.relative_to(root).as_posix()
            target = full.resolve(strict=False)
            if denied(rel, deny):
                return rel
            if not target.is_relative_to(root) or denied(target.relative_to(root).as_posix(), deny):
                return f"{rel} (links to a denied or outside file)"
    return None


def pattern_reason(tool: str, tool_input: Mapping[str, object], policy: Policy) -> str | None:
    """Glob's ``pattern`` and Grep's ``glob`` select files on their own, so the path check alone is
    not enough. Three independent checks, any of which denies:

    1. shape: only the white-listed glob shape above (no ``[ ] { } ? !``, no absolute paths, no
       ``..``, no leading dot);
    2. names: the glob does not name or obviously cover a denied file (``*.pem``, ``id_*``);
    3. files: listing the files under ROOT that the glob would select finds no denied file."""
    field = FILE_PATTERN_FIELDS.get(tool)
    value = tool_input.get(field) if field else None
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("!"):
        return f"{field} {value!r}: negated globs select everything else, including denied files"
    if not glob_shape_ok(value):
        return (
            f"{field} {value!r}: globs are limited to letters, digits, - _ * and a fixed extension "
            "(for example *.sh or docs/**/*.md); they may not match .env or other denied files"
        )
    if ".env" in value.casefold() or can_match_denied(value, policy.deny):
        return f"{field} {value!r} may match .env or other denied files"
    hit = denied_matches(value, policy.root, policy.deny)
    if hit is not None:
        return f"{field} {value!r} would select a denied file ({hit})"
    return None


def path_reason(raw: object, policy: Policy) -> str | None:
    if not isinstance(raw, str) or not raw:
        return f"give an absolute path inside {policy.root}"
    path = expand(raw, policy.home)
    if path is None:
        return "give an absolute path (or one starting with ~/ or $HOME/)"
    resolved = path.resolve(strict=False)
    if not resolved.is_relative_to(policy.root):
        return f"{raw} is outside {policy.root}"
    match = denied(resolved.relative_to(policy.root).as_posix(), policy.deny)
    if match is not None:
        return f"{raw} matches the deny list ({match}); .env files, keys and credentials may not be read"
    return None


def bash_reason(command: str, policy: Policy) -> str | None:
    if not command.strip():
        return "empty command"
    if "`" in command or "$" in command.replace("$HOME/", ""):
        return f"no $ expansion or backticks ($HOME/ only). {policy.hint()}"
    if has_unquoted_newline(command):
        return f"one command at a time (unquoted newline). {policy.hint()}"
    if has_unquoted_expansion(command):
        return f"no brace or glob expansion outside quotes ({{ }} * ? [). {policy.hint()}"
    tokens = tokenize(command)
    if tokens is None:
        return f"unbalanced quotes. {policy.hint()}"
    if any(t and set(t) <= OPERATOR_CHARS for t in tokens):
        return f"no chaining, pipes or redirection. {policy.hint()}"
    return shape_reason(tokens, policy)


def has_unquoted_newline(command: str) -> bool:
    quote, escaped = "", False
    for ch in command:
        if escaped:
            escaped = False
            if ch == "\n" and not quote:
                return True
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            return True
    return False


def has_unquoted_expansion(command: str) -> bool:
    """Brace and glob characters outside quotes. Bash expands them before the command runs, so
    ``get {1,--server=http://elsewhere}`` reaches the CLI as two arguments, one of them a flag the
    allow-list never saw. Inside quotes they are literal and stay allowed."""
    quote, escaped = "", False
    for ch in command:
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "{}*?[":
            return True
    return False


def tokenize(command: str) -> list[str] | None:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def shape_reason(tokens: list[str], policy: Policy) -> str | None:
    head, rest = tokens[0], tokens[1:]
    if head == "bash":
        return script_reason(rest, policy)
    if head == policy.tracker:
        return tracker_reason(rest, policy)
    if head == "git":
        return git_reason(rest, policy)
    if head in INTROSPECTION:
        if len(rest) <= 1 and set(rest) <= INTROSPECTION[head]:
            return None
        return f"{head} accepts only {sorted(INTROSPECTION[head]) or 'no arguments'}"
    return f"{head} is not allowed. {policy.hint()}"


def expand(token: str, home: Path) -> Path | None:
    if token.startswith("~/"):
        return home / token[2:]
    if token.startswith("$HOME/"):
        return home / token[len("$HOME/") :]
    return Path(token) if token.startswith("/") else None


def script_reason(args: list[str], policy: Policy) -> str | None:
    if not args:
        return f"bash needs a script path. {policy.hint()}"
    path = expand(args[0], policy.home)
    if path is None:
        return "script path must start with ~/, $HOME/ or /"
    resolved = Path(os.path.normpath(path)).resolve(strict=False)
    if resolved.parent != policy.scripts:
        # not the resolved directory itself: the reason goes back to the agent and into logs
        return f"{args[0]} resolves outside the scripts directory"
    if not SCRIPT_NAME_RE.match(resolved.name):
        return f"{resolved.name} is not an allowed script name (lowercase, digits, -, .sh; _ is internal)"
    if not resolved.is_file():
        return f"{resolved.name} does not exist; pull the checkout first"
    bad = [a for a in args[1:] if not SAFE_ARG_RE.match(a)]
    return f"arguments may only use [A-Za-z0-9._:/=@+,-]: {bad[:3]}" if bad else None


def tracker_reason(args: list[str], policy: Policy) -> str | None:
    if len(args) < 2 or args[0] != "issue":
        return f"{policy.tracker}: only the issue sub-command. {policy.hint()}"
    if args[1] == "comment" and len(args) >= 3 and f"comment {args[2]}" in ISSUE_FLAGS:
        sub, rest = f"comment {args[2]}", args[3:]
    elif args[1] in ISSUE_FLAGS:
        sub, rest = args[1], args[2:]
    else:
        return f"{policy.tracker} issue {args[1]} is not allowed (only {', '.join(ISSUE_FLAGS)})"
    flags, positional, i = ISSUE_FLAGS[sub], [], 0
    while i < len(rest):
        token = rest[i]
        if not token.startswith("-"):
            if not SAFE_ARG_RE.match(token):
                return f"{policy.tracker} issue {sub}: argument {token[:40]!r} has unsafe characters"
            positional.append(token)
            i += 1
            continue
        name = token.split("=", 1)[0]
        if name not in flags:
            return f"{policy.tracker} issue {sub} may not use {name}"
        takes_value = flags[name] and "=" not in token
        if takes_value and i + 1 < len(rest) and rest[i + 1].startswith("-"):
            # `--content --server=x`: whether the CLI takes that as a value or a flag depends on its
            # parser. Do not depend on it.
            return f"{policy.tracker} issue {sub}: the value of {name} may not start with '-'"
        i += 2 if takes_value else 1
    if sub == "status" and (len(positional) != 2 or positional[1] not in ISSUE_STATUSES):
        return f"status accepts only <id> {'|'.join(sorted(ISSUE_STATUSES))}"
    return None


def git_reason(args: list[str], policy: Policy) -> str | None:
    if len(args) < 3 or args[0] != "-C" or args[2] != "pull":
        return f"git: only git -C {policy.root} pull --ff-only"
    target = expand(args[1], policy.home)
    if target is None or target.resolve(strict=False) != policy.root:
        return f"git -C may only point at {policy.root}"
    options = set(args[3:])
    if "--ff-only" not in options or not options <= {"--ff-only", "-q"}:
        return "git pull needs --ff-only and allows only -q besides"
    return None


# ── hook entry point ─────────────────────────────────────────────────────────
def deny_output(reason: str) -> dict[str, object]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"[tool-allowlist] {reason}",
        }
    }


def guard(stdin: TextIO, stdout: TextIO, policy: Policy | None) -> int:
    """Always exit 0; the decision travels in the JSON on stdout."""
    if policy is None:
        json.dump(deny_output("TOOL_ALLOWLIST_ROOT is not set; denying everything"), stdout)
        return 0
    try:
        payload = json.load(stdin)
        tool, tool_input = payload["tool_name"], payload.get("tool_input") or {}
    except (ValueError, KeyError, TypeError) as exc:
        json.dump(deny_output(f"cannot parse hook input, denying ({exc!r})"), stdout)
        return 0
    try:
        reason = decide(str(tool), tool_input if isinstance(tool_input, dict) else {}, policy)
    except Exception as exc:  # noqa: BLE001 - a bug in the rules denies and says so
        reason = f"internal error ({exc!r}), denying"
    if reason:
        json.dump(deny_output(reason), stdout)
    return 0


def check_script_path(script: str) -> str:
    """The settings command puts the path inside double quotes so that ``$HOME`` still expands.
    Characters that would end or escape that quoting are refused. The same function, character for
    character, is in both hooks (each hook is a single file with no imports from this repository);
    a test keeps the copies identical."""
    if any(c in script for c in '"`\\'):
        raise ValueError(f"script path may not contain quotes, backticks or backslashes: {script!r}")
    return script


def settings_json(script: str) -> str:
    """Wrap the guard so that a missing file or a crash also denies (exit 2 blocks the call)."""
    check_script_path(script)
    command = (
        f'G="{script}"; [ -f "$G" ] || {{ echo "tool-allowlist: $G missing, denying" >&2; exit 2; }}; '
        'python3 "$G" guard || { echo "tool-allowlist: guard failed, denying" >&2; exit 2; }'
    )
    hook = {"type": "command", "command": command, "timeout": HOOK_TIMEOUT_SEC, "onFailure": "block"}
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PreToolUse allow-list for a host-operator agent")
    parser.add_argument("--root", help="overrides TOOL_ALLOWLIST_ROOT")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("guard")
    check = sub.add_parser("check")
    check.add_argument("command")
    install = sub.add_parser("settings-json")
    install.add_argument("--script", default="$HOME/.local/share/agent-hooks/tool_allowlist.py")
    args = parser.parse_args(argv)
    env = {**os.environ, **({"TOOL_ALLOWLIST_ROOT": args.root} if args.root else {})}
    policy = Policy.from_env(env)
    if args.cmd == "guard":
        return guard(sys.stdin, sys.stdout, policy)
    if args.cmd == "settings-json":
        try:
            print(settings_json(args.script))
        except ValueError as exc:
            print(f"tool-allowlist: {exc}", file=sys.stderr)
            return 2
        return 0
    if policy is None:
        print("TOOL_ALLOWLIST_ROOT is not set", file=sys.stderr)
        return 1
    reason = decide("Bash", {"command": args.command}, policy)
    print(reason or "allow")
    return 1 if reason else 0


if __name__ == "__main__":
    sys.exit(main())
