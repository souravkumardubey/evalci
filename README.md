# evalci

[![CI](https://github.com/souravkumardubey/evalci/actions/workflows/ci.yml/badge.svg)](https://github.com/souravkumardubey/evalci/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Regression testing for LLM applications.** Describe the behaviour you expect
in YAML, run it against your app, and fail CI when a prompt or model change
breaks something.

> **Status:** early development. Deterministic checks, LLM-judge grading,
> repeated sampling, caching and cost tracking work today; statistically
> sound baseline comparisons are next on the [roadmap](#roadmap).

## Why

Changing a prompt to fix one case often breaks others, and model providers
change behaviour without notice. Most teams test this by eye. evalci makes
those checks repeatable:

- **Tests as YAML**, versioned next to your prompts
- **Any app:** call a Python function directly or any HTTP endpoint
- **LLM-as-judge** for qualities string matching can't express, with
  structured verdicts and scores
- **Repeated sampling** to measure non-determinism instead of trusting one call
- **Cheap re-runs:** judge responses are cached and every run reports its cost
- **CI-native:** clear exit codes, readable logs and JSON reports
- **History:** every run is stored with its git commit, ready to compare
  against a baseline

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/souravkumardubey/evalci.git
cd evalci
uv sync

cd examples/hello
uv run evalci run
```

```
5 passed in 0.0s (run 8f990580)
```

Change `5 business days` in [`examples/hello/support_bot.py`](examples/hello/support_bot.py)
and run again to see a failing report and exit code `1`.

To try the LLM judge (needs an OpenAI API key, costs a fraction of a cent):

```bash
OPENAI_API_KEY=sk-... uv run evalci run judged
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

`evalci run` loads a single file or every `*.yaml` / `*.yml` file under a
directory (default `./evals`). Unknown keys are rejected, so typos fail fast.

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
can be added with `evalci.assertions.register_assertion`.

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

Judge responses are cached in `.evalci/cache.db`, keyed by the endpoint and
the full request. If your app's output for a test didn't change, its verdict
is reused for free on the next run. Only deterministic (temperature 0) judge
calls are cached, and your app is never cached. Use `--refresh-cache` to
re-grade or `--no-cache` to bypass it.

Every run reports judge usage, e.g. `judge: 42 calls (30 cached), 18.2k
tokens, $0.0041`. Built-in prices cover common OpenAI models; set
`judge.pricing` for others. `--max-cost 0.50` stops judge calls once the run
has spent that much, and reports the remaining tests as errors.

## CLI

```
evalci run [PATH] [--samples/-n N] [--concurrency/-c N] [--max-cost USD]
           [--no-cache | --refresh-cache] [--json-out FILE] [--no-store] [--db FILE]
           [--verbose/-v]
evalci --version
```

| Exit code | Meaning |
|---|---|
| `0` | every test passed |
| `1` | at least one test failed (assertion) or errored (exception, timeout) |
| `2` | usage, configuration or storage error |

Runs are recorded in `.evalci/evalci.db` (SQLite) with the current git sha
and branch. Add `.evalci/` to your `.gitignore`.

### GitHub Actions

```yaml
- uses: astral-sh/setup-uv@v6
- run: uv tool install git+https://github.com/souravkumardubey/evalci
- run: evalci run evals --json-out evalci-report.json
  env:
    OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

## Roadmap

- [x] YAML suites, Python and HTTP targets, deterministic assertions
- [x] Concurrent runner with timeouts, SQLite history, console and JSON reports
- [x] LLM-as-judge assertions with rubrics, response caching and cost tracking
- [x] Repeated sampling per test to measure non-determinism
- [ ] `evalci compare`: baseline vs. branch with bootstrap confidence intervals
- [ ] GitHub Action that comments regressions on pull requests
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
