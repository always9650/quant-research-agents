import pytest

from tiers import classify as tc


def tier(kind: str, *paths: str) -> str:
    return tc.RuleClassifier().classify(tc.Example(kind, paths)).tier


def test_no_paths_is_tier_c():
    assert tier("research") == "C"


@pytest.mark.parametrize(
    ("kind", "paths", "expected"),
    [
        ("research", ("autoresearch/x-001/campaign.yaml", "principles/p.md"), "B"),
        ("research", ("autoresearch/lessons.yaml", "README.md"), "B"),
        ("research", ("autoresearch/schemas/campaign.yaml",), "A"),
        ("research", ("autoresearch/x-001/tools/probe.py",), "A"),
        ("research", ("autoresearch/x-001/tools/notes.md",), "B"),
        ("research", ("autoresearch/schemas/README.md",), "B"),
        ("research", ("autoresearch/x-001/tools/notes.md", "autoresearch/x-001/tools/probe.py"), "A"),
        ("research", ("modules/train.py", "docs/a.md"), "A"),
        ("live-service", ("docs/runbook.md", "stages/STAGE_01.md", "config/case/driver.yaml"), "B"),
        ("live-service", ("runtime/loop.py",), "S"),  # not on any list: fails closed
        ("live-service", ("docs/run.py",), "S"),  # only Markdown is B under docs/ and stages/
        ("live-service", ("stages/x.yaml",), "S"),
        ("live-service", ("stages/sub/params.py",), "S"),
        ("live-service", ("src/actions/handler.py",), "S"),  # a moved directory is not let through
        ("live-service", ("tests/test_loop.py", ".gitignore"), "A"),
        ("live-service", (".forge/workflows/ci.yml",), "S"),  # CI deploys what runs
        ("live-service", (".dockerignore",), "S"),  # decides what goes into the image
        ("live-service", ("actions/handler.py", "docs/a.md"), "S"),
        ("live-service", ("cases/c1/approved_table.yaml",), "S"),
        ("live-service", ("config/manual/manual.settings.yaml",), "S"),
        ("live-service", ("config/case/driver.freeze.yaml",), "S"),  # frozen run parameters
        ("live-service", ("config/case/driver.v2.freeze.yaml", "docs/a.md"), "S"),
        ("live-service", ("config/case/v1.freeze.json",), "S"),
        ("live-service", ("cases/c1/case.yaml",), "S"),
        ("other", ("CLAUDE.md", ".claude/skills/x/SKILL.md"), "B"),
        ("other", ("src/app.py", "README.md"), "A"),
        ("other", ("pyproject.toml",), "A"),
    ],
)
def test_highest_tier_of_any_path(kind, paths, expected):
    assert tier(kind, *paths) == expected


def test_reasons_name_only_the_paths_that_set_the_tier():
    decision = tc.RuleClassifier().classify(tc.Example("live-service", ("docs/a.md", "guards/gates.py")))
    assert decision.tier == "S" and decision.reasons == ("guards/gates.py: S (guards/*)",)


def test_custom_profiles_replace_the_defaults():
    rules = tc.RuleClassifier(profiles={"live-service": tc.Profile(s=("custom/*",))})
    assert rules.classify(tc.Example("live-service", ("custom/x.py",))).tier == "S"
    assert rules.classify(tc.Example("live-service", ("actions/x.py",))).tier == "A"


def test_cli_reads_paths_from_arguments_and_stdin(capsys, monkeypatch):
    assert tc.main(["--repo-kind", "live-service", "limits/caps.py"]) == 0
    assert capsys.readouterr().out.startswith("S\n")
    monkeypatch.setattr("sys.stdin", iter(["docs/a.md\n", "\n"]))
    assert tc.main([]) == 0
    assert capsys.readouterr().out.startswith("B\n")


def test_live_service_fails_closed_and_says_why():
    decision = tc.RuleClassifier().classify(
        tc.Example("live-service", ("tests/a.py", "runtime/new_module.py"))
    )
    assert decision.tier == "S"
    assert decision.reasons == ("runtime/new_module.py: S (not on any list; fails closed)",)


def test_profile_otherwise_is_a_or_s():
    with pytest.raises(ValueError, match="otherwise must be A or S"):
        tc.Profile(otherwise="B")


@pytest.mark.parametrize(
    "path",
    ["config/live/driver.FREEZE.yaml", "config/live/driver.frozen.yaml", "config/freeze/notes.md"],
)
def test_frozen_config_paths_are_s_in_any_case_and_as_a_directory(path):
    assert tc.path_tier(path, tc.PROFILES["live-service"])[0] == "S"


def test_unfrozen_config_yaml_stays_b_as_in_the_real_system():
    assert tc.path_tier("config/live/params.yaml", tc.PROFILES["live-service"])[0] == "B"


@pytest.mark.parametrize("kind", ["research", "live-service", "other"])
@pytest.mark.parametrize("path", ["tests/../runtime/loop.py", "../outside.md", "/etc/notes.md"])
def test_absolute_or_dotdot_paths_fail_closed_in_every_profile(kind, path):
    tier, reason = tc.path_tier(path, tc.PROFILES.get(kind, tc.DEFAULT_PROFILE))
    assert tier == "S" and "fails closed" in reason


def test_dots_inside_a_name_are_not_a_dotdot_segment():
    assert tc.path_tier("docs/a..b.md", tc.DEFAULT_PROFILE)[0] == "B"


def test_research_principles_are_b_only_for_records_not_code():
    research = tc.PROFILES["research"]
    assert tc.path_tier("principles/evidence_rules.yaml", research)[0] == "B"
    assert tc.path_tier("principles/check.py", research)[0] == "A"
