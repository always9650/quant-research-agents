# /// script
# requires-python = ">=3.13"
# dependencies = ["matplotlib>=3.9,<4"]
# ///
"""Draw the four history figures of docs/llm-hyperparameter-agent.md.

    uv run --script docs/figures/make_hpo_history.py --quant-research <checkout of quant-research>

The trial tables, the bug log and the campaign records are read from the checkout at run time;
the SVGs written next to this file hold only what is drawn.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import hpo_history_data as data

OUT_DIR = Path(__file__).resolve().parent
EXPECTED_TRIALS = 115
EXPECTED_CAMPAIGNS = 104

# Reference palette (light mode). The SVGs carry an opaque light card so that they read the
# same on light and dark pages.
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
GRID = "#e4e3df"
NEUTRAL = "#8a8985"
NEUTRAL_FILL = "#d6d5d0"
NEUTRAL_MID = "#b3b2ad"
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"

DECISION_STYLE = {  # group -> (label, colour, marker, size)
    "iterate": ("Explore / refine / change", NEUTRAL, "o", 22),
    "keep": ("Keep (new baseline)", BLUE, "o", 40),
    "stop": ("Saturated, noise or stop", AQUA, "^", 40),
    "crash": ("Crashes or overfits (excluded)", ORANGE, "X", 55),
}
VERDICT_STYLE = {
    "Go": ("Go", BLUE),
    "NoGo": ("NoGo", ORANGE),
    "GateFail": ("GateFail", AQUA),
    "GREY": ("GREY (partly passed)", NEUTRAL),
    "TrialWord": ("Trial-level word, not a verdict (Refine, Noise, ...)", NEUTRAL_MID),
    "None": ("No verdict written", NEUTRAL_FILL),
}
# campaign folders behind the 115 trials
EARLY_CAMPAIGNS = len({path.split("/")[0] for _, _, path in data.TRIAL_TABLES})


def setup_matplotlib():
    import matplotlib

    matplotlib.use("svg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "svg.fonttype": "none",
            "svg.hashsalt": "hpo-history",
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans"],
            "font.size": 10,
            "text.color": INK,
            "axes.edgecolor": NEUTRAL,
            "axes.labelcolor": INK_2,
            "axes.facecolor": SURFACE,
            "figure.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "xtick.color": INK_2,
            "ytick.color": INK_2,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "lines.linewidth": 2,
        }
    )
    return plt


def save(fig, name: str) -> Path:
    path = OUT_DIR / name
    fig.savefig(path, format="svg", metadata={"Date": None, "Creator": None})
    plt_close(fig)
    return path


def plt_close(fig) -> None:
    import matplotlib.pyplot as plt

    plt.close(fig)


# --- Figure 1: learning rates ---------------------------------------------------------------


def _lr_text(lr: float) -> str:
    mantissa, exponent = f"{lr:.0e}".split("e")
    return f"{mantissa}e{int(exponent)}"


LR_OUTCOMES = {  # outcome -> colour
    "blew up": ORANGE,
    "did not trade": NEUTRAL,
    "trained": BLUE,
}


def lr_points(trials: list[data.Trial]) -> list[tuple[float, str, str, str]]:
    """(learning rate, outcome, label, source) for the runs the figure marks, smallest rate first.

    The labels are the behaviour recorded in each trial's diagnosis; scores are left out on
    purpose, because a run that did not trade scores 0 and reads as a failure of the rate.
    """
    picks = (
        ("PPO 1", "012", "did not trade", "converged to not trading"),
        ("Net 3", "012", "did not trade", "training stalled; best checkpoint never traded"),
        ("PPO 1", "004", "trained", "no blow-up; trained in later trials once entropy was raised"),
        ("PPO 1", "003", "blew up", "account blown up (first reward, 50x leverage)"),
        ("Net 3", "013", "trained", "kept as the new baseline"),
    )
    points = []
    for campaign, trial_id, outcome, label in picks:
        trial = data.find_trial(trials, campaign, trial_id)
        points.append((trial.lr, outcome, label, f"{campaign} trial {trial_id}"))
    return sorted(points, key=lambda p: (p[0], p[3]))


def figure_learning_rate(plt, trials: list[data.Trial]) -> Path:
    points = lr_points(trials)
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.set_xscale("log")
    ax.set_xlim(5e-7, 2e-2)
    ax.set_ylim(-0.7, len(points) + 0.9)
    ax.axvspan(1e-6, 1e-5, color=NEUTRAL_FILL, lw=0)
    ax.text(
        3.2e-6,
        len(points) + 0.7,
        "Earlier Optuna\nsearch range\n1e-6 to 1e-5\n(narrowed from a first\nversion, 1e-5 to 1e-3)",
        ha="center",
        va="top",
        color=INK,
        fontsize=9,
    )
    ax.axvspan(1e-4, 1e-3, facecolor="none", edgecolor=BLUE, hatch="//", lw=0, alpha=0.35)
    ax.text(
        3.2e-4,
        len(points) + 0.7,
        "Optuna default after these runs:\n1e-4 to 1e-3 (no study was run on it)",
        ha="center",
        va="top",
        color=INK_2,
        fontsize=8.5,
    )
    for row, (lr, outcome, label, source) in enumerate(points):
        ax.plot([1e-5, lr], [row, row], color=GRID, lw=1, zorder=1)
        ax.scatter([lr], [row], s=80, color=LR_OUTCOMES[outcome], edgecolor=SURFACE, linewidth=2, zorder=3)
        ax.text(lr * 1.35, row, f"{_lr_text(lr)}: {label}\n{source}", va="center", fontsize=8.5)
    fig.text(
        0.01,
        0.02,
        "Every run the agent made sits above the earlier range. The rates that trained were 1e-4 and 3e-4;"
        " at 5e-5 and below\nthe policy stopped trading. 3e-4 is the Stable-Baselines3 default, not a value"
        " the agent found: it blew up under the\nfirst reward setup and was kept in a later campaign,"
        " after other settings had changed.",
        fontsize=8.5,
        color=INK_2,
    )
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    ax.set_xlabel("PPO learning rate (log scale)")
    ax.set_title("Learning rates: the earlier Optuna range and the values the agent ran", loc="left")
    fig.tight_layout(rect=(0, 0.12, 1, 1))
    return save(fig, "hpo-learning-rate.svg")


# --- Figure 2: reward bugs ------------------------------------------------------------------

# English wording per bug id; the bug log itself supplies which bugs exist and their fix commits.
BUG_TEXT = {
    "001": (
        "Reward magnitudes around 100",
        "An annualisation factor applied\ninside the per-step reward",
        "Factor removed",
    ),
    "002": (
        "Positive reward after heavy losses",
        "Change in rolling Sharpe used as reward;\nafter a loss the denominator grows faster",
        "Per-step return as reward",
    ),
    "003": (
        "Policy that never trades",
        "Per-step return swamped by fees at 50x\nleverage; peak not reset between episodes",
        "Reset clears the state;\nreward only when a trade closes",
    ),
}
REFACTOR_COMMIT = "f470693"


def _box(ax, x, y, w, h, text, edge, fill=SURFACE, weight="normal"):
    from matplotlib.patches import FancyBboxPatch

    ax.add_patch(
        FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.08", fc=fill, ec=edge, lw=1.5)
    )
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=8.5, color=INK, weight=weight)


def _arrow(ax, x0, x1, y):
    ax.annotate("", (x1, y), (x0, y), arrowprops={"arrowstyle": "->", "color": NEUTRAL, "lw": 1.5})


def figure_bugs(plt, bugs: list[data.Bug]) -> Path:
    missing = [bug.bug_id for bug in bugs if bug.bug_id not in BUG_TEXT]
    if missing or len(bugs) != len(BUG_TEXT):
        raise ValueError(f"bug log does not match the figure's wording: {[b.bug_id for b in bugs]}")
    fig, ax = plt.subplots(figsize=(11.5, 5))
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 6.9)
    ax.axis("off")
    columns = ((0.9, 3.0, "Anomaly in the training curves"), (4.4, 3.8, "Cause"), (8.7, 3.1, "Fix"))
    for x, w, title in columns:
        ax.text(x + w / 2, 5.0, title, ha="center", va="bottom", fontsize=9.5, color=INK_2, weight="bold")
    for row, bug in enumerate(bugs):
        y = 3.75 - row * 1.4
        anomaly, cause, fix = BUG_TEXT[bug.bug_id]
        ax.text(0.45, y + 0.5, f"Bug {row + 1}", ha="center", va="center", fontsize=9.5, weight="bold")
        _box(ax, columns[0][0], y, columns[0][1], 1.0, anomaly, ORANGE)
        _box(ax, columns[1][0], y, columns[1][1], 1.0, cause, NEUTRAL)
        commit = f"\ncommit {bug.commit}" if bug.commit else ""
        if bug.status == "fix_unverified":
            commit += ", not yet re-verified" if bug.commit else "\nnot yet re-verified"
        _box(ax, columns[2][0], y, columns[2][1], 1.0, fix + commit, BLUE)
        _arrow(ax, 3.9, 4.4, y + 0.5)
        _arrow(ax, 8.2, 8.7, y + 0.5)
    ax.text(
        0.1,
        6.85,
        "Three reward bugs, in the order the debugging loop found them",
        ha="left",
        va="top",
        fontsize=12,
    )
    ax.text(
        0.1,
        6.35,
        "All three came in with or after one refactor of the trading environment "
        f"(commit {REFACTOR_COMMIT}). The earlier Optuna studies\n"
        "ran before that refactor, so they are not affected by these bugs.",
        ha="left",
        va="top",
        fontsize=9,
        color=INK_2,
    )
    ax.text(
        0.1,
        0.05,
        "Commit hashes as recorded in the quant-research bug log; that repository's history-map branch"
        " maps them to its published commits.",
        ha="left",
        va="bottom",
        fontsize=8,
        color=INK_2,
    )
    return save(fig, "hpo-reward-bugs.svg")


# --- Figure 3: the iteration ----------------------------------------------------------------

SHARPE_FLOOR = -10.0


def _campaign_spans(trials: list[data.Trial]) -> list[tuple[str, int, int]]:
    spans: list[tuple[str, int, int]] = []
    for index, trial in enumerate(trials):
        if spans and spans[-1][0] == trial.campaign:
            spans[-1] = (trial.campaign, spans[-1][1], index)
        else:
            spans.append((trial.campaign, index, index))
    return spans


def _scatter_by_decision(ax, trials, values):
    for group in data.DECISION_GROUPS:
        label, colour, marker, size = DECISION_STYLE[group]
        xs = [i for i, t in enumerate(trials) if data.decision_group(t.decision) == group]
        ys = [values[i] for i in xs]
        ax.scatter(
            xs, ys, s=size, marker=marker, color=colour, edgecolor=SURFACE, lw=0.8, label=label, zorder=3
        )


def _shade_campaigns(ax, spans):
    for n, (_, start, end) in enumerate(spans):
        if n % 2 == 0:
            ax.axvspan(start - 0.5, end + 0.5, color="#f0efec", lw=0, zorder=0)


def figure_iterations(plt, trials: list[data.Trial]) -> Path:
    spans = _campaign_spans(trials)
    sharpe = [max(t.sharpe, SHARPE_FLOOR) for t in trials]
    drawdown = [t.drawdown for t in trials]
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(11, 6.4), sharex=True, height_ratios=(1.1, 1))
    _shade_campaigns(top, spans)
    _shade_campaigns(bottom, spans)
    for ax in (top, bottom):
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.set_axisbelow(True)
    top.axhline(0, color=NEUTRAL, lw=1)
    _scatter_by_decision(top, trials, sharpe)
    _scatter_by_decision(bottom, trials, drawdown)
    bottom.axhline(1.0, color=ORANGE, lw=1, ls="--")
    bottom.text(
        len(trials) - 0.5,
        1.03,
        "100%: account wiped out (above it: losses larger than the account, possible at 50x leverage)",
        ha="right",
        va="bottom",
        fontsize=8,
        color=INK_2,
    )
    bottom.text(
        len(trials) - 0.5,
        0.03,
        "0% with Sharpe 0: the run did not trade (a crash at 0 recorded no metrics)",
        ha="right",
        va="bottom",
        fontsize=8,
        color=INK_2,
    )
    for i, t in enumerate(trials):
        if t.sharpe < SHARPE_FLOOR:
            top.annotate(
                f"{t.sharpe:.1f}",
                (i, SHARPE_FLOOR),
                (i + 1.2, SHARPE_FLOOR + 1.2),
                fontsize=8,
                color=INK_2,
                arrowprops={"arrowstyle": "-", "color": NEUTRAL, "lw": 1},
            )
    _mark_fooled_trial(top, bottom, trials)
    top.set_ylim(SHARPE_FLOOR - 1, 16)
    bottom.set_ylim(-0.05, 1.65)
    top.set_ylabel("Validation Sharpe")
    bottom.set_ylabel("Max drawdown")
    bottom.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    bottom.set_xlabel(
        f"{len(trials)} trials from {EARLY_CAMPAIGNS} early campaigns (PPO, network, reward, data), "
        "in trial order within each"
    )
    names = [name if n % 2 == 0 else f"\n{name}" for n, (name, _, _) in enumerate(spans)]
    bottom.set_xticks([(start + end) / 2 for _, start, end in spans], names, fontsize=8)
    bottom.tick_params(axis="x", length=0)
    handles, labels = top.get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower left", ncol=4, frameon=False, fontsize=8.5)
    top.set_title("Every recorded trial: validation Sharpe and drawdown, with the decision taken", loc="left")
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    return save(fig, "hpo-iterations.svg")


def _mark_fooled_trial(top, bottom, trials):
    trial = data.find_trial(trials, "Net 1", "001")
    index = trials.index(trial)
    for ax, y in ((top, trial.sharpe), (bottom, trial.drawdown)):
        ax.scatter([index], [y], s=170, facecolor="none", edgecolor=INK, lw=1.5, zorder=4)
    top.annotate(
        f"Net 1 trial {trial.trial}: Sharpe {trial.sharpe:.1f} but drawdown {trial.drawdown:.1%},\n"
        f"decision '{trial.decision}'. After this a step was judged by a weighted score\n"
        "of Sharpe, Sortino, drawdown and win rate instead of Sharpe alone.",
        (index, trial.sharpe),
        (index + 14, 9.8),
        fontsize=8.5,
        color=INK,
        va="bottom",
        arrowprops={"arrowstyle": "-", "color": INK, "lw": 1},
    )


# --- Figure 4: campaign verdicts ------------------------------------------------------------


def figure_verdicts(plt, counts) -> Path:
    families = sorted(
        {f for f, _ in counts}, key=lambda f: (-sum(counts[(f, g)] for g in data.VERDICT_GROUPS), f)
    )
    totals = {g: sum(counts[(f, g)] for f in families) for g in data.VERDICT_GROUPS}
    fig, ax = plt.subplots(figsize=(10, 6))
    ys = range(len(families))
    left = [0] * len(families)
    for group in data.VERDICT_GROUPS:
        label, colour = VERDICT_STYLE[group]
        widths = [counts[(f, group)] for f in families]
        ax.barh(
            list(ys),
            widths,
            left=left,
            height=0.62,
            color=colour,
            edgecolor=SURFACE,
            lw=2,
            label=f"{label} ({totals[group]})",
        )
        left = [a + b for a, b in zip(left, widths, strict=True)]
    for y, total in zip(ys, left, strict=True):
        ax.text(total + 0.4, y, str(total), va="center", fontsize=8.5, color=INK_2)
    ax.set_yticks(list(ys), families)
    ax.invert_yaxis()
    ax.set_xlabel("Campaigns")
    ax.set_ylabel("Family: the axis the campaign varied")
    ax.grid(axis="x", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    ax.legend(loc="lower right", frameon=False, fontsize=9)
    rl = sum(counts[(f, "Go")] for f in ("ppo", "reward"))
    ax.text(
        16,
        1.7,
        f"RL line (families ppo and reward): {rl} Go.\n\n"
        "Two Go results were BTC 1-minute execution strategies;\n"
        "both were overturned on the frozen test window.\n"
        "One (label) was read on the development window only.\n\n"
        "The one result that passed its frozen test is a non-RL\n"
        "allocation model (cross_asset_alloc, portfolio): Sharpe\n"
        "+0.645 vs +0.517 for equal weight, but plain buy-and-hold\n"
        "had 0.83 over the same window.\n\n"
        f"The {EARLY_CAMPAIGNS} early campaigns behind the 115-trial figure are among\n"
        "these: 4 ppo (the PPO and network runs), 2 reward, 2 data, and\n"
        "1 label (a baseline campaign that holds PPO and reward trials).",
        fontsize=8.5,
        va="top",
        color=INK,
    )
    n = sum(left)
    ax.set_title(f"{n} research campaigns by family and verdict", loc="left")
    fig.tight_layout()
    return save(fig, "hpo-campaign-verdicts.svg")


# --- entry point ----------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--quant-research", type=Path, required=True, help="checkout of quant-research")
    args = parser.parse_args(argv)
    autoresearch = args.quant_research / "autoresearch"
    if not autoresearch.is_dir():
        parser.error(f"no autoresearch/ under {args.quant_research}")
    trials = data.load_trials(autoresearch)
    counts = data.load_verdicts(autoresearch)
    if len(trials) != EXPECTED_TRIALS or sum(counts.values()) != EXPECTED_CAMPAIGNS:
        print(
            f"warning: {len(trials)} trials, {sum(counts.values())} campaigns "
            f"(the doc says {EXPECTED_TRIALS} and {EXPECTED_CAMPAIGNS})",
            file=sys.stderr,
        )
    plt = setup_matplotlib()
    written = [
        figure_learning_rate(plt, trials),
        figure_bugs(plt, data.load_bugs(autoresearch)),
        figure_iterations(plt, trials),
        figure_verdicts(plt, counts),
    ]
    for path in written:
        print(path.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
