import io
import json
from pathlib import Path

import pytest

from hooks import tool_allowlist as ta


@pytest.fixture
def policy(tmp_path: Path) -> ta.Policy:
    home = tmp_path / "home"
    root = home / "ops-repo"
    scripts = root / "scripts" / "ops"
    scripts.mkdir(parents=True)
    (scripts / "disk-usage.sh").write_text("#!/usr/bin/env bash\n")
    (scripts / "_lib.sh").write_text("")
    (root / ".env").write_text("SECRET=1\n")
    env = {"TOOL_ALLOWLIST_ROOT": str(root), "TRACKER_CLI": "tracker"}
    found = ta.Policy.from_env(env, home=home)
    assert found is not None
    return found


def bash(command: str, policy: ta.Policy) -> str | None:
    return ta.decide("Bash", {"command": command}, policy)


@pytest.mark.parametrize(
    "command",
    [
        "bash ~/ops-repo/scripts/ops/disk-usage.sh",
        "bash $HOME/ops-repo/scripts/ops/disk-usage.sh --days=7 host:a,b",
        "tracker issue get 123 --output json",
        "tracker issue comment list 123 --tail 5 --roots-only",
        "tracker issue comment add 123 --content 'done; see output' --parent abc",
        "tracker issue status 123 done",
        "git -C ~/ops-repo pull --ff-only -q",
        "hostname",
        "uname -m",
    ],
)
def test_allowed_commands(command, policy):
    assert bash(command, policy) is None


@pytest.mark.parametrize(
    ("command", "fragment"),
    [
        ("", "empty"),
        ("bash ~/ops-repo/scripts/ops/disk-usage.sh; rm -rf /", "chaining"),
        ("hostname | tee x", "chaining"),
        ("hostname > /tmp/x", "chaining"),
        ("echo $SECRET", "expansion"),
        ("echo `id`", "expansion"),
        ("hostname\nid", "newline"),
        ("tracker issue get 'unterminated", "unbalanced"),
        ("curl http://example.com", "not allowed"),
        ("bash", "needs a script"),
        ("bash scripts/ops/disk-usage.sh", "must start with"),
        ("bash ~/ops-repo/scripts/ops/_lib.sh", "internal"),
        ("bash ~/ops-repo/scripts/ops/../ops/../../evil.sh", "outside the scripts directory"),
        ("bash ~/ops-repo/scripts/ops/missing.sh", "does not exist"),
        ("bash ~/ops-repo/scripts/ops/disk-usage.sh a*b", "expansion"),
        ("bash ~/ops-repo/scripts/ops/disk-usage.sh a:b%c", "arguments"),
        ("tracker issue get {1,--server-url=http://elsewhere}", "expansion"),
        ("tracker issue comment add 1 --content {a,--attachment=/etc/passwd}", "expansion"),
        ("tracker issue get *", "expansion"),
        ("tracker issue get 1?", "expansion"),
        ("tracker issue get [1]", "expansion"),
        ("tracker issue get 'x y'", "unsafe characters"),
        ("tracker issue comment add 1 --content --server-url=http://elsewhere", "may not start with"),
        ("tracker issue comment add 1 --content -x", "may not start with"),
        ("tracker agent list", "only the issue"),
        ("tracker issue delete 1", "not allowed"),
        ("tracker issue comment add 1 --attachment /etc/passwd", "--attachment"),
        ("tracker issue get 1 --server-url=http://elsewhere", "--server-url"),
        ("tracker issue status 1 cancelled", "status accepts"),
        ("git push", "only git -C"),
        ("git -C /tmp pull --ff-only", "may only point"),
        ("git -C ~/ops-repo pull", "--ff-only"),
        ("git -C ~/ops-repo pull --ff-only --rebase", "--ff-only"),
        ("uname -x", "accepts only"),
        ("date +%s extra", "accepts only"),
    ],
)
def test_denied_commands(command, fragment, policy):
    reason = bash(command, policy)
    assert reason is not None
    assert fragment in reason


def test_symlink_out_of_scripts_names_the_directory_not_the_name_rule(policy, tmp_path):
    outside = tmp_path / "elsewhere.sh"
    outside.write_text("#!/usr/bin/env bash\n")
    (policy.scripts / "linked.sh").symlink_to(outside)
    reason = bash("bash ~/ops-repo/scripts/ops/linked.sh", policy)
    assert reason is not None
    assert "outside the scripts directory" in reason
    assert "internal" not in reason
    # the reason goes back to the agent and into logs: it does not spell out the machine's path
    assert str(policy.scripts) not in reason


