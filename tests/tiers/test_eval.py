import json

import pytest

from tiers import eval as te
from tiers.classify import Decision, Example


class Always:
    def __init__(self, tier: str) -> None:
        self.name = f"always-{tier}"
        self.tier = tier

    def classify(self, example: Example) -> Decision:
        return Decision(self.tier, ("fixed",))


def rows() -> list[te.Labelled]:
    return [
        te.Labelled("P1", Example("live-service", ("actions/x.py",)), "S"),
        te.Labelled("P2", Example("other", ("src/keys.py",)), "S"),
        te.Labelled("P3", Example("research", ("modules/a.py",)), "A"),
        te.Labelled("P4", Example("research", ("docs/a.md",)), "B"),
    ]


def test_rule_classifier_metrics():
    result = te.evaluate(te.RuleClassifier(), rows())
    assert (result.n, result.correct, result.s_total, result.s_missed) == (4, 3, 2, 1)
    assert (result.under, result.over) == (1, 0)
    assert result.confusion["S"] == {"S": 1, "A": 1}
    assert [m.id for m in result.misses] == ["P2"] and result.accuracy == 0.75


def test_any_classifier_with_the_protocol_can_be_compared():
    result = te.evaluate(Always("S"), rows())
    assert result.classifier == "always-S" and result.s_missed == 0 and result.over == 2


def test_load_validates_rows(tmp_path):
    good = tmp_path / "d.jsonl"
    good.write_text(json.dumps({"id": "P1", "repo_kind": "x", "paths": ["a.md"], "label": "B"}) + "\n\n")
    assert te.load(good)[0].example.paths == ("a.md",)
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"id": "P1", "repo_kind": "x", "paths": [], "label": "Z"}) + "\n")
    with pytest.raises(ValueError, match="bad.jsonl:1"):
        te.load(bad)


def test_main_text_json_and_errors(tmp_path, capsys):
    data = tmp_path / "d.jsonl"
    data.write_text(
        "".join(
            json.dumps(
                {
                    "id": r.id,
                    "repo_kind": r.example.repo_kind,
                    "paths": list(r.example.paths),
                    "label": r.label,
                }
            )
            + "\n"
            for r in rows()
        )
    )
    assert te.main([str(data), "--show", "1"]) == 0
    out = capsys.readouterr().out
    assert "S missed   1/2" in out and "P2 other: label S, predicted A" in out
    assert te.main([str(data), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["accuracy"] == 0.75 and [m["id"] for m in out["misses"]] == ["P2"]
    assert te.main([str(data), "--json", "--show", "0"]) == 0
    assert json.loads(capsys.readouterr().out)["misses"] == []
    assert te.main([str(tmp_path / "missing.jsonl")]) == 2


def test_bundled_dataset_loads():
    data = te.load()
    assert len(data) > 500 and {r.label for r in data} <= {"A", "B", "C", "S"}


def test_fail_open_profile_reproduces_the_54_misses(capsys):
    assert te.main(["--profile", "fail-open", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["s_missed"] == 54
    assert te.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["s_missed"] == 1
