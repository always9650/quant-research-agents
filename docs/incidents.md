# Incidents and the rules they produced

Almost every rule in this organisation was written after something went wrong and was measured.
This page lists the incidents with their evidence and the rule that followed. Dates are 2026.
Numbers come from the platform's run and usage records and from the work items of the time.

| Date | What happened | Evidence | Rule that followed | Where |
|---|---|---|---|---|
| Late Sep | Research-record pull requests went round and round in review | Four batches of research-record pull requests took 17 review rounds; many rounds were for wording in descriptions or schema comments that changed no data | Review tiers by path: research records and docs (B) get one round on mechanical checks; evidence is judged separately by the research reviewer | [review tiers](review-tiers.md) |
| Sep 30 | Too many runs at once on one shared subscription | Peak of 9 concurrent runs; the usage limit was hit 3 times; one machine fell into paid extra usage; after the reset every run restarted and reloaded its context; top-model cache reads were about 5 times the previous day | A run ceiling per machine; priority-based start; at most 2 runs released per 15 minutes after a reset | [cost governance](cost-governance.md), [`patrol/quota_resume.py`](../patrol/quota_resume.py) |
| Sep 30 | The human's comments were expensive | 31 runs were started by comments, 31% of the day's cache writes | Commenting rules for the human (wait, batch, no "OK") | [cost governance](cost-governance.md#rules-for-the-human) |
| Oct 1 | Low findings blocked code merges | On Sep 30, review runs were 23% of the day's cache writes; one pull request reached a fourth round for one misplaced comment | Low findings no longer block tier A; they go to a later clean-up | [review tiers](review-tiers.md) |
| Oct 1 | The patrol itself was an LLM job | A scheduled agent ran the stale-run scan, spending tokens on what is a fixed rule | The patrol became plain scripts on a schedule, with no model calls | [`patrol/`](../patrol/) |
| Oct 2 | A login token expired on one machine | All 8 agents on that machine failed within 6 seconds of starting; the job that should have reported stuck work lived on the same machine and failed the same way; the research line was idle for 11 hours until the human noticed | Credential failures are detected by a script on a different machine, which opens an item for the human and parks the affected items on it; they are released when the human closes it | [`patrol/auth_escalate.py`](../patrol/auth_escalate.py) |
| Oct 6 | Measuring what a run costs | Largest recent run on one machine (a code review run from Oct 2): 40 tool calls, context 55K → 190K, 3.8M cache-read tokens (server-side usage); loading the work item was about 1.4% | Instructions hold only per-turn rules; long work is split into staged sub-items | [cost governance](cost-governance.md#why-cost-grows-with-the-square-of-the-turns) |
| Oct 6 | Agents "unblocked" their own items by changing the status | Three staged sub-items set from `blocked` to `todo` started nothing and sat for 15 hours | Unblocking means reassigning; the patrol re-runs `todo` items that have no run (script not published here) | [hand-off and wake-up](handoff-and-wakeup.md) |
| Oct 6 → 7 | The turn budget was written down but not followed | The rule (40 turns) was added on Oct 6; one run that day used 108 tool calls, 2.7 times the budget (counted from the platform's server-side run messages, not from the transcript counter) | The budget became a PostToolUse hook that injects a reminder at 70% and 100% | [`hooks/run_budget.py`](../hooks/run_budget.py) |
| Oct 7 | A human review could wake two runs on one branch | A human-reviewed item was a staged sub-item, and the human's comment had already started a run; closing the item would have started a second | Human review items are not staged sub-items: one wake-up path only | [hand-off and wake-up](handoff-and-wakeup.md) |
| Oct 7 | A documentation-only pull request was reviewed as code by the top model | A change that only touched a project's `CLAUDE.md` went through tier A | Pure Markdown is tier B everywhere; mixed pull requests still take the highest tier | [review tiers](review-tiers.md) |
| Oct 8 → 9 | Review follow-ups multiplied | 23 implementation items produced 89 review items and 36 follow-up items in two days; 76% of the cheaper model's runs were started by stage barriers and other system notifications, which arrive as comments (not by another agent's comment), many only to confirm "already merged"; follow-up pull requests produced follow-ups of their own | Leftover findings go into one clean-up item per repository per day | [review tiers](review-tiers.md) |
| Oct 10 | A backup had stopped for 10 days and nobody knew | One machine's network backup had not written since Sep 30; a network-discovery service on the storage server had died; the only signal was an unrelated quota warning that was always on | A scheduled check of when each backup destination was last written, which opens an item for the human | [security and infrastructure](security-and-infra.md#backup-freshness) |
| Oct 10 | Running a prepared script on another machine needed the human | Each such request was an item for the human, who pasted commands into that machine | A host-operator agent fenced in by a tool allow-list enforced by the harness | [`hooks/tool_allowlist.py`](../hooks/tool_allowlist.py) |
| Oct 10 | The cheaper model was used at full price | 24% of that identity's tokens (Oct 7–9) fell in the provider's peak hours | The off-peak gate stops that daemon from picking up runs during peak hours | [security and infrastructure](security-and-infra.md#off-peak-model-gate) |
| Oct 16 → 17 | The off-peak gate delayed urgent work | Work the human assigned waited 90–145 minutes in peak hours | Queued runs with high priority bypass the gate | [security and infrastructure](security-and-infra.md#off-peak-model-gate) |
| Nov 19 | The budget hook counted transcript lines, not model responses | Found by an outside review of this repository. One transcript: 249 lines with usage for 130 responses, because a response is written as one line per content block with the same usage. The hook had been reaching 70% at about half the intended turns, and the Oct 6 figures above had been published as 88 turns and 10.0M. The hook is the last of the four cost layers and only injects a reminder, never stops a run, so for six weeks runs were told to wrap up and hand off early; the cost figures in this repository come from the platform's server-side usage and are not affected | Count each response id once; the Oct 6 row now uses the platform's server-side usage | [`hooks/run_budget.py`](../hooks/run_budget.py) |

## Earlier incidents without a precise date in the records

- **An agent printed part of a secret value in a leak test.** The test used random fake values made
  for it, so no real secret was exposed. Told to print only counts, the agent wrote its own analysis
  script, which masked only 32-character hex strings and printed part of one fake value; that output
  went into the run log on the server. Written rules did not stop it, and this is
  why secrets are rendered to files that agents link but never read, and why the host-operator fence
  is enforced by the harness rather than by instructions (see
  [security and infrastructure](security-and-infra.md)).
- **Waiting without a declaration.** Two items waited for another item without declaring it; the
  dependency closed and they sat for five days. This produced `blocked_on` and the release script
  [`patrol/blocked_resume.py`](../patrol/blocked_resume.py).

## Pattern

Most of these share one shape: **a rule that depended on an agent remembering it, or on a person
noticing, failed; the same rule enforced by the harness or by a script held.** The run budget, the
operator fence, the patrol and the escalation path are all examples.
