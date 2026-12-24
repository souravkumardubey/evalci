import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evalsentry import __version__
from evalsentry.cli import ExitCode, app
from evalsentry.github import CommentAction, GitHubClient, GitHubError, PullRequestContext
from evalsentry.llm import ChatRequest, ChatResponse, Usage
from evalsentry.storage import RunStore

APP_SOURCE = """
def reply(message):
    return f"Hello! You said: {message}"
"""

SUITE = """
suite: greeter
target:
  type: python
  function: cli_fake_app:reply
tests:
  - id: echoes
    input: hi
    assert:
      - {type: contains, value: "You said: hi"}
  - id: polite
    input: hi
    assert:
      - {type: contains, value: "%(expected)s"}
"""

runner = CliRunner(env={"COLUMNS": "200"})


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "cli_fake_app.py").write_text(APP_SOURCE)
    (tmp_path / "evals").mkdir()
    monkeypatch.chdir(tmp_path)
    # Tests also run in GitHub Actions; keep CI variables from overriding the temp repo's git.
    for var in (
        "GITHUB_ACTIONS",
        "GITHUB_HEAD_REF",
        "GITHUB_REF_NAME",
        "GITHUB_SHA",
        "EVALSENTRY_BRANCH",
        "EVALSENTRY_COMMIT",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "cli_fake_app", raising=False)
    return tmp_path


def _write_suite(project: Path, expected: str) -> None:
    (project / "evals" / "greeter.yaml").write_text(SUITE % {"expected": expected})


def test_passing_run_exits_zero_records_run_and_writes_json(project: Path) -> None:
    _write_suite(project, expected="Hello")

    result = runner.invoke(app, ["run", "--json-out", "out/report.json"])

    assert result.exit_code == ExitCode.OK, result.output
    assert "2 passed" in result.stdout
    with RunStore(project / ".evalsentry" / "evalsentry.db") as store:
        assert [s.passed for s in store.list_runs()] == [2]
    report = json.loads((project / "out" / "report.json").read_text())
    assert report["summary"]["passed"] == 2


def test_failing_test_exits_one_and_shows_reason(project: Path) -> None:
    _write_suite(project, expected="Goodbye")

    result = runner.invoke(app, ["run", "--no-store"])

    assert result.exit_code == ExitCode.TESTS_FAILED
    assert "expected output to contain 'Goodbye'" in result.stdout
    assert "1 passed, 1 failed" in result.stdout
    assert not (project / ".evalsentry").exists()


def test_config_error_exits_two_with_message_on_stderr(project: Path) -> None:
    (project / "evals" / "broken.yaml").write_text("suite: x\ntests: []\n")

    result = runner.invoke(app, ["run"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "error:" in result.stderr
    assert "invalid suite" in result.stderr


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == f"evalsentry {__version__}"


JUDGE_SUITE = """
suite: judged
target:
  type: python
  function: cli_fake_app:reply
judge:
  model: fake-judge
  pricing: {input_per_mtok: 1, output_per_mtok: 1}
tests:
  - id: polite
    input: hi
    assert:
      - {type: llm_judge, rubric: "Greets the user."}
"""


class FakeJudge:
    endpoint = "fake://judge"
    calls = 0

    async def complete(self, request: ChatRequest) -> ChatResponse:
        FakeJudge.calls += 1
        return ChatResponse(
            content='{"reasoning": "greets", "score": 4, "pass": true}',
            model=request.model,
            usage=Usage(input_tokens=600_000, output_tokens=0),
        )

    async def aclose(self) -> None:
        return None


@pytest.fixture
def judge_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (project / "evals" / "judged.yaml").write_text(JUDGE_SUITE)
    FakeJudge.calls = 0
    monkeypatch.setattr("evalsentry.cli.create_judge_client", lambda _: FakeJudge())
    return project


def test_samples_flag_overrides_suite(project: Path) -> None:
    _write_suite(project, expected="Hello")

    result = runner.invoke(app, ["run", "--no-store", "-n", "3", "--json-out", "r.json"])

    assert result.exit_code == ExitCode.OK, result.output
    report = json.loads((project / "r.json").read_text())
    assert [len(r["samples"]) for r in report["results"]] == [3, 3]


def test_judge_responses_are_cached_between_runs(judge_project: Path) -> None:
    first = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store"])
    second = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store"])
    refreshed = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store", "--refresh-cache"])
    uncached = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store", "--no-cache"])

    assert all(r.exit_code == ExitCode.OK for r in (first, second, refreshed, uncached))
    assert "judge: 1 call (0 cached), 600.0k tokens, $0.6000" in first.stdout
    assert "judge: 1 call (1 cached), 0 tokens, $0.0000" in second.stdout
    assert FakeJudge.calls == 3
    assert (judge_project / ".evalsentry" / "cache.db").exists()


def test_max_cost_turns_unaffordable_judge_calls_into_errors(judge_project: Path) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            "evals/judged.yaml",
            "--no-store",
            "--no-cache",
            "-n",
            "3",
            "-c",
            "1",
            "--max-cost",
            "1",
        ],
    )

    assert result.exit_code == ExitCode.TESTS_FAILED
    assert "budget of $1.00 reached" in result.stdout
    assert FakeJudge.calls == 2


