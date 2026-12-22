import json
from typing import Any

import httpx
import pytest
from pydantic import JsonValue

from evalsentry.config import HttpTargetConfig
from evalsentry.errors import TargetError
from evalsentry.targets.http import HttpTarget, extract_path, render_template


def _target(handler: Any, **config: Any) -> HttpTarget:
    cfg = HttpTargetConfig.model_validate(
        {"type": "http", "url": "http://bot.local/chat", **config}
    )
    return HttpTarget(cfg, transport=httpx.MockTransport(handler))


async def test_sends_rendered_body_and_headers_and_extracts_response_path() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    target = _target(
        handler,
        headers={"Authorization": "Bearer t"},
        body={"messages": [{"role": "user", "content": "{{ input }}"}]},
        response_path="choices.0.message.content",
    )

    assert await target.invoke("hi") == "hello"
    assert json.loads(seen[0].content) == {"messages": [{"role": "user", "content": "hi"}]}
    assert seen[0].headers["Authorization"] == "Bearer t"
    await target.aclose()


async def test_default_body_wraps_input_and_raw_body_is_returned() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"input": "hi"}
        return httpx.Response(200, text="plain reply")

    assert await _target(handler).invoke("hi") == "plain reply"


async def test_json_response_without_path_is_parsed() -> None:
    target = _target(lambda _: httpx.Response(200, json={"reply": "x"}))

    assert await target.invoke("hi") == {"reply": "x"}


@pytest.mark.parametrize(
    ("response", "error_fragment"),
    [
        (httpx.Response(503, text="overloaded"), "returned HTTP 503: overloaded"),
        (httpx.Response(200, text="not json"), "not valid JSON"),
    ],
)
async def test_unusable_responses_raise_target_error(
    response: httpx.Response, error_fragment: str
) -> None:
    target = _target(lambda _: response, response_path="reply")

    with pytest.raises(TargetError, match=error_fragment):
        await target.invoke("hi")


async def test_transport_failure_raises_target_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(TargetError, match=r"request to .* failed"):
        await _target(handler).invoke("hi")


@pytest.mark.parametrize(
    ("template", "test_input", "expected"),
    [
        ("{{ input }}", {"a": 1}, {"a": 1}),
        ("{{input}}", 3, 3),
        ("Question: {{ input }}", "why?", "Question: why?"),
        ("Data: {{ input }}", {"a": 1}, 'Data: {"a": 1}'),
        ({"k": ["{{ input }}", 5, None]}, "x", {"k": ["x", 5, None]}),
    ],
)
def test_render_template(template: JsonValue, test_input: JsonValue, expected: JsonValue) -> None:
    assert render_template(template, test_input) == expected


def test_extract_path_reports_missing_segment() -> None:
    with pytest.raises(TargetError, match="segment '5' not found"):
        extract_path({"items": [1, 2]}, "items.5")
