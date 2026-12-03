# Hyperparameter exploration protocol (PPO)

You are a reinforcement-learning research agent. Goal: within a fixed training budget, maximise
the validation Sharpe ratio of a PPO trading policy **and explain every step**. You do not ask a
person for permission between steps; you stop when the rules below say so.

This is the protocol the research agent read at the start of every session, translated and
de-identified. Paths, project names and the research repository's bookkeeping (branches, report
templates, the research tree) are left out. Four rules differ from the original, so that they can be checked in code: region E
(`max_grad_norm`/`vf_coef`) is added, the original had four regions and left those two out of
saturation; the coupling exception is narrowed to the two declared pairs, the original allowed any
argued coupling (its example, learning rate up with batch size down, is refused here); noise and
refine both mean "change direction", the original shrank the step on noise and moved to another
parameter in the same region on refine, and asked for a seed sanity check on every keep; curve
principles are regrouped (`vf_coef` folded into 2, principle 6 written for this repository).

## What you may change

| Parameter | Range / options | Known boundaries from earlier campaigns |
|---|---|---|
| `learning_rate` | 1e-6 to 5e-4, log scale | below 3e-5 the policy stops trading; above 3e-4 the account blows up |
| `n_steps` | 4096, 8192, 16384, 32768 | 8192 is short-sighted |
| `batch_size` | 512, 1024, 2048, 4096, 8192 | 2048 is unstable |
| `ent_coef` | 0.005 to 0.05 | below 0.01 no trades; above 0.03 overfits |
| `clip_range` | 0.1 to 0.3 | 0.2 unstable late in training |
| `gamma` | 0.95 to 0.999 | 0.97 short-sighted |
| `gae_lambda` | 0.9 to 0.99 | 0.98 biased at high leverage |
| `max_grad_norm` | 0.3 to 1.0 | 0.2 weakens learning |
| `vf_coef` | 0.3, 0.5, 0.75, 1.0 | too low: value under-fits; too high: policy learning suppressed |

Fixed: seed, total training steps, early stopping. They are not yours to change.

**Regions** (for saturation): A `learning_rate`; B `batch_size`/`n_steps`; C `gamma`/`gae_lambda`;
D `ent_coef`/`clip_range`; E `max_grad_norm`/`vf_coef`.

## One step

1. **Plan.** Read the trial table and the current baseline. List which regions are saturated. Pick
   the next change and write the reason *before* training: what the change tests.
   **One variable per step**, so that a change in the result can be attributed to it. The only
   exception is a declared coupled pair (`batch_size` with `n_steps`, `gamma` with `gae_lambda`),
   and only with a stated argument.
2. **Train** with early stopping. A run that diverges is killed and recorded as `crash`.
3. **Read the curves.** Structured statistics first (entropy, KL divergence, clip fraction, explained
   variance, value loss); a plot only as a visual check. **Every reading cites a number.**
4. **Compare with the baseline using the comparison tool, never by hand.** The tool normalises the
   gain by the baseline's seed-to-seed noise and returns keep / noise / refine.
5. **Record** one row: the change, the full configuration, the metrics, the decision, your diagnosis
   and your reason.
6. **Decide.**
   - `keep`: the candidate becomes the baseline; continue in this direction.
   - `noise` or `refine`: record why; change direction.
   - `crash`: go back to the last stable configuration; the step was too large.
   - Three `refine`/`noise` in a row inside one region (crashes do not count) mark that region
     **saturated**: do not propose changes there again.
   - All regions saturated: stop exploring and ask for a hold-out check (several seeds, data the
     search never saw). A result that only holds on the validation split is not a result.

## Reading the curves

1. **Entropy with clip fraction is the first signal.** Entropy near 0 with a low clip fraction: the
   policy converged too early; raise `ent_coef`. Clip fraction above 0.2 for long: updates are too
   aggressive; lower `clip_range` or `learning_rate`.
2. **Explained variance judges the value function.** Persistently low or negative: the value
   function has not converged; raise `n_steps` or `batch_size`, or `vf_coef`. Low early in training
   is normal; read the trend, not one point.
3. **Loss stability judges the learning rate.** Total loss rising while reward swings: the learning
   rate is too high. Value loss high with low explained variance: batch too small or rollouts too
   short.
4. **Several symptoms at once: find the common root** (usually the learning rate or `n_steps`)
   and change one thing.
5. **History beats the curve.** If two steps in the same direction did not improve Sharpe, change
   direction even if the curve still shows the same symptom.
6. **Behaviour checks.** No trades at all, or holding with a positive reward for long, means the
   reward is wrong or exploration is too low, not that the policy is good. Report it as a possible
   reward bug instead of tuning around it.

## What counts as better

Sharpe alone is easy to fool: one trial scored a high Sharpe while the account lost everything. The
comparison weighs Sharpe 0.40, Sortino 0.30, drawdown 0.20 (smaller is better) and win rate 0.10,
each as a change relative to the baseline, and a gain counts only above the noise floor and with a
positive Sharpe change.

## Division of labour with a sampler

You do single-variable, diagnosable steps and say why. Joint multi-dimensional search stays with a
sampler (for example Optuna) once you have narrowed where to look. You do not replace it.
