"""JSON Schema for suite files, for editor validation and AI assistants.

Point editors at it with a first line in the suite file::

    # yaml-language-server: $schema=<SCHEMA_URL>
"""

from __future__ import annotations

import json
from typing import Any

from evalsentry.assertions import registered_types
from evalsentry.assertions.registry import assertion_class
from evalsentry.config.schema import Suite

SCHEMA_URL = (
    "https://raw.githubusercontent.com/souravkumardubey/evalsentry/main/schema/suite.schema.json"
)


def suite_json_schema() -> dict[str, Any]:
    """Schema of a suite file, with per-type checks for every registered assertion.

    Pydantic describes assertions generically (a ``type`` plus any params);
    here each known type gets its exact params, so an editor flags a typo in
    ``type`` or a missing ``rubric`` the same way ``evalsentry validate`` does.
    """
    schema = Suite.model_json_schema(by_alias=True)
    defs: dict[str, Any] = schema["$defs"]
    types = registered_types()

    rules = []
    for name in types:
        params = assertion_class(name).model_json_schema(by_alias=True)
        for def_name, definition in params.pop("$defs", {}).items():
            defs.setdefault(def_name, definition)
        params["properties"] = {"type": {"const": name}, **params.get("properties", {})}
        params.pop("title", None)
        rules.append({"if": {"properties": {"type": {"const": name}}}, "then": params})

    defs["AssertionSpec"] = {
        "title": "Assertion",
        "description": "A check on the output; `type` selects it, other keys are params.",
        "type": "object",
        "properties": {"type": {"enum": types}},
        "required": ["type"],
        "allOf": rules,
    }
    _drop_url_formats(schema)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_URL,
        **schema,
    }


def suite_json_schema_text() -> str:
    return json.dumps(suite_json_schema(), indent=2, sort_keys=True) + "\n"


def _drop_url_formats(node: Any) -> None:
    # URLs are often written as "${BOT_URL}/chat" and only become valid after
    # env interpolation, so editors must not reject them as malformed URIs.
    if isinstance(node, dict):
        if node.get("format") == "uri":
            del node["format"]
        for value in node.values():
            _drop_url_formats(value)
    elif isinstance(node, list):
        for value in node:
            _drop_url_formats(value)
