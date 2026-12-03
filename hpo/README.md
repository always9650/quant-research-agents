# hpo: the LLM agent in the hyperparameter loop

Before there was an agent organisation there was one agent: a coding agent that read a written
protocol and tuned a PPO trading model (backtests only, no real orders) one diagnosed step at a
time, to narrow the search space for Optuna (it does not replace the sampler; in that project the Optuna study on the narrowed
space was never run). What it did and found is in [`docs/llm-hyperparameter-agent.md`](../docs/llm-hyperparameter-agent.md).
This directory is that agent's protocol and decision rules as code that runs on its own.

## What is here, and where it came from

| File | What | Origin |
|---|---|---|
| [`protocol.md`](protocol.md) | The protocol the agent read at the start of every session: search space, one variable per step, how to read the curves, when a region is saturated, when to stop | The research protocol and its PPO playbook, translated and de-identified; rules unchanged except four, listed at the top of the file |
| [`compare.py`](compare.py) | Noise-normalised comparison with the baseline (keep / noise / refine) | Ported from the tool the agent ran after every trial; same formula and thresholds (the special case for a campaign's first two trials is left out), reads metrics from JSON instead of TensorBoard |
| [`proposal.py`](proposal.py) | The model's reply as a JSON schema, and every protocol rule as a check on it | **New.** In the original the rules were prose the agent was asked to follow |
| [`loop.py`](loop.py) | Plan → check → train → compare → record → decide, with retries for refused proposals | **New.** In the original the loop was the coding agent itself, working through the protocol |
| [`model.py`](model.py) | `Model` interface; `RecordedModel` (replays replies); `AnthropicModel` (Messages API with structured output, prompt caching and refusal fallbacks) | **New** |
| [`claude_code.py`](claude_code.py) | `ClaudeCodeModel`: the same interface over the Claude Code CLI (`claude -p`), for running on a Claude subscription; differences below | **New** |
| [`trainer.py`](trainer.py) | `Trainer` interface and `SimulatedTrainer`, a small deterministic response surface | **New.** Stands in for hours of GPU training; it is not a model of the real problem |
| [`space.py`](space.py), [`trials.py`](trials.py) | Search space with regions and coupled pairs; the append-only trial table and the saturation rule | Values from the playbook; the table was a TSV the agent appended to |

So the comparison rule is what ran, and the protocol is what ran with four rules adapted (listed in
`protocol.md`). The loop around them is a rewrite: the
original agent was a general coding agent that read `protocol.md`, ran the project's training and
plotting commands, called the comparison tool and appended to a TSV. Writing the loop as code makes
the rules testable and moves the ones a model forgets (one variable, stay in range, do not return to
a saturated region) from the prompt into checks that run before any training starts.

In this rewrite each step is one structured call: the model gets the state and returns one proposal
(or a stop), and the program does everything else. The model has no tools; training, comparison
and bookkeeping are the loop's. The original was the agentic version: a coding agent with shell
access that ran those steps itself.

## Run it

```bash
uv run python -m hpo.loop --replies examples/hpo_replies.json --trials 8   # offline, recorded replies
uv run python -m hpo.compare --baseline base.json --candidate cand.json    # the comparison alone
uv run --extra llm python -m hpo.loop --trials 8 --transcript run.json   # Claude, simulated trainer; keeps prompts, replies, tokens
```

The recorded replies in [`examples/hpo_replies.json`](../examples/hpo_replies.json) are synthetic,
written to match the simulated trainer's numbers; they are not excerpts of real trial records. Output
of the first command:

```
start: learning_rate=1e-05, n_steps=8192, batch_size=1024, ent_coef=0.01, clip_range=0.2, gamma=0.99, gae_lambda=0.95, max_grad_norm=0.5, vf_coef=0.5
001  learning_rate=0.0003     sharpe=-1.000  crash   Test whether the learning rate is the bottleneck by moving one order of magnitude and a half up, to the library default 3e-4.
refused before 002: learning_rate=0.0001, clip_range=0.15 (change ['clip_range', 'learning_rate']: one parameter per step (or one declared coupled pair))
002  learning_rate=0.0001     sharpe=+1.164  keep    Back off to 1e-4, between the stable 1e-5 and the unstable 3e-4, changing only the learning rate.
003  vf_coef=0.75             sharpe=+1.263  noise   Raise the value-loss weight to see whether a better critic lifts the result (curve principle 2).
004  ent_coef=0.015           sharpe=+1.228  noise   Move the entropy coefficient a little above the no-trade boundary to test whether more exploration helps.
005  learning_rate=5e-05      sharpe=+1.123  refine  Check the low side of the learning-rate optimum, so the region is mapped in both directions.
stopped: model_stop; proposals refused before training: 1
final baseline (last keep): learning_rate=0.0001, n_steps=8192, batch_size=1024, ent_coef=0.01, clip_range=0.2, gamma=0.99, gae_lambda=0.95, max_grad_norm=0.5, vf_coef=0.5
```

Between trials 001 and 002 the model proposed changing the learning rate and the clip range
together (the `refused before 002` line). The check refused it ("one parameter per step") before any training, the reason went back
to the model, and the next reply changed the learning rate alone. Trial 003 raised Sharpe but stayed
inside the noise floor, so it did not become the baseline; that is the comparison tool deciding,
not the model.

The noise floor (`--noise-floor`, default 0.10) is an input. In the research it was the
baseline's seed-to-seed spread, measured by re-running the baseline with other seeds; this loop does
not re-run the baseline to estimate it, and the simulated trainer stands in for seed noise with a
fixed, deterministic jitter.

Without `--replies`, `AnthropicModel` uses `claude-opus-5-5` (override with
`HPO_MODEL`) and reads credentials the way the Anthropic SDK does. The system prompt (the protocol)
is the same at every step and is cached; the reply is constrained to the proposal schema by the API
and then checked against the rules here, because a schema cannot say "one parameter per step".

## Through Claude Code instead of the API

Every statement below gives its source: the CLI's own `claude --help` (Claude Code 2.1.319), the
Claude Code documentation at code.claude.com/docs/en/ (page named, quotes verbatim), or a
measurement from a probe call (stated as such).

`--backend claude-code` runs the same loop with [`claude_code.py`](claude_code.py): each model call
is one `claude -p` process. It exists so the loop could be run on a real model with a Claude
subscription, without an API account. It is not the production path, and the two differ:

| | `AnthropicModel` (`--backend api`, default) | `ClaudeCodeModel` (`--backend claude-code`) |
|---|---|---|
| **Call path** | Messages API through the `anthropic` SDK | Claude Code CLI in non-interactive mode, `claude -p --output-format json`, one new session per call (`--no-session-persistence`); help text |
| **Billing** | Per token on an API account | The logged-in Claude subscription. `total_cost_usd` is a "client-side estimate, not authoritative billing data" (Agent SDK cost-tracking page; the headless page: "can differ from your actual bill"), so it is stored as `api_equivalent_cost_usd`. With `-p`, an `ANTHROPIC_API_KEY` in the environment "is always used when present" (authentication page: "In non-interactive mode (`-p`), the key is always used when present"), so the adapter removes it from the child's environment. An `apiKeyHelper` in a settings file is not handled: under `--safe-mode` "Auth, model selection, built-in tools and plugins, and permissions work normally" (help text), so on a machine with one configured the calls may be billed to the API; check `claude auth status` first |
| **What the model is sent** | The protocol as the system prompt, the step as the user message, nothing else | `--system-prompt-file` replaces Claude Code's system prompt ("Load system prompt from a file, replacing the default prompt", CLI reference), but Claude Code still prefixes one sentence ("You are a Claude agent, built on Anthropic's Claude Agent SDK.") and adds an environment block (working directory, platform, OS, date) and account context in the conversation. The SDK page says environment details are delivered "in the conversation, not the system prompt"; the exact text is the model's own report in a probe call, so treat it as indicative. Probe measurement: a one-line system prompt and a one-line question, tools off and no schema, came to 968 prompt tokens. Token counts are therefore higher than the API path's for the same step; by how much on the API path was not measured (no API run exists, see below) |
| **Structured output** | `output_config.format` with the proposal schema: the API returns JSON of that shape | `--json-schema` with the same schema: Claude Code gives the model a `StructuredOutput` tool, and on a mismatch "the agent calls `StructuredOutput` again" (structured-outputs page); the documentation gives no number for the retry limit, and running out ends with `subtype: error_max_structured_output_retries`. Either way the reply then goes through `proposal.parse` and `check`, and a reply without `structured_output` is passed on as text and refused there |
| **Effort** | `output_config.effort = "high"` | `--effort high` (CLI reference). The result does not report the effort used. The adapter also drops `CLAUDE_EFFORT` and other variables a parent Claude Code session sets, so a session that starts the loop does not pass its own setting down |
| **Fallbacks** | Server-side fallbacks (`fallbacks="default"`) re-run a refused request on a fallback model | Not set. `--fallback-model` switches on overload or unavailability, and "Authentication, billing, rate-limit, request-size, and transport errors [...] never trigger a switch" (model-config page); a refusal in this path was not tested |
| **Prompt cache** | The system prompt is marked `cache_control: ephemeral` | Not controllable from the CLI; Claude Code caches on its own (probe calls reported 1-hour cache writes, `ephemeral_1h_input_tokens`) |
| **Tools and files** | No tools are defined | `--tools ""` disables all built-in tools (CLI reference); `--safe-mode` turns off CLAUDE.md, hooks, plugins, skills and MCP servers while keeping subscription login (`--bare` would skip them too, but "never reads OAuth credentials" and needs `ANTHROPIC_API_KEY` or an `apiKeyHelper` for the Anthropic API, headless page); `--strict-mcp-config` without a config loads no MCP server. Each call runs in a new empty temporary directory, and the system prompt file sits outside it. The prompt goes on standard input, so no text the model is shown is parsed as a command-line option |
| **Model id** | `response.model` | Taken from the reply's `modelUsage`, the model with the most output tokens (`model` in each call record); every model in `modelUsage` is kept (`models`), because Claude Code can make small calls on another model (a Haiku-class call appeared in probe calls) |

`AnthropicModel` itself has still never run against the API: it is covered by tests with a fake
client only. The run below is the only run of the loop on a real model, and it went through Claude
Code.

### One run on the simulated trainer

`uv run python -m hpo.loop --backend claude-code --trials 8 --transcript run.json` (Claude Code
2.1.319, model id from the replies: `claude-opus-5-5`, effort high). The transcript, with every
prompt, reply and token count, is [`docs/data/hpo-claude-code-run.json`](../docs/data/hpo-claude-code-run.json);
all numbers here are from it:

```
001  learning_rate=5e-05      sharpe=+1.123  keep
002  learning_rate=0.0001     sharpe=+1.164  noise
003  n_steps=16384            sharpe=+1.112  refine
004  clip_range=0.15          sharpe=+1.104  refine
005  gamma=0.995              sharpe=+1.103  refine
006  vf_coef=0.75             sharpe=+1.215  noise
007  ent_coef=0.02            sharpe=+1.127  noise
008  max_grad_norm=0.7        sharpe=+1.133  noise
stopped: budget; proposals refused before training: 0
usage: 8 calls; input 16, cache read 23033, cache write 34301, output 12879 tokens
api-equivalent cost (estimate, not charged to a subscription): $0.5367
```

Every reply arrived as structured output on the second turn (the `StructuredOutput` call), and none
broke a rule, so the refuse-and-retry path did not run here; it runs in the recorded demo above.
The diagnoses cite the numbers in their prompts: every number in the eight diagnoses is in that
call's prompt or the protocol, or is a change in Sharpe or drawdown between two trials in the table,
or a ratio of two learning rates ([`tests/hpo/test_run_record.py`](../tests/hpo/test_run_record.py),
which also replays the replies through the loop and gets the same prompts, trials and decisions).
That check is a filter, not a proof: the prompts hold many numbers, so a made-up two-decimal value
would pass by chance 17-28% of the time (2-6% for three decimals; the test's docstring has the method).
The reasons were not checked that way, because they also name the values being proposed; read by
hand, one stretches its source: trial 006 says earlier campaigns found policy learning suppressed at
`vf_coef` 1.0, where the protocol says only "too high". From trial 002 the model pointed out that the curve
summary repeated the same five values while it changed the learning rate, and suspected a broken
statistics feed. That is the simulated trainer, not a bug: its KL and clip fraction only move above
a learning rate of 1e-4, and its trade count is either 0 or 120 ([`trainer.py`](trainer.py)). When
entropy and explained variance did move (trials 006 and 007), the model withdrew the broken-feed
reading for those two statistics and kept flagging only the trade count.

## What this does not show

- **Results.** The simulated trainer has a known optimum, so the demo shows the loop's mechanics,
  not that the agent finds good configurations. The real campaigns' outcomes, including that the
  model never found an edge, are in the case study and in `quant-research`.
- **Reading plots.** The original agent also looked at a training-summary image; here the curves
  arrive as summary statistics, which the protocol already ranked first.
- **The debugging loop** that found the three reward bugs ran on a separate protocol and is
  described, not reproduced, in the case study.
