import json
from typing import Any

import pytest

from evalsentry.assertions import EvalContext, Observation, build_assertion
from evalsentry.assertions.judge import JUDGE_INSTRUCTIONS, VERDICT_SCHEMA, LlmJudge
from evalsentry.config import AssertionSpec
from evalsentry.errors import ConfigError, ModelError
from evalsentry.llm import ChatRequest, ChatResponse, ModelHandle

OBSERVATION = Observation(
    input="Where is my refund?", output="Refunds take 5 business days.", latency_ms=10
)


def _verdict(passed: bool = True, score: int = 5, reasoning: str = "Gives a timeline.") -> str:
    return json.dumps({"reasoning": reasoning, "score": score, "pass": passed})


class ScriptedModel:
    endpoint = "fake://judge"

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.requests: list[ChatRequest] = []

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        return ChatResponse(content=self.replies.pop(0), model=request.model)

    async def aclose(self) -> None:
        return None


def _judge(**params: Any) -> LlmJudge:
    assertion = build_assertion(AssertionSpec.model_validate({"type": "llm_judge", **params}))
    assert isinstance(assertion, LlmJudge)
    return assertion


def _context(model: ScriptedModel) -> EvalContext:
    return EvalContext(judge=ModelHandle(client=model, model="judge-model"))


async def test_sends_static_instructions_then_rubric_input_and_response() -> None:
    model = ScriptedModel(_verdict())

    result = await _judge(rubric="Gives a refund timeline.").evaluate(OBSERVATION, _context(model))

    request = model.requests[0]
    assert request.model == "judge-model"
    assert request.temperature == 0
    assert request.json_schema == VERDICT_SCHEMA
    system, user = request.messages
    assert (system.role, system.content) == ("system", JUDGE_INSTRUCTIONS)
    rubric_at = user.content.index("Gives a refund timeline.")
    input_at = user.content.index("Where is my refund?")
    assert rubric_at < input_at < user.content.index("Refunds take 5 business days.")
    assert result.passed
    assert result.score == 5
    assert result.message == "5/5: Gives a timeline."


@pytest.mark.parametrize(
    ("passed", "score", "min_score", "expected"),
    [
        (True, 4, None, True),
        (False, 4, None, False),
        (True, 3, 4, False),
        (True, 4, 4, True),
    ],
)
async def test_pass_requires_verdict_and_min_score(
    passed: bool, score: int, min_score: int | None, expected: bool
) -> None:
    model = ScriptedModel(_verdict(passed=passed, score=score))

    result = await _judge(rubric="r", min_score=min_score).evaluate(OBSERVATION, _context(model))

    assert result.passed is expected
    assert result.score == score


async def test_retries_once_on_malformed_verdict() -> None:
    model = ScriptedModel("not json", _verdict(score=2, passed=False))

    result = await _judge(rubric="r").evaluate(OBSERVATION, _context(model))

    assert result.score == 2
    retry_messages = model.requests[1].messages
    assert [m.role for m in retry_messages] == ["system", "user", "assistant", "user"]
    assert retry_messages[2].content == "not json"


async def test_two_malformed_verdicts_raise_model_error() -> None:
    model = ScriptedModel('{"score": 9}', "still not json")

    with pytest.raises(ModelError, match="invalid verdict twice"):
        await _judge(rubric="r").evaluate(OBSERVATION, _context(model))


async def test_structured_input_and_output_are_rendered_as_json() -> None:
    model = ScriptedModel(_verdict())
    observation = Observation(input={"q": "hi"}, output={"a": [1]}, latency_ms=1)

    await _judge(rubric="r").evaluate(observation, _context(model))

    user = model.requests[0].messages[1].content
    assert '{"q": "hi"}' in user
    assert '{"a": [1]}' in user


async def test_missing_judge_raises_model_error() -> None:
    with pytest.raises(ModelError, match="needs a `judge` model"):
        await _judge(rubric="r").evaluate(OBSERVATION, EvalContext())


@pytest.mark.parametrize("params", [{}, {"rubric": ""}, {"rubric": "r", "min_score": 6}])
def test_invalid_params_are_rejected(params: dict[str, Any]) -> None:
    with pytest.raises(ConfigError, match="invalid params for assertion 'llm_judge'"):
        _judge(**params)
