# Organisation: who does what

The research in [quant-research](https://github.com/always9650/quant-research) was run by one person
and a set of AI coding agents. This page describes the roles and the rules that decide which role
a piece of work belongs to.

The agents run on Multica, a third-party open-source
platform that provides work items (issues), agents bound to machines, and scheduled jobs.
Everything below is the organisation designed on top of it, not the platform.

## The human

One person. Decides what to research, approves hypothesis cards, sets the review rules and the
evidence standard, rules on disputes, and personally handles anything that needs production keys,
secrets or hardware. Delegates implementation to the agents.

## The agents

Fourteen agent identities over the project, plus the scheduled-job agent below, grouped by what they
are measured on. Five were archived in the 2026-11-22 downsizing (marked below); since then a research
item that meets its definition of done goes to the human, who reads it and closes it.

| Group | Role | Measured on | Must not |
|---|---|---|---|
| Research | Research executor (two identities: CPU machine, CUDA machine) | Runs the approved hypothesis to its pre-registered verdict, with records and report | Generate its own hypotheses; judge its own results |
| | Hypothesis lead (archived 2026-11) | Hypothesis cards with every required field, at most 10 a week | Run experiments; read the kill criteria of running campaigns |
| | Research reviewer (archived 2026-11) | Checks the evidence behind a verdict, not the idea | Implement; let a criterion change after the result |
| | Librarian | Lessons register, glossary, generated indexes, readability | Change research content |
| Engineering | Data platform (two identities: main model, and a cheaper off-peak model, archived 2026-11) | Market data arrives on time and within broker limits | Hold write or admin credentials (its own database access is read-only; schema changes reach production only through the host operator's one reviewed script, applied by the human); touch production schedules |
| | Model server, downstream client (archived 2026-11) | Serving models that passed forward testing to their consumers | Train or select models |
| | Live service: implementer and verifier | Implementer writes code and key-free tests; verifier only runs the acceptance items that need keys, with test keys, on the exact commit under review | Implementer holds no keys; verifier holds only test keys and never writes code |
| Review | Code reviewer (tier A) | Merge only what meets the tier's bar; merges and closes the work item itself | Implement the changes it reviews; review tier S, which it hands to the human |
| | Code reviewer B (tier B) | Mechanical correctness of documentation and research-record PRs | Review code; it hands A/S work back |
| Operations | Host operator (one, on the always-on Linux machine) | Runs whitelisted scripts on its machine and posts the output | Write code, decide, assign work |

A scheduled-job agent dispatches unassigned work once a day and runs a few safety-net scans.

## How a role is decided

**Separate agent when the work needs an adversary or must run in parallel; a role file when it is
the same worker at a different stage.** The research reviewer is a separate agent because an author
cannot review their own result. The hypothesis lead is separate so that it never sees the kill
criteria of the campaigns it feeds. Specialist research stances (microstructure, regime, portfolio)
are role files that the research executor loads from a label on the work item; a stance becomes an
agent only when its queue is deep enough to justify one.

## Rules that follow from the platform

- **One agent identity is bound to one machine.** When the same instructions must run on two
  machines (CPU and CUDA), they become two identities that share one instruction file. On pickup an
  agent checks that its host matches the work item and hands it to its sibling if not.
- **Names that are prefixes of each other are assigned by id.** The platform matches assignee names
  loosely, so `Reviewer` would also match `Reviewer-B`. All automated assignment goes through one
  script that resolves names to ids exactly.
- **Instructions hold only the rules used on every turn.** Instructions are re-read on every turn of
  a run, so their cost is length × turns. Long-tail detail and the history of why a rule exists live
  in separate reference files that an agent opens only when needed.
- **Keys stay with people and with one machine.** Implementers run without production write credentials or production keys.
  Acceptance checks that need keys go to a verifier identity that holds only test keys; anything that uses
  production keys is done by the human.

## Machines

Four machines and a NAS: two Apple Silicon Macs (research on CPU, and the human's console), a Linux
machine with a consumer GPU (CUDA research and most engineering agents), and a second Linux machine
for review and verification. Each machine runs the platform daemon with its own concurrency limit
(see [cost governance](cost-governance.md)).
