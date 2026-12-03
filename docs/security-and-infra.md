# Security and infrastructure: design only

This page describes how secrets, remote access, work that needs production keys, model routing and backups were
designed. It deliberately contains no policies, configuration files, host lists or credential paths.
The two small programs that are safe to publish are in [`hooks/`](../hooks/) and [`patrol/`](../patrol/).

The starting assumption: **an agent will do whatever its tools allow, and its own account of what it
did can be wrong.** Instructions are not a security boundary. Everything that matters is enforced by
the harness, by the server, or by keeping the capability off the machine.

## Secrets: one store, rendered files, values never in a run

```mermaid
flowchart LR
    H[Human at an interactive terminal] -->|put values| S[(Self-hosted secrets manager)]
    S -->|each machine may read only its own path| A[Agent process on each machine]
    A -->|render, validate, atomic replace| F[Rendered env files, owner-only]
    F --> P[Production programs: .env is a link to the rendered file]
    F --> R[Agent runs: a helper links the rendered file into the task directory]
```

- **One source.** Every machine's environment files and forge tokens come from one self-hosted
  secrets manager. Editing a local `.env` does nothing: the next render overwrites it. A value is
  changed in the store, by the human.
- **Machine-scoped reads.** Each machine authenticates as itself and can read only its own subtree.
  If the store is down, the files already rendered stay in place, so the store is not a single point
  of failure for running jobs; a patrol check reports when it is sealed.
- **Agents link, they never read.** An agent that needs credentials runs a helper that links the
  rendered file into its task directory and reports only key names and set/empty, never values.
  Production-only files live in a subdirectory the helper cannot link, so an implementer identity
  cannot obtain them.
- **Steps that need the store's password run only in the human's interactive terminal.** The
  scripts refuse to run inside an agent run.

Why: in a leak test with random fake values, an agent told to print only counts wrote its own script
and printed part of one value, which then went into the run log on the server. Run output is stored server-side, so a value
that is ever printed is leaked.

## Remote access: short-lived certificates, and agents never use it

- Machines do not trust each other's long-lived SSH keys. The human requests a certificate signed by
  the secrets manager, valid for 30 minutes, from one console machine.
- **No agent and no automation uses SSH.** Work that has to run on a particular machine goes to an
  agent bound to that machine: every machine already runs the platform daemon, which pulls work
  rather than accepting connections.
- When the human wants their own local coding session to run something remotely, they open a
  time-limited grant, and the session borrows that channel for its duration only.

## The host operator and its fence

A host-operator agent exists so that "run this prepared script on that machine and post the output"
no longer needs the human. Because it sits on a machine with production credentials, it is fenced in
by a PreToolUse hook enforced by the harness: [`hooks/tool_allowlist.py`](../hooks/tool_allowlist.py).

- It may run only scripts from one whitelisted directory, with arguments limited to a safe character
  set; use a small set of work-tracker commands with their own flag lists; pull its checkout; and
  read files inside that checkout except `.env`.
- Any shell expansion, chaining, pipe, redirection or unquoted newline is denied.
- **It fails closed.** Unparsable input, an error in the guard, a missing guard file or a timeout all
  deny. A wrongful denial costs one retry; a wrongful allow on a production machine costs much more.
- The hook is installed only for that agent (through its own launch settings), not machine-wide.
- Scripts are added to the whitelist through a reviewed commit. A read-only database query script
  takes named queries only, never raw SQL.

## Production keys: tier S

Changes that need production keys or account permissions are tier S (see
[review tiers](review-tiers.md)), as is any change to the code that acts with those keys.

- **The human reviews and merges them.** An agent reviewer that finds tier S paths in a pull request
  stops and hands it back.
- **Production keys never enter an agent run.** The implementer has no keys. Acceptance checks that need
  keys run in a separate verifier identity on one machine with test keys, and that verifier
  only runs checks; it never writes code. Its results count as a pre-run reference, not as review
  evidence: the human reruns the evidence personally.
- **Production keys are borrowed, not stored.** For work that needs them the human opens a time-limited lease that
  puts the key into one new shell only; when the lease is revoked server-side, the key exists nowhere
  else, including in the human's coding session.

## Off-peak model gate

One identity ran pure code tasks on a cheaper third-party model whose price halves outside the
provider's weekday peak hours. Delaying assignments was not enough: most of that identity's runs were
started by stage barriers and other system notifications, which arrive as comments, not by assignment. The only place that stops every wake-up path is
the daemon itself, so a scheduled script decides on every pass:

| Situation | Action |
|---|---|
| Peak, daemon running, no run in progress | Stop the daemon and leave a marker |
| Peak, daemon running, a run in progress | Wait; never cut a run off midway |
| Peak, run list unavailable | Do nothing: better to pay full price than kill a run |
| Off-peak, daemon stopped by the gate (marker present) | Start it and clear the marker |
| Off-peak, daemon stopped without a marker | Do nothing: a person stopped it |
| Peak, daemon stopped by the gate, a queued run with high priority | Start it (urgent work bypasses the gate) |

Queued runs simply wait while the daemon is stopped, and the patrol treats them as waiting, not stuck.
The bypass row was added after urgent work waited 90–145 minutes in peak hours.

## Backup freshness

Network backups of the machines once stopped for 10 days without anyone noticing. A discovery service
on the storage server had died; the backups failed silently; the only visible signal was a quota
warning that had always been on.

The check that followed asks one question: **when was each backup destination last written?** It
reads the modification time of the backup bundle's data directory through the storage server's API
(one query covers every machine, no remote shell needed), compares epoch seconds (the server's shell
time zone was inconsistent), picks the newest bundle when a rebuild left an old one behind, and treats
a missing bundle as a failure too. Past a threshold it opens one deduplicated item for the human.

The design point is the same as the patrol's: the failure itself was ordinary; **the absence of any
path from the failure to a person** was the real problem.
