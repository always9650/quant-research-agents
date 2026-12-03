# quant-research-agents

The AI agent organisation that ran [quant-research](https://github.com/always9650/quant-research):
who does what, how work is reviewed, how cost is kept under a fixed budget, and the small
scripts that enforce those rules.

`quant-research` holds the research: 104 campaigns with their records, reports and verdicts. The
69 confirmatory ones set their pass/fail criteria in a design file before the run (for 53 of them
git shows the criteria committed before the first reading); exploratory ones are not pre-registered. This repository holds the system around it. Since September 2026 that
research has been implemented by AI coding agents, reviewed by other agents, and ruled on by one human.

**Ten minutes?** Three commands from the repository root (`uv sync` first), and what each shows:

```bash
uv run python -m hpo.loop --replies examples/hpo_replies.json --trials 8   # LLM hyperparameter agent, offline
uv run python -m tiers.eval                                                 # review-tier classifier, 588 real PRs
uv run pytest tests/hooks/test_tool_allowlist.py -q                         # a guard that fails closed
```

1. **The model proposes, code decides.** Each proposal is checked against the protocol before
   anything trains; the demo prints the one it refused and the reason that went back to the model.
   One run with a real LLM (Claude), on the simulated trainer, is recorded in
   [`docs/data/hpo-claude-code-run.json`](docs/data/hpo-claude-code-run.json) and replayed by a test.
   It went through Claude Code on a Claude subscription, not the API; the differences are in
   [`hpo/README.md`](hpo/README.md).
2. **The classifier reports where it fails.** While unlisted paths defaulted to A, the rules missed
   54 of 70 changes that needed a human; the rule for the service that holds production keys now fails closed (1 of 70 missed, at the
   cost of 49 extra human reviews).
3. **Every bypass of the guard found in review is a regression test.** The guard is
   [`hooks/tool_allowlist.py`](hooks/tool_allowlist.py); the bypasses and their fixes are listed in
   [`docs/evaluation.md`](docs/evaluation.md).

How the pieces connect: [`docs/forge-integration.md`](docs/forge-integration.md).

## What this is, and what it is not

- The agents run on **Multica**, a third-party open-source platform that provides work items,
  agents bound to machines, and scheduled jobs. **The platform is not mine.** What is documented
  here is the organisation designed on top of it: roles, review tiers, hand-off and wake-up rules,
  budgets, failure escalation and secret handling.
- The scripts are rewritten from the ones that ran in production so that they run on their own:
  settings come from arguments or environment variables, and calls to the platform go through one
  thin interface with a fake implementation for tests.
- Infrastructure (secrets, remote access, storage, backups) is described as design only. No
  policies, host lists or credential paths are published.

## Contents

| Path | What | Status |
|---|---|---|
| [`docs/forge-integration.md`](docs/forge-integration.md) | How tracker, forge, webhooks and permissions connect so work moves without a person pushing it | ready |
| [`docs/organization.md`](docs/organization.md) | Roles, what each is measured on and must not do, how a role is decided | ready |
| [`docs/review-tiers.md`](docs/review-tiers.md) | Tiers A / B / C / S, merge conditions, and the incidents that shaped them | ready |
| [`docs/handoff-and-wakeup.md`](docs/handoff-and-wakeup.md) | The work item as the only state; who wakes whom; staged sub-items | ready |
| [`docs/cost-governance.md`](docs/cost-governance.md) | Concurrency limits, priority, batched release, per-run budget | ready |
| [`docs/review-excerpts.md`](docs/review-excerpts.md) | Three blocking review findings on this repository, with the fix and the re-review | ready |
| [`docs/llm-hyperparameter-agent.md`](docs/llm-hyperparameter-agent.md) | Case study: the LLM agent loop that mapped where Optuna should search next, the reward bugs found on the way, and how its learning rates compare with the earlier Optuna range | ready |
| [`docs/evaluation.md`](docs/evaluation.md) | How the published repositories were checked from outside (blind review loop, scores, real bugs found, limits) | ready |
| [`docs/review-stats.md`](docs/review-stats.md) | What two months of internal review (2026-09-23 to 11-21) caught and cost, from de-identified data in `docs/data/` | ready |
| [`docs/incidents.md`](docs/incidents.md) | Incident → rule, with before and after | ready |
| [`docs/security-and-infra.md`](docs/security-and-infra.md) | Secrets, short-lived access, changes that need production keys, off-peak model routing, backup checks | ready |
| [`prompts/`](prompts/) | Excerpts from the role instructions | ready |
| [`hooks/`](hooks/) | Per-run budget hook (PostToolUse), tool allow-list guard (PreToolUse) | ready |
| [`patrol/`](patrol/) | LLM-free patrol: batched resume after usage limits, wake on dependency, credential failure escalation, failing-cron escalation | ready |
| [`tiers/`](tiers/) | Review-tier classifier from changed paths, and an evaluation harness against 588 real pull requests | ready |
| [`hpo/`](hpo/) | The LLM hyperparameter agent as code: its protocol, the ported comparison rule, the protocol's rules as checks on the model's structured reply, the agent loop, a Claude adapter and an offline demo | ready |

## Hooks

Both hooks are single files with no dependencies beyond the standard library, so they run with any
Python 3.13 from the repository root (`python -m`, as below, or `uv run python -m`); the project is
not packaged, so every command here runs from the root. Each module docstring explains why the rule
exists and what it allows.

```bash
# Per-run budget: silent below 70%, one reminder per band after that
python -m hooks.run_budget settings-json --script /path/to/run_budget.py   # settings block
python -m hooks.run_budget report --transcript ~/.claude/projects/<dir>/<session>.jsonl

# Tool allow-list for a host-operator agent (fails closed)
TOOL_ALLOWLIST_ROOT=~/ops-repo python -m hooks.tool_allowlist check 'bash ~/ops-repo/scripts/ops/disk.sh'
python -m hooks.tool_allowlist settings-json --script /path/to/tool_allowlist.py
```

## Running the patrol

Each patrol script reads the work tracker through one interface (`patrol/tracker.py`), reports by
default and acts only with `--apply`. Tests use an in-memory fake, so none of them needs the platform.

```bash
export TRACKER_CLI=<platform CLI>               # required; there is no fallback
uv run python -m patrol.quota_resume            # restart work stopped by a usage limit, after reset
uv run python -m patrol.blocked_resume --apply  # wake items whose declared dependencies closed
uv run python -m patrol.auth_escalate           # park credential failures behind one escalation
uv run python -m patrol.cron_guard --job ingest --shell 'run-ingest'   # acts by default; see --dry-run
```

Settings: `TRACKER_CLI` or `--cli` (the platform CLI; **required**: without it the scripts exit
before any call, so a dry run never reads a real tracker by accident. Only `cron_guard` and the tool
allow-list fall back to the conventional name `multica`), `PATROL_ASSIGNEE` (the **id** of the person who receives escalations; required with
`--apply` when escalation is on, no default; ids rather than names because the platform matches
names loosely), `PATROL_HOST`, `CRON_GUARD_STATE` and `--timeout` (cron guard only). The tool
allow-list also reads `TOOL_ALLOWLIST_DENY`, a comma-separated list of files it never reads
(default `.env*,.git/config,*.pem,*.key,.netrc,id_*,.pgpass,.npmrc,.pypirc,*credential*,*secret*,*.p12,*.pfx,*.jks,*.kdbx,.aws/*,.ssh/*`).

### Example

[`examples/blocked_resume_demo.py`](examples/blocked_resume_demo.py) runs one pass against the
in-memory tracker: one item's dependency has closed, one is still waiting, and one never declared
what it waits for. Output of `uv run python -m examples.blocked_resume_demo`:

```
unblock      T-10         high    T-1 satisfied
waiting      T-11         high    waiting on T-2
undeclared   T-12         high    no readable blocked_on / not_before
3 checked, 3 listed

writes:
   ('meta_delete', 'id-10', 'blocked_on')
   ('status', 'id-10', 'todo')
   ('comment', 'id-10', '[wake] patrol: T-1 satisfied. Cleared blocked_on and set todo. Check the premise still holds before continuing; if still blocked, declare again and set blocked.')
   ('rerun', 'id-10')
   ('meta_set', 'id-10', 'blocked_woken', 'T-1')
   ('meta_set', 'id-12', 'blocked_since', '2026-01-05T12:00:00+00:00')
```

Only the item whose declared dependency closed is woken. The undeclared one is left for a person:
a blocked item with no declaration is usually waiting for something a rerun cannot fix. Its
`blocked_since` is recorded so that the escalation clock does not restart on every edit.

## Who did what

- **The human** designed the organisation: roles, what each may read and must not do, the review
  tiers and their merge conditions, the hand-off and wake-up rules, the cost limits, and the
  evidence standard for research. The human also rules on disputes and handles production
  keys, secrets and hardware. Rules the owner decided (each one's origin, the incident behind it and the
  ruling are kept in the private decision log; the agents implemented them):
  - the LLM hyperparameter loop and its protocol: one variable per step, every trial recorded with
    a diagnosis, the division of labour with Optuna ([case study](docs/llm-hyperparameter-agent.md),
    [code](hpo/))
  - the research organisation: who proposes, who runs, who judges; hypothesis cards run only after
    the owner approves them; a failed gate is not re-run to make it pass
  - review tiers by path with the highest tier winning, pure Markdown as tier B, low findings not
    blocking merge, leftover findings collected into one daily sweep
  - changes that need production keys or account permissions (tier S) reviewed by the human with
    evidence the human runs personally; approval tables that the service treats as approved count
    as tier S; the list of known issues in that service can only be changed by the human
  - exactly one wake-up path per hand-off, which is why human reviews are not staged sub-items
  - concurrency ceilings, priority and batched release after usage limits
  - which steps only a person may do: passwords, secret values, privileged commands, hardware,
    account settings, anything that uses production keys
  - the blind external review of these repositories and what they may publish
- **What the owner judged, and why** (three of the decisions above, in the owner's words):
  - *The LLM loop narrows; it does not replace the sampler.* The starting point was hardware and
    time: on the machines available, an Optuna trial could only train a twentieth of a full run, and
    the trial count still had to be cut from 100 to 50. So the agent reads the curves and moves one
    variable at a time to find where to look, so that Optuna can then search a narrower region. In
    this project only the first half happened: the range it mapped became Optuna's default, but no
    study was run on it, because the research had concluded the model has no edge. The learning rate
    the research used after the reward fixes (3e-4, the library default) is thirty times the top of
    the earlier narrowed Optuna range; that range was set before the reward fixes, on an older network
    and environment, so the gap shows the later setup ran outside it, not that it was wrong when set.
  - *Rules a model must not break go into the harness, not the prompt.* In a leak test with fake
    values, an agent told to print only the number of secrets printed part of one. Since then such rules are hooks that run before every
    tool call, and the same idea is why `hpo/` checks each proposal in code before training. When
    the read guard was bypassed a fourth time by the same kind of glob trick, the decision was to
    stop patching syntax and switch to an allow-list plus listing the files a glob would select.
  - *Review effort goes where errors are likely.* Pure documentation goes to a cheaper reviewer and
    low findings do not block merge; the data in `docs/review-stats.md` shows tier B costing about a
    quarter as much per item, and `tiers/` shows that a path rule may raise a tier but must never be
    trusted to clear a change as "not tier S".
- **The agents** implemented and reviewed under those rules. The public history of this repository
  is a single commit. During development the owner's local Claude Code sessions, committing as
  `Ai-agent`, rewrote the scripts here from the versions that ran in production, after the decisions
  above had been made; the code reviewer agent (`Ai-reviewer`) reviewed and merged them and sent most
  back with requested changes at least once. Three of those findings are in
  [`docs/review-excerpts.md`](docs/review-excerpts.md); the pull requests themselves live on a
  self-hosted forge and are not part of the public history.
- How well that review worked is measured, with its limits, in [`docs/evaluation.md`](docs/evaluation.md):
  the review loop's own statistics, the bugs that got past it and were found later by an outside
  review, and how a path-based tier rule compares with the tiers reviewers actually chose.
- The incident table in [`docs/incidents.md`](docs/incidents.md) includes a mistake found while
  preparing this repository: the budget hook counted transcript lines instead of model responses,
  and figures published from it were inflated.

## Evidence elsewhere

- The `quant-research` git history: commits by `Ai-agent` (research agents) and `Ai-reviewer`
  (the code reviewer, which also performs the merges). Separate agent author names were introduced
  in mid-2026. Earlier commits, commits from the owner's own interactive sessions, and from
  2026-11-17 the research agent's commits on one machine that had been the owner's workstation (it
  kept the owner's git identity) carry the owner's name, so author counts understate the agents'
  share.
- Closure files in `quant-research`, such as `autoresearch/well_carry2/closure.md`, record the review
  chain of a research result.

## Development

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest --cov=hooks --cov=patrol --cov=tiers --cov=hpo
```

## License

Code is MIT ([`LICENSE`](LICENSE)); documentation is CC BY 4.0 ([`LICENSE-docs`](LICENSE-docs)).

## 中文摘要

`quant-research-agents` 記錄跑 [quant-research](https://github.com/always9650/quant-research) 的 AI agent 組織：
角色與分工、依路徑分級的審核（A 程式、B 文件與研究紀錄、C 狀態、S 需要正式金鑰或帳戶權限的變更由人審）、交棒與喚醒規則、
成本與併發治理，以及執行這些規則的小程式（run 預算 hook、工具白名單、無 LLM 巡檢）。
agent 平台是第三方開源的 Multica，這裡呈現的是在其上設計的組織與規則；基礎設施只寫設計，不公開設定。
評估（`docs/evaluation.md`）：公開版每輪交給不知背景的 AI 盲審、兩個角色各自評分，目標是都達 8 分；到 r8 為止面試官角色最高 7.5，還沒達到；
內部審核兩個月的統計（`docs/review-stats.md`：907 張審核、首輪通過 72%）；
依路徑判級的分類器對 588 個真實 PR 的評估（`tiers/`：A 與 B 之間只混淆 2/518，另有 49 個 A 被保守升為 S；S 級只靠路徑時只抓到 16/70，因此持有正式金鑰的服務（live-service）改成未列名的路徑一律判 S，漏判降到 1/70、多送 49 個 A 級 PR 給人審）。
起點是 LLM 調參迴圈（`docs/llm-hyperparameter-agent.md`，程式版在 `hpo/`）：它不取代 Optuna，而是先讀訓練曲線、一次改一個變數並寫下診斷，把範圍縮小，再交給 Optuna 搜。這個專案只做到前半段：縮小後的範圍寫進了 Optuna 的預設值，但研究已判定模型沒有 edge，所以沒有再跑 study。過程中抓出三個 reward bug。修正 reward 之後研究採用的 learning rate 3e-4（函式庫預設值），是舊 Optuna 縮小後搜尋上限（1e-5）的 30 倍；那個範圍是在 reward 修正之前、用舊的網路與環境定的，所以這只表示後來的設定跑在範圍外，不表示當初定錯。Optuna 第一版搜過 1e-5～1e-3（含 3e-4），同一天依「先前 tune 結果」縮到 1e-6～1e-5，之後的 study 都在縮小後的範圍裡。`hpo/` 用真的 LLM（Claude）在模擬 trainer 上跑過一次（紀錄 `docs/data/hpo-claude-code-run.json`），走的是 Claude Code 與 Claude 訂閱，不是 API；兩條路徑的差異見 `hpo/README.md`。
組織規則（審核分級、需要正式金鑰的變更由人審、單一喚醒路徑、只有人能做的步驟等）由作者裁決、agent 實作，見 Who did what。
