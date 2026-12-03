# Review tiers

Every change to a repository goes through a pull request and a review by a different agent.
How strict the review is depends on which paths the pull request touches. When a pull request
touches paths from several tiers, the highest tier applies.

| Tier | Paths | Reviewer | Merge when |
|---|---|---|---|
| **A** code | Platform code, configuration, tests, tools, scripts, data contracts (schemas), campaign tools | Code reviewer (strongest model) | No critical, high or medium findings. Each fix round is a new review |
| **B** records and docs | Research records (yaml, md) and any pure Markdown change | Code reviewer B (mid-tier model) | One round: mechanical checks pass and no critical or high findings |
| **C** status | No file changes: progress reports, verification results, decisions | — | No pull request; a comment on the work item |
| **S** keys and accounts | Changes that need production keys or account permissions, and the code that acts with them | The human | The human runs the evidence personally; keys never enter an agent run |

Findings are graded critical, high, medium or low. The verdict is Approve, Warning (high, or medium in tier A) or Block
(critical).

## How a review round works

1. The implementer opens a pull request and a review work item for that round. The review item is a
   **staged sub-item of the implementation item** (see [hand-off and wake-up](handoff-and-wakeup.md)).
2. The reviewer posts its report. Findings that block merge are fixed on the same branch, and the
   implementer opens a **new** review item for the next round. One round, one review item.
3. When the bar is met, the reviewer merges, deletes the branch and closes the implementation item.
   An implementation item is not done until its pull request is merged.
4. Findings that do not block merge are collected into one clean-up item per repository per day,
   which the owner works through the next night.

## Why the tiers look like this

The rules were tightened or relaxed in response to measured problems.

- **The tiers themselves** (September 2026). Four batches of research-record pull requests went
  through 17 review rounds in total, many of them for findings in pull-request descriptions or schema
  comments that did not change any data. Research content was judged by the research reviewer on the
  work item (by the human since that role was archived in 2026-11); the code reviewer only needs to guard mechanical correctness for these.
- **Low findings stopped blocking tier A** (October 2026). One pull request reached its fourth round
  for a single misplaced comment, and review runs were 23% of that day's cache writes. Every round
  costs one implementer run and one reviewer run, each reloading its context.
- **Tier B moved to a cheaper reviewer** (October 2026). Model choice on the platform is per
  agent, not per work item, so the only way to review documentation more cheaply was a second
  reviewer identity. A tier B reviewer that finds code in a pull request stops and hands it back.
- **Pure Markdown became tier B everywhere** (October 2026). Before that, a pull request that only
  edited a project's documentation was reviewed as code. Because mixed pull requests still take the
  highest tier, this cannot be used to slip code past tier A.
- **Leftover findings go to a daily sweep instead of one follow-up item each** (October 2026). In two
  days, 23 implementation items had produced 89 review items and 36 follow-up items, and follow-up
  pull requests generated follow-ups of their own.
- **Human review is not a staged sub-item.** The human is a member, and a member's comment already
  wakes the implementer. Making the human's review item a staged sub-item as well would wake a second
  run on the same branch. There must be exactly one wake-up path.
