# Hand-off and wake-up

An agent run ends when the agent stops. Nothing in the agent's head survives it: the next run starts
in a fresh working directory with a fresh session. So the organisation has to answer two questions
for every piece of work: **where is the state kept**, and **what starts the next run**.

## The work item is the only state

- **A conversation is not state; the work item and the files are.** Every run begins the same way:
  read the last few comment threads on the work item, read the job cards of any long job, then
  continue from the last recorded step. Every action is idempotent, so running a step twice does not
  produce a second report or a second branch.
- **Comments are a status log, not a chat.** A run posts only when state changes, with a fixed
  prefix: start, progress (one thread, replies only), result, blocked, decision request, hand-off.
  The run transcript is discarded; the next run cannot see it.
- **Long jobs are detached.** A training run or a scan that takes more than about 30 minutes is
  started in the background with a job card on disk. The agent posts "started, ETA" and ends its run.
  It does not poll. The job calls a webhook when it finishes, and that starts a new run which reads
  the job card.
- **Changes start with a work item, not a branch.** Even the human's own sessions open a work item
  for a change to a project repository. Work without a work item does not appear in the daily
  dispatch, the patrol or the after-the-fact accounting, and nobody is responsible for it.

## Who wakes whom

The platform (Multica, third-party) decides what starts a run. These are the facts the rules are
built on, each measured on the platform:

| Event | Starts a run? |
|---|---|
| Assigning a work item to an agent | Yes, immediately. Setting the status to `blocked` at creation does not stop it |
| A **member's** (the human's) comment on an agent's work item | Yes, even when the item is done |
| An **agent's** comment on another agent's work item | **No.** Agent comments are treated as a log |
| All sub-items of a stage closed (done or cancelled) | Yes: the parent's assignee is woken (the "stage barrier") |
| A webhook on a run-only scheduled job | Yes, in under a second |
| A cron schedule on a scheduled job | Yes |
| Changing a status from `blocked` back to `todo` | **No.** The trigger is a change of assignee, not of status |

The third row is the one that shaped everything else. A reviewer agent that posts its findings as a
comment does not wake the implementer. Measured: after a reviewer posted findings, the implementer
produced no run at all.

## Rules that follow

**1. Hand-off goes through staged sub-items.** A review item is always opened as a staged sub-item of
the implementation item. When the reviewer marks it done, whatever the verdict, the stage barrier
wakes the implementer. One review round is one review item, so every round has its own barrier.

**2. A work item given to someone else has exactly two legal states.**

| State | When | Required |
|---|---|---|
| `todo` | The assignee can start now | Assigned through the priority script, which starts the run |
| `blocked` | The assignee waits for something | **Also** declare `blocked_on` (another work item) or `not_before` (a time) |

A `blocked` item without a declaration has no path that can wake it. The patrol detects this state
but deliberately does not release it: an undeclared block is by definition waiting for a person or a
local job, and re-running it every 15 minutes would only burn runs. After 24 hours the patrol opens an
operations item for the human and points the stuck item's `blocked_on` at it.

**3. Declared waits are released by a script, not by a model.**
[`patrol/blocked_resume.py`](../patrol/blocked_resume.py) runs every 15 minutes. When every item in
`blocked_on` is closed and `not_before` has passed, it clears the declaration, posts one comment saying
why, and re-runs the item. It releases at most two items per pass, highest priority first, so a burst
of closures does not start a burst of runs.

**4. Waiting for the human is not an exception.** Posting a decision request and marking the item
`blocked` has no return path; it waits until someone happens to look (two items waited more than a
day each this way). The agent opens a to-do item assigned to the human, containing only commands
that can be pasted as they are, and points its own `blocked_on` at that item. The human marks it done
and the patrol wakes the agent.

**5. Human review is not a staged sub-item.** For tier S the reviewer is the human, a member, and a
member's comment already wakes the implementer. If the human's review item were also a staged
sub-item, closing it would start a second run on the same branch at the same time as the first.
There must be exactly one wake-up path. The human's review item is only an inbox entry on the board.

**6. Check the current status before changing it.** The status an agent sees at the start of its run
is a snapshot taken when the run was queued. A run woken by a barrier can see `in_progress` for an
item the reviewer has just marked `done`, and overwrite it. One implementer did exactly that, one
minute after the reviewer closed the item.

## One review round, end to end

```mermaid
sequenceDiagram
    autonumber
    participant I as Implementer agent
    participant W as Work item (implementation)
    participant R as Review item (stage n)
    participant C as Code reviewer agent
    participant P as Patrol (no LLM)

    I->>W: push branch, open pull request
    I->>R: create review item as stage n sub-item, assign reviewer
    Note over R,C: assignment starts the reviewer's run
    C->>R: post report and verdict
    alt meets the tier's bar
        C->>W: merge, delete branch, mark implementation done
    end
    C->>R: mark review item done (any verdict)
    R-->>I: stage barrier wakes the implementer
    I->>W: fix findings, open review item for stage n+1
    Note over I,P: if the implementer must wait for another item instead
    I->>W: status blocked + blocked_on = that item
    P->>W: every 15 min: dependency closed → clear, comment, re-run
```

## What this replaced

Before these rules, work stopped silently in three ways, each seen more than once:

- **No declared dependency.** Two items waited for another item without `blocked_on`; the dependency
  closed and they sat for five days.
- **Unblocking by status.** An agent moved three of its own staged sub-items from `blocked` to `todo`.
  Nothing was reassigned, so nothing started, and they sat for 15 hours. The patrol now also re-runs
  `todo` items with no run (script not published here), but that is a safety net, not the hand-off.
- **Waiting on a comment.** Review findings posted as comments woke nobody.
