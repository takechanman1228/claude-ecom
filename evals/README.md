# Eval suite

Seven prompts that check whether the plugin answers store questions correctly,
run with `claude plugin eval`. The prompts name only a file and a question, so
the same suite runs against any version of the plugin and against a no-plugin
baseline.

Each run starts real model sessions and is billed to your account.

## Cases

| Case | Prompt | Passes when |
|---|---|---|
| `last-month` | "How was last month?" on a 90-day export | November 2026 revenue (24,242.50) and orders (355) are right; no report file |
| `repeat-90d` | Repeat purchase, asked in Japanese, same file | Rate is 61.7% (208 of 337), answer is in Japanese and flags the short window |
| `cohort-immature` | First-year LTV for November buyers on a 90-day export | States why observed value is unavailable and labels buyers as first observed |
| `yoy-insufficient` | "What was our growth over the last year?" on 401 flat days | No +914% growth claim; says the prior year is not fully in the data |
| `concept-aov` | "What is AOV and how is it calculated?", no data | Correct formula; no shell command is run |
| `revenue-drop` | "Why did revenue drop in the last 30 days?" | Blames fewer new-customer orders, AOV flat; other causes are labelled hypotheses |
| `monthly-review` | Monthly business review, asked in Japanese, two years of line items | `REVIEW.md` in Japanese with summary, action plan and data scope; figures match; no assumed currency |

Each case is a directory: `case.yaml` (metadata, scaffold script), `prompt.md`
(run settings and the prompt), `fixture.sh` (copies the CSV into the run's
empty workspace and prepares the engine), and `graders/*.md`. Graders are
`regex`, `tool_used` and `file_exists` where a deterministic check is
possible and `llm` rubrics otherwise; the rubrics quote the true numbers from
`fixtures/expected.json`. `skill-fired` graders are indicators and are not
scored in a with/without run.

## Fixtures

`fixtures/generate.py` writes the four CSVs and `fixtures/expected.json`. It
is seeded, so re-running it reproduces the same files:

    python evals/fixtures/generate.py            # needs pandas and numpy

Every file ends on 2026-12-05, so "last month" means November 2026 while the
suite is run in December 2026. To run it later, re-anchor with `--end
YYYY-MM-DD` and copy the new numbers from `expected.json` into the graders
that quote them.

## One-time setup

Inside a run, shell commands are sandboxed: no network, writes only to the
run's temporary home and workspace, and your real home directory is
unreadable. That has three consequences on a machine whose Python lives under
the home directory (miniconda, pyenv, uv's default):

1. The session's `python3` does not start, and neither does a virtual environment
   built on it. Put a system-wide Python 3.10+ first on `PATH`. The scaffold
   uses the first `python3` it finds to create the environment. On macOS the
   python.org build at `/usr/local/bin/python3` works. An interpreter placed under
   `/private/tmp` does not: the session can read it but may not execute it,
   and the engine fails with `bad interpreter: Operation not permitted`.

2. Older plugin installs (0.2.x) may leave a launcher from
   `~/.claude/plugins/cache/...` on `PATH`. The sandbox cannot read that
   directory. Drop those entries and any home-directory Python for the eval:

       EVAL_PATH="/usr/local/bin:$(echo "$PATH" | tr ':' '\n' | grep -v '/.claude/plugins/cache/\|miniconda\|pyenv' | paste -sd: -)"

   When the engine cannot start, the model computes the answer with its own
   scripts and the case can still pass, so a green run alone does not show
   that the engine was used. Run with `--keep-temp` and check that no
   `trace.jsonl` contains `bad interpreter`.

3. Each case's `fixture.sh` runs the plugin's launcher with
   `--bootstrap-only` before the session starts. The current launcher
   installs the libraries into the run's temporary home so the session
   can run the bundled engine offline. Use `--scaffold` to perform this setup
   outside the measured run.

Run the plugin from a directory outside your home as well, since the session
has to execute the launcher:

    PLUGIN=/private/tmp/claude-ecom-eval-src
    rsync -a --delete --exclude .git --exclude 'evals/results' ./ "$PLUGIN/"

## Running

    cd "$PLUGIN"
    PATH="$EVAL_PATH" claude plugin eval . \
      --trust-plugin --scaffold --allow-tools Bash Write Edit \
      --runs 1 -j 2 --no-publish \
      --output-dir /private/tmp/claude-ecom-eval-results/$(date +%Y%m%d-%H%M)

- Two arms run by default: with the plugin, and without it. The `Δ` column is
  what the plugin adds. `--ablation none` runs the plugin arm only.
- `--case last-month` or `--tag core` narrows the run. `monthly-review` is
  tagged `slow`.
- Sessions use your default model unless you pass `--model`, for example
  `--model claude-sonnet-5-5`. Use the same model for every run you intend to
  compare. `llm` graders use Haiku unless `--judge-model` says otherwise.
  `--max-cost-usd` sets a hard ceiling.
- `--runs 1` is a quick comparison. Use `--runs 3` before a release; answers
  vary between runs.
- Results land in `--output-dir` as `aggregate-result.json` (score, turns,
  duration and cost per run, grader verdicts with explanations) and
  `report.html`. Add `--keep-temp` to keep each run's `trace.jsonl` if you
  need tool-call counts. Without `--output-dir` they go to `evals/results/`,
  which is git-ignored.

To compare against an older release, check it out as a worktree outside your
home, copy this directory into it, and run the same command there:

    git worktree add --detach /private/tmp/claude-ecom-0.2.0 7ddf7ff
    rsync -a --delete --exclude results evals/ /private/tmp/claude-ecom-0.2.0/evals/
