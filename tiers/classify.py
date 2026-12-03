"""Review-tier classifier: which tier (C, B, A or S) a pull request belongs to, from its changed paths.

Why
---
The tier decides how strict the review is and who does it (see ``docs/review-tiers.md``). The
reviewers decide the tier by reading the list of changed paths and applying the table in their
instructions. That is a deterministic rule, so it can be written down as code and checked against
what the reviewers actually did. If the rule and the reviewers disagree, either the rule is
incomplete or a reviewer misread it; both are worth knowing.

The most expensive mistake is a tier S change (one that needs production keys or account
permissions) classified lower: it would be reviewed by an agent and merged without the human.
``tiers.eval`` therefore reports S misses separately from accuracy.

Rules
-----
A pull request takes the **highest** tier of any of its paths. No changed paths is tier C (status
only, no pull request). Per repository kind:

* ``research``: research records under ``autoresearch/`` and ``principles/`` (yaml, md) are B,
  except data contracts (``autoresearch/schemas/``) and campaign tools
  (``autoresearch/<campaign>/tools/``), which are A. Markdown is B everywhere, including there.
  Everything else is A.
* ``live-service``: a service that holds production keys. The code that acts with those keys
  (``actions/``, ``limits/``, ``guards/``, ``supervision/``), the signed-off manual settings, the
  per-case approval tables (``cases/*/approved_table.yaml``, which the service treats as approved
  once merged) and frozen run parameters (any path under ``config/`` containing ``freeze`` or
  ``froz``, in any case, so a ``freeze/`` directory and ``.FROZEN.yaml`` count too) are S.
  Markdown (including everything under ``docs/`` and ``stages/`` that is Markdown) and other
  config yaml or md (per-case parameter drafts, which become binding only when frozen) are B;
  any other file under ``docs/`` or ``stages/`` falls through to S. Paths that cannot change what
  the service does (``tests/``, ``.gitignore``) are A. CI workflows build and
  deploy what runs, and ``.dockerignore`` decides what goes into the deployed image, so neither is
  on that list. **Everything else is S**: the rule fails closed, so a moved directory or a new
  module goes to the human instead of being merged on an agent's review.
* any other kind: Markdown is B, everything else is A.

In every kind, a path that is absolute or has a ``..`` segment is S: git never reports one, so it
is not a plain repository path and the rule does not guess what it points at.

The live-service rule only sees paths. Before it failed closed, everything that was not S or B
was A, and a change that altered what the service does with its keys from a file outside the S
directories (``runtime/``,
``tools/``) was merged on an agent's review; the evaluation counted 54 of 70 such misses. The A
list is chosen by what a path can do, not fitted to the dataset; the cost is extra human
reviews, which ``tiers.eval`` reports as ``over``. The earlier rule is kept as
``FAIL_OPEN_PROFILES`` so that count can be reproduced (``python -m tiers.eval --profile fail-open``).

Interface
---------
``Classifier`` is the protocol ``tiers.eval`` runs. ``RuleClassifier`` is the deterministic one
here; another classifier (for example one that asks a language model and also reads the diff) only
needs ``name`` and ``classify(example)`` to be compared on the same dataset.
"""

from __future__ import annotations

import argparse
import fnmatch
import posixpath
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

TIERS = ("C", "B", "A", "S")
RANK = {t: i for i, t in enumerate(TIERS)}


@dataclass(frozen=True)
class Example:
    """One pull request: what kind of repository, which paths it changed."""

    repo_kind: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Decision:
    tier: str
    reasons: tuple[str, ...]


class Classifier(Protocol):
    name: str

    def classify(self, example: Example) -> Decision: ...


@dataclass(frozen=True)
class Profile:
    """Glob lists per tier. A path matching ``s`` is S; else a non-Markdown path matching ``a_override``
    is A; else ``b`` is B; else ``a`` is A; else ``otherwise``."""

    s: tuple[str, ...] = ()
    a_override: tuple[str, ...] = ()
    b: tuple[str, ...] = ("*.md",)
    a: tuple[str, ...] = ()
    otherwise: str = "A"

    def __post_init__(self) -> None:
        if self.otherwise not in ("A", "S"):
            raise ValueError(f"otherwise must be A or S, not {self.otherwise!r}")


