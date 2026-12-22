"""Load eval suites from YAML files."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from evalsentry.config.schema import Suite
from evalsentry.errors import ConfigError

SUITE_FILE_SUFFIXES = (".yaml", ".yml")

# ${VAR} or ${VAR:-default}; a leading "$" escapes it ($${VAR} -> ${VAR}).
_ENV_PATTERN = re.compile(r"\$(\$?)\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def load_suites(path: Path, env: Mapping[str, str] | None = None) -> list[Suite]:
    """Load one suite file, or every ``*.yaml``/``*.yml`` file in a directory."""
    files = _discover(path)
    return [load_suite(file, env) for file in files]


def load_suite(path: Path, env: Mapping[str, str] | None = None) -> Suite:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read file ({exc.strerror})") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML\n{exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")

    # Interpolate after parsing so env values can never alter YAML structure.
    data = _interpolate(raw, os.environ if env is None else env, path)

    try:
        return Suite.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: invalid suite\n{_format_errors(exc)}") from exc


def _discover(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    if path.is_dir():
        files = sorted(p for p in path.rglob("*") if p.suffix in SUITE_FILE_SUFFIXES)
        if not files:
            raise ConfigError(f"{path}: no suite files (*.yaml, *.yml) found")
        return files
    raise ConfigError(f"{path}: no such file or directory")


def _interpolate(value: Any, env: Mapping[str, str], path: Path) -> Any:
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: _resolve(m, env, path), value)
    if isinstance(value, list):
        return [_interpolate(item, env, path) for item in value]
    if isinstance(value, dict):
        return {key: _interpolate(item, env, path) for key, item in value.items()}
    return value


def _resolve(match: re.Match[str], env: Mapping[str, str], path: Path) -> str:
    escaped, name, default = match.groups()
    if escaped:
        return match.group(0)[1:]
    if name in env:
        return env[name]
    if default is not None:
        return default
    raise ConfigError(f"{path}: environment variable {name!r} is not set")


def _format_errors(exc: ValidationError) -> str:
    lines = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"  - {location}: {error['msg']}")
    return "\n".join(lines)
