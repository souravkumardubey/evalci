"""Checks applied to a target's output.

Importing this package registers the built-in assertion types.
"""

from evalsentry.assertions import builtin as _builtin  # noqa: F401  (registers built-ins)
from evalsentry.assertions import judge as _judge  # noqa: F401  (registers llm_judge)
from evalsentry.assertions.registry import (
    Assertion,
    AssertionResult,
    EvalContext,
    Observation,
    build_assertion,
    register_assertion,
    registered_types,
)

__all__ = [
    "Assertion",
    "AssertionResult",
    "EvalContext",
    "Observation",
    "build_assertion",
    "register_assertion",
    "registered_types",
]