DOC_EXT = ("*.md", "*.yaml", "*.yml")

PROFILES: dict[str, Profile] = {
    "research": Profile(
        a_override=("autoresearch/schemas/*", "autoresearch/*/tools/*"),
        b=("*.md", *(f"{d}/*{ext[1:]}" for d in ("autoresearch", "principles") for ext in DOC_EXT)),
    ),
    "live-service": Profile(
        s=(
            "actions/*",
            "limits/*",
            "guards/*",
            "supervision/*",
            "cases/*/approved_table.yaml",
            "config/manual/manual.settings.yaml",
            # frozen run parameters; S is checked before the B list, and S patterns match case-folded
            "config/*freeze*",
            "config/*froz*",
        ),
        b=("*.md", *(f"config/*{ext[1:]}" for ext in DOC_EXT)),
        a=("tests/*", ".gitignore"),
        otherwise="S",
    ),
}
DEFAULT_PROFILE = Profile()

# The live-service rule before it failed closed (review r7): every path not on the S or B list was A.
# Kept only so ``tiers.eval --profile fail-open`` reproduces the misses that rule had.
FAIL_OPEN_PROFILES: dict[str, Profile] = {
    **PROFILES,
    "live-service": Profile(
        s=(
            "actions/*",
            "limits/*",
            "guards/*",
            "supervision/*",
            "cases/*/approved_table.yaml",
            "config/manual/manual.settings.yaml",
        ),
        b=("*.md", "docs/*", "stages/*", *(f"config/*{ext[1:]}" for ext in DOC_EXT)),
    ),
}
PROFILE_SETS: dict[str, dict[str, Profile]] = {"current": PROFILES, "fail-open": FAIL_OPEN_PROFILES}


def _match(path: str, patterns: Sequence[str]) -> str | None:
    """fnmatch's ``*`` crosses ``/``, so ``config/*`` covers the whole tree and ``*.md`` any depth."""
    return next((p for p in patterns if fnmatch.fnmatchcase(path, p)), None)


def _not_plain(path: str) -> bool:
    return posixpath.isabs(path) or ".." in path.split("/")


def path_tier(path: str, profile: Profile) -> tuple[str, str]:
    if _not_plain(path):
        return "S", f"{path}: S (absolute or '..' path; fails closed)"
    # S is matched case-folded: a renamed ``.FREEZE.yaml`` must not fall to a lower tier
    if hit := _match(path.lower(), profile.s):
        return "S", f"{path}: S ({hit})"
    # Pure Markdown is B everywhere below S; a_override only lifts records and code
    if not path.endswith(".md") and (hit := _match(path, profile.a_override)):
        return "A", f"{path}: A ({hit})"
    if hit := _match(path, profile.b):
        return "B", f"{path}: B ({hit})"
    if hit := _match(path, profile.a):
        return "A", f"{path}: A ({hit})"
    if profile.otherwise == "S":
        return "S", f"{path}: S (not on any list; fails closed)"
    return "A", f"{path}: A (not a record or document)"


@dataclass(frozen=True)
class RuleClassifier:
    profiles: dict[str, Profile] | None = None
    name: str = "rules"

    def classify(self, example: Example) -> Decision:
        if not example.paths:
            return Decision("C", ("no changed paths",))
        profile = (self.profiles or PROFILES).get(example.repo_kind, DEFAULT_PROFILE)
        decided = [path_tier(p, profile) for p in example.paths]
        tier = max((t for t, _ in decided), key=RANK.__getitem__)
        # Report only the paths that set the tier: that is what a reviewer needs to see
        return Decision(tier, tuple(r for t, r in decided if t == tier))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print the review tier of a set of changed paths.")
    ap.add_argument("--repo-kind", default="other", help="research, live-service, or anything else")
    ap.add_argument("paths", nargs="*", help="changed paths; read from stdin (one per line) when omitted")
    args = ap.parse_args(argv)
    paths = args.paths or [ln.strip() for ln in sys.stdin if ln.strip()]
    decision = RuleClassifier().classify(Example(args.repo_kind, tuple(paths)))
    print(decision.tier)
    for reason in decision.reasons:
        print(f"  {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