@pytest.mark.parametrize(
    "args",
    [["--no-cache", "--refresh-cache"], ["--max-cost", "0"], ["--samples", "0"]],
)
def test_invalid_flag_combinations_are_usage_errors(project: Path, args: list[str]) -> None:
    _write_suite(project, expected="Hello")

    result = runner.invoke(app, ["run", "--no-store", *args])

    assert result.exit_code == ExitCode.USAGE_ERROR


def test_runs_lists_recorded_runs_newest_first(project: Path) -> None:
    _write_suite(project, expected="Hello")
    runner.invoke(app, ["run"])
    _write_suite(project, expected="Goodbye")
    runner.invoke(app, ["run"])

    result = runner.invoke(app, ["runs"])

    assert result.exit_code == ExitCode.OK, result.output
    with RunStore(project / ".evalsentry" / "evalsentry.db") as store:
        newest, oldest = store.list_runs()
    assert result.stdout.index(newest.run_id[:8]) < result.stdout.index(oldest.run_id[:8])
    assert "$0.0000" in result.stdout


def test_runs_without_database_is_a_usage_error_and_creates_nothing(project: Path) -> None:
    result = runner.invoke(app, ["runs"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "no runs recorded yet" in result.stderr
    assert not (project / ".evalsentry").exists()


def _git(project: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=project,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repo whose main branch has a recorded, fully passing 5-sample run."""
    _write_suite(project, expected="Hello")
    _git(project, "init", "-q", "-b", "main")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "base")
    assert runner.invoke(app, ["run", "-n", "5"]).exit_code == ExitCode.OK
    _git(project, "checkout", "-q", "-b", "feat")
    return project


def _break_app(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project / "cli_fake_app.py").write_text("def reply(message):\n    return 'Go away'\n")
    monkeypatch.delitem(sys.modules, "cli_fake_app", raising=False)
    _git(project, "commit", "-q", "-am", "break the app")
    runner.invoke(app, ["run", "-n", "5"])


def test_compare_flags_regression_against_main_and_writes_reports(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_app(repo, monkeypatch)

    result = runner.invoke(
        app,
        ["compare", "--md-out", "out/c.md", "--html-out", "out/c.html", "--json-out", "out/c.json"],
    )

    assert result.exit_code == ExitCode.TESTS_FAILED, result.output
    assert "regressed" in result.stdout
    assert "2 regressed" in result.stdout
    assert "🔴 **Regressions detected**" in (repo / "out" / "c.md").read_text()
    assert "Regressions detected" in (repo / "out" / "c.html").read_text()
    assert json.loads((repo / "out" / "c.json").read_text())["summary"]["regressed"] == 2


def test_compare_fail_on_never_reports_without_failing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_app(repo, monkeypatch)

    result = runner.invoke(app, ["compare", "main", "HEAD", "--fail-on", "never"])

    assert result.exit_code == ExitCode.OK
    assert "regressed" in result.stdout


def test_compare_unchanged_app_passes(repo: Path) -> None:
    (repo / "notes.txt").write_text("unrelated change")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs")
    runner.invoke(app, ["run", "-n", "5"])

    result = runner.invoke(app, ["compare"])

    assert result.exit_code == ExitCode.OK, result.output
    assert "2 unchanged" in result.stdout


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["compare", "main", "HEAD"], "both resolve to run"),
        (["compare", "nope"], "no recorded run matches 'nope'"),
    ],
)
def test_compare_reference_errors_exit_two(repo: Path, args: list[str], error: str) -> None:
    result = runner.invoke(app, args)

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert error in result.stderr


def test_compare_resolves_git_refs_like_head_parent(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_app(repo, monkeypatch)

    result = runner.invoke(app, ["compare", "HEAD~1", "HEAD"])

    assert result.exit_code == ExitCode.TESTS_FAILED, result.output
    assert "regressed" in result.stdout


def test_compare_commit_without_recorded_run_explains_what_to_do(repo: Path) -> None:
    (repo / "notes.txt").write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "not evaluated yet")

    result = runner.invoke(app, ["compare"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "no recorded run for 'HEAD' (commit" in result.stderr


def test_compare_rejects_invalid_alpha(repo: Path) -> None:
    result = runner.invoke(app, ["compare", "--alpha", "1"])

    assert result.exit_code == ExitCode.USAGE_ERROR


def test_branch_and_commit_can_be_overridden_for_other_ci_systems(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_suite(project, expected="Hello")
    monkeypatch.setenv("EVALSENTRY_BRANCH", "jenkins-branch")

    result = runner.invoke(app, ["run", "--commit", "0123abcd"])

    assert result.exit_code == ExitCode.OK, result.output
    with RunStore(project / ".evalsentry" / "evalsentry.db") as store:
        (summary,) = store.list_runs()
    assert (summary.git_branch, summary.git_sha) == ("jenkins-branch", "0123abcd")


def test_compare_without_baseline_can_report_instead_of_failing(project: Path) -> None:
    _write_suite(project, expected="Hello")
    _git(project, "init", "-q", "-b", "feat")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "first")
    runner.invoke(app, ["run"])

    strict = runner.invoke(app, ["compare"])
    lenient = runner.invoke(
        app, ["compare", "--if-no-base", "skip", "--md-out", "c.md", "--json-out", "c.json"]
    )

    assert strict.exit_code == ExitCode.USAGE_ERROR
    assert lenient.exit_code == ExitCode.OK, lenient.output
    assert "No baseline yet" in lenient.stdout
    markdown = (project / "c.md").read_text()
    assert "**No baseline yet**" in markdown
    assert "**This run:** 2 passed" in markdown
    assert json.loads((project / "c.json").read_text())["missing_base"] == "main"


@pytest.fixture
def pr_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 7}}))
    monkeypatch.setenv("GITHUB_REPOSITORY", "octo/app")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    report = tmp_path / "c.md"
    report.write_text("### evalsentry comparison\n")
    return report


def test_github_comment_posts_report(pr_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    posted: list[tuple[str, str]] = []

    def fake_upsert(
        self: GitHubClient, pr: PullRequestContext, body: str, *, marker: str
    ) -> tuple[CommentAction, str]:
        posted.append((f"{pr.repository}#{pr.number}", body))
        return CommentAction.UPDATED, "https://gh/c/1"

    monkeypatch.setattr(GitHubClient, "upsert_pr_comment", fake_upsert)

    result = runner.invoke(app, ["github-comment", str(pr_env)])

    assert result.exit_code == ExitCode.OK, result.output
    assert posted == [("octo/app#7", "### evalsentry comparison\n")]
    assert "updated comment https://gh/c/1" in result.stdout


def test_github_comment_best_effort_turns_failures_into_warnings(
    pr_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> tuple[CommentAction, str]:
        raise GitHubError("HTTP 403 (fork)")

    monkeypatch.setattr(GitHubClient, "upsert_pr_comment", forbidden)

    strict = runner.invoke(app, ["github-comment", str(pr_env)])
    lenient = runner.invoke(app, ["github-comment", str(pr_env), "--best-effort"])

    assert strict.exit_code == ExitCode.USAGE_ERROR
    assert lenient.exit_code == ExitCode.OK
    assert "::warning title=evalsentry::comment not posted: HTTP 403 (fork)" in lenient.stderr


def test_github_comment_requires_token(pr_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")

    result = runner.invoke(app, ["github-comment", str(pr_env)])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "no GitHub token" in result.stderr


def test_validate_accepts_good_suites_without_calling_the_target(project: Path) -> None:
    _write_suite(project, expected="Hello")
    (project / "cli_fake_app.py").write_text("raise RuntimeError('must not be imported')\n")

    result = runner.invoke(app, ["validate"])

    assert result.exit_code == ExitCode.OK, result.output
    assert "ok 1 suite, 2 tests" in result.stdout
    assert not (project / ".evalsentry").exists()


@pytest.mark.parametrize(
    ("assertion", "error"),
    [
        ("{type: contans, value: x}", "test 'echoes': unknown assertion type 'contans'"),
        ("{type: regex, pattern: '('}", "test 'echoes': invalid params for assertion 'regex'"),
        ("{type: llm_judge, rubric: r}", "uses 'llm_judge', which needs a `judge`"),
    ],
)
def test_validate_reports_assertion_mistakes_with_context(
    project: Path, assertion: str, error: str
) -> None:
    (project / "evals" / "bad.yaml").write_text(
        "suite: bad\ntarget: {type: python, function: m:f}\n"
        f"tests:\n  - id: echoes\n    input: hi\n    assert: [{assertion}]\n"
    )

    result = runner.invoke(app, ["validate"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "suite 'bad'" in result.stderr
    assert error in result.stderr
