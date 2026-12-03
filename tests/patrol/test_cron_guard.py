from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from patrol import cron_guard as cg
from patrol._escalate import Escalator
from patrol.tracker import FakeTracker


def fixed(rc: int, output: str = ""):
    """A runner that passes its output through, as the real one streams it."""

    def run(_command: str) -> tuple[int, str]:
        sys.stdout.write(output)
        return rc, output

    return run


def job(threshold: int = 1, log: Path | None = None) -> cg.Job:
    return cg.Job("ingest", "box-a", "run-ingest", log, threshold)


def test_redact_hides_secrets_in_common_spellings():
    text = (
        "postgres://user:hunter2@db:5432/x DB_PASSWORD=abc psword: 'q' pwd=z token=t "
        "Authorization: Bearer abc.def api_key=k"
    )
    out = cg.redact(text)
    for secret in ("hunter2", "abc", "'q'", "pwd=z", "token=t", "abc.def", "api_key=k"):
        assert secret not in out
    assert "postgres://***@db" in out


def test_fingerprint_ignores_numbers_and_prefers_error_lines():
    a = cg.fingerprint("starting 12\nValueError: row 41 bad\ndone in 3s")
    b = cg.fingerprint("starting 99\nValueError: row 7 bad\ndone in 8s")
    c = cg.fingerprint("starting\nPermission denied\n")
    assert a == b != c


def test_threshold_then_one_escalation(tmp_path):
    fake = FakeTracker()
    esc = Escalator(fake, "owner", apply=True)
    state = tmp_path / "ingest.json"
    rc, note = cg.guard(job(threshold=2), state_path=state, escalator=esc, runner=fixed(3, "OSError: x\n"))
    assert rc == 3 and "not escalating" in note and fake.actions == []
    cg.guard(job(threshold=2), state_path=state, escalator=esc, runner=fixed(3, "OSError: x\n"))
    cg.guard(job(threshold=2), state_path=state, escalator=esc, runner=fixed(3, "OSError: x\n"))
    created = [a for a in fake.actions if a[0] == "create"]
    assert len(created) == 1 and "box-a" in created[0][2]


def test_different_error_opens_a_new_item(tmp_path):
    fake = FakeTracker()
    esc = Escalator(fake, "owner", apply=True)
    state = tmp_path / "ingest.json"
    cg.guard(job(), state_path=state, escalator=esc, runner=fixed(1, "OSError: disk\n"))
    cg.guard(job(), state_path=state, escalator=esc, runner=fixed(1, "LookupError: codec\n"))
    assert len([a for a in fake.actions if a[0] == "create"]) == 2


def test_recovery_comments_but_does_not_close(tmp_path):
    fake = FakeTracker()
    esc = Escalator(fake, "owner", apply=True)
    state = tmp_path / "ingest.json"
    cg.guard(job(), state_path=state, escalator=esc, runner=fixed(1, "OSError: disk\n"))
    rc, note = cg.guard(job(), state_path=state, escalator=esc, runner=fixed(0, "ok\n"))
    assert rc == 0 and "recovered" in note
    assert [a[0] for a in fake.actions].count("comment") == 1
    assert not any(a[0] == "status" for a in fake.actions)
    assert cg.load_state(state) == cg.State()


def test_body_is_redacted_and_includes_log_tail(tmp_path):
    log = tmp_path / "ingest.log"
    log.write_text("line\nconnect failed password=s3cret\n", encoding="utf-8")
    fake = FakeTracker()
    cg.guard(
        job(log=log),
        state_path=tmp_path / "s.json",
        escalator=Escalator(fake, "owner", apply=True),
        runner=fixed(2),
    )
    body = next(a[3] for a in fake.actions if a[0] == "create")
    assert "s3cret" not in body and "connect failed" in body


def test_dry_run_keeps_no_state_and_opens_nothing(tmp_path):
    fake = FakeTracker()
    rc = cg.main(
        ["--job", "demo", "--shell", "false", "--dry-run", "--state-dir", str(tmp_path)],
        tracker=fake,
        runner=fixed(1, "boom\n"),
    )
    assert rc == 1 and fake.actions == [] and not list(tmp_path.iterdir())


def test_main_returns_the_command_exit_code(tmp_path, capsys):
    rc = cg.main(
        ["--job", "demo", "--shell", "true", "--state-dir", str(tmp_path)],
        tracker=FakeTracker(),
        runner=fixed(0, "hello\n"),
    )
    assert rc == 0 and "hello" in capsys.readouterr().out


