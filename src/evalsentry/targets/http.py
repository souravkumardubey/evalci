"""Target that sends test inputs to an HTTP endpoint."""

from __future__ import annotations

import json
import re

import httpx
from pydantic import JsonValue

from evalsentry.config.schema import HttpTargetConfig
from evalsentry.errors import TargetError

_PLACEHOLDER = re.compile(r"\{\{\s*input\s*\}\}")
_ERROR_BODY_PREVIEW_CHARS = 200
DEFAULT_BODY: JsonValue = {"input": "{{ input }}"}


class HttpTarget:
    def __init__(
        self, config: HttpTargetConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._config = config
        # Timeouts are enforced by the runner per test, so httpx must not cut requests short.
        self._client = httpx.AsyncClient(headers=config.headers, timeout=None, transport=transport)

    async def invoke(self, test_input: JsonValue) -> JsonValue:
        body = self._config.body if self._config.body is not None else DEFAULT_BODY
        try:
            response = await self._client.request(
                self._config.method,
                str(self._config.url),
                json=render_template(body, test_input),
            )
        except httpx.HTTPError as exc:
            raise TargetError(f"request to {self._config.url} failed: {exc}") from exc

        if response.is_error:
            preview = response.text[:_ERROR_BODY_PREVIEW_CHARS]
            raise TargetError(f"{self._config.url} returned HTTP {response.status_code}: {preview}")

        if self._config.response_path is None:
            return _parse_body(response)
        return extract_path(_parse_json(response), self._config.response_path)

    async def aclose(self) -> None:
        await self._client.aclose()


def render_template(template: JsonValue, test_input: JsonValue) -> JsonValue:
    """Substitute ``{{ input }}`` placeholders throughout a JSON template.

    A string that is exactly the placeholder becomes the input value itself,
    preserving its JSON type; a placeholder embedded in longer text is
    replaced by the input's text form.
    """
    if isinstance(template, str):
        if _PLACEHOLDER.fullmatch(template.strip()):
            return test_input
        as_text = test_input if isinstance(test_input, str) else json.dumps(test_input)
        return _PLACEHOLDER.sub(lambda _: as_text, template)
    if isinstance(template, list):
        return [render_template(item, test_input) for item in template]
    if isinstance(template, dict):
        return {key: render_template(value, test_input) for key, value in template.items()}
    return template


def extract_path(document: JsonValue, path: str) -> JsonValue:
    """Follow a dotted path such as ``choices.0.message.content``."""
    current = document
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit() and int(segment) < len(current):
            current = current[int(segment)]
        else:
            raise TargetError(f"response_path {path!r}: segment {segment!r} not found")
    return current


def _parse_body(response: httpx.Response) -> JsonValue:
    if "json" in response.headers.get("content-type", ""):
        return _parse_json(response)
    return response.text


def _parse_json(response: httpx.Response) -> JsonValue:
    try:
        parsed: JsonValue = response.json()
    except ValueError as exc:
        raise TargetError("response body is not valid JSON") from exc
    return parsed
