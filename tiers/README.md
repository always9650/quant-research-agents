# Review-tier classifier and its evaluation

Which review a pull request gets depends on the paths it changes (see
[review tiers](../docs/review-tiers.md)). The reviewers apply that table by hand. This package writes
the table down as code (`classify.py`), and measures it against what the reviewers actually did
(`eval.py`) on 588 real pull requests.

```bash
uv run python -m tiers.classify --repo-kind live-service actions/handler.py docs/runbook.md   # → S
uv run python -m tiers.eval --show 5
```

## Result (rule classifier, bundled dataset; figures as of 2026-12-02)

```
classifier rules: 588 pull requests
  accuracy   536/588 = 91.2%
  S missed   1/70
  under      2   (classified lower than reviewed: weaker review than needed)
  over       50   (classified higher: costs review time only)
  confusion (rows = label, columns = predicted)
              C     B     A     S
       B      0   118     1     0
       A      0     1   349    49
       S      0     0     1    69
```

- **A versus B is a path question, and the rule gets it right.** Among the pull requests labelled
  A or B, the rule never confuses the two except twice: a Markdown-only change a reviewer graded A,
  and a change to the two licence files a reviewer graded B (the rule says A because they are not
  Markdown; the reviewer's call is the more sensible one).
- **S is not a path question, so the live-service rule fails closed.** The written policy for
  tier S has two parts: a list of directories (the code that acts with production keys, two
  signed-off settings files) and "any change that needs production keys or account permissions".
  A path rule can only implement the first part. An earlier version
  sent every other path to A and found 16 of the 70 pull requests the human reviewed; the other 54
  changed the key store, frozen run parameters, the run loop, the adapters to outside services and
  similar files outside those directories (described from the original pull requests; the dataset replaces
  those names with numbers). A reviewer recognised them from the diff.
  `python -m tiers.eval --profile fail-open` runs that earlier rule on the same dataset and prints
  the 54.
  The rule now does the opposite in the live-service repository: only paths that cannot change what
  the service does (tests, `.gitignore`) are A, and **anything not on a list is S**.
  It misses 1 of 70 (a change to a test file only, which the human chose to review) and sends 49
  pull requests labelled A to the human as well (`over`: deployment, CI, the app, the run loop,
  tools). That is the trade: an extra human review costs time, a missed S change is merged
  without the human.
- **Config yaml that is not frozen is B, as in the real system.** A config file is a per-case
  parameter draft; it becomes binding when it is frozen, and only frozen files (any path under
  `config/` containing `freeze` or `froz`, in any case) are S. The one pull request in the dataset
  that changed only a non-frozen config yaml (P0641) was reviewed as B. Paths that are absolute or
  contain `..` are S in every profile: git never reports one.
- **What that means for routing.** A path rule may raise a pull request's tier, but it must never be
  the thing that clears a change as "not S". In the organisation that is how it worked: an agent
  reviewer that saw code acting with production keys refused to review and sent the change to the human (see
  `docs/review-stats.md`).

**These are in-sample numbers.** The fail-closed rule was written after reading the 54 misses on
this same dataset, and no later pull requests were held out, so 1/70 is not an estimate for the
next pull request. What keeps the rule from being fitted to these 588 is how the lists are chosen:
the A list by what a path can do, not by which files were missed; adding the 54 missed files to the
S list instead would raise the score here and say nothing about the next one.

## How the dataset was built

`data/tier_dataset.jsonl`: one line per pull request, `{"id", "repo_kind", "paths", "label"}`.

- **Pull requests**: every pull request that had a review work item, or a human tier S review item,
  opened from 2026-10-07 on. That is the day pure Markdown became tier B everywhere; earlier labels
  follow a different rule and are left out.
- **Paths**: the pull request's final list of changed files from the forge API, de-identified:
  - in every repository, internal names (the organisation's repository, package and host names,
    work item numbers, and the outside services it used) are replaced by generic words,
    dated directories by `DATED`, and file names under a secrets-rendering directory by numbers.
    Names of public services that appear in file names (for example a public forum or a quote
    site) are left as they are;
  - in the `live-service` repository, which is not published, top-level directory names that
    describe what the service does are replaced by generic words (`actions/`, `limits/`,
    `guards/`, `app/`, `facts/`, `live/`, `config/`; the rule also has `supervision/`, which no
    path in the dataset uses), with the rule renamed to match, and every
    directory and file name below the top level is replaced by a number (`runtime/f0042.py`),
    except the names the rule needs (`config/manual/manual.settings.yaml`, `approved_table.yaml`). The same name always gets
    the same number, so repeated files are still visible; everything after the first dot is kept
    (`f0041.v2.freeze.yaml`), which is how the rule still sees frozen run parameters.
  - **Why numbers, not hashes.** An earlier version used the first six hex digits of an unsalted
    SHA-1 of each name. An outside review showed that this hides nothing: hashing a short list of
    likely file names reversed all five names it tried. Numbers assigned in order of first
    appearance carry no information about the name, only about which entries are the same file.
    What this protects is the names; the top-level directory, the extension, how many files a pull
    request touched and which ones recur are still visible, on purpose, because the tier rule and
    any comparison need them.
  - The published file was converted from the hashed version one to one (each distinct hash became
    one number, in order of first appearance), not rebuilt: one source repository has since been
    closed, so a rebuild would drop its pull requests. `python -m tiers.eval` prints the same output
    before and after the conversion.
- **Label**: S if the human reviewed it as S or a reviewer refused it as S; otherwise the highest tier a
  reviewer wrote at the top of a report for it (`級別：A` / `B` in the original reports). A tier B
  reviewer handing a pull request to the code reviewer counts as A.
- **Checks**: a pull request must have been opened before its first review item (guards against a
  wrong number after a repository was moved and its numbering restarted; no pull request failed it).
  The pull requests referenced in review reports from 2026-10-07 on, less 14 that could not be
  looked up, 10 with no tier written in any report and 1 with no changed files, leave 588. This is
  a different selection from the 616 pull requests in `docs/review-stats.md`, which covers both
  months.

## Limits

- **The label is what was done, not what was right.** Reviewers can misjudge a tier; the label then
  carries the mistake. Disagreements are worth reading one by one (`--show`), not only counting.
- **The final file list hides history.** A pull request that touched an S path in its first round and
  dropped it later is labelled from all of its rounds but classified from its last file list.
- **One organisation, about two months, mostly one repository for S.** All 70 S labels come from
  the one repository that held production keys.
- **Paths only, and numbered for the live service.** The dataset has no diffs, and its file names are
  replaced by numbers, so a classifier that reads names or code (for example a language model) cannot be
  compared on S without a richer, non-public dataset.

## Plugging in another classifier

`eval.evaluate` takes anything with a `name` and `classify(example) -> Decision`:

```python
from tiers.classify import Decision, Example
from tiers.eval import evaluate, load, render


class AlwaysA:
    name = "always-A"

    def classify(self, example: Example) -> Decision:
        return Decision("A", ("baseline",))


print(render(evaluate(AlwaysA(), load())))
```
