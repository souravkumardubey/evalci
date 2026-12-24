from typing import Any

import pytest
from pydantic import ValidationError

from evalsentry.config import HttpTargetConfig, PythonTargetConfig, Suite


def _suite(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "suite": "demo",
        "target": {"type": "python", "function": "app.bot:reply"},
        "tests": [
            {"id": "greets", "input": "hi", "assert": [{"type": "contains", "value": "hello"}]}
        ],
    }
    data.update(overrides)
    return data


def test_target_type_selects_target_model() -> None:
    python_suite = Suite.model_validate(_suite())
    http_suite = Suite.model_validate(
        _suite(target={"type": "http", "url": "http://localhost:8000/chat"})
    )

    assert isinstance(python_suite.target, PythonTargetConfig)
    assert isinstance(http_suite.target, HttpTargetConfig)


def test_assertion_params_are_kept_as_extra_fields() -> None:
    suite = Suite.model_validate(_suite())

    assertion = suite.tests[0].assertions[0]
    assert assertion.type == "contains"
    assert assertion.params == {"value": "hello"}


def test_duplicate_test_ids_are_rejected() -> None:
    test = {"id": "same", "input": "x", "assert": [{"type": "contains", "value": "x"}]}

    with pytest.raises(ValidationError, match="duplicate test ids: same"):
        Suite.model_validate(_suite(tests=[test, test]))


@pytest.mark.parametrize(
    ("overrides", "error_fragment"),
    [
        ({"tsets": []}, "Extra inputs are not permitted"),
        ({"target": {"type": "grpc"}}, "does not match any of the expected tags"),
        ({"target": {"type": "python", "function": "no_colon"}}, "String should match pattern"),
        ({"tests": [{"id": "bad id", "input": "x", "assert": [{"type": "t"}]}]}, "pattern"),
        (
            {"tests": [{"id": "no-asserts", "input": "x", "assert": []}]},
            "without assertions: no-asserts",
        ),
    ],
)
def test_invalid_suites_are_rejected(overrides: dict[str, Any], error_fragment: str) -> None:
    with pytest.raises(ValidationError, match=error_fragment):
        Suite.model_validate(_suite(**overrides))


def test_test_timeout_overrides_suite_default() -> None:
    suite = Suite.model_validate(
        _suite(
            defaults={"timeout_s": 10},
            tests=[
                {"id": "default", "input": "x", "assert": [{"type": "t"}]},
                {"id": "custom", "input": "x", "assert": [{"type": "t"}], "timeout_s": 2},
            ],
        )
    )

    assert [suite.timeout_for(t) for t in suite.tests] == [10, 2]


def test_judge_config_defaults_to_openai() -> None:
    suite = Suite.model_validate(_suite(judge={"model": "gpt-4o-mini", "api_key": "sk"}))

    assert suite.judge is not None
    assert str(suite.judge.base_url).startswith("https://api.openai.com/v1")
    assert suite.judge.temperature == 0
    assert suite.judge.pricing is None


def test_samples_and_pass_rate_fall_back_to_suite_defaults() -> None:
    suite = Suite.model_validate(
        _suite(
            defaults={"samples": 5, "min_pass_rate": 0.8},
            tests=[
                {"id": "default", "input": "x", "assert": [{"type": "t"}]},
                {
                    "id": "custom",
                    "input": "x",
                    "assert": [{"type": "t"}],
                    "samples": 1,
                    "min_pass_rate": 1,
                },
            ],
        )
    )

    assert [(suite.samples_for(t), suite.min_pass_rate_for(t)) for t in suite.tests] == [
        (5, 0.8),
        (1, 1.0),
    ]


@pytest.mark.parametrize(
    "defaults",
    [{"samples": 0}, {"min_pass_rate": 0}, {"min_pass_rate": 1.5}],
)
def test_invalid_sampling_settings_are_rejected(defaults: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Suite.model_validate(_suite(defaults=defaults))


def _fingerprint(**overrides: Any) -> str:
    suite = Suite.model_validate(_suite(**overrides))
    return suite.fingerprint_for(suite.tests[0])


def test_fingerprint_tracks_what_a_test_measures_but_not_how_it_runs() -> None:
    base = _fingerprint()
    test = {"id": "greets", "input": "hi", "assert": [{"type": "contains", "value": "hello"}]}

    # The app under test and run settings may change between compared runs.
    assert _fingerprint(target={"type": "http", "url": "http://other"}) == base
    assert _fingerprint(defaults={"samples": 5, "timeout_s": 3}) == base
    assert _fingerprint(tests=[{**test, "tags": ["x"], "description": "d"}]) == base
    # The question being asked may not.
    assert _fingerprint(tests=[{**test, "input": "hello"}]) != base
    assert _fingerprint(tests=[{**test, "assert": [{"type": "contains", "value": "hey"}]}]) != base
    assert _fingerprint(judge={"model": "a"}) != _fingerprint(judge={"model": "b"})
    assert _fingerprint(judge={"model": "a", "api_key": "x"}) == _fingerprint(
        judge={"model": "a", "api_key": "y"}
    )


def test_suite_wide_assertions_apply_unless_a_test_opts_out() -> None:
    shared = {"type": "llm_judge", "rubric": "polite"}
    suite = Suite.model_validate(
        _suite(
            defaults={"assert": [shared]},
            tests=[
                {"id": "plain", "input": "hi"},
                {"id": "extra", "input": "hi", "assert": [{"type": "contains", "value": "x"}]},
                {
                    "id": "own",
                    "input": "hi",
                    "inherit": False,
                    "assert": [{"type": "equals", "value": 1}],
                },
            ],
        )
    )

    types = {t.id: [a.type for a in suite.assertions_for(t)] for t in suite.tests}
    assert types == {"plain": ["llm_judge"], "extra": ["llm_judge", "contains"], "own": ["equals"]}


def test_opting_out_without_own_assertions_is_rejected() -> None:
    with pytest.raises(ValidationError, match="without assertions: bare"):
        Suite.model_validate(
            _suite(
                defaults={"assert": [{"type": "contains", "value": "x"}]},
                tests=[{"id": "bare", "input": "hi", "inherit": False}],
            )
        )


def test_editing_a_shared_assertion_changes_every_fingerprint() -> None:
    def fingerprint(rubric: str) -> str:
        suite = Suite.model_validate(
            _suite(
                defaults={"assert": [{"type": "llm_judge", "rubric": rubric}]},
                tests=[{"id": "t", "input": "hi"}],
            )
        )
        return suite.fingerprint_for(suite.tests[0])

    assert fingerprint("polite") != fingerprint("polite and brief")
