# Case study: an LLM agent in the hyperparameter loop

> All trading on this page is in backtests and simulation: every "account", drawdown and leverage
> figure below belongs to a simulated account, and no model here placed real orders.

Before there was an agent organisation, there was one agent: a coding agent driven by a written
protocol, asked to tune a reinforcement-learning trading model. It is where the research
directory of `quant-research` (`autoresearch/`) comes from, and most of the later rules grew out
of what went wrong in it. This page describes what the loop does, what it found, and how it
relates to the Optuna setup it came before. The loop does not replace the sampler: the intended
split is that the loop narrows the space and the sampler then searches inside it. In this project
only the first half happened, for reasons given in the comparison below.

## The problem it was built for

The model is a PPO agent (Stable-Baselines3, maskable actions, a Transformer feature extractor)
built for crypto; Taiwan equities came later, as a side line opened once the agents were running.
Every trial on this page is BTC 1-minute. Hyperparameter search had been done with Optuna. Two things
made blind search a poor fit on the hardware available:

- **A trial is expensive.** A full training run is hundreds of thousands of environment steps, so
  the Optuna setup trained each trial on a twentieth of the steps and pruned early, and the trial
  count still had to be cut from 100 to 50 because studies took too long.
- **A low score does not say why.** A run can fail because the learning rate is too high, because
  entropy collapsed into a policy that never trades, or because the reward function itself is
  wrong. A sampler only sees the number. A person reading the training curves sees the reason,
  and the reason decides what to try next.

## How the loop works

The protocol is a Markdown file the agent reads at the start of every session
(`autoresearch/program.md` in `quant-research`, with shared rules in `_common.md` and one playbook
per research type: PPO, network, reward, data, debugging). One iteration:

1. **Plan.** Read the trial table and the current baseline, list which parameter ranges are
   saturated, and pick the next change with a written reason. One variable at a time, so that a
   change in the result can be attributed to it; coupled parameters (for example learning rate with
   batch size) may move together only with a stated argument.
2. **Train** with the project's CLI, with early stopping and a monitor that kills runs that crash.
3. **Plot and read the curves.** Structured metrics first (entropy, KL divergence, clip fraction,
   explained variance, value loss), the training-summary image as a visual check. Every reading has
   to cite a number.
4. **Compare against the baseline** with a tool, not by hand: the improvement is normalised by the
   seed-to-seed noise of the baseline, so a gain inside the noise floor is reported as noise.
5. **Record** one row per trial (parameters, metrics, decision) and a short report with the
   diagnosis and the reasoning.
6. **Decide**: keep, refine, noise, crash, overfit. Three refine-or-noise results in a row mark
   that range as saturated; when everything is saturated the loop stops exploring and runs a
   hold-out check instead.

The division of labour with Optuna is written into the protocol: the agent does single-variable,
diagnosable steps; joint multi-dimensional search stays with Optuna (`main.py --mode tune`). The
agent narrows where to look and explains each step; it does not replace the sampler. In this
project the second step was never reached: the range the agent mapped was written into Optuna's
defaults, but no study was run on it.

### What a recorded step looks like

From the first PPO campaign (`autoresearch/btcusdt_1min_PPO/results.tsv`), three consecutive
trials, translated:

| Trial | Change | Agent's diagnosis and next step |
|---|---|---|
| 003 | learning rate 3e-4 | KL spike and value-loss collapse, drawdown above 100%: at 50× leverage this learning rate makes updates unstable. Next: lower it to 1e-4 |
| 004 | learning rate 1e-4 | The blow-ups are gone, but entropy collapsed and the policy converged to never trading; best mid-training Sharpe 0.68, final 0. Next: raise the entropy coefficient to 0.03 |
| 005 | entropy coefficient 0.03 | Forced to trade, but KL spikes are larger and the simulated account blows up; the entropy direction does not work, the drawdown penalty is the root cause. Next: entropy back to 0.01, drawdown weight down to 0.3 |

Each row is a hypothesis about the cause, tested by the next row.

## What it found

The most valuable output was not a better configuration. It was evidence that the objective was
broken. A separate debugging protocol (`debug_program.md`, log in `bug_log.tsv`) starts from an
anomaly in the training curves and works back to the code. Three bugs in the reward function came
out of it:

