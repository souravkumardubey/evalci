"""Machine-readable run report, e.g. for CI artifacts."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from evalci.models import RunResult, TestStatus

REPORT_SCHEMA_VERSION = 1


def run_to_dict(run: RunResult) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "run_id": run.run_id,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat(),
        "duration_s": run.duration_s,
        "ok": run.ok,
        "summary": {
            "total": len(run.results),
            **{status.value: run.count(status) for status in TestStatus},
        },
        "results": [
            {
                "suite": r.suite,
                "test_id": r.test_id,
                "status": r.status.value,
                "output": r.output,
                "latency_ms": r.latency_ms,
                "error": r.error,
                "assertions": [asdict(a) for a in r.assertions],
            }
            for r in run.results
        ],
    }


def run_to_json(run: RunResult) -> str:
    return json.dumps(run_to_dict(run), indent=2)
