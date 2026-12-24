from collections.abc import Iterator

import pytest

from evalsentry.assertions import registry


@pytest.fixture(autouse=True)
def _isolated_assertion_registry() -> Iterator[None]:
    """Undo assertion types registered by a test, so they can't leak into others."""
    snapshot = dict(registry._REGISTRY)
    yield
    registry._REGISTRY.clear()
    registry._REGISTRY.update(snapshot)