| Anomaly in training | Cause | Effect on any search |
|---|---|---|
| Reward magnitudes around 100 | An annualisation factor applied inside the per-step reward | Rewards dominated by a constant scale; every configuration optimised the wrong quantity |
| Positive reward after heavy losses | The change in rolling Sharpe was used as reward; after a loss its denominator grows faster than its numerator, so the reward turned positive | Selling at a loss was rewarded |
| Policy that never trades | The per-step return was swamped by fees at high leverage, and peak and entry values were not reset between episodes | State leaked across episodes; "do nothing" scored best |

An optimiser searching over that reward would have tuned hyperparameters to exploit the bugs.
Finding them needed someone to look at why a run behaved as it did, which is the part the agent
was given. All three came in with or after a March refactor of the trading environment: the
rolling-Sharpe reward with the refactor itself, the oversized annualisation factor and the
fee-swamped per-step return with later fixes to that reward (the per-step return was the fix for
the second bug). The earlier Optuna studies ran before the refactor, so they did not search over a
broken reward. The bug log still marks the third fix as not re-verified: the network campaign
trained on it from its fifth trial, but the policy did not trade again until trial 008 changed the
reward and the observations, and no run was recorded as the check for that fix.

![Three reward bugs, each from the anomaly in the training curves to its cause and fix](figures/hpo-reward-bugs.svg)

Across the early campaigns the loop ran 115 recorded trials (PPO hyperparameters, network
architecture, reward design and data preprocessing), each with a report. The limits it ran into shaped
the rest of the project:

- **Validation Sharpe is easy to fool.** One trial scored a high Sharpe while the simulated account lost
  everything (a drawdown of 100.7%). From then on a step was judged by a weighted score of Sharpe,
  Sortino, drawdown and win rate instead of Sharpe alone, and later research pre-registers its
  criteria and re-checks results on held-out data with several seeds.
- **Small gains are usually noise.** Later versions of the protocol compare every candidate with a
  tool that normalises the gain by the baseline's seed-to-seed noise, and mark a range saturated
  after three results in a row that do not clear it.
- **The model never found an edge.** The research later concluded that, with these inputs, the RL
  approach has no directional signal (buy-and-hold beats it; see the `quant-research` README). The
  loop's value is in how quickly it got to well-founded negative results and to the bugs, not in a
  profitable configuration.

The figure below is every one of the 115 trials, in order within each campaign. The trials come
from nine early campaigns (BTC 1-minute PPO, network, reward and data runs; in the family figure
further down the PPO and network runs are family `ppo` and one baseline campaign is `label`), which are nine of the
104 campaigns counted further down: a trial is one full training run, a campaign is one research
question with its own folder. The figure is not a curve that climbs: most steps are explorations
that did not move the baseline, several were thrown out as crashes or overfits, and the highest Sharpe in the
first network round belongs to a run that lost its whole simulated account and was still marked `keep`. That
trial is why a single validation Sharpe stopped counting. It was not the only one: 10 of the 16
`keep` trials have a drawdown of 80% or more. A `keep` meant better than the previous baseline on
Sharpe or on the training curves, or the first sign that the policy traded at all, and most of those diagnoses do
not mention drawdown at all. Drawdowns above 100% are losses larger
than the simulated account, which the backtest's 50x leverage allows; the row at 0% drawdown and Sharpe 0 is runs that never
traded.

![115 trials from nine early campaigns: validation Sharpe and drawdown per trial, marked by the decision taken](figures/hpo-iterations.svg)

The lack of an edge is not a tuning problem. The RL line (the `ppo` and `reward` families) found
none, and the research went on to other methods. Each campaign records one `family`, the axis it
varied, and the families follow the order in which the questions were asked:

- **`ppo`, `reward`, `data`** (first): tune the RL model, fix its reward, fix its inputs.
- **`label`, `representation`** (next, and the largest group): with no direction from RL, ask
  whether any predictable target or feature exists at all, through label definitions and IC or
  mutual-information gates. `instrument` belongs here too: one decisive run on spot without
  leverage, to rule out leverage as the cause.
- **`execution`, `portfolio`**: if the directional signal is weak, test whether execution
  (maker fills, exits) or allocation can still extract value.
