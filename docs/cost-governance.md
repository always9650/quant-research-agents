# Cost governance

All agents and the human shared one model subscription with a usage limit that resets every few
hours. Running out did not just cost money: every run that was cut off lost its unsaved work, and
every run restarted after the reset reloaded its whole context. The rules below keep the
organisation inside that limit. Each one was added after a measured incident
(see [incidents](incidents.md)).

## Why cost grows with the square of the turns

A run is a fresh session in a fresh working directory; nothing carries over from the previous run.
On every turn the whole context so far is sent again (mostly served from the prompt cache, but still
counted). If a run starts with context `C0` and grows by roughly `g` per turn, the tokens read over
`N` turns are about

```
N × C0  +  g × N² / 2
```

Measured on 2026-10-06 on the largest recent run on one machine (a code review run from Oct 2): 40 tool calls, context growing
from 55K to 190K tokens, 3.8M tokens read from cache in total (the platform's server-side usage).
Loading the work item and its comments on the first turn was about 1.4% of that.

These numbers were first published as 88 turns and 10.0M, read from the run's transcript. The
transcript writes one model response as several lines with the same usage, so summing lines inflated
both (88 against 40 tool calls, 10.0M against 3.8M); see [incidents](incidents.md). The conclusions below do not depend on the exact figures.

Three conclusions came out of that measurement:

1. **Re-loading a work item is cheap; repeating exploration is not.** The real loss when a run is cut
   off is the exploration it had not yet written down.
2. **Shrink what is paid on every turn.** Agent instructions are re-read on every turn, so their cost
   is length × turns. Instructions keep only the rules used on every turn; history and long-tail
   detail live in reference files that are opened when needed.
3. **Split long work.** Cutting one run into `k` runs divides the quadratic term by about `k`.

## The four controls

| Layer | Rule | Enforced by |
|---|---|---|
| **Ceiling** | Each machine's daemon runs at most a fixed number of agent runs at once, set per machine (2 to 4 when it was introduced in October; the main Linux machine was cut to 3 when the organisation was scaled down) | Platform daemon setting, one value per machine; the cut to 3 is a server-side limit on that machine |
| **Priority** | Quantitative research is `high` and starts immediately. Other work was `medium`/`low` and waited for the evening while the human was using the same subscription (paused later, when usage turned out to be well under the limit) | Every assignment goes through one script that reads the priority |
| **Batched release** | After a usage-limit reset, and whenever many dependencies close at once, at most 2 runs are started per 15-minute pass, highest priority first | [`patrol/quota_resume.py`](../patrol/quota_resume.py), [`patrol/blocked_resume.py`](../patrol/blocked_resume.py) |
| **Per-run budget** | One run stays within 40 tool turns and 5M cache-read tokens. At 70% it makes progress visible; over 100% it posts a hand-off, opens the rest as a staged sub-item and stops | [`hooks/run_budget.py`](../hooks/run_budget.py), a PostToolUse hook |

Long background jobs (training, scans) do not take a run slot. The ceiling only limits how fast
tokens are spent, not how much computing is done.

## Why the budget is a hook

The 40-turn rule was written into every agent's instructions on 2026-10-06. That same day one run
went 108 tool turns, 2.7 times the budget, because the check depended on the agent remembering to run
it. From the next day the budget is a PostToolUse hook: when a run crosses 70% or 100%, the harness
injects one line into the context. The hook only acts inside agent runs (it is gated on an
environment variable that the platform sets), so the human's own sessions are never interrupted.

Going over budget is not treated as failure. Splitting the remaining work into a staged sub-item is
the intended outcome; pushing on until the usage limit hits is what wastes the tokens.

## Choosing a model per kind of work

Model choice on the platform is per agent, not per work item. So routing work to a cheaper model
means creating another agent identity for that kind of work:

- **Code review** of tier A and S pull requests: the strongest model. Documentation and research-record
  pull requests (tier B): a mid-tier model, through a second reviewer identity
  (see [review tiers](review-tiers.md)).
- **Host operations** (running whitelisted scripts): the smallest model. The work is fixed by a
  whitelist, so there is nothing for a larger model to decide.
- **Pure code tasks** (refactors, tests, follow-ups) were routed for a time to a cheaper third-party
  model through a separate identity, behind an off-peak gate (see
  [security and infrastructure](security-and-infra.md#off-peak-model-gate)).
  That identity was paused when its credit ran low.

## Rules for the human

The human's comments wake agents too, and every wake-up reloads the whole conversation. On
2026-09-30, 31 runs were started by comments, 31% of that day's cache writes. The human's rules:

1. If an agent is running, wait for it to post a result, then comment once.
2. Collect points first and post them once, numbered.
3. Do not reply "OK" or "thanks": that starts a full run.
4. An idea that needs no answer goes into an idea item assigned to the human, not a comment.
5. A follow-up on the same work is a comment; independent new work is a new item with a clear
   description, which is cheaper than continuing a long thread.

## What is not claimed

There is no monthly cost curve. The evidence is a set of before-and-after comparisons around
specific incidents, listed in [incidents](incidents.md).
