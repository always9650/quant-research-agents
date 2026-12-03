# Review statistics

How much the review loop caught, how often it had to go round again, and what it cost on the
reviewer side. Every number below is computed from the two files in [`data/`](data/), which were
exported from the work tracker and the git forge; nothing is estimated. Where the data cannot answer
a question the table says **no data**.

## How the data was produced

- One row in [`data/review_rounds.csv`](data/review_rounds.csv) is one review work item (one round).
  One row in [`data/review_prs.csv`](data/review_prs.csv) is one pull request.
- The export script reads each review item's report (the reviewer always ends with a severity table
  and a verdict, see [review tiers](review-tiers.md)), its token usage as recorded by the platform,
  and the pull request it points to. It lives in the private workspace because it reads the private
  tracker; its output is what is published here.
- De-identified: work items and pull requests are renumbered (`R0001`, `P0001`), repositories are
  replaced by what they are for (`research`, `data-gateway`, `ledger`, `live-service`, `agents`, `ops`,
  `client`), and no titles, descriptions or comments are included.
- Parsing is pattern-based. 896 of 907 review items yielded a report; the rest are duplicates,
  hand-offs or runs that stopped early, and are counted separately rather than dropped.

## What the numbers say (figures as of 2026-12-02)

- **Most pull requests pass in one round, and one in five rounds blocks merge.** 72% of pull
  requests were approved in the first round (441 of the 616 with at least one reviewed round; 3 of
  them have no verdict line in their first round); 22% of code-review rounds found at least one critical
  or high finding. The mean is 1.45 reviewed rounds per pull request and the worst case was 7.
- **Tier B is cheap and rarely blocks.** The cheaper reviewer used about a quarter of the cache
  reads of the main reviewer per item (median 0.45M vs 1.55M) and found critical or high problems in
  5% of its rounds. That is the trade the [tier B decision](review-tiers.md#why-the-tiers-look-like-this) made.
- **Routing mistakes were rare.** Reviewer B handed 2 pull requests back because they touched code;
  the main reviewer refused 2 because they touched tier S paths and sent them to the human.
- **Low findings dominate and do not block.** 1,010 low findings in tier A rounds, against 235
  high. Since low findings stopped blocking merge, they go to the daily sweep.

## What it does not show

- **Misses.** A bug found after merge is not linked back to the review round that let it through,
  so the miss rate is **no data** here. The misses that are known come from the blind external
  reviews and are listed in the evaluation write-up.
- **Full round cost.** Only the reviewer's tokens are attached to a review item; the implementer's
  fix run is not, so the cost of a full round is **no data**.
- **Finding quality.** Nobody graded findings after the fact, so false positives are **no data**.

## Column reference

`review_rounds.csv`: `round_id`, `pr_id`, `repo_kind`, `date` (UTC day the item was opened),
`review_seq` (order among the pull request's review items), `reviewer` (`A` = code reviewer, `B` =
code reviewer B), `outcome` (`reviewed`, `duplicate`, `rerouted_to_a`, `to_human`, `no_report`),
`stated_tier` (the tier the reviewer wrote at the top of the report; reviewers only started writing
it on 2026-09-29, when the tiers were introduced), `verdict`, `critical` / `high` / `medium` / `low` (counts from the report's table),
`runs`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` (platform usage
for the item; cost in money is not recorded because the agents ran on a flat subscription).

`review_prs.csv`: `pr_id`, `repo_kind`, `first_seen`, `review_items`, `reviewed_rounds`,
`first_verdict`, `last_verdict`, `rerouted_b_to_a`, `to_human` (items that sent it to the human,
including the human's own tier S review items), `label_tier` (highest tier it was handled as, S if a
human reviewed it), `merged` (from the forge; empty when the pull request could not be looked up).

## Generated tables

### Volume and outcome

| Measure | Value |
|---|---|
| Review items | 907 |
| … by the code reviewer / code reviewer B | 790 / 117 |
| … with a parsed review report | 896 (99%) |
| … duplicates closed without review | 3 |
| … handed from reviewer B to the code reviewer (not tier B) | 2 |
| … refused by the code reviewer and sent to the human (tier S) | 2 |
| Human tier S review items (outside the counts above) | 90 |
| … no parseable report | 4 |
| Pull requests with at least one reviewed round | 616 |
| Reviewed rounds per pull request (mean / median / max) | 1.45 / 1 / 7 |
| Approved in the first round | 441 (72%) |

### Verdicts

| Verdict | Rounds |
|---|---|
| Approve | 651 |
| Warning | 233 |
| (counts only, no verdict line) | 8 |
| Block | 4 |

Rounds whose verdict disagrees with their own severity counts (Warning with no critical, high or medium): 3. They are kept as reported.

### Findings per severity

| Reviewer | Rounds with counts | Critical | High | Medium | Low | Rounds with critical/high |
|---|---|---|---|---|---|---|
| code reviewer (tiers A/S) | 779 | 4 | 235 | 217 | 1010 | 173 (22%) |
| code reviewer B (tier B) | 110 | 0 | 6 | 8 | 34 | 5 (5%) |

### Cost per review item (tokens, reviewer side only)

| Reviewer | Review items with usage | Median cache read | Mean cache read | Median output |
|---|---|---|---|---|
| code reviewer | 786 | 1.55M | 1.89M | 12.8k |
| code reviewer B | 116 | 0.45M | 0.48M | 3.3k |

Implementer fix runs are not linked to review items in the tracker data, so the full cost of a
round (reviewer plus implementer) is **no data** here.

### Not measurable from this data

- **Errors found after merge.** The tracker does not link a later fix back to the review that
  missed it, so this is **no data**. Known cases are listed by hand in the evaluation write-up.
- **Findings that were wrong.** Reviewers' findings are not graded after the fact: **no data**.

