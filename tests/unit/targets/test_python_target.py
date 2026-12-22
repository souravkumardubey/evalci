import threading
from pathlib import Path

import pytest

from evalsentry.config import PythonTargetConfig
from evalsentry.errors import ConfigError
from evalsentry.targets import PythonTarget

MODULE_SOURCE = """
import threading

def sync_echo(value):
    return {"echo": value, "thread": threading.get_ident()}

async def async_upper(value):
    return value.upper()

NOT_CALLABLE = 42
"""


@pytest.fixture(autouse=True)
def fake_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "fake_app.py").write_text(MODULE_SOURCE)
    monkeypatch.syspath_prepend(str(tmp_path))


def _target(function: str) -> PythonTarget:
    return PythonTarget(PythonTargetConfig(type="python", function=function))


async def test_sync_function_runs_off_the_event_loop_thread() -> None:
    result = await _target("fake_app:sync_echo").invoke("hi")

    assert isinstance(result, dict)
    assert result["echo"] == "hi"
    assert result["thread"] != threading.get_ident()


async def test_async_function_is_awaited() -> None:
    assert await _target("fake_app:async_upper").invoke("hi") == "HI"


@pytest.mark.parametrize(
    ("function", "error_fragment"),
    [
        ("missing_module:fn", "cannot import 'missing_module'"),
        ("fake_app:missing", "'missing' is not a callable"),
        ("fake_app:NOT_CALLABLE", "'NOT_CALLABLE' is not a callable"),
    ],
)
def test_unresolvable_function_is_a_config_error(function: str, error_fragment: str) -> None:
    with pytest.raises(ConfigError, match=error_fragment):
        _target(function)
