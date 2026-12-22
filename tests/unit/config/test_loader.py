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
    path.write_text("suite: x\ntarget: {type: python, function: m:f}\ntests: [{id: t, input: 1}]")

    with pytest.raises(ConfigError) as excinfo:
        load_suite(path, env={})

    message = str(excinfo.value)
    assert message.startswith(f"{path}: invalid suite")
    assert "tests.0.assert: Field required" in message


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
