import io
import json
import os
from pathlib import Path

import pytest

from hooks import run_budget as rb


def assistant(read: int, write: int = 0, inp: int = 10, out: int = 5, msg_id: str | None = None) -> str:
    usage = {
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
        "input_tokens": inp,
        "output_tokens": out,
    }
    message = {"usage": usage, **({"id": msg_id} if msg_id else {})}
    return json.dumps({"type": "assistant", "message": message})


def write_transcript(path: Path, turns: int, read_each: int = 1000) -> Path:
    lines = [json.dumps({"type": "user", "message": {"content": "hi"}})]
    lines += [assistant(read_each * (n + 1)) for n in range(turns)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_usage_sums_assistant_messages_and_skips_bad_lines():
    lines = [assistant(100, 50), "not json", json.dumps({"message": {}}), assistant(300), '{"half":']
    usage = rb.usage_from_lines(lines)
    assert usage.turns == 2
    assert usage.cache_read == 400
    assert usage.cache_write == 50
    assert usage.output_tokens == 10
    assert usage.context_first == 160
    assert usage.context_now == 310


def test_ratio_is_the_larger_axis():
    budget = rb.Budget(turns=40, read_tokens=5_000_000)
    assert rb.used_ratio(rb.Usage(turns=20, cache_read=4_000_000), budget) == pytest.approx(0.8)
    assert rb.used_ratio(rb.Usage(turns=30, cache_read=0), budget) == pytest.approx(0.75)


@pytest.mark.parametrize(
    ("ratio", "band", "code"),
    [(0.0, "ok", 0), (0.69, "ok", 0), (0.7, "warn", 1), (0.99, "warn", 1), (1.0, "over", 2)],
)
def test_bands_and_exit_codes(ratio, band, code):
    assert rb.band(ratio) == band
    assert rb.exit_code(ratio) == code


def test_should_remind_on_band_change_then_every_ten_turns():
    assert not rb.should_remind("ok", 5, {})
    assert rb.should_remind("warn", 28, {})
    assert not rb.should_remind("warn", 37, {"band": "warn", "turns": 28})
    assert rb.should_remind("warn", 38, {"band": "warn", "turns": 28})
    assert rb.should_remind("over", 40, {"band": "warn", "turns": 38})


def test_budget_from_env_and_validation():
    assert rb.Budget.from_env({}) == rb.Budget()
    assert rb.Budget.from_env({"RUN_BUDGET_TURNS": "10", "RUN_BUDGET_READ_M": "1.5"}) == rb.Budget(
        10, 1_500_000
    )
    with pytest.raises(ValueError):
        rb.Budget.from_env({"RUN_BUDGET_TURNS": "0"})


def test_reminder_text_differs_by_band():
    budget = rb.Budget(turns=10, read_tokens=10**9)
    warn = rb.reminder(rb.Usage(turns=7), budget, 0.7)
    over = rb.reminder(rb.Usage(turns=10), budget, 1.0)
    assert "70% reached" in warn and "turn 7/10" in warn
    assert "Over budget" in over


def test_find_transcript_prefers_explicit_path_then_session_then_newest(tmp_path):
    projects = tmp_path / "projects"
    cwd = tmp_path / "work_dir.x"
    cwd.mkdir()
    folder = projects / rb.slug_for(cwd.resolve())
    folder.mkdir(parents=True)
    old = write_transcript(folder / "old.jsonl", 1)
    sess = write_transcript(folder / "abc.jsonl", 1)
    explicit = write_transcript(tmp_path / "explicit.jsonl", 1)
    assert rb.find_transcript({"transcript_path": str(explicit)}, projects) == explicit
    assert rb.find_transcript({"cwd": str(cwd), "session_id": "abc"}, projects) == sess
    newest = write_transcript(folder / "new.jsonl", 1)
    # Set mtimes explicitly: on ext4 two writes in the same tick share an mtime.
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(sess, (1_000_010, 1_000_010))
    os.utime(newest, (1_000_020, 1_000_020))
    assert rb.find_transcript({"cwd": str(cwd)}, projects) == newest
    assert old.exists()
    assert rb.find_transcript({}, projects) is None


def run(payload: dict, env: dict) -> tuple[int, str]:
    out = io.StringIO()
    code = rb.run_hook(io.StringIO(json.dumps(payload)), out, env)
    return code, out.getvalue()


def test_hook_is_silent_outside_agent_runs(tmp_path):
    transcript = write_transcript(tmp_path / "t.jsonl", 39)
    assert run({"transcript_path": str(transcript)}, {}) == (0, "")


def test_hook_reminds_once_per_band_and_respects_custom_gate(tmp_path):
    transcript = write_transcript(tmp_path / "t.jsonl", 8)
    env = {
        "RUN_ID": "run-1",
        "RUN_BUDGET_GATE_ENV": "RUN_ID",
        "RUN_BUDGET_TURNS": "10",
        "RUN_BUDGET_STATE_DIR": str(tmp_path / "state"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg"),
    }
    code, out = run({"transcript_path": str(transcript)}, env)
    body = json.loads(out)
    assert code == 0
    assert body["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "turn 8/10" in body["hookSpecificOutput"]["additionalContext"]
    assert run({"transcript_path": str(transcript)}, env) == (0, "")
    write_transcript(transcript, 10)
    assert "Over budget" in run({"transcript_path": str(transcript)}, env)[1]


def test_hook_fails_open_on_bad_input(tmp_path, capsys):
    out = io.StringIO()
    env = {"AGENT_TASK_ID": "x", "RUN_BUDGET_STATE_DIR": str(tmp_path)}
    assert rb.run_hook(io.StringIO("{broken"), out, env) == 0
    assert out.getvalue() == ""
    assert "skipped" in capsys.readouterr().err


def test_hook_without_transcript_is_silent(tmp_path):
    env = {"AGENT_TASK_ID": "x", "CLAUDE_CONFIG_DIR": str(tmp_path)}
    assert run({"cwd": str(tmp_path)}, env) == (0, "")


def test_state_survives_unwritable_dir(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    rb.save_state(blocker / "sub" / "s.json", {"band": "warn"})
    assert "could not save" in capsys.readouterr().err
    assert rb.load_state(tmp_path / "missing.json") == {}


def test_report_exit_codes_and_json(tmp_path, capsys):
    transcript = write_transcript(tmp_path / "t.jsonl", 3)
    budget = rb.Budget(turns=4, read_tokens=10**9)
    out = io.StringIO()
    assert rb.run_report(transcript, budget, True, out) == 1
    assert json.loads(out.getvalue())["band"] == "warn"
    out = io.StringIO()
    assert rb.run_report(transcript, rb.Budget(turns=100, read_tokens=10**9), False, out) == 0
    assert "turns       3 / 100" in out.getvalue()
    assert rb.run_report(tmp_path / "none.jsonl", budget, False, io.StringIO()) == 3


def test_settings_json_and_main(tmp_path, capsys, monkeypatch):
    block = json.loads(rb.settings_json("/opt/hooks/run_budget.py"))
    hook = block["hooks"]["PostToolUse"][0]
    assert hook["matcher"] == rb.HOOK_MATCHER
    assert hook["hooks"][0]["command"].endswith('run_budget.py" hook')
    assert rb.main(["settings-json", "--script", "x.py"]) == 0
    transcript = write_transcript(tmp_path / "t.jsonl", 1)
    monkeypatch.delenv("RUN_BUDGET_TURNS", raising=False)
    assert rb.main(["report", "--transcript", str(transcript)]) == 0
    monkeypatch.setenv("RUN_BUDGET_TURNS", "-1")
    assert rb.main(["report", "--transcript", str(transcript)]) == 4


def test_usage_counts_each_message_id_once():
    lines = [assistant(100, msg_id="m1"), assistant(100, msg_id="m1"), assistant(100, msg_id="m1")]
    lines += [assistant(300, msg_id="m2"), assistant(300, msg_id="m2"), assistant(50)]
    usage = rb.usage_from_lines(lines)
    assert usage.turns == 3
    assert usage.cache_read == 450
    assert usage.context_first == 110
    assert usage.context_now == 60


def test_usage_without_ids_counts_every_line():
    usage = rb.usage_from_lines([assistant(100), assistant(100)])
    assert usage.turns == 2 and usage.cache_read == 200


def test_matcher_covers_every_tool():
    assert rb.HOOK_MATCHER == "*"


def test_saving_state_prunes_week_old_files(tmp_path):
    old = tmp_path / "old-run.json"
    recent = tmp_path / "recent-run.json"
    for f in (old, recent):
        f.write_text("{}")
    week_ago = rb.time.time() - 8 * 86400
    os.utime(old, (week_ago, week_ago))
    rb.save_state(tmp_path / "current.json", {"band": "warn", "turns": 30})
    assert not old.exists() and recent.exists() and (tmp_path / "current.json").exists()
    assert rb.prune_state(tmp_path / "missing", keep=tmp_path / "x.json") == 0


def test_settings_json_shares_the_quote_check_with_the_allow_list(capsys):
    import inspect

    from hooks import tool_allowlist

    assert inspect.getsource(rb.check_script_path) == inspect.getsource(tool_allowlist.check_script_path)
    for bad in ('/tmp/x"; rm -rf ~; "', "/tmp/a`b`.py", "C:\\x.py"):
        with pytest.raises(ValueError, match="quotes"):
            rb.settings_json(bad)
    assert rb.main(["settings-json", "--script", "/tmp/a`b`.py"]) == 2
    assert "backticks" in capsys.readouterr().err
    hook = json.loads(rb.settings_json("$HOME/x/run_budget.py"))["hooks"]["PostToolUse"][0]["hooks"][0]
    assert hook["command"] == 'python3 "$HOME/x/run_budget.py" hook'
