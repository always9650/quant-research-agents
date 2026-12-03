"""The agent loop: plan, train, compare, record, decide, repeat.

One step:

1. **Plan.** The model gets the protocol (system prompt) and the state (trial table, baseline,
   last curves, saturated regions) and replies with a diagnosis, one change and a reason.
2. **Check.** :func:`hpo.proposal.check` enforces the protocol's rules. A broken proposal goes back
   to the model with the reasons, up to ``max_retries`` times, and is never trained.
3. **Train** through the :class:`~hpo.trainer.Trainer` interface.
4. **Compare** with the baseline through :func:`hpo.compare.compare`, never by the model.
5. **Record** the trial; a ``keep`` becomes the new baseline.
6. **Decide** whether to continue: the loop stops when the model asks to, when every region is
   saturated (then a hold-out check is due), or when the trial budget is spent.

Usage (offline demo with recorded replies and the simulated trainer):
    python -m hpo.loop --replies examples/hpo_replies.json --trials 6
With Claude (needs the ``llm`` extra and API credentials), keeping every prompt, reply and token count:
    uv run --extra llm python -m hpo.loop --trials 8 --transcript run.json
With Claude through the Claude Code CLI on a subscription (see ``hpo/claude_code.py``):
    uv run python -m hpo.loop --backend claude-code --trials 8 --transcript run.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType

from hpo import prompt
from hpo.compare import compare
from hpo.model import Message, Model, ModelError, RecordedModel
from hpo.proposal import InvalidProposal, Proposal, check, parse
from hpo.space import PPO_SPACE, SearchSpace
from hpo.trainer import BASE_PARAMS, SimulatedTrainer, Trainer
from hpo.trials import Trial, append, frozen, next_trial_id, saturated_regions


@dataclass(frozen=True)
class Refusal:
    """A proposal the checks refused before any training, and why."""

    before_trial: int
    change: Mapping[str, float]  # empty when the reply could not be parsed at all
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Outcome:
    table: tuple[Trial, ...]
    baseline: Mapping[str, float]  # the final baseline: the last kept configuration, or the start
    stopped_because: str  # model_stop | all_saturated | budget | invalid_proposals
    rejected: int  # proposals refused before training
    refusals: tuple[Refusal, ...] = ()
    start: Mapping[str, float] = MappingProxyType({})  # the configuration the run started from


def ask(
    model: Model,
    system: str,
    user: str,
    current: Mapping[str, float],
    space: SearchSpace,
    saturated: frozenset[str],
    max_retries: int,
    tried: Sequence[Mapping[str, float]] = (),
    before_trial: int = 1,
) -> tuple[Proposal | None, tuple[Refusal, ...]]:
    """One planning turn with retries. Returns the accepted proposal (or None) and the refusals."""
    messages: list[Message] = [{"role": "user", "content": user}]
    refusals: tuple[Refusal, ...] = ()
    for _ in range(max_retries + 1):
        reply = model.complete(system, messages)
        try:
            proposal = parse(reply)
            problems = check(proposal, current, space, saturated, tried)
        except InvalidProposal as exc:
            proposal, problems = None, list(exc.problems)
        if not problems:
            return proposal, refusals
        change = frozen(proposal.change) if proposal is not None else frozen({})
        refusals = (*refusals, Refusal(before_trial, change, tuple(problems)))
        messages = [
            *messages,
            {"role": "assistant", "content": reply},
            {"role": "user", "content": prompt.retry_message(problems)},
        ]
    return None, refusals


def run(
    model: Model,
    trainer: Trainer,
    trials: int,
    space: SearchSpace = PPO_SPACE,
    start: Mapping[str, float] = BASE_PARAMS,
    noise_floor: float = 0.10,
    max_retries: int = 2,
) -> Outcome:
    system = prompt.system_prompt()
    baseline_params = start_params = frozen(start)
    baseline_run = trainer.train(baseline_params)
    last_curves = baseline_run.curves
    table: tuple[Trial, ...] = ()
    rejected = 0
    refusals: tuple[Refusal, ...] = ()
    for _ in range(trials):
        saturated = saturated_regions(table, space)
        if saturated == frozenset(space.regions):
            return Outcome(table, baseline_params, "all_saturated", rejected, refusals, start_params)
        user = prompt.step_message(table, baseline_params, last_curves, space, saturated)
        tried = [start, *(t.params for t in table)]
        proposal, refused = ask(
            model, system, user, baseline_params, space, saturated, max_retries, tried, next_trial_id(table)
        )
        refusals = (*refusals, *refused)
        rejected += len(refused)
        if proposal is None:
            return Outcome(table, baseline_params, "invalid_proposals", rejected, refusals, start_params)
        if proposal.stop:
            return Outcome(table, baseline_params, "model_stop", rejected, refusals, start_params)
        params = frozen({**baseline_params, **proposal.change})
        result = trainer.train(params)
        decision = (
            "crash" if result.crashed else compare(baseline_run.metrics, result.metrics, noise_floor).decision
        )
        trial = Trial(
            trial=next_trial_id(table),
            change=frozen(proposal.change),
            params=params,
            metrics=result.metrics,
            decision=decision,
            diagnosis=proposal.diagnosis,
            reason=proposal.reason,
            regions=tuple(sorted({space.region_of(n) for n in proposal.change})),
        )
        table = append(table, trial)
        last_curves = result.curves
        if decision == "keep":
            baseline_params, baseline_run = params, result
    return Outcome(table, baseline_params, "budget", rejected, refusals, start_params)


BACKENDS = ("api", "claude-code")


def _build_model(replies: Path | None, backend: str = "api") -> Model:
    if replies:
        return RecordedModel.from_file(replies)
    if backend == "claude-code":
        from hpo.claude_code import ClaudeCodeModel

        return ClaudeCodeModel()
    from hpo.model import AnthropicModel

    return AnthropicModel()


def _params(params: Mapping[str, float]) -> str:
    return ", ".join(f"{k}={v:g}" for k, v in params.items())


def _trial_line(t: Trial) -> str:
    change = _params(t.change)
    return f"{t.trial:03d}  {change:<24} sharpe={t.metrics['sharpe']:+.3f}  {t.decision:<7} {t.reason}"


def _refusal_line(r: Refusal) -> str:
    change = _params(r.change) or "(unparsed reply)"
    return f"refused before {r.before_trial:03d}: {change} ({'; '.join(r.problems)})"


def _timeline(outcome: Outcome) -> list[str]:
    """Trials and refusals in the order they happened: a refusal comes before the trial it preceded."""
    events = [(t.trial, 1, _trial_line(t)) for t in outcome.table] + [
        (r.before_trial, 0, _refusal_line(r)) for r in outcome.refusals
    ]
    return [line for _, _, line in sorted(events, key=lambda e: (e[0], e[1]))]


def _print_outcome(model: Model, outcome: Outcome) -> None:
    if outcome.start:
        print("start: " + _params(outcome.start))
    for line in _timeline(outcome):
        print(line)
    print(f"stopped: {outcome.stopped_because}; proposals refused before training: {outcome.rejected}")
    print("final baseline (last keep): " + _params(outcome.baseline))
    usage = getattr(model, "usage", None)
    if usage is not None:
        print(f"usage: {usage.summary()}")
    cost = getattr(model, "api_equivalent_cost_usd", None)
    if cost is not None:
        print(f"api-equivalent cost (estimate, not charged to a subscription): ${cost:.4f}")


def _write_transcript(path: Path, data: Mapping[str, object]) -> bool:
    try:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"hpo: cannot write transcript: {exc}", file=sys.stderr)
        return False
    print(f"transcript: {path}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the hyperparameter agent loop")
    parser.add_argument("--replies", type=Path, help="recorded replies (JSON); omit to call the API")
    parser.add_argument(
        "--backend",
        choices=BACKENDS,
        default="api",
        help="api: Messages API (default); claude-code: claude -p on a Claude subscription",
    )
    parser.add_argument("--trials", type=int, default=6)
    parser.add_argument("--noise-floor", type=float, default=0.10)
    parser.add_argument(
        "--transcript", type=Path, help="write prompts, replies, trials and token usage (JSON)"
    )
    args = parser.parse_args(argv)
    if args.trials < 1:
        parser.error("--trials must be at least 1")
    if args.replies and args.backend != "api":
        parser.error("--replies replays recorded replies; it cannot be combined with --backend")
    try:
        model = _build_model(args.replies, args.backend)
    except (ModelError, OSError, ValueError) as exc:
        print(f"hpo: {exc}", file=sys.stderr)
        return 2
    try:
        outcome = run(model, SimulatedTrainer(), args.trials, noise_floor=args.noise_floor)
    except (ModelError, OSError, ValueError) as exc:
        print(f"hpo: {exc}", file=sys.stderr)
        # Calls already made were billed; keep them so the run can still be inspected
        if args.transcript:
            _write_transcript(args.transcript, {"error": str(exc), **transcript(model, None)})
        return 2
    _print_outcome(model, outcome)
    if args.transcript and not _write_transcript(args.transcript, transcript(model, outcome)):
        return 2
    return 0


def transcript(model: Model, outcome: Outcome | None) -> dict[str, object]:
    """Everything needed to check a run afterwards: what the model was shown, what it replied, what
    was trained and decided, and what it cost in tokens."""
    usage = getattr(model, "usage", None)
    return {
        "backend": getattr(model, "backend", None),
        "billing": getattr(model, "billing", None),
        "model": _model_id(model),
        "effort": getattr(model, "effort", None),
        "stopped_because": outcome.stopped_because if outcome else None,
        "rejected_before_training": outcome.rejected if outcome else None,
        "refused": [
            {"before_trial": r.before_trial, "change": dict(r.change), "problems": list(r.problems)}
            for r in (outcome.refusals if outcome else ())
        ],
        "baseline": dict(outcome.baseline) if outcome else None,
        "trials": [
            {
                "trial": t.trial,
                "change": dict(t.change),
                "decision": t.decision,
                "sharpe": t.metrics.get("sharpe"),
                "diagnosis": t.diagnosis,
                "reason": t.reason,
            }
            for t in (outcome.table if outcome else ())
        ],
        "calls": list(getattr(model, "calls", ())),
        "usage": asdict(usage) if usage is not None else None,
        "api_equivalent_cost_usd": getattr(model, "api_equivalent_cost_usd", None),
    }


def _model_id(model: Model) -> object:
    """The model that answered, from the replies when they say (a fallback can differ from the
    request); otherwise the requested one, or the class name for a recorded model."""
    answered = {c.get("model") for c in getattr(model, "calls", ()) if c.get("model")}
    if len(answered) == 1:
        return answered.pop()
    if answered:
        return sorted(answered)
    return getattr(model, "model", type(model).__name__)


if __name__ == "__main__":
    sys.exit(main())
