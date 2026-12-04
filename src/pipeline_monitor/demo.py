"""A synthetic report for `pipeline-monitor app --demo` and the tests. No real data."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from pipeline_monitor.report import Report, parse_report


def _runs(
    rng: random.Random,
    *,
    now: datetime,
    hour: int,
    count: int,
    skip_recent_days: int = 0,
    fail_days: frozenset[int] = frozenset(),
    failed_step: str = "fetch",
    error_type: str = "ApiError",
    dbt_pass: int,
    warn_days: frozenset[int] = frozenset(),
) -> list[dict]:
    runs = []
    today = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if today > now:
        today -= timedelta(days=1)
    for day in range(skip_recent_days, skip_recent_days + count):
        start = today - timedelta(days=day) + timedelta(seconds=rng.randint(0, 20))
        if day in fail_days:
            finish = start + timedelta(seconds=rng.randint(20, 60))
            runs.append(
                {
                    "started_at": start.isoformat(),
                    "finished_at": finish.isoformat(),
                    "status": "failure",
                    "trigger": "schedule",
                    "failed_step": failed_step,
                    "error_type": error_type,
                }
            )
            continue
        warned = 1 if day in warn_days else 0
        runs.append(
            {
                "started_at": start.isoformat(),
                "finished_at": (start + timedelta(seconds=rng.randint(70, 200))).isoformat(),
                "status": "success",
                "trigger": "manual" if day == count - 1 else "schedule",
                "rows_synced": rng.randint(0, 12),
                "dbt": {
                    "pass": dbt_pass - warned,
                    "warn": warned,
                    "error": 0,
                    "skip": 0,
                    "failed_tests": ["uncategorized_share"] if warned else [],
                },
            }
        )
    return runs


def demo_report(now: datetime | None = None) -> Report:
    now = now or datetime.now(UTC)
    rng = random.Random(7)
    boot = now - timedelta(hours=5, minutes=12)
    unit = {
        "active_state": "active",
        "sub_state": "running",
        "enabled": "enabled",
        "active_since": boot.isoformat(),
        "restarts": 0,
    }
    doc = {
        "report_version": 1,
        "collected_at": now.isoformat(),
        "host": {
            "uptime_seconds": (now - boot).total_seconds() + 40,
            "load_1m": 0.62,
            "memory_total_bytes": 3_977_000_000,
            "memory_available_bytes": 1_840_000_000,
            "disk_total_bytes": 62_000_000_000,
            "disk_free_bytes": 41_500_000_000,
            "temperature_celsius": 51.3,
        },
        "pipelines": [
            {
                "name": "cards",
                "unit_name": "cards-daemon.service",
                "unit": unit | {"memory_bytes": 412_000_000, "cpu_seconds": 3120.4},
                "status": {
                    "schema_version": 1,
                    "pipeline": "cards",
                    "updated_at": now.isoformat(),
                    "expected_interval_hours": 24,
                    "auth": {"ok": True, "checked_at": now.isoformat(), "error_code": None},
                    "runs": _runs(
                        rng,
                        now=now,
                        hour=18,
                        count=30,
                        fail_days=frozenset({4, 5}),
                        failed_step="sync",
                        error_type="RateLimitError",
                        dbt_pass=48,
                        warn_days=frozenset({0, 1, 2}),
                    ),
                },
                "status_error": None,
                "status_detail": None,
            },
            {
                "name": "sleep",
                "unit_name": "sleep-daemon.service",
                "unit": unit | {"memory_bytes": 388_000_000, "cpu_seconds": 2954.0},
                "status": {
                    "schema_version": 1,
                    "pipeline": "sleep",
                    "updated_at": (now - timedelta(hours=30)).isoformat(),
                    "expected_interval_hours": 24,
                    "auth": {
                        "ok": False,
                        "checked_at": (now - timedelta(hours=6)).isoformat(),
                        "error_code": "invalid_grant",
                    },
                    "runs": _runs(
                        rng,
                        now=now,
                        hour=14,
                        count=21,
                        fail_days=frozenset({0}),
                        failed_step="refresh_token",
                        error_type="AuthError",
                        dbt_pass=52,
                    ),
                },
                "status_error": None,
                "status_detail": None,
            },
            {
                "name": "weather",
                "unit_name": "weather-daemon.service",
                "unit": unit | {"memory_bytes": 96_000_000, "cpu_seconds": 40.2},
                "status": None,
                "status_error": "missing",
                "status_detail": None,
            },
        ],
    }
    return parse_report(doc)