def test_expansion_characters_inside_quotes_are_literal(policy):
    assert bash("tracker issue comment add 1 --content 'a {b,c} * ? [d]'", policy) is None
    assert bash('tracker issue comment add 1 --content "a {b} *"', policy) is None
    assert ta.has_unquoted_expansion("a \\{b\\}") is False
    assert ta.has_unquoted_expansion("a {b}") is True


def test_grep_over_a_directory_needs_a_glob(policy):
    root = policy.root
    assert "needs a glob" in ta.decide("Grep", {"path": str(root), "pattern": "x"}, policy)
    assert "needs a glob" in ta.decide("Grep", {"path": "~/ops-repo/scripts"}, policy)
    assert ta.decide("Grep", {"path": str(root), "pattern": "x", "glob": "*.sh"}, policy) is None
    assert ta.decide("Grep", {"path": str(root / "README.md"), "pattern": "x"}, policy) is None
    for glob in ("*", "**", ".*", "[.]env", "{*.sh,*}", "sub/*"):
        assert "match .env" in ta.decide("Grep", {"path": str(root), "pattern": "x", "glob": glob}, policy)
    for glob in ("*.sh", "**/*.md", "*.py"):
        assert ta.decide("Grep", {"path": str(root), "pattern": "x", "glob": glob}, policy) is None
    # Braces are refused by shape now, even when every alternative is harmless.
    assert "limited to" in ta.decide(
        "Grep", {"path": str(root), "pattern": "x", "glob": "{*.sh,*.md}"}, policy
    )


def test_default_tracker_matches_patrol(tmp_path):
    from patrol.tracker import DEFAULT_CLI

    found = ta.Policy.from_env({"TOOL_ALLOWLIST_ROOT": str(tmp_path)})
    assert found is not None and found.tracker == DEFAULT_CLI


def test_file_patterns_of_glob_and_grep(policy):
    root = str(policy.root)
    assert ta.decide("Glob", {"path": root, "pattern": "**/*.md"}, policy) is None


def test_literal_globs_naming_denied_files_are_refused(policy):
    root = str(policy.root)
    for glob in ("id_rsa", "server.pem", "tls.key", "{a.txt,id_rsa}"):
        assert "denied" in ta.decide("Grep", {"path": root, "pattern": "x", "glob": glob}, policy), glob
    assert "denied" in ta.decide("Glob", {"path": root, "pattern": "**/id_ed25519"}, policy)
    for glob in ("*.sh", "*.py", "docs/*.md"):
        assert ta.decide("Grep", {"path": root, "pattern": "x", "glob": glob}, policy) is None, glob
    assert ta.decide("Glob", {"path": root, "pattern": "src/**/*.md"}, policy) is None
    assert ta.decide("Grep", {"path": root, "pattern": "/etc/.*", "glob": "*.py"}, policy) is None
    assert "pattern" in ta.decide("Glob", {"path": root, "pattern": "/etc/*"}, policy)
    assert "pattern" in ta.decide("Glob", {"path": root, "pattern": "../*"}, policy)
    assert "glob" in ta.decide("Grep", {"path": root, "glob": ".env*"}, policy)
    assert "glob" in ta.decide("Grep", {"path": root, "glob": "~/x"}, policy)


def test_quoted_newline_and_escaped_chars_are_handled(policy):
    assert bash("tracker issue comment add 1 --content 'line one\nline two'", policy) is None
    assert ta.has_unquoted_newline("a \\\nb")
    assert not ta.has_unquoted_newline('a "b\\"c"')


def test_tools_and_paths(policy):
    root = policy.root
    assert ta.decide("TodoWrite", {}, policy) is None
    assert ta.decide("Read", {"file_path": str(root / "README.md")}, policy) is None
    assert ta.decide("Grep", {"path": "~/ops-repo/scripts", "glob": "*.sh"}, policy) is None
    assert "not allowed" in ta.decide("Write", {"file_path": str(root / "x")}, policy)
    assert ".env" in ta.decide("Read", {"file_path": str(root / ".env")}, policy)
    assert ".env" in ta.decide("Read", {"file_path": str(root / ".env.prod")}, policy)
    assert ta.decide("Read", {"file_path": str(root / ".env.example")}, policy) is None
    assert "outside" in ta.decide("Read", {"file_path": str(root / ".." / "x")}, policy)
    assert "absolute path (or" in ta.decide("Glob", {"path": "relative/dir"}, policy)
    assert "absolute path inside" in ta.decide("LS", {}, policy)


