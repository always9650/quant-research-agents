# Forge integration: how work keeps moving without a person in the loop

The other pages describe the rules. This one describes the wiring that makes them run: a work
tracker with agents (Multica, third-party), a self-hosted git forge, webhooks, scheduled jobs and
permissions, connected so that a change goes from "assigned" to "merged" without anyone pushing it
along, and so that the human is called only for the steps that need a human.

Nothing here is a product of its own. It is configuration and a few small scripts on top of two
existing tools. The design work is in deciding who may do what, what starts the next step, and
what happens when a step is missed.

## The path of one change

```mermaid
sequenceDiagram
    autonumber
    participant H as Human
    participant T as Work tracker
    participant I as Implementer agent
    participant F as Forge
    participant P as PR patrol (scheduled agent)
    participant R as Reviewer agent
    H->>T: assign work item to implementer (assignment starts a run)
    T->>I: run
    I->>F: push feature branch, open pull request (identity: author)
    I->>T: open review item as a staged sub-item, assign reviewer by id
    F-->>P: webhook "pull request" (also every 12 h)
    P->>T: any open pull request without an open review item? open one, by tier
    T->>R: run
    R->>F: review: request changes / approve (identity: reviewer)
    R->>T: report on the review item, close it
    T-->>I: closing the staged sub-item wakes the implementer
    I->>F: fix on the same branch
    I->>T: new review item for the next round
    R->>F: approve, merge with the reviewed head commit, delete branch
    R->>T: close the implementation item (merged = done)
```

Every arrow that starts a run is one of three things: an assignment, the closing of a staged
sub-item, or a scheduled or webhook job. Agent comments never start a run (measured on the
platform), so a reviewer cannot wake an implementer by posting findings; it has to close the review
item. The reasons are in [hand-off and wake-up](handoff-and-wakeup.md).

## Identities and permissions

The forge sees tokens, not machines. Early on every agent shared one forge account, so "review by a
different agent" existed only in the tracker and in the prompts: at the forge, the author, the
reviewer and the merger were the same account. Splitting identities made the review a fact the
server enforces.

| Identity | Used by | Forge permission | Can do |
|---|---|---|---|
| Author | Implementer agents and the human's local sessions | write, not admin | Push branches, open pull requests, comment |
| Reviewer | The two code reviewer agents (tiers A and B) | write, not admin | Approve or request changes, merge |
| Owner | The human only, in the web interface | owner | Approve tier-S pull requests; change protection rules and webhooks |

Measured before the design was settled:

- The forge rejects a review of one's own pull request (HTTP 422). With one shared account, any
  "one approval required" rule would have blocked every merge in every repository for good.
  **So the order mattered: split identities, prove the reviewer can review the author's pull
  request, and only then turn on branch protection.**
- The agent token gets HTTP 403 on the branch-protection and webhook endpoints. Agents can read the
  rules but cannot change the gate they are judged by.
- The forge API client picks one of **two fixed token files** (author or reviewer) and accepts no
  path or URL override, so a changed environment variable cannot send a token to another host. On
  a machine without the reviewer token, a review fails loudly instead of quietly running as the
  author.
- Tier-S approvals use the human's own account and the review sessions do not hold that token. If
  an AI account sent that vote, the audit trail could not tell "an agent approved" from "a person
  approved".

## Branch protection

Per repository, on the main branch:

| Setting | Value | Why |
|---|---|---|
| Required approvals | 1 | No merge without a review by a different identity |
| Block merge on rejected reviews | on | A "request changes" verdict cannot be forgotten |
| Dismiss stale approvals | on | A new commit voids the approval; the reviewer merges with the exact head it reviewed |
| Block merge on outdated branch | off | Conflicts in a few shared files are resolved by the reviewer at merge time, not sent back |
| Push to main | the human only | Direct pushes are closed, with one escape hatch for a person |

Result, checkable in the public history of
[quant-research](https://github.com/always9650/quant-research): since October 2026 no commit
reaches `main` except through a merge, and almost all merges are by the reviewer identity.

## Webhooks and the safety net

Opening the review item is the implementer's job, and implementers forget. A scheduled agent, the
PR patrol, closes that gap:

- **What it does.** It lists open pull requests in every repository, decides the tier from the
  changed paths (highest tier wins), and opens a review item only where an open pull request has no
  open review item. Tier A goes to the code reviewer, tier B to the cheaper reviewer, tier S to the
  human. It never reviews, merges or comments; its only job is to make the pull request visible.
- **Triggers.** A forge webhook on pull-request events, and a 12-hour schedule. The webhook gives
  seconds of delay instead of hours; the schedule covers deliveries the webhook drops.
- **It ignores the payload.** Each trigger runs the same full scan, so a dropped, duplicated or
  unrelated event cannot make it wrong.
- **Only one event type.** The forge cannot subscribe to "opened" alone; "pull request" also brings
  edits and closes, which cost one empty scan each. Commit pushes, comments and reviews are not
  subscribed: each would start a run per commit or per finding.
- **The URL is the credential.** The tracker's generic webhook carries its token in the URL, so the
  URL is never pasted into a work item, a pull request or a chat.

Two incidents shaped it:

- **The webhook never fired for a month (Oct 7 → Nov 5, 2026).** The forge only calls hosts on an
  allow-list, and the tracker's internal address was not on it. Every delivery was refused, the
  trigger's "last fired" stayed empty, and the 12-hour schedule did all the work without anyone
  noticing. The fix was one setting; the rule is that a new webhook is not done until a test
  delivery shows up as a webhook-started run.
- **Duplicate review items (Nov 6, 2026).** The webhook arrived in the 3–9 seconds between an agent
  opening a pull request and opening its review item, so the patrol opened a second one. Pull
  requests younger than 30 minutes are now skipped; the patrol checks again right before creating.

## Models follow the tiers

The platform sets the model per agent, not per work item. So "use a cheaper model for documentation
review" can only be done by giving that work to a different agent. That is why tier B has its own
reviewer on a mid-tier model, while tier A stays on the strongest model, and why a reviewer that
finds a B-tier pull request touching code hands it back to the tier-A reviewer instead of reviewing
it. The routing decision is made by paths, before any model reads the diff.

## What the human still does

The point of the wiring is that the human is needed only where a person is required:

- approving tier-S pull requests in the web interface, after running the evidence personally;
- forge and branch-protection settings, webhooks, accounts and tokens (agents get 403 there);
- anything that needs a password, a hardware action or production keys.

When an agent reaches such a step it stops, opens a work item assigned to the human with commands
that can be pasted as they are, and declares that its own item waits for that one. When the human
closes it, the LLM-free patrol ([`patrol/blocked_resume.py`](../patrol/blocked_resume.py)) wakes the
agent again.

## This repository as an example

The pull requests that built this repository went through the same loop. In the first review round
of the hooks pull request, the reviewer found that unquoted brace expansion, for example
`get {1,--server-url=…}`, let a command smuggle a flag past the tool allow-list. The same gap
existed in the production guard. Both were fixed the same day.