def test_corrupt_state_is_treated_as_fresh(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("{not json", encoding="utf-8")
    assert cg.load_state(path) == cg.State()


def test_missing_recipient_still_runs_the_job_and_warns(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("PATROL_ASSIGNEE", raising=False)
    rc = cg.main(
        ["--job", "demo", "--shell", "true", "--state-dir", str(tmp_path)],
        tracker=FakeTracker(),
        runner=fixed(0, "hello\n"),
    )
    captured = capsys.readouterr()
    assert rc == 0 and "hello" in captured.out and "PATROL_ASSIGNEE" in captured.err


def test_redact_hides_cli_passwords_key_ids_and_jwts():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"
    text = (
        "mysql -uapp -psecret1 db; tool --password hunter3 x; tool --password='q2' "
        f"key AKIAABCDEFGHIJKLMNOP token {jwt} -n 5"
    )
    out = cg.redact(text)
    for secret in ("secret1", "hunter3", "q2", "AKIAABCDEFGHIJKLMNOP", jwt):
        assert secret not in out, secret
    assert "-n 5" in out and "-uapp" in out


def test_redaction_leaves_non_password_dash_p_alone() -> None:
    from patrol.cron_guard import redact

    assert redact("find . -print -prune; gcc -pthread x; psql -p5432 db") == (
        "find . -print -prune; gcc -pthread x; psql -p5432 db"
    )
    assert redact("mysql -uapp -psecret1 db") == "mysql -uapp -p*** db"
    assert redact("tool --password 'a b' x") == "tool --password *** x"


def test_redact_env_names_json_keys_basic_auth_and_private_keys():
    text = (
        "PGPASSWORD=hunter2 PRIVATE_KEY=abc123 "
        "{\"password\": \"jsonpw\", 'token': 'yamltok'} "
        "Authorization: Basic dXNlcjpwYXNz"
    )
    out = cg.redact(text)
    for secret in ("hunter2", "abc123", "jsonpw", "yamltok", "dXNlcjpwYXNz"):
        assert secret not in out, secret
    assert "PGPASSWORD=***" in out and '"password": ***' in out


def test_shell_streams_output_and_times_out(capsys):
    rc, out = cg._shell("echo one; echo two 1>&2; exit 3", timeout=10)
    assert rc == 3 and out == "one\ntwo\n"
    assert capsys.readouterr().out == "one\ntwo\n"
    rc, out = cg._shell("sleep 5", timeout=0.2)
    assert rc == cg.TIMEOUT_RC and "timeout" in out


def test_timeout_flag_is_validated(tmp_path):
    import pytest

    with pytest.raises(SystemExit):
        cg.main(
            ["--job", "x", "--shell", "true", "--timeout", "0", "--state-dir", str(tmp_path)],
            tracker=FakeTracker(),
            runner=fixed(0),
        )


def test_shell_timeout_kills_the_whole_command():
    # sh forks `sleep`; killing only sh would leave sleep holding the pipe for 30 s
    start = time.monotonic()
    rc, out = cg._shell("sleep 30; echo never", timeout=1)
    assert rc == cg.TIMEOUT_RC and "never" not in out
    assert time.monotonic() - start < 5


def test_redact_quoted_values_with_spaces():
    text = 'PGPASSWORD="hunter two" {"password": "a b c", "user": "x"} DB_PASSWORD=\'p w\''
    out = cg.redact(text)
    for secret in ("hunter two", "a b c", "p w"):
        assert secret not in out, secret
    assert '"user": "x"' in out
    assert "PGPASSWORD=***" in out and '"password": ***' in out and "DB_PASSWORD=***" in out


def test_shell_keeps_only_the_tail_in_memory(capsys):
    rc, out = cg._shell(f"seq 1 {cg.KEEP_LINES + 500}", timeout=10)
    assert rc == 0 and out.splitlines()[0] == "501" and len(out.splitlines()) == cg.KEEP_LINES
    assert capsys.readouterr().out.splitlines()[0] == "1"


def test_redact_r5_vendor_tokens_pem_curl_and_space_separated():
    from patrol.cron_guard import redact

    gh = "ghp_" + "A" * 36
    pat = "github_pat_" + "B1_" * 10
    sk = "sk-ant-api03-" + "c" * 30
    slack = "xoxb-" + "1234-5678-abcdEFGH"
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\nabc\n-----END RSA PRIVATE KEY-----"
    text = "\n".join(
        [
            f"token {gh} rejected",
            f"using {pat}",
            f"ANTHROPIC said {sk}",
            f"slack {slack}",
            pem,
            "curl -s -u deploy:s3cr3t https://example.invalid",
            "curl --user='ci:hunter3' https://example.invalid",
            "PGPASSWORD hunter2 psql",
            "password authentication failed for user app",
        ]
    )
    out = redact(text)
    for secret in (gh[4:], pat[11:], sk[3:], slack[5:], "MIIEowIBAAKCAQEA", "s3cr3t", "hunter3", "hunter2"):
        assert secret not in out, secret
    assert "deploy:***" in out and "ci:***" in out
    assert "PGPASSWORD ***" in out
    assert "password authentication failed for user app" in out


def test_redact_pem_block_cut_off_by_the_log_tail():
    from patrol.cron_guard import redact

    out = redact("before\n-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg")
    assert "MIIEvQ" not in out and out.startswith("before\n")


@pytest.mark.parametrize(
    "line, secret",
    [
        ("PASSWORD hunter2", "hunter2"),
        ("TOKEN abc123def", "abc123def"),
        ("SECRET s3cr3t", "s3cr3t"),
        ("export PASSWORD hunter4", "hunter4"),
        ("slack xoxs-1234-5678-abcdEF", "1234-5678-abcdEF"),
        ("slack xoxr-1234-5678-abcdEF", "1234-5678-abcdEF"),
        ("curl -su alice:pw1 https://example.invalid", "pw1"),
        ("curl -u 'alice:p w' https://example.invalid", "p w"),
        ('curl --user "alice:p w2" https://example.invalid', "p w2"),
    ],
)
def test_redact_review_r5_round2(line, secret):
    from patrol.cron_guard import redact

    out = redact(line)
    assert secret not in out, out
    if "curl" in line:
        assert "alice:***" in out


def test_redact_pem_block_that_lost_its_begin_line():
    from patrol.cron_guard import redact

    text = (
        "job output\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nabcdEFGHijklMNOP1234\n-----END PRIVATE KEY-----\ndone"
    )
    out = redact(text)
    assert "MIIEvQ" not in out and "abcdEFGH" not in out
    assert out == "job output\n[private key redacted]\ndone"
    full = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234\n-----END RSA PRIVATE KEY-----"
    assert redact(full) == "[private key redacted]"
