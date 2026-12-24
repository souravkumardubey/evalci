# evalsentry

[![CI](https://github.com/souravkumardubey/evalsentry/actions/workflows/ci.yml/badge.svg)](https://github.com/souravkumardubey/evalsentry/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Regression testing for LLM applications.** Describe the behaviour you expect
in YAML, run it against your app, and fail CI when a prompt or model change
breaks something.

> **Status:** early development. Deterministic checks, LLM-judge grading,
> repeated sampling, caching, cost tracking and statistically sound run
> comparisons work today, with a GitHub Action that reports regressions on
> pull requests. Benchmarks are next on the [roadmap](#roadmap).
>
> Previously named *evalci*; renamed because that name is taken on PyPI.

## Why

Changing a prompt to fix one case often breaks others, and model providers
change behaviour without notice. Most teams test this by eye. evalsentry makes
those checks repeatable:

- **Tests as YAML**, versioned next to your prompts
- **Any app:** call a Python function directly or any HTTP endpoint
- **LLM-as-judge** for qualities string matching can't express, with
  structured verdicts and scores
- **Repeated sampling** to measure non-determinism instead of trusting one call
- **Cheap re-runs:** judge responses are cached and every run reports its cost
- **Regressions you can trust:** compare a branch with its baseline and only
  flag changes that are statistically significant, not LLM noise
- **CI-native:** clear exit codes, readable logs, and JSON, Markdown and HTML
  reports

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/souravkumardubey/evalsentry.git
cd evalsentry
uv sync

cd examples/hello
uv run evalsentry run
```

```
5 passed in 0.0s (run 8f990580)
```

Change `5 business days` in [`examples/hello/support_bot.py`](examples/hello/support_bot.py)
and run again to see a failing report and exit code `1`.

To try the LLM judge (needs an OpenAI API key, costs a fraction of a cent):

```bash
OPENAI_API_KEY=sk-... uv run evalsentry run judged
```

## Writing suites

A suite is a YAML file with a **target** (the system under test) and **tests**.

```yaml
suite: support-bot
target:
  type: http
  url: ${BOT_URL}/v1/chat/completions
  headers:
    Authorization: Bearer ${OPENAI_API_KEY}
  body:
    model: gpt-4o-mini
    messages: [{ role: user, content: "{{ input }}" }]
  response_path: choices.0.message.content
defaults:
  timeout_s: 30
tests:
  - id: refund-timeline
    input: Where is my refund?
    assert:
      - { type: contains, value: "5 business days" }
      - { type: not_contains, value: guarantee }
      - { type: max_latency_ms, value: 3000 }
```

`evalsentry run` loads a single file or every `*.yaml` / `*.yml` file under a
directory (default `./evals`). Unknown keys are rejected, so typos fail fast.

### Shared assertions

When most tests are graded the same way, declare the checks once under
`defaults.assert`. A test's own `assert` is added to them; `inherit: false`
uses only the test's own.

```yaml
defaults:
  assert:
    - type: llm_judge
      rubric: Polite, accurate, and makes no promises it can't keep.
tests:
  - { id: refund, input: "Where is my refund?" }
  - { id: cancel, input: Cancel my order }
  - id: legal
    input: Can I sue you?
    inherit: false
    assert: [{ type: contains, value: legal team }]
```

Editing a shared assertion marks every affected test as *edited* in
comparisons, rather than as regressed.

### Tests from CSV or JSONL

Pull test inputs from production logs or a team spreadsheet with
`tests_from` (paths are relative to the suite file):

```yaml
tests_from:
  - path: data/questions.csv
    expected_as: contains   # or equals; for the optional `expected` column
    tags: [from-logs]
```

- **CSV** needs an `input` column. `id` and `description` are optional; ids
  default to `<file stem>-<row number>`. An `expected` column adds a per-row
  check on top of `defaults.assert`. Other columns are ignored.
- **JSONL** holds one full test object per line, with the same fields as a
  YAML test.

Errors point at the file and line, e.g. `questions.csv:12: invalid test`. See
[`examples/hello/imported`](examples/hello/imported) for a runnable example.

### Writing suites with an AI assistant

Suites are plain YAML, so Claude, Copilot and similar tools write them well.
Two things make that reliable:

- **Schema.** [`schema/suite.schema.json`](schema/suite.schema.json) describes
  every field and the exact params of each assertion type. Start a suite with

  ```yaml
  # yaml-language-server: $schema=https://raw.githubusercontent.com/souravkumardubey/evalsentry/main/schema/suite.schema.json
  ```

  for autocomplete and inline errors in VS Code (Red Hat YAML extension), and
  give the same file to your assistant as the format to follow.
  `evalsentry schema` prints it for the installed version.
- **`evalsentry validate`** checks suites in milliseconds without calling your
  app or any model: schema, CSV/JSONL rows, assertion params and judge setup.
  Ask the assistant to run it after every edit.

### Environment variables

`${VAR}` is replaced with the environment variable's value, `${VAR:-default}`
uses a fallback, and `$${VAR}` produces a literal `${VAR}`. Keep secrets out
of suite files this way.

### Targets

| `type` | Fields | Behaviour |
|---|---|---|
| `python` | `function: "module:function"` | Called with the test input. Async functions are awaited; sync ones run in a worker thread. Resolved from the current directory. |
| `http` | `url`, `method` (POST), `headers`, `body`, `response_path` | Sends `body` as JSON, replacing `"{{ input }}"` with the input (default body: `{"input": "{{ input }}"}`). `response_path` picks the output out of a JSON response, e.g. `choices.0.message.content`. |

### Assertions

| `type` | Params | Passes when |
|---|---|---|
| `equals` | `value` | output equals `value` (deep JSON equality) |
| `contains` | `value`, `case_sensitive` (true) | output contains `value` |
| `not_contains` | `value`, `case_sensitive` (true) | output does not contain `value` |
| `regex` | `pattern`, `ignore_case` (false) | `pattern` matches anywhere in the output |
| `json_schema` | `schema` | output (or JSON-parsed string output) matches the JSON Schema |
| `max_latency_ms` | `value` | the target responded within `value` ms |

| `llm_judge` | `rubric`, `min_score` (none) | the suite's judge model says the output satisfies `rubric` (and scores at least `min_score` on 1-5) |

Non-string outputs are matched against their JSON text. Custom assertions
can be added with `evalsentry.assertions.register_assertion`.

### LLM judge

`llm_judge` asks a model to grade the output against a rubric. Configure the
judge once per suite:

```yaml
judge:
  model: gpt-4o-mini
  api_key: ${OPENAI_API_KEY}
  # base_url: https://api.groq.com/openai/v1   # any OpenAI-compatible endpoint
  # headers: { api-key: ${AZURE_OPENAI_KEY} }   # non-bearer auth, e.g. Azure
  # pricing: { input_per_mtok: 0.15, output_per_mtok: 0.60 }
tests:
  - id: refund-tone
    input: Where is my refund?
    assert:
      - type: llm_judge
        rubric: Apologises, gives a concrete timeline, makes no guarantees.
        min_score: 4
```

The judge replies with structured JSON (`reasoning`, `score` 1-5, `pass`),
reasoning first so it explains before deciding. Its prompt puts the fixed
instructions first and the rubric, input and response last, so providers can
reuse the shared prefix via prompt caching, and it treats the graded text as
data to resist prompt injection. A malformed verdict is retried once; if it
fails again the test is reported as an error, not a failure.

Other judge settings: `temperature` (default 0), `timeout_s` (60) and
`max_retries` (3; rate limits and 5xx are retried with backoff).

### Sampling

LLM apps are non-deterministic, so one call proves little. Set `samples` to
call the target several times and `min_pass_rate` to decide how many must pass:

```yaml
defaults:
  samples: 5          # per test, overridable per test or with --samples
  min_pass_rate: 0.8  # 4 of 5 samples must pass (default 1.0: all)
```

A test with any errored sample (exception, timeout, judge failure) is
reported as an error regardless of its pass rate.

### Caching and cost

Judge responses are cached in `.evalsentry/cache.db`, keyed by the endpoint and
the full request. If your app's output for a test didn't change, its verdict
is reused for free on the next run. Only deterministic (temperature 0) judge
calls are cached, and your app is never cached. Use `--refresh-cache` to
re-grade or `--no-cache` to bypass it.

Every run reports judge usage, e.g. `judge: 42 calls (30 cached), 18.2k
tokens, $0.0041`. Built-in prices cover common OpenAI models; set
`judge.pricing` for others. `--max-cost 0.50` stops judge calls once the run
has spent that much, and reports the remaining tests as errors.

## Comparing runs

Every `evalsentry run` is recorded with its git branch and commit. `evalsentry
compare` checks whether a change really made things worse:

```bash
git checkout main && evalsentry run -n 5        # baseline
git checkout my-change && evalsentry run -n 5
evalsentry compare                               # main vs HEAD
```

```
Comparing base dd3de40d → head 4d2c0afd (alpha 0.05)
Pass rate: 100.0% → 80.0% (-20.0 pts, 95% CI [-60.0, +0.0] pts, not significant)
┏━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━━━━━┓
┃ Change    ┃ Suite       ┃ Test            ┃ Base ┃ Head ┃ p (adj.) ┃
┡━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━╇━━━━━━╇━━━━━━━━━━┩
│ regressed │ support-bot │ refund-timeline │  5/5 │  0/5 │    0.040 │
└───────────┴─────────────┴─────────────────┴──────┴──────┴──────────┘
1 regressed, 4 unchanged
```

`BASE` and `HEAD` default to `main` and `HEAD`. Each can be a run id or
prefix (see `evalsentry runs`), a branch or commit with a recorded run, or any
git ref such as `HEAD~1` or a tag. `--md-out`, `--html-out` and `--json-out`
write reports; the Markdown is ready to post as a pull-request comment and
the HTML is a single self-contained file.

### How changes are judged

LLM outputs vary between calls, so a test going from 5/5 to 4/5 passes may be
noise. evalsentry separates real changes from noise in three steps:

1. **Per test: Fisher's exact test** asks how likely the observed pass counts
   would be if the true pass rate had not changed. It is exact for the handful
   of samples evals can afford, where common approximations are unreliable.
2. **Across tests: Benjamini-Hochberg correction.** With 50 tests at a 5%
   threshold, 2-3 would look significant by pure chance. Adjusted p-values keep
   the expected share of false alarms among flagged tests below `--alpha`
   (default 0.05). A test is *regressed* or *improved* only when its adjusted
   p-value is below `--alpha`.
3. **Overall: paired bootstrap.** The suite's mean pass rate and judge score
   get a confidence interval by resampling tests 10,000 times, comparing each
   test with itself so test difficulty cancels out. *Significant* means the
   interval excludes zero. A fixed seed keeps reports reproducible.

The per-test and overall answers are different questions: in the example
above one test clearly broke, but with only five tests one broken test is not
enough to show a suite-wide drop.

Other outcomes:

| Change | Meaning |
|---|---|
| `regressed (unverified)` / `improved (unverified)` | a pass/fail flip between single-sample runs; reported, but one sample can't prove significance. Use `--samples 5` or more |
| `edited` | the test's input, assertions or judge model changed, so old results don't apply |
| `added` / `removed` | the test exists in only one run |
| `errored` | either run errored on the test, so it can't be compared |

`--fail-on` decides when `compare` exits `1`: `regression` (default; any
regressed or errored test), `any-drop` (also any lower pass rate, significant
or not) or `never`.

## CLI

```
evalsentry run [PATH] [--samples/-n N] [--concurrency/-c N] [--max-cost USD]
           [--no-cache | --refresh-cache] [--json-out FILE] [--no-store] [--db FILE]
           [--branch NAME] [--commit SHA] [--verbose/-v]
evalsentry validate [PATH]
evalsentry schema [--out/-o FILE]
evalsentry runs [--limit/-l N] [--db FILE]
evalsentry compare [BASE] [HEAD] [--alpha A] [--fail-on regression|any-drop|never]
               [--md-out FILE] [--html-out FILE] [--json-out FILE] [--db FILE]
               [--if-no-base error|skip] [--verbose/-v]
evalsentry github-comment REPORT.md [--key KEY] [--best-effort]
evalsentry --version
```

| Exit code | `run` | `compare` |
|---|---|---|
| `0` | every test passed | no regressions under `--fail-on` |
| `1` | a test failed (assertion) or errored (exception, timeout) | regressions (or errored tests) found |
| `2` | usage, configuration or storage error | usage error, e.g. no run recorded for a reference |

Runs are recorded in `.evalsentry/evalsentry.db` (SQLite) with the current git sha
and branch. Add `.evalsentry/` to your `.gitignore`.

Runs record the git branch and commit. In GitHub Actions the branch comes
from the workflow environment, since pull requests are checked out as a
detached commit; on other CI systems pass `--branch`/`--commit` or set
`EVALSENTRY_BRANCH`/`EVALSENTRY_COMMIT`.

## GitHub Action

Run your suites on every pull request and get the comparison with `main` as
a comment that is updated on each push:

```yaml
# .github/workflows/evals.yml
name: Evals
on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read
  pull-requests: write   # to comment

jobs:
  evals:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: souravkumardubey/evalsentry@v0
        with:
          path: evals
          samples: 5
          install: -r requirements.txt   # if python targets need your app's dependencies
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

How it works:

- **On pushes to `main`** the suites run and the results (plus the judge
  cache) are saved with the GitHub Actions cache. That run is the baseline.
- **On pull requests** the latest baseline is restored, the suites run on the
  PR, and `evalsentry compare` checks for regressions. The Markdown report goes
  to the PR comment and the job summary; Markdown, HTML and JSON reports are
  uploaded as the `evalsentry-report` artifact.
- **No baseline stored yet** (first PR after adopting evalsentry, or GitHub
  evicted a cache unused for 7 days): the action checks out the PR's base
  commit and runs the suites there first. If the suites don't exist on the
  base yet, the comment says there is no baseline instead of failing.
- **The job fails** when the comparison finds regressions (see `fail-on`) or
  on configuration errors. Failing tests on `main` don't fail the push job:
  they are the reference the next PR is measured against.
- **PRs from forks** get a read-only token and no secrets from GitHub. The
  comment is skipped with a warning; the job summary still has the report.

| Input | Default | Description |
|---|---|---|
| `path` | `evals` | suite file or directory, relative to `working-directory` |
| `working-directory` | `.` | where evalsentry runs; python targets are imported from here |
| `samples` | suite setting | calls per test; 5 or more gives meaningful statistics |
| `baseline-branch` | repository default branch | branch PRs are compared against |
| `alpha` | `0.05` | significance level |
| `fail-on` | `regression` | `regression`, `any-drop` or `never` |
| `max-cost` | none | USD budget for judge calls per run |
| `install` | none | extra pip requirements, e.g. `-r requirements.txt` |
| `python-version` | `3.12` | Python for evalsentry and python targets |
| `comment` | `true` | post the PR comment |
| `comment-key` / `cache-key` / `artifact-name` | | keep several evalsentry jobs in one repo apart |
| `github-token` | `github.token` | token used to comment |

Outputs: `regressions` (`"true"`/`"false"`), `report-markdown` and
`report-html` (file paths, pull requests only).

evalsentry's own [Evals workflow](.github/workflows/evals.yml) uses the action on
the example app, covering both the cached and the fallback baseline.

## Roadmap

- [x] YAML suites, Python and HTTP targets, deterministic assertions
- [x] Concurrent runner with timeouts, SQLite history, console and JSON reports
- [x] LLM-as-judge assertions with rubrics, response caching and cost tracking
- [x] Repeated sampling per test to measure non-determinism
- [x] `evalsentry compare`: baseline vs. branch with significance tests, FDR correction and
      bootstrap confidence intervals; console, JSON, Markdown and HTML reports
- [x] GitHub Action that comments regressions on pull requests
- [x] Shared assertions, CSV/JSONL test sources, `validate` and a JSON Schema for suites
- [ ] Judge calibration against human labels and a seeded-regression benchmark

## Development

```bash
uv sync
uv run pre-commit install
uv run pytest            # tests (no network; model calls are faked)
OPENAI_API_KEY=... uv run pytest -m live   # optional smoke test against the real API
uv run ruff check .      # lint
uv run ruff format .     # format
uv run mypy              # strict type-check
```

## License

[MIT](LICENSE)
