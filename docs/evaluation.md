# Evaluation

How this repository and its companion `quant-research` were checked from the outside, what that
found, and what the internal review data says about the review loop itself. There are three
measurements, each with its own limits:

1. **Blind external review** of the published repositories, repeated until it passes (below).
2. **Review statistics** from two months of internal reviews (2026-09-23 to 11-21): [review-stats.md](review-stats.md).
3. **Review-tier classifier** evaluated on 588 real pull requests: [tiers/README.md](../tiers/README.md).

## 1. Blind external review

### Method

The internal reviewers know the organisation's rules and history. A hiring interviewer does not.
To see the repository the way a first-time reader does, each round runs a fresh AI agent that gets
**only** a fixed prompt and the path of a local copy of the published repository: no background, no
tracker, no previous rounds.

- **The published copy.** The repositories are developed on a private forge. Each round exports a
  public copy from the private main branch (history rewritten to remove internal names, hosts and
  work item numbers), checks it against a list of forbidden strings, and reviews only that copy. If
  the check finds anything, the round stops and the export rules are fixed first.
- **One prompt, word for word, every round.** Changing the prompt would change the score. The prompt
  is in Chinese; in English it says:

  > You are reviewing a local copy of a public GitHub repository at `<path>` (read only; do not
  > modify files, do not use the network). Play two roles and score each independently.
  > Role 1: a technical interviewer hiring an AI agent application engineer. You have 10 minutes:
  > read the README first, then pick the 3–5 places you think best show ability and look closely.
  > Role 2: an automated AI code review tool. Check structure, dependency management, tests, CI,
  > code quality, whether documentation matches the code, and any sign of leaked secrets or
  > personal data.
  > For each role give: (1) a score from 1 to 10 and a one-sentence conclusion; (2) the top 3
  > strengths with file paths; (3) every problem, graded fatal / important / minor, each with a path
  > and a concrete fix; (4) which abilities the repository convinces you the author has, and what
  > evidence is missing. Finally list the commands you actually ran and their results. You may run
  > the repository's tests and `--help`, but install nothing outside it and do not use the network.

- **Two roles, scored separately.** The interviewer judges what a reader can conclude about the
  author in ten minutes; the review tool judges the engineering. A repository can score well on
  one and badly on the other.
- **Severity.** *Fatal* means the repository's central claim is undermined (for example, a bug that
  makes a documented feature silently do nothing). *Important* weakens a claim. *Minor* is polish.
- **Triage after each round.** Every finding goes one of three ways, decided by the owner and
  written down with the reason: a change to the repository (made through the normal pull request
  and code review), a change to the export rules, or not adopted (for example, a request to publish
  something that was deliberately left private, or a change judged not worth its cost).
- **End condition.** Both roles at 8 or above with no fatal finding. Relaxing the condition is the
  owner's decision, not the reviewer's or the agent's. After r8 the condition is not met: the
  interviewer role is at 6.5 for `quant-research` and 7.5 for this repository.

### Scores

| Round | quant-research: interviewer / review tool | this repository: interviewer / review tool |
|---|---|---|
| r1 | 6 / 5, **1 fatal** | — (did not exist yet) |
| r2 | 7.5 / 6.5 | 7 / 8 |
| r3 | 7 / 6.5, **1 fatal** | 7 / 8 |
| r4 | 6 / 7 | 7 / 6.5, **1 fatal** |
| r5 | 6.5 / 7 | 7 / 6.5, **1 fatal** |
| r6 | 7 / 6.5 | 7.5 / 8 |
| r7 | 6.5 / 6, **1 fatal** | 7.5 / 8 |
| r8 | 6.5 / 7 | 7.5 / 8.5 |

- **r1 fatal:** the `quant-research` README described an agent organisation, but there was no agent
  code anywhere to verify it. This repository is the answer to that finding.
- **r3 fatal:** see the second bug below. The score went down from r2 to r3 because the reviewer
  looked deeper at code that had just changed, not because the repository got worse.
