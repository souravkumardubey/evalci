from pathlib import Path

import pytest

from evalsentry.config import HttpTargetConfig, load_suite, load_suites
from evalsentry.errors import ConfigError

SUITE_YAML = """
suite: {name}
target:
  type: http
  url: ${{BOT_URL}}/chat
  headers:
    Authorization: Bearer ${{TOKEN:-anonymous}}
    X-Literal: $${{NOT_EXPANDED}}
tests:
  - id: greets
    input: hi
    assert:
      - type: contains
        value: hello
"""


def _write(path: Path, name: str = "demo") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SUITE_YAML.format(name=name), encoding="utf-8")
    return path


def test_env_vars_are_interpolated_with_defaults_and_escapes(tmp_path: Path) -> None:
    suite = load_suite(_write(tmp_path / "s.yaml"), env={"BOT_URL": "http://bot.local"})

    assert isinstance(suite.target, HttpTargetConfig)
    assert str(suite.target.url) == "http://bot.local/chat"
    assert suite.target.headers == {
        "Authorization": "Bearer anonymous",
        "X-Literal": "${NOT_EXPANDED}",
    }


def test_missing_env_var_without_default_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="environment variable 'BOT_URL' is not set"):
        load_suite(_write(tmp_path / "s.yaml"), env={})


def test_directory_loads_all_suite_files_in_sorted_order(tmp_path: Path) -> None:
    _write(tmp_path / "b.yml", name="second")
    _write(tmp_path / "nested" / "c.yaml", name="third")
    _write(tmp_path / "a.yaml", name="first")
    (tmp_path / "notes.txt").write_text("ignored")

    suites = load_suites(tmp_path, env={"BOT_URL": "http://x"})

    assert [s.name for s in suites] == ["first", "second", "third"]


def test_validation_errors_report_file_and_field_location(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("suite: x\ntarget: {type: python, function: m:f}\ntests: [{id: t}]")

    with pytest.raises(ConfigError) as excinfo:
        load_suite(path, env={})

    message = str(excinfo.value)
    assert message.startswith(f"{path}: invalid suite")
    assert "tests.0.input: Field required" in message


@pytest.mark.parametrize(
    ("content", "error_fragment"),
    [
        ("suite: [unclosed", "invalid YAML"),
        ("- just\n- a list", "expected a mapping at the top level"),
    ],
)
def test_malformed_files_raise_config_error(
    tmp_path: Path, content: str, error_fragment: str
) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(content)

    with pytest.raises(ConfigError, match=error_fragment):
        load_suite(path, env={})


def test_missing_path_and_empty_directory_raise_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no such file or directory"):
        load_suites(tmp_path / "missing")
    with pytest.raises(ConfigError, match="no suite files"):
        load_suites(tmp_path)


def _suite_with_sources(tmp_path: Path, sources: str, extra: str = "") -> Path:
    path = tmp_path / "evals" / "bot.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        "suite: bot\n"
        "target: {type: python, function: app:reply}\n"
        "defaults:\n  assert: [{type: llm_judge, rubric: polite}]\n"
        f"tests_from:\n{sources}{extra}"
    )
    return path


def test_csv_rows_become_tests_with_generated_ids_and_expected_checks(tmp_path: Path) -> None:
    (tmp_path / "evals" / "data").mkdir(parents=True)
    (tmp_path / "evals" / "data" / "support questions.csv").write_text(
        "\ufeffinput,expected,channel\n"
        '"Where is my refund?","5 business days",email\n'
        '"Cancel, please",,chat\n',
        encoding="utf-8",
    )
    path = _suite_with_sources(
        tmp_path, "  - {path: data/support questions.csv, expected_as: equals, tags: [csv]}\n"
    )

    suite = load_suite(path, env={})

    first, second = suite.tests
    assert (first.id, first.input, first.tags) == (
        "support-questions-1",
        "Where is my refund?",
        ["csv"],
    )
    assert [a.type for a in suite.assertions_for(first)] == ["llm_judge", "equals"]
    assert first.assertions[0].params == {"value": "5 business days"}
    assert (second.id, second.input) == ("support-questions-2", "Cancel, please")
    assert [a.type for a in suite.assertions_for(second)] == ["llm_judge"]


def test_jsonl_rows_are_full_tests_merged_after_yaml_tests(tmp_path: Path) -> None:
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "cases.jsonl").write_text(
        '{"id": "structured", "input": {"q": 1}, "samples": 3}\n\n'
        '{"id": "own", "input": "x", "inherit": false,'
        ' "assert": [{"type": "equals", "value": "x"}]}\n'
    )
    path = _suite_with_sources(
        tmp_path, "  - {path: cases.jsonl}\n", extra="tests:\n  - {id: inline, input: hi}\n"
    )

    suite = load_suite(path, env={})

    assert [t.id for t in suite.tests] == ["inline", "structured", "own"]
    assert suite.samples_for(suite.tests[1]) == 3


@pytest.mark.parametrize(
    ("filename", "content", "error"),
    [
        ("q.csv", "question\nhi\n", "CSV needs an `input` column"),
        ("q.csv", "id,input\nbad id,hi\n", r"q.csv:2: invalid test\n  - id: String should match"),
        ("q.jsonl", '{"id": "a", "input": 1}\n{oops\n', r"q.jsonl:2: invalid JSON"),
        ("q.jsonl", '{"id": "a", "input": 1, "typo": 2}\n', r"q.jsonl:1: invalid test\n  - typo"),
        ("q.txt", "hi", "supports .csv and .jsonl"),
        ("missing.csv", None, "cannot read file"),
    ],
)
def test_test_source_errors_point_at_file_and_line(
    tmp_path: Path, filename: str, content: str | None, error: str
) -> None:
    (tmp_path / "evals").mkdir()
    if content is not None:
        (tmp_path / "evals" / filename).write_text(content)
    path = _suite_with_sources(tmp_path, f"  - {{path: {filename}}}\n")

    with pytest.raises(ConfigError, match=error):
        load_suite(path, env={})


def test_duplicate_ids_across_yaml_and_files_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "q.csv").write_text("id,input\ndup,hi\n")
    path = _suite_with_sources(
        tmp_path, "  - {path: q.csv}\n", extra="tests:\n  - {id: dup, input: hi}\n"
    )

    with pytest.raises(ConfigError, match="duplicate test ids: dup"):
        load_suite(path, env={})


def test_suite_without_any_tests_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "s.yaml"
    path.write_text("suite: x\ntarget: {type: python, function: m:f}\n")

    with pytest.raises(ConfigError, match="suite has no tests"):
        load_suite(path, env={})
