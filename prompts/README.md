# Role instruction excerpts

These are excerpts from the instructions three agents ran with, translated from the original
Chinese and shortened. Machine names, account names, work-item numbers and project-specific paths
are removed or generalised. The originals also carry operational detail (commands, file locations)
that only makes sense inside that workspace.

| File | Role | Why it is here |
|---|---|---|
| [`code-reviewer.md`](code-reviewer.md) | Code reviewer (tier A) | Tiering before reading, evidence before findings, round limits |
| [`research-reviewer.md`](research-reviewer.md) | Research reviewer (archived 2026-11) | Judges evidence, not ideas; the rule against fixing a failed gate until it passes |
| [`host-operator.md`](host-operator.md) | Host operator | The smallest useful agent: one job, fenced in by the harness |

Instructions are re-read on every turn of a run, so they are kept to rules used on every turn.
The reasons behind each rule live in separate reference files that are not loaded by default
(see [cost governance](../docs/cost-governance.md)).
