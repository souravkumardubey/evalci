# evalci

[![CI](https://github.com/souravkumardubey/evalci/actions/workflows/ci.yml/badge.svg)](https://github.com/souravkumardubey/evalci/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Regression testing for LLM applications.** Describe the behaviour you expect
in YAML, run it against your app, and fail CI when a prompt or model change
breaks something.

> **Status:** early development. The deterministic test runner works today;
> LLM-judge assertions, repeated sampling and statistically sound
> baseline comparisons are on the [roadmap](#roadmap).

## Why

Changing a prompt to fix one case often breaks others, and model providers
change behaviour without notice. Most teams test this by eye. evalci makes
those checks repeatable:

- **Tests as YAML**, versioned next to your prompts
- **Any app:** call a Python function directly or any HTTP endpoint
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

Non-string outputs are matched against their JSON text. Custom assertions
can be added with `evalci.assertions.register_assertion`.

## CLI

```
evalci run [PATH] [--concurrency/-c N] [--json-out FILE] [--no-store] [--db FILE] [--verbose/-v]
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
- [ ] LLM-as-judge assertions with rubrics, response caching and cost tracking
- [ ] Repeated sampling per test to measure non-determinism
- [ ] `evalci compare`: baseline vs. branch with bootstrap confidence intervals
- [ ] GitHub Action that comments regressions on pull requests
- [ ] Judge calibration against human labels and a seeded-regression benchmark

## Development

```bash
uv sync
uv run pre-commit install
uv run pytest            # tests
uv run ruff check .      # lint
uv run ruff format .     # format
uv run mypy              # strict type-check
```

## License

[MIT](LICENSE)
