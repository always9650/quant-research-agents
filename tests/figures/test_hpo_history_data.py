"""The counts behind the hpo history figures in docs/figures/, on small synthetic tables."""

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "docs" / "figures" / "hpo_history_data.py"
_SPEC = importlib.util.spec_from_file_location("hpo_history_data", _PATH)
data = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = data  # dataclasses look their module up here
_SPEC.loader.exec_module(data)

HEADER = "trial\tproject_name\tsharpe\tdrawdown\tlr\tdecision\tdiagnosis\n"


def write_tables(root: Path, rows_per_table: int = 2) -> Path:
    autoresearch = root / "autoresearch"
    for _, _, rel in data.TRIAL_TABLES:
        path = autoresearch / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(f"{i:03d}\tp\t1.5\t0.4\t0.0001\tkeep\tok\n" for i in range(1, rows_per_table + 1))
        path.write_text(HEADER + body + "\n\t\t\t\t\t\t\n", encoding="utf-8")
    return autoresearch


def test_blank_rows_are_not_trials(tmp_path):
    autoresearch = write_tables(tmp_path, rows_per_table=3)
    trials = data.load_trials(autoresearch)
    assert len(trials) == 3 * len(data.TRIAL_TABLES)
    assert trials[0].sharpe == 1.5 and trials[0].lr == 0.0001


def test_shared_campaign_directory_is_read_per_table(tmp_path):
    autoresearch = write_tables(tmp_path)
    campaigns = [t.campaign for t in data.load_trials(autoresearch)]
    assert campaigns.count("PPO 2") == 2 and campaigns.count("Rew 3") == 2


def test_missing_table_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        data.load_trials(tmp_path / "autoresearch")


def test_empty_numbers_and_missing_lr(tmp_path):
    path = tmp_path / "t.tsv"
    path.write_text("trial\tsharpe\tdrawdown\tdecision\n001\t\t\tcrash\n", encoding="utf-8")
    (row,) = data.read_rows(path)
    assert data._float(row["sharpe"], 0.0) == 0.0
    assert data._float(row.get("lr")) is None


@pytest.mark.parametrize(
    ("decision", "group"),
    [
        ("keep", "keep"),
        ("Keep(P2-best)", "keep"),
        ("keep_direct", "keep"),
        ("Baseline", "keep"),
        ("Crash", "crash"),
        ("overfit", "crash"),
        ("Saturate", "stop"),
        ("Noise(sanity-failed)", "stop"),
        ("STOP", "stop"),
        ("break-even", "stop"),
        ("Dead_Code", "stop"),
        ("explore", "iterate"),
        ("Refine(seed)", "iterate"),
        ("change", "iterate"),
    ],
)
def test_decision_groups(decision, group):
    assert data.decision_group(decision) == group


def test_find_trial(tmp_path):
    trials = data.load_trials(write_tables(tmp_path))
    assert data.find_trial(trials, "Net 1", "002").trial == "002"
    with pytest.raises(LookupError):
        data.find_trial(trials, "Net 1", "099")


def test_bug_log_commits(tmp_path):
    autoresearch = tmp_path / "autoresearch"
    path = autoresearch / data.BUG_LOG
    path.parent.mkdir(parents=True)
    path.write_text(
        "bug_id\tanomaly_type\tproposed_fix\n"
        "001\treward_spike\tremove the factor (commit def42b7)\n"
        "002\talways_hold\treset state\n",
        encoding="utf-8",
    )
    bugs = data.load_bugs(autoresearch)
    assert [(b.bug_id, b.commit) for b in bugs] == [("001", "def42b7"), ("002", None)]


def test_bug_log_status(tmp_path):
    autoresearch = tmp_path / "autoresearch"
    path = autoresearch / data.BUG_LOG
    path.parent.mkdir(parents=True)
    path.write_text(
        "bug_id\tanomaly_type\tproposed_fix\tstatus\n"
        "001\treward_spike\tremove the factor (commit def42b7)\tfixed\n"
        "003\tflat_reward\tclip it (commit e8502ac)\tfix_unverified\n",
        encoding="utf-8",
    )
    bugs = data.load_bugs(autoresearch)
    assert [b.status for b in bugs] == ["fixed", "fix_unverified"]


def test_bug_log_without_status_column(tmp_path):
    autoresearch = tmp_path / "autoresearch"
    path = autoresearch / data.BUG_LOG
    path.parent.mkdir(parents=True)
    path.write_text("bug_id\tanomaly_type\tproposed_fix\n001\treward_spike\tx\n", encoding="utf-8")
    assert [b.status for b in data.load_bugs(autoresearch)] == [""]


def test_verdicts_by_family(tmp_path):
    autoresearch = tmp_path / "autoresearch"
    records = {
        "a": "family: ppo\nverdict: NoGo\n",
        "b": "family: ppo\nverdict: null\n",
        "c": "family: portfolio\nverdict: Go  # frozen test\nlinks: {verdict: x}\n",
        "d/e": "id: X\nfamily: label\nverdict: 'GateFail'\n",
        "f": "verdict: Converge\n",
        "g": "family: data\n",
        "h": "family: data\nverdict: ~\n",
    }
    for rel, text in records.items():
        (autoresearch / rel).mkdir(parents=True)
        (autoresearch / rel / "campaign.yaml").write_text(text, encoding="utf-8")
    counts = data.load_verdicts(autoresearch)
    assert counts == {
        ("ppo", "NoGo"): 1,
        ("ppo", "None"): 1,
        ("portfolio", "Go"): 1,
        ("label", "GateFail"): 1,
        ("unknown", "TrialWord"): 1,
        ("data", "None"): 2,
    }


@pytest.mark.parametrize(
    ("verdict", "group"),
    [
        ("Go", "Go"),
        ("NoGo", "NoGo"),
        ("GateFail", "GateFail"),
        (None, "None"),
        ("", "None"),
        ("null", "None"),
        ("~", "None"),
        ("GREY", "GREY"),
        ("Keep", "TrialWord"),
        ("Refine", "TrialWord"),
        ("Converge", "TrialWord"),
        ("Noise", "TrialWord"),
        ("Crash", "TrialWord"),
        ("holds, only the magnitude flips", "TrialWord"),
    ],
)
def test_verdict_groups(verdict, group):
    assert data.verdict_group(verdict) == group
