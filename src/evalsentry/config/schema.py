"""Typed schema for eval suite files.

Models are strict (unknown keys are rejected) so typos in YAML surface as
validation errors instead of being silently ignored.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from evalsentry.llm import DEFAULT_BASE_URL

TEST_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AssertionSpec(BaseModel):
    """An assertion reference: a registered ``type`` plus its free-form params.

    Params are validated later by the assertion implementation itself, which
    keeps this schema open to assertion types registered by plugins.
    """

    model_config = ConfigDict(extra="allow", frozen=True)

    type: str = Field(min_length=1)

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class PythonTargetConfig(_StrictModel):
    """Calls a Python function given as ``"package.module:function"``."""

    type: Literal["python"]
    function: str = Field(pattern=r"^[\w.]+:[\w]+$")


class HttpTargetConfig(_StrictModel):
    """Sends each test input to an HTTP endpoint.

    ``body`` is a JSON template in which the placeholder ``{{ input }}`` is
    replaced with the test input; it defaults to ``{"input": "{{ input }}"}``.
    ``response_path`` is a dotted path into the JSON response (e.g.
    ``choices.0.message.content``); when omitted the raw response body is used.
    """

    type: Literal["http"]
    url: AnyHttpUrl
    method: Literal["GET", "POST", "PUT", "PATCH"] = "POST"
    headers: dict[str, str] = Field(default_factory=dict)
    body: JsonValue = None
    response_path: str | None = None


TargetConfig = Annotated[PythonTargetConfig | HttpTargetConfig, Field(discriminator="type")]


PassRate = Annotated[float, Field(gt=0, le=1)]


class PricingConfig(_StrictModel):
    """USD per million tokens; overrides evalsentry's built-in prices for the judge model."""

    input_per_mtok: NonNegativeFloat
    output_per_mtok: NonNegativeFloat
    cached_input_per_mtok: NonNegativeFloat | None = None


class JudgeConfig(_StrictModel):
    """The model used by model-graded assertions such as ``llm_judge``.

    Any OpenAI-compatible endpoint works; set ``base_url`` (and ``headers``
    for non-bearer auth such as Azure's ``api-key``) to use another provider.
    """

    model: str = Field(min_length=1)
    base_url: AnyHttpUrl = AnyHttpUrl(DEFAULT_BASE_URL)
    api_key: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    temperature: float = Field(default=0.0, ge=0, le=2)
    timeout_s: PositiveFloat = 60.0
    max_retries: NonNegativeInt = 3
    pricing: PricingConfig | None = None


class Defaults(_StrictModel):
    timeout_s: PositiveFloat = 30.0
    # How many times each test calls the target; >1 measures non-determinism.
    samples: PositiveInt = 1
    # Fraction of samples that must pass for the test to pass.
    min_pass_rate: PassRate = 1.0
    # Assertions applied to every test (unless a test sets `inherit: false`).
    assertions: list[AssertionSpec] = Field(default_factory=list, alias="assert")

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class TestCase(_StrictModel):
    __test__ = False  # not a pytest test class despite the name

    id: str = Field(pattern=TEST_ID_PATTERN)
    description: str | None = None
    input: JsonValue
    # Added to the suite's `defaults.assert`; may be empty when defaults cover the test.
    assertions: list[AssertionSpec] = Field(default_factory=list, alias="assert")
    # Set to false to ignore `defaults.assert` for this test.
    inherit: bool = True
    tags: list[str] = Field(default_factory=list)
    timeout_s: PositiveFloat | None = None
    samples: PositiveInt | None = None
    min_pass_rate: PassRate | None = None

    model_config = ConfigDict(populate_by_name=True)


class TestSource(_StrictModel):
    """A CSV or JSONL file of test cases, resolved relative to the suite file.

    JSONL: one test object per line, with the same fields as a YAML test.
    CSV: an ``input`` column is required; ``id`` and ``description`` are optional
    (ids default to ``<file stem>-<row number>``). An ``expected`` column adds a
    per-row assertion of type ``expected_as``. Other columns are ignored, so
    exported logs or spreadsheets can be used as they are.
    """

    __test__ = False  # not a pytest test class despite the name

    path: str = Field(min_length=1)
    expected_as: Literal["contains", "equals"] = "contains"
    tags: list[str] = Field(default_factory=list)


class Suite(_StrictModel):
    name: str = Field(alias="suite", min_length=1)
    description: str | None = None
    target: TargetConfig
    judge: JudgeConfig | None = None
    defaults: Defaults = Field(default_factory=Defaults)
    tests: list[TestCase] = Field(default_factory=list)
    # Loaded by the suite loader and merged into `tests`.
    tests_from: list[TestSource] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("tests")
    @classmethod
    def _unique_test_ids(cls, tests: list[TestCase]) -> list[TestCase]:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for test in tests:
            if test.id in seen:
                duplicates.add(test.id)
            seen.add(test.id)
        if duplicates:
            raise ValueError(f"duplicate test ids: {', '.join(sorted(duplicates))}")
        return tests

    @model_validator(mode="after")
    def _every_test_has_assertions(self) -> Suite:
        if not self.tests:
            raise ValueError("suite has no tests; add `tests` or `tests_from`")
        empty = [t.id for t in self.tests if not self.assertions_for(t)]
        if empty:
            raise ValueError(
                f"tests without assertions: {', '.join(empty)}; add `assert` to the test "
                "or `defaults.assert` to the suite"
            )
        return self

    def assertions_for(self, test: TestCase) -> list[AssertionSpec]:
        """The suite-wide assertions (unless opted out) followed by the test's own."""
        inherited = self.defaults.assertions if test.inherit else []
        return [*inherited, *test.assertions]

    def timeout_for(self, test: TestCase) -> float:
        return test.timeout_s if test.timeout_s is not None else self.defaults.timeout_s

    def fingerprint_for(self, test: TestCase) -> str:
        """Hash of everything that defines what a test measures.

        Results are only comparable across runs when this matches: editing
        the input, an assertion or the judge model changes the question being
        asked. The target, timeouts and sampling settings are left out on
        purpose, since changing the app or how often it is sampled is exactly
        what comparisons are for.
        """
        judge = self.judge
        definition: dict[str, Any] = {
            "input": test.input,
            "assert": [{"type": a.type, **a.params} for a in self.assertions_for(test)],
            "judge": None
            if judge is None
            else {
                "model": judge.model,
                "base_url": str(judge.base_url),
                "temperature": judge.temperature,
            },
        }
        canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]

    def samples_for(self, test: TestCase) -> int:
        return test.samples if test.samples is not None else self.defaults.samples

    def min_pass_rate_for(self, test: TestCase) -> float:
        if test.min_pass_rate is not None:
            return test.min_pass_rate
        return self.defaults.min_pass_rate