def test_policy_defaults_and_overrides(tmp_path):
    assert ta.Policy.from_env({}) is None
    custom = ta.Policy.from_env(
        {"TOOL_ALLOWLIST_ROOT": str(tmp_path), "TOOL_ALLOWLIST_SCRIPTS": str(tmp_path / "s")}
    )
    assert custom is not None
    assert custom.scripts == (tmp_path / "s").resolve()
    assert custom.tracker == "multica"


def guard(stdin: str, policy: ta.Policy | None) -> dict | None:
    out = io.StringIO()
    assert ta.guard(io.StringIO(stdin), out, policy) == 0
    return json.loads(out.getvalue()) if out.getvalue() else None


def test_guard_allows_silently_and_denies_with_json(policy):
    allowed = json.dumps({"tool_name": "Bash", "tool_input": {"command": "hostname"}})
    assert guard(allowed, policy) is None
    denied = guard(json.dumps({"tool_name": "Bash", "tool_input": {"command": "id"}}), policy)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_guard_fails_closed(policy, monkeypatch):
    assert "not set" in guard("{}", None)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "cannot parse" in guard("{broken", policy)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "cannot parse" in guard("{}", policy)["hookSpecificOutput"]["permissionDecisionReason"]

    def boom(*_args):
        raise RuntimeError("bug")

    monkeypatch.setattr(ta, "decide", boom)
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "hostname"}})
    assert "internal error" in guard(payload, policy)["hookSpecificOutput"]["permissionDecisionReason"]


