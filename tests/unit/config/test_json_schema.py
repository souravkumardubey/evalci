import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from evalsentry.config.json_schema import suite_json_schema, suite_json_schema_text

ROOT = Path(__file__).parents[3]
CHECKED_IN = ROOT / "schema" / "suite.schema.json"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = suite_json_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_checked_in_schema_is_up_to_date() -> None:
    assert CHECKED_IN.read_text() == suite_json_schema_text(), (
        "schema/suite.schema.json is stale; run `evalsentry schema -o schema/suite.schema.json`"
    )


@pytest.mark.parametrize(
    "suite_file", sorted((ROOT / "examples").rglob("*.yaml")), ids=lambda p: p.name
)
def test_example_suites_match_the_schema(validator: Draft202012Validator, suite_file: Path) -> None:
    assert list(validator.iter_errors(yaml.safe_load(suite_file.read_text()))) == []


def _errors(validator: Draft202012Validator, assertion: dict[str, Any]) -> list[str]:
    suite = {
        "suite": "x",
        "target": {"type": "http", "url": "${BOT_URL}/chat"},
        "tests": [{"id": "t", "input": "hi", "assert": [assertion]}],
    }
    return [error.message for error in validator.iter_errors(suite)]


@pytest.mark.parametrize(
    ("assertion", "message"),
    [
        ({"type": "contans", "value": "x"}, "'contans' is not one of"),
        ({"type": "llm_judge"}, "'rubric' is a required property"),
        ({"type": "regex", "pattern": "a", "ignorecase": True}, "'ignorecase' was unexpected"),
        ({"type": "llm_judge", "rubric": "r", "min_score": 9}, "9 is not valid"),
    ],
)
def test_schema_catches_assertion_mistakes(
    validator: Draft202012Validator, assertion: dict[str, Any], message: str
) -> None:
    assert any(message in error for error in _errors(validator, assertion))


def test_valid_assertions_and_unexpanded_env_urls_pass(validator: Draft202012Validator) -> None:
    assert _errors(validator, {"type": "json_schema", "schema": {"type": "object"}}) == []
    assert _errors(validator, {"type": "llm_judge", "rubric": "r", "min_score": 4}) == []


def test_schema_is_valid_json_with_stable_ordering() -> None:
    text = suite_json_schema_text()
    assert json.loads(text)["$id"].endswith("/schema/suite.schema.json")
    assert text == suite_json_schema_text()
