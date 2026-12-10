"""Data summaries: the totals a pipeline publishes for charts, and `pipeline-summaries`.

Each pipeline may write `<summary_root>/<name>/summary.json` (docs/summary-contract.md):
a few series of (time, category, number) points, such as daily spend per category. They
are totals for charts, never records: categories are short lowercase identifiers, so a
merchant's name, a description or an ID has nowhere to go but a key, and the contract
documents that keys are categories only.

    pipeline-summaries           a values-free table: series, point counts, date range
    pipeline-summaries --json    every validated summary, for the Mac app

Summaries live in their own folder tree and group (`pipeline-summary`), separate from the
status files, so the `monitor` login that reads statuses can't read them, and the
`monitor-data` login that reads them can't read anything else.

The Mac app validates the output again with `parse_summary_report` and keeps it in memory
only. Stdlib only, Python 3.11+: this module runs on the Pi's system Python.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pipeline_monitor.contract import (
    NAME_RE,
    ContractError,
    _choice,
    _int,
    _obj,
    parse_timestamp,
)

SCHEMA_VERSION = 1
REPORT_VERSION = 1
MAX_SUMMARY_BYTES = 1024 * 1024
MAX_SERIES = 8
MAX_POINTS = 5000  # per series: 90 days x 50 categories, or 200 days of hours
MAX_KEYS = 50  # distinct categories per series
MAX_ABS_VALUE = 1e9
MAX_PIPELINES = 20

GRAINS = frozenset({"hour", "day", "week", "month"})
UNITS = frozenset({"usd", "count", "minutes", "hours", "percent"})
SERIES_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SUMMARY_ERRORS = frozenset({"missing", "invalid", "unreadable", "too_large"})
MAX_DETAIL = 200

When = date | datetime


@dataclass(frozen=True)
class Point:
    t: When  # a date for day/week/month; a timestamp with offset for hour
    k: str | None  # category key; None for a single-line series
    v: float


@dataclass(frozen=True)
class Series:
    name: str
    grain: str
    unit: str
    points: tuple[Point, ...]

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(sorted({p.k for p in self.points if p.k is not None}))


@dataclass(frozen=True)
class PipelineSummary:
    pipeline: str
    updated_at: datetime
    series: tuple[Series, ...]


# --- contract --------------------------------------------------------------------------


def _when(value: Any, field: str, grain: str) -> When:
    if grain == "hour":
        return parse_timestamp(value, field)
    if not isinstance(value, str) or len(value) != 10:
        raise ContractError(f"{field}: expected a date (YYYY-MM-DD)")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ContractError(f"{field}: expected a date (YYYY-MM-DD)") from None
    if grain == "week" and day.weekday() != 0:
        raise ContractError(f"{field}: a week starts on a Monday")
    if grain == "month" and day.day != 1:
        raise ContractError(f"{field}: a month starts on its 1st")
    return day


def _value(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ContractError(f"{field}: expected a number")
    number = float(value)
    if not math.isfinite(number) or abs(number) > MAX_ABS_VALUE:
        raise ContractError(f"{field}: out of range")
    return number


def _parse_series(value: Any, field: str) -> Series:
    doc = _obj(value, field, {"name", "grain", "unit", "points"})
    name = doc["name"]
    if not isinstance(name, str) or not SERIES_RE.fullmatch(name):
        raise ContractError(f"{field}.name: expected a lowercase identifier")
    grain = _choice(doc["grain"], f"{field}.grain", GRAINS)
    unit = _choice(doc["unit"], f"{field}.unit", UNITS)
    raw = doc["points"]
    if not isinstance(raw, list) or len(raw) > MAX_POINTS:
        raise ContractError(f"{field}.points: expected a list of at most {MAX_POINTS}")
    points, seen = [], set()
    for i, item in enumerate(raw):
        where = f"{field}.points[{i}]"
        if not isinstance(item, list) or len(item) != 3:
            raise ContractError(f"{where}: expected [time, key, value]")
        t, k, v = item
        if k is not None and (not isinstance(k, str) or not KEY_RE.fullmatch(k)):
            raise ContractError(f"{where}: key must be a lowercase category identifier or null")
        point = Point(_when(t, where, grain), k, _value(v, where))
        if (point.t, point.k) in seen:
            raise ContractError(f"{where}: duplicate time and key")
        seen.add((point.t, point.k))
        points.append(point)
    series = Series(name, grain, unit, tuple(points))
    if len(series.keys) > MAX_KEYS:
        raise ContractError(f"{field}: more than {MAX_KEYS} keys")
    return series


def parse_summary(doc: Any, *, expected_name: str | None = None) -> PipelineSummary:
    doc = _obj(doc, "summary", {"schema_version", "pipeline", "updated_at", "series"})
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ContractError(f"schema_version: expected {SCHEMA_VERSION}")
    name = doc["pipeline"]
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ContractError("pipeline: expected a short lowercase name")
    if expected_name is not None and name != expected_name:
        raise ContractError("pipeline: doesn't match its folder name")
    raw = doc["series"]
    if not isinstance(raw, list) or len(raw) > MAX_SERIES:
        raise ContractError(f"series: expected a list of at most {MAX_SERIES}")
    series = tuple(_parse_series(s, f"series[{i}]") for i, s in enumerate(raw))
    if len({s.name for s in series}) != len(series):
        raise ContractError("series: names must be unique")
    return PipelineSummary(name, parse_timestamp(doc["updated_at"], "updated_at"), series)


def summary_to_dict(s: PipelineSummary) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "pipeline": s.pipeline,
        "updated_at": s.updated_at.isoformat(),
        "series": [
            {
                "name": x.name,
                "grain": x.grain,
                "unit": x.unit,
                "points": [[p.t.isoformat(), p.k, p.v] for p in x.points],
            }
            for x in s.series
        ],
    }


# --- report (what --json prints and the Mac app reads) ---------------------------------


@dataclass(frozen=True)
class SummaryEntry:
    name: str
    summary: PipelineSummary | None
    error: str | None  # one of SUMMARY_ERRORS
    detail: str | None  # which field broke the contract; never a value


@dataclass(frozen=True)
class SummaryReport:
    collected_at: datetime
    pipelines: tuple[SummaryEntry, ...]


def summary_report_to_dict(report: SummaryReport) -> dict:
    return {
        "report_version": REPORT_VERSION,
        "collected_at": report.collected_at.isoformat(),
        "pipelines": [
            {
                "name": e.name,
                "summary": None if e.summary is None else summary_to_dict(e.summary),
                "error": e.error,
                "detail": e.detail,
            }
            for e in report.pipelines
        ],
    }


def parse_summary_report(doc: Any) -> SummaryReport:
    """Validate everything again: the Mac app treats the Pi's output as untrusted."""
    doc = _obj(doc, "report", {"report_version", "collected_at", "pipelines"})
    _int(doc["report_version"], "report_version", minimum=REPORT_VERSION, maximum=REPORT_VERSION)
    raw = doc["pipelines"]
    if not isinstance(raw, list) or len(raw) > MAX_PIPELINES:
        raise ContractError(f"pipelines: expected a list of at most {MAX_PIPELINES}")
    entries = []
    for i, item in enumerate(raw):
        where = f"pipelines[{i}]"
        e = _obj(item, where, {"name", "summary", "error", "detail"})
        name = e["name"]
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ContractError(f"{where}.name: expected a short lowercase name")
        error = (
            None if e["error"] is None else _choice(e["error"], f"{where}.error", SUMMARY_ERRORS)
        )
        detail = e["detail"]
        if detail is not None and (not isinstance(detail, str) or len(detail) > MAX_DETAIL):
            raise ContractError(f"{where}.detail: expected short text")
        summary = None if e["summary"] is None else parse_summary(e["summary"], expected_name=name)
        if (summary is None) == (error is None):
            raise ContractError(f"{where}: needs exactly one of summary and error")
        entries.append(SummaryEntry(name, summary, error, detail))
    return SummaryReport(parse_timestamp(doc["collected_at"], "collected_at"), tuple(entries))