def test_settings_json_blocks_on_failure():
    block = json.loads(ta.settings_json("$HOME/hooks/tool_allowlist.py"))
    hook = block["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["onFailure"] == "block"
    assert hook["timeout"] == ta.HOOK_TIMEOUT_SEC
    assert "exit 2" in hook["command"]


def test_main_check_and_settings(policy, capsys, monkeypatch):
    monkeypatch.delenv("TOOL_ALLOWLIST_ROOT", raising=False)
    assert ta.main(["check", "hostname"]) == 1
    assert ta.main(["--root", str(policy.root), "check", "hostname"]) == 0
    assert ta.main(["--root", str(policy.root), "check", "id"]) == 1
    assert ta.main(["settings-json"]) == 0
    assert "allow" in capsys.readouterr().out


def test_deny_list_blocks_keys_and_git_config(policy):
    root = policy.root
    for rel in (".git/config", "deploy/server.pem", "tls.key", ".netrc", "id_ed25519", ".env.prod"):
        reason = ta.decide("Read", {"file_path": str(root / rel)}, policy)
        assert reason is not None and "deny list" in reason, rel
    for rel in (".env.example", ".git/HEAD", "docs/keys.md", "README.md"):
        assert ta.decide("Read", {"file_path": str(root / rel)}, policy) is None, rel


def test_globs_may_not_be_negated_or_match_denied_names(policy):
    root = str(policy.root)
    assert "negated" in ta.decide("Grep", {"path": root, "pattern": "x", "glob": "!*.sh"}, policy)
    assert "negated" in ta.decide("Glob", {"path": root, "pattern": "!**/*.md"}, policy)
    for glob in ("*.pem", "*.p*", "config", "id_*"):
        assert "denied" in ta.decide("Grep", {"path": root, "pattern": "x", "glob": glob}, policy), glob
    assert ta.decide("Glob", {"path": root, "pattern": "**/*.md"}, policy) is None


def test_deny_list_is_configurable(tmp_path):
    custom = ta.Policy.from_env(
        {"TOOL_ALLOWLIST_ROOT": str(tmp_path), "TOOL_ALLOWLIST_DENY": "secrets.txt, *.db"}
    )
    assert custom is not None and custom.deny == ("secrets.txt", "*.db")
    assert "deny list" in ta.decide("Read", {"file_path": str(tmp_path / "secrets.txt")}, custom)
    assert ta.decide("Read", {"file_path": str(tmp_path / "id_rsa")}, custom) is None
    assert ta.parse_deny(None) == ta.DEFAULT_DENY
    assert ta.denied("a/b/.git/config", (".git/config",)) == ".git/config"


def test_deny_list_ignores_case(policy):
    # macOS file systems are case-insensitive by default: .ENV opens .env
    root = policy.root
    for rel in (".ENV", ".Env.local", "ID_RSA", "Server.PEM", ".GIT/config", "sub/.Git/CONFIG"):
        reason = ta.decide("Read", {"file_path": str(root / rel)}, policy)
        assert reason is not None and "deny list" in reason, rel
    assert ta.decide("Read", {"file_path": str(root / ".ENV.EXAMPLE")}, policy) is None
    for glob in ("*.ENV", ".EN*", "ID_RSA", "*.PEM"):
        assert "denied" in ta.decide("Grep", {"path": str(root), "pattern": "x", "glob": glob}, policy), glob
    assert "denied" in ta.decide("Glob", {"path": str(root), "pattern": ".EN*"}, policy)


def test_settings_json_refuses_paths_that_break_quoting(capsys):
    with pytest.raises(ValueError, match="quotes"):
        ta.settings_json('/tmp/x"; rm -rf ~; "')
    assert ta.main(["settings-json", "--script", "/tmp/a`b`.py"]) == 2
    assert "backticks" in capsys.readouterr().err


# Review r5 (fourth bypass of the same kind): character classes spelled the denied names past every
# probe. Globs are now accepted by shape, and the files a glob would select are listed.
@pytest.mark.parametrize(
    "glob", ["[.]e[n]v.s*", "s*.pe[m]", "?env", "*.p?m", "id_rs[a]", "a{,b}.sh", ".env", "x.*"]
)
def test_r5_character_class_and_wildcard_globs_are_refused(glob, policy):
    root = policy.root
    (root / ".env.staging").write_text("SECRET=1\n")
    (root / "server.pem").write_text("key\n")
    for tool, field in (("Grep", "glob"), ("Glob", "pattern")):
        reason = ta.decide(tool, {"path": str(root), "pattern": "x", field: glob}, policy)
        assert reason is not None, (tool, glob)


def test_r5_glob_shape():
    for ok in ("*.sh", "docs/*.md", "**/*.md", "run-*_v2.log", "scripts/ops/*.sh"):
        assert ta.glob_shape_ok(ok), ok
    for bad in (
        "*",
        "**",
        "*.*",
        ".env",
        "[a].sh",
        "a?.sh",
        "{a,b}.sh",
        "/etc/x.sh",
        "../x.sh",
        "a/./b.sh",
        "x.s*",
    ):
        assert not ta.glob_shape_ok(bad), bad


def test_r5_glob_refused_when_it_would_select_a_denied_file(policy, tmp_path):
    root = policy.root
    secrets = tmp_path / "outside.txt"
    secrets.write_text("x\n")
    (root / "notes.txt").symlink_to(secrets)
    reason = ta.decide("Grep", {"path": str(root), "pattern": "x", "glob": "*.txt"}, policy)
    assert "notes.txt" in reason
    custom = ta.Policy(home=policy.home, root=root, scripts=policy.scripts, deny=("*.db",))
    (root / "sub").mkdir()
    (root / "sub" / "prod.db").write_text("x\n")
    assert ta.denied_matches("**/prod*.db", root, custom.deny) == "sub/prod.db"
    assert ta.denied_matches("**/*.md", root, custom.deny) is None
    assert ta.decide("Glob", {"path": str(root), "pattern": "**/*.md"}, custom) is None


def test_r5_walk_limit_fails_closed(policy, monkeypatch):
    monkeypatch.setattr(ta, "MAX_WALK_FILES", 1)
    for name in ("a.sh", "b.sh"):
        (policy.root / name).write_text("x\n")
    assert "more than 1 files under ROOT (.venv" in ta.decide(
        "Grep", {"path": str(policy.root), "pattern": "x", "glob": "*.sh"}, policy
    )


def test_r5_directory_link_out_of_root_refuses_globs(policy, tmp_path):
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    (outside / ".env-x.y").write_text("SECRET=1\n")
    (policy.root / "linkdir").symlink_to(outside, target_is_directory=True)
    for glob in ("*-x.y", "**/*-x.y", "linkdir/*-x.y", "*.md"):
        reason = ta.decide("Grep", {"path": str(policy.root), "pattern": "x", "glob": glob}, policy)
        assert "directory link out of ROOT" in reason, glob


# Review r6: common credential files were readable with the default deny list.
@pytest.mark.parametrize(
    "rel",
    [
        ".pgpass",
        "credentials.json",
        ".aws/credentials",
        "secrets.yaml",
        "cert.p12",
        ".npmrc",
        ".pypirc",
        "store.jks",
        "vault.kdbx",
        "home/.ssh/config",
        "deploy/app_secret.txt",
    ],
)
def test_r6_default_deny_covers_credential_files(rel, policy):
    path = policy.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    assert "deny list" in ta.decide("Read", {"file_path": str(path)}, policy), rel


def test_r6_ordinary_files_stay_readable(policy):
    for rel in ("scripts/ops/disk.sh", "docs/runbook.md", ".env.example"):
        path = policy.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")
        assert ta.decide("Read", {"file_path": str(path)}, policy) is None, rel
