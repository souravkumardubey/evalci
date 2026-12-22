"""Smoke test against the real OpenAI API. Run with: OPENAI_API_KEY=... pytest -m live"""

import json
import os

import pytest

from evalsentry.llm import ChatRequest, Message, OpenAICompatibleClient

pytestmark = pytest.mark.live


@pytest.mark.skipif("OPENAI_API_KEY" not in os.environ, reason="OPENAI_API_KEY not set")
async def test_structured_completion_round_trip() -> None:
    client = OpenAICompatibleClient(api_key=os.environ["OPENAI_API_KEY"])
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "integer"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    try:
        response = await client.complete(
            ChatRequest(
                model=os.environ.get("EVALSENTRY_LIVE_MODEL", "gpt-4o-mini"),
                messages=(Message("user", "What is 2 + 2?"),),
                json_schema=schema,
            )
        )
    finally:
        await client.aclose()

    assert json.loads(response.content) == {"answer": 4}
    assert response.usage.input_tokens > 0