- **`macro`, `regime`, `microstructure`, `horizon`, `event`**: other time scales and outside
  variables, and later other markets (Taiwan equities, FX).

A family is an axis, not a single storyline: `label` spans BTC 1-minute, BTC 4-hour and Taiwan
equities, and `data` holds both the early BTC preprocessing work and later price-basis fixes for
Taiwan equities.

Of the 104 campaigns in the `quant-research` export at commit `feedd78` (2026-12-02; the counts
and the figure below are pinned to that commit, and later commits add campaigns), four reached
`Go`. Two were BTC 1-minute execution results that the frozen test later overturned, one was
read on the development window only, and the one that passed its frozen test is a non-RL
allocation model that still trails plain buy-and-hold over the same window (Sharpe +0.645
against +0.517 for equal weight and 0.83 for buy-and-hold; see `cross_asset_alloc` in the
`quant-research` README, "Start here"). The bottleneck is the signal, not the search. Of the
rest, 18 have no verdict written (12 exploratory campaigns, which do not issue one by design,
two of them still active; and 6 confirmatory campaigns closed without the field filled in), and
3 are `GREY`, for a result that partly passed but is not enough for `Go` or `NoGo` (see the
`quant-research` GLOSSARY): in `btcusdt_1min_fbtime` the statistical and the economic readings have
opposite signs, and in `btcusdt_1min_portfolio_div` the combined gain is positive but thinner than
the best single carrier. The other 17 have a trial-level word in the verdict field: the
platform uses `Keep`, `Noise`, `Refine`, `Converge` and `Crash` for "did this step beat the
baseline", and the campaign schema allowed them in the verdict field too (one campaign wrote free
text). Those words say where a line of work stopped, not whether the campaign passed, so the figure
shows them as their own group rather than counting them as `Go` or `NoGo`.

![104 campaigns by family and verdict: 4 Go, 42 NoGo, 20 GateFail, 3 GREY, 17 with a trial-level word, 18 with no verdict](figures/hpo-campaign-verdicts.svg)

## What the agent loop added to the Optuna setup

The intended split was: the agent finds the region, Optuna searches inside it. Only the first half
happened. The two setups were never run head to head, so the table compares what each could see,
not which scored better.

| | Optuna, as it was run before | The agent loop |
|---|---|---|
| Role | Sample a fixed space; return the best short-run score | Run full trainings, read the curves, change the space or the objective |
| Search space | Fixed. Learning rate 1e-6 to 1e-5, narrowed from a first version that searched 1e-5 to 1e-3 | Changed as it went. Learning rate 3e-5 to 3e-4; added `vf_coef`, which was not in the space |
| Training per configuration | A twentieth of a full run, with pruning | A full run |
| What comes back | The best parameters | A diagnosis per trial, and the three reward bugs above |
| What happened next | — | The learning-rate range it mapped became Optuna's default (1e-4 to 1e-3, platform 1.14.10). No study was run on it, because the research had by then concluded the model has no edge. |

The learning rate shows the difference most clearly. The first version of the tuning code
searched 1e-5 to 1e-3, which contains 3e-4. The same day the range was narrowed to 1e-6 to 1e-5
"based on previous tuning results", on an older network and environment; the record does not keep
those results, so this page does not say what they showed. What can be said is that the narrowed
range is the one the later studies searched, and that every run the agent made sat above it. The
runs mapped a narrow working region. Under the first reward setup and 50x backtest leverage, 3e-4 blew up
the simulated account (the trial's diagnosis: KL spikes and a value-loss collapse; at that leverage a small
policy update is a large swing in profit and loss). At 1e-4 the first run did not blow up, but the
policy collapsed into not trading; later 1e-4 runs trained once the entropy coefficient was raised,
and some of them, with other changes, still blew up. At 3e-5 entropy collapsed at once and the
policy never traded. At 5e-5, in the third network campaign, the critic learned too slowly
(explained variance peaked at 0.57 against 0.83 a trial earlier) and the best checkpoint never
traded. The campaign's results table lists 1e-4 and `clip_range` 0.15 for trials 001 to 011, but
the configuration file those trials ran with set neither, so they ran at the library defaults
(3e-4 and 0.2); the table carried the values over from the previous campaign, which had passed them
on the command line. Trial 012 therefore cut the rate six-fold, not by half as its plan said. Trial 013 went back to 3e-4
and tightened `clip_range` from 0.2 to 0.10, which its diagnosis credits for the improvement; that
run was kept and 3e-4 became the rate later campaigns use. The same value that blew up early worked once other settings had changed, so the working
region is a property of the whole setup, not of the learning rate alone.