# --- the command on the Pi -------------------------------------------------------------


def read_summary(summary_root: Path, name: str) -> SummaryEntry:
    from pipeline_monitor.collect import read_json_file

    doc, error, detail = read_json_file(summary_root / name / "summary.json", MAX_SUMMARY_BYTES)
    if error:
        return SummaryEntry(name, None, error, detail)
    try:
        return SummaryEntry(name, parse_summary(doc, expected_name=name), None, None)
    except ContractError as exc:
        return SummaryEntry(name, None, "invalid", str(exc)[:MAX_DETAIL])


def collect_summaries(config, *, now: datetime) -> SummaryReport:
    return SummaryReport(
        now, tuple(read_summary(config.summary_root, p.name) for p in config.pipelines)
    )


def _table_time(t: date | datetime) -> str:
    """Hourly points in local time, like `updated`; dates (day, week, month) as they are."""
    if isinstance(t, datetime):
        return f"{t.astimezone():%Y-%m-%d %H:%M}"
    return t.isoformat()


def format_table(report: SummaryReport) -> str:
    """Names, counts and date ranges only: safe to paste."""
    lines = []
    for e in report.pipelines:
        if e.summary is None:
            detail = f" ({e.detail})" if e.detail else ""
            lines.append(f"{e.name}: {e.error}{detail}")
            continue
        s = e.summary
        lines.append(f"{e.name}: updated {s.updated_at.astimezone():%Y-%m-%d %H:%M}")
        for x in s.series:
            span = ""
            if x.points:
                times = sorted(p.t for p in x.points)
                span = f", {_table_time(times[0])} to {_table_time(times[-1])}"
            lines.append(
                f"  {x.name} ({x.grain}, {x.unit}): {len(x.points)} points, "
                f"{len(x.keys)} keys{span}"
            )
        if not s.series:
            lines.append("  (no series)")
    if not report.pipelines:
        lines.append("(no pipelines configured in the monitor config)")
    if any(e.detail == "permission denied" for e in report.pipelines):
        lines.append("")
        lines.append(
            "Summaries are readable only by the pipeline-summary group. "
            "Run: sudo -u monitor-data pipeline-summaries"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from pipeline_monitor.collect import DEFAULT_CONFIG, ConfigError, load_config

    parser = argparse.ArgumentParser(
        prog="pipeline-summaries", description="Show the data summaries pipelines publish."
    )
    parser.add_argument("--json", action="store_true", help="print every summary as JSON")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help=argparse.SUPPRESS)
    parser.add_argument(
        "--print-writers",
        action="store_true",
        help=argparse.SUPPRESS,  # for setup.sh: "<name> <user>" per configured pipeline
    )
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"pipeline-summaries: {exc}", file=sys.stderr)
        return 2
    if args.print_writers:
        for p in config.pipelines:
            print(p.name, p.user)
        return 0
    report = collect_summaries(config, now=datetime.now(UTC))
    if args.json:
        json.dump(summary_report_to_dict(report), sys.stdout, separators=(",", ":"))
        sys.stdout.write("\n")
        return 0
    print(format_table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
