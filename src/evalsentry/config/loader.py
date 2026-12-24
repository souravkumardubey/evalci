"""Load eval suites from YAML files, with tests optionally read from CSV or JSONL."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import TypeAdapter, ValidationError

from evalsentry.config.schema import Suite, TestCase, TestSource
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
    data = _merge_test_sources(data, path)

    try:
        return Suite.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: invalid suite\n{_format_errors(exc)}") from exc


def _merge_test_sources(data: dict[str, Any], suite_path: Path) -> dict[str, Any]:
    raw_sources = data.get("tests_from")
    if not raw_sources:
        return data
    try:
        sources = TypeAdapter(list[TestSource]).validate_python(raw_sources)
    except ValidationError as exc:
        details = _format_errors(exc).replace("  - ", "  - tests_from.")
        raise ConfigError(f"{suite_path}: invalid suite\n{details}") from exc

    loaded: list[dict[str, Any]] = []
    for source in sources:
        loaded += load_test_source(suite_path.parent / source.path, source)
    tests = data.get("tests") or []
    if not isinstance(tests, list):
        return data  # let schema validation report the malformed `tests`
    return {**data, "tests": [*tests, *loaded]}


def load_test_source(path: Path, source: TestSource) -> list[dict[str, Any]]:
    """Read test cases from a CSV or JSONL file, validating each row.

    Rows are returned as plain dicts so the suite-level checks (unique ids,
    every test has an assertion) still apply to the combined test list.
    """
    if path.suffix == ".jsonl":
        rows = _read_jsonl(path)
    elif path.suffix == ".csv":
        rows = _read_csv(path, source)
    else:
        raise ConfigError(f"{path}: tests_from supports .csv and .jsonl files")

    tests = []
    for line, row in rows:
        if source.tags:
            row = {**row, "tags": [*source.tags, *row.get("tags", [])]}
        try:
            TestCase.model_validate(row)
        except ValidationError as exc:
            raise ConfigError(f"{path}:{line}: invalid test\n{_format_errors(exc)}") from exc
        tests.append(row)
    return tests


def _read_jsonl(path: Path) -> list[tuple[int, dict[str, Any]]]:
    rows: list[tuple[int, dict[str, Any]]] = []
    for line, text in enumerate(_read_text(path).splitlines(), start=1):
        if not text.strip():
            continue
        try:
            row = json.loads(text)
        except ValueError as exc:
            raise ConfigError(f"{path}:{line}: invalid JSON ({exc})") from exc
        if not isinstance(row, dict):
            raise ConfigError(f"{path}:{line}: expected a JSON object")
        rows.append((line, row))
    return rows


def _read_csv(path: Path, source: TestSource) -> list[tuple[int, dict[str, Any]]]:
    # utf-8-sig drops the byte-order mark spreadsheets often write.
    reader = csv.DictReader(io.StringIO(_read_text(path, encoding="utf-8-sig")))
    if "input" not in (reader.fieldnames or []):
        raise ConfigError(f"{path}: CSV needs an `input` column")
    stem = re.sub(r"[^A-Za-z0-9_.-]", "-", path.stem).strip("-.") or "row"

    rows: list[tuple[int, dict[str, Any]]] = []
    for row in reader:
        line = reader.line_num
        test: dict[str, Any] = {
            "id": (row.get("id") or "").strip() or f"{stem}-{len(rows) + 1}",
            "input": row["input"],
        }
        if description := (row.get("description") or "").strip():
            test["description"] = description
        if expected := row.get("expected"):
            test["assert"] = [{"type": source.expected_as, "value": expected}]
        rows.append((line, test))
    return rows


def _read_text(path: Path, encoding: str = "utf-8") -> str:
    try:
        return path.read_text(encoding=encoding)
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read file ({exc.strerror})") from exc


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