![Learning rates on a log axis: the earlier Optuna range 1e-6 to 1e-5, the range Optuna defaults to now, and five runs by the agent from 3e-5 to 3e-4](figures/hpo-learning-rate.svg)

3e-4 is the Stable-Baselines3 default; the agent did not discover it. What the agent added is
having run that order of magnitude, which is how it became visible that the earlier range never
reached it. The value-function coefficient was not in the Optuna search space at all, yet lowering it (0.5 to
0.3) is the change that ended four straight trials with zero CAGR in the network campaign; that
campaign's summary lists it with trials 008 and 013 as its turning points. A sampler cannot leave the space it is given;
reading the curves is what showed that the space was wrong.

### A step the curves decided, not a default

The value-function coefficient is the case where no default would have given the answer. In the
third network campaign (`autoresearch/btcusdt_1min_PPO_Network3/` in `quant-research`), trials 009
and 010 worked on regularisation (dropout 0.1 to 0.3 to 0.2, with a smaller network in 009), and no
evaluation in trials 008 to 010 had a positive CAGR. The agent read the training curves rather than
the scores: across those trials the critic's explained variance rose from 0.77 to 0.84 while the
peak episode reward fell from 846 to 572 to 244. Its diagnosis was that the value loss was
outweighing the policy loss, and it switched axis from dropout to `vf_coef`, lowering it from 0.5
(the library default) to 0.3.

| | Trial 010, `vf_coef` 0.5 | Trial 011, `vf_coef` 0.3 |
|---|---|---|
| Peak episode reward (training) | +244 | +444 |
| Final value loss (training) | 123 | 87 |
| Best evaluation CAGR | 0 (the best checkpoint did not trade) | +0.471, drawdown 0.349, win rate 60.7% |

The result is a direction, not a finished configuration: only one of trial 011's ten evaluations was
positive (the agent labelled it a "lucky early breakthrough"), its Sharpe at that point was −1.20
(same checkpoint, about eight trades: CAGR compares the end with the starting capital, Sharpe
averages the day-to-day changes after the first day, and with so few trades the two can disagree in sign),
and later trials in the campaign kept 0.3 while changing other parameters. The point is where 0.3
came from: below the default, from a parameter that was not in the Optuna search space at all, and
chosen from a reading of two curves. Sources: `reports/net_011.md` and `network_results.tsv` in that
campaign.

**No time-saving figure is claimed.** The two setups trained at very different speeds and
searched different spaces, so their wall-clock times cannot be converted into each other. A
budget-matched rerun of both was designed and then not run: the model has no edge to find, and the
rerun would cost weeks of training to measure the search on a problem whose answer is already
negative.

## Where to look

In this repository, [`hpo/`](../hpo/) has the protocol (translated), the comparison rule (ported),
and the loop rewritten as code with the protocol's rules enforced on the model's reply, runnable
offline with recorded replies and a simulated trainer.

In `quant-research`:

- `autoresearch/program.md`, `autoresearch/_common.md`, `autoresearch/playbook/`: the protocol
- `autoresearch/debug_program.md`, `autoresearch/btcusdt_1min/bug_log.tsv`: the debugging loop
- `autoresearch/btcusdt_1min_PPO/`, `autoresearch/btcusdt_1min_PPO_Network*/`: trial tables and reports
- `autoresearch/baseline.md`: the inherited best settings, saturated axes and lessons
- `autoresearch/**/campaign.yaml`: family and verdict of every campaign (figure of verdicts)

The four figures on this page are drawn by [`figures/make_hpo_history.py`](figures/make_hpo_history.py)
from a checkout of `quant-research`; no trial rows are copied into this repository:

```bash
uv run --script docs/figures/make_hpo_history.py --quant-research <path to quant-research>
```
