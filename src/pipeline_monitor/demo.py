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


# --- data summaries (synthetic) --------------------------------------------------------

_DEMO_CATEGORIES = {
    "groceries": 38.0,
    "restaurants": 26.0,
    "coffee": 6.0,
    "food_delivery": 22.0,
    "rideshare": 15.0,
    "subscriptions": 12.0,
    "travel": 140.0,
    "electronics": 90.0,
}


def demo_summaries(now: datetime | None = None):
    """Made-up totals in the summary contract's shape, for `app --demo` and the tests."""
    from pipeline_monitor.summary import parse_summary_report

    now = now or datetime.now(UTC)
    rng = random.Random(11)
    today = now.date()
    daily, weekly, monthly = [], {}, {}
    for back in range(89, -1, -1):
        day = today - timedelta(days=back)
        for category, typical in _DEMO_CATEGORIES.items():
            chance = 0.05 if typical > 80 else 0.35
            if rng.random() < chance:
                value = round(typical * rng.uniform(0.4, 1.6), 2)
                daily.append([day.isoformat(), category, value])
                week = (day - timedelta(days=day.weekday())).isoformat()
                weekly[(week, category)] = round(weekly.get((week, category), 0) + value, 2)
                month = day.replace(day=1).isoformat()
                monthly[month] = round(monthly.get(month, 0) + value, 2)
    hours_presence, hours_people = [], []
    start = now.replace(minute=0, second=0, microsecond=0) - timedelta(days=14)
    for h in range(14 * 24):
        t = start + timedelta(hours=h)
        local_hour = t.astimezone().hour
        busy = 7 <= local_hour <= 9 or 18 <= local_hour <= 23
        share = min(100.0, max(0.0, (70 if busy else 8) + rng.uniform(-15, 15)))
        hours_presence.append([t.isoformat(), None, round(share, 1)])
        hours_people.append([t.isoformat(), None, round(share / 100 * rng.uniform(0.8, 1.9), 2)])

    def entry(name, series):
        summary = {
            "schema_version": 1,
            "pipeline": name,
            "updated_at": now.isoformat(),
            "series": series,
        }
        return {"name": name, "summary": summary, "error": None, "detail": None}

    return parse_summary_report(
        {
            "report_version": 1,
            "collected_at": now.isoformat(),
            "pipelines": [
                entry(
                    "cards",
                    [
                        {
                            "name": "daily_spend_by_category",
                            "grain": "day",
                            "unit": "usd",
                            "points": daily,
                        },
                        {
                            "name": "weekly_spend_by_category",
                            "grain": "week",
                            "unit": "usd",
                            "points": [[w, k, v] for (w, k), v in sorted(weekly.items())],
                        },
                        {
                            "name": "monthly_spend",
                            "grain": "month",
                            "unit": "usd",
                            "points": [[m, None, v] for m, v in sorted(monthly.items())],
                        },
                    ],
                ),
                entry(
                    "sleep",
                    [
                        {
                            "name": "presence_share",
                            "grain": "hour",
                            "unit": "percent",
                            "points": hours_presence,
                        },
                        {
                            "name": "people_tracked",
                            "grain": "hour",
                            "unit": "count",
                            "points": hours_people,
                        },
                    ],
                ),
                {"name": "weather", "summary": None, "error": "missing", "detail": None},
            ],
        }
    )


def demo_dashboards(now: datetime | None = None):
    """A made-up spending dashboard in the metrics API's shape, for `app --demo` and tests."""
    from pipeline_monitor.dashboard import Dashboard, _months_back
    from pipeline_monitor.metrics import MetricInfo
    from pipeline_monitor.summary import Point, Series

    now = now or datetime.now(UTC)
    today = now.astimezone().date()
    rng = random.Random(23)
    cats = list(_DEMO_CATEGORIES)
    metrics = (
        MetricInfo("net_spend", "spending", "usd", "Net spend", None, ("category",)),
        MetricInfo("purchases", "spending", "count", "Purchases", None, ("category",)),
    )
    months = [_months_back(today, back) for back in range(12, -1, -1)]
    spend = [Point(m, None, round(rng.uniform(1800, 3200), 2)) for m in months]
    count = [Point(m, None, float(rng.randint(40, 90))) for m in months]
    monday = today - timedelta(days=today.weekday())
    weeks = [monday - timedelta(weeks=back) for back in range(25, -1, -1)]
    weekly = [Point(w, None, round(rng.uniform(350, 800), 2)) for w in weeks]
    split = [
        Point(m, c, round(_DEMO_CATEGORIES[c] * rng.uniform(2, 9), 2))
        for m in months[-6:]
        for c in cats
    ]
    return (
        Dashboard(
            "spending",
            metrics,
            (
                Series("net_spend", "month", "usd", tuple(spend)),
                Series("purchases", "month", "count", tuple(count)),
            ),
            Series("net_spend", "week", "usd", tuple(weekly)),
            Series("net_spend", "month", "usd", tuple(split)),
            "category",
        ),
    )