- **The interviewer stayed at 7 for this repository through r5**, and the reason given every time
  was the same: the repository showed governance and tooling for agents, not an LLM application (an
  agent loop, structured model output, checks on it). After r5 the owner decided to add the
  hyperparameter agent as code ([`hpo/`](../hpo/)): its comparison rule as it ran and its protocol with four rules adapted,
  and the loop rewritten so that the protocol's rules are checks on the model's reply. The rewrite is
  labelled as one; the original agent was a coding agent reading the protocol.
- **r7 still asked for real execution evidence.** After r7 one run of the loop with a real LLM was
  added ([`docs/data/hpo-claude-code-run.json`](data/hpo-claude-code-run.json)). It went through
  Claude Code on a Claude subscription, not the API; the two paths differ in what the model is sent,
  how output is structured and what is billed ([`hpo/README.md`](../hpo/README.md)). It runs on the
  simulated trainer, so it shows the model reading the curves and following the protocol, not results.
- **r8, after that run:** the interviewer stayed at 7.5 and asked for what the run does not show:
  the loop against random search and Optuna on the same trial budget, and more runs on a real model,
  including one where a proposal is refused and retried.

### Real bugs it found

Each of these had already passed internal code review.

| Found | What | Why review missed it | Fix |
|---|---|---|---|
| r2, this repository | The run-budget hook counted transcript **lines**, not model responses. One transcript had 249 lines carrying usage for 130 responses, because a response with several content blocks is written as several lines with the same usage. Figures published from it (88 turns, 10.0M cache reads for one run) were inflated; the platform's own records say 40 tool calls and 3.8M. | The reviewer checked the arithmetic, not the file format the arithmetic ran on. | Count each response id once; corrected figures and an incident row in [incidents.md](incidents.md). |
| r3, quant-research | **Retraining silently dropped the tuned hyperparameters.** Tuning saved parameters under bare names (`learning_rate`); the configuration loader only read `section__field` names (`ppo__learning_rate`), so retraining ran on defaults. The per-seed value went to the wrong section too, so every seed was 42. The configuration object also had a read hook but no write hook, so assignments created shadow attributes. | The pull request's test used a fake model and never checked that parameters reached it. | Bare names resolve to their owning section (unknown or ambiguous names are an error), writes mirror reads, and a round-trip regression test was added (12 of its 14 cases fail on the old version). The changelog lists the past outputs that were affected. |
| r2 → r3 → internal review, this repository | **The tool allow-list could be made to read secret files through search globs.** r2: a content search over a directory with no glob could reach `.env`. r3: a negated glob (`!*.sh`, "everything except") selected everything else, and only `.env` was protected. The internal review of the r3 fixes then found that a literal glob naming the file (`id_rsa`, `server.pem`) still passed. | Each fix closed the reported case; the next reviewer tried the next spelling. | Configurable deny list applied to paths and globs in both directions; the tests list every bypass found so far. |
| r4, this repository | **The deny list was case-sensitive.** On a case-insensitive file system (the macOS default) reading `.ENV` opens `.env`, and `ID_RSA` opens `id_rsa`; the guard compared names case-sensitively and let both through, including as search globs. | Every earlier review and every test ran its bypass attempts in lower case; nobody asked which file system the guard would run on. | Names and patterns are compared case-folded (over-blocking `.ENV` on Linux is the cheaper mistake), with regression tests for upper-case spellings. |
| r5, this repository | **Character-class globs spelled denied names past the guard** (fourth bypass of the same kind). `[.]e[n]v.s*` selected `.env.staging` and `s*.pe[m]` selected `server.pem`: the guard tested globs against fixed sample names and a `.env` substring, and neither sees `.env` inside `[.]e[n]v`. | Each earlier fix reasoned about glob syntax and closed the spelling it was shown; a deny list over a pattern language has no last spelling. | Stopped reasoning about syntax. Globs must have one allowed shape (letters, digits, `-`, `_`, `*`, `**` directories and a literal extension; no `[ ] { } ?`), and the guard lists the files under its root that a glob would select and refuses if any is denied (including symbolic links to denied files). Both bypasses are regression tests. |
| r5, this repository | **De-identification missed git history and could be reversed.** The review data set had been de-identified in a later commit, so two earlier commits still held the original changed paths of the live-service pull requests; and the replacement names were unsalted hash prefixes, which a dictionary of likely file names reversed (five of five tried). | Review looked at the final files. Nobody checked the history of a file that had been rewritten, or asked whether a hash of a guessable name hides it. | Paths are numbered in order of first appearance (the same name always gets the same number, so repeats stay visible, and nothing can be reversed); the export rewrites every historical version of the data set to the final one and fails if any version in the published history differs. |
| r7, this repository | **The review-tier rule failed open in the live-service repository.** Every path that was not on the S or B list was A, so a moved directory or a new module that acted with production keys would be reviewed by an agent and merged without the human; the evaluation already showed 54 of 70 S changes classified A, and the documentation treated that as a limit of path rules rather than as the wrong default. | Review checked that the rule matched the written table; nobody asked which way it should fail. | Unlisted live-service paths are S; only tests and `.gitignore` are A (CI workflows deploy what runs). S misses 54 → 1 of 70, at the cost of 49 extra human reviews ([tiers/README.md](../tiers/README.md)). |
| r8, this repository | **The fail-closed live-service rule still let two directories through.** Anything under `docs/` or `stages/` was B whatever its type, so a Python module or a YAML file read at run time there would skip the human. | The r7 fix changed the default; nobody re-read the B list under the new default. | Only Markdown (and config yaml or md) is B; any other file under `docs/` or `stages/` is S. The evaluation numbers do not change: every such path in the data set is Markdown. |

The internal review of the r3 fixes also caught three bugs in the fixes themselves: a timeout that
killed the shell but not its child process (so a hung job still hung the guard), quoted secret values
containing spaces that were not redacted, and an escalation clock carried over from a previous
blocked period. All three were reproduced by running the code, and fixed before merge.

### Limits

- **The reviewer could not run everything.** It works offline and installs nothing, so for
  `quant-research` it could not install the machine-learning stack and ran only the tests that need
  no third-party packages. Its comments on that repository's test coverage are from reading, not
  running.
- **The reviewer is also a language model**, from the same family as the agents that wrote the
  code. Shared blind spots are likely, and a human interviewer may weigh things differently.
- **Scores are noisy.** One reviewer, one sample per round. A half-point change is not a signal; the
  findings are.
- **The loop optimises for this prompt.** Fixing what one reviewer asks for can over-fit to that
  reviewer. Findings that would only please the prompt (for example, publishing private material
  to "show more") are not adopted.

## 2. Review statistics

[review-stats.md](review-stats.md) has the numbers, from 907 review items and 616 pull requests over
two months, with the de-identified data in [`data/`](data/). In short: 72% of pull requests passed
in the first round, 22% of code-review rounds found a critical or high problem, and the cheaper tier
B reviewer cost about a quarter as much per item. What that data cannot show is the miss rate: a bug
found after merge is not linked back to the review that let it through. The table of real bugs above
is the only measurement of misses, and every entry in it was a miss by internal review.

## 3. Review-tier classifier

[tiers/README.md](../tiers/README.md) evaluates a deterministic path classifier against the tier
each of 588 pull requests was actually reviewed at. It agrees on A versus B for 516 of 518. Most
tier S changes were recognised from the diff, not the path, so a version that sent
unlisted paths to A found only 16 of 70. After the r7 review the live-service rule fails closed (unlisted
paths are S): it misses 1 of 70 and sends 49 tier A pull requests to the human as well. The harness
takes any classifier with the same interface, so a classifier that reads the diff can be compared
on the same data.
