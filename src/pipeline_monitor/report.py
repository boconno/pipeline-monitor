"""The report `pipelines --json` prints on the Pi and the Mac app reads.

It carries raw state only (systemd, host, validated status files). Health is worked out
by whoever reads it, with their own clock, so a report that's a while old still shows
staleness correctly. The Mac app treats the report as untrusted: `parse_report` validates
every field again.

Stdlib only, Python 3.11+.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pipeline_monitor.contract import (
    NAME_RE,
    TIMER_RE,
    UNIT_RE,
    ContractError,
    PipelineStatus,
    parse_status,
    parse_timestamp,
    status_to_dict,
)
from pipeline_monitor.health import Assessment, HostState, UnitState, assess_pipeline

REPORT_VERSION = 1
MAX_PIPELINES = 20
STATUS_ERRORS = frozenset({"missing", "invalid", "unreadable", "too_large"})
MAX_DETAIL = 200
MAX_STATE = 32


@dataclass(frozen=True)
class PipelineReport:
    name: str
    unit_name: str
    unit: UnitState | None
    status: PipelineStatus | None
    status_error: str | None  # one of STATUS_ERRORS
    status_detail: str | None  # which field broke the contract; never a value
    timer_name: str | None = None  # set for a job started by a systemd timer
    timer: UnitState | None = None


def assess(p: PipelineReport, now: datetime) -> Assessment:
    """Health of one pipeline in a report. The Pi's table and the Mac app both use this."""
    return assess_pipeline(
        unit=p.unit,
        status=p.status,
        status_error=p.status_error,
        now=now,
        scheduled=p.timer_name is not None,
        timer=p.timer,
    )


@dataclass(frozen=True)
class Report:
    collected_at: datetime
    host: HostState
    pipelines: tuple[PipelineReport, ...]


# --- to JSON ---------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def report_to_dict(report: Report) -> dict[str, Any]:
    h = report.host
    return {
        "report_version": REPORT_VERSION,
        "collected_at": _iso(report.collected_at),
        "host": {
            "uptime_seconds": h.uptime_seconds,
            "load_1m": h.load_1m,
            "memory_total_bytes": h.memory_total_bytes,
            "memory_available_bytes": h.memory_available_bytes,
            "disk_total_bytes": h.disk_total_bytes,
            "disk_free_bytes": h.disk_free_bytes,
            "temperature_celsius": h.temperature_celsius,
        },
        "pipelines": [
            {
                "name": p.name,
                "unit_name": p.unit_name,
                "unit": _unit_to_dict(p.unit),
                "status": None if p.status is None else status_to_dict(p.status),
                "status_error": p.status_error,
                "status_detail": p.status_detail,
                # Only for timer jobs, so a daemon's entry stays as it was.
                **(
                    {"timer_name": p.timer_name, "timer": _unit_to_dict(p.timer)}
                    if p.timer_name is not None
                    else {}
                ),
            }
            for p in report.pipelines
        ],
    }


def _unit_to_dict(unit: UnitState | None) -> dict[str, Any] | None:
    if unit is None:
        return None
    return {
        "active_state": unit.active_state,
        "sub_state": unit.sub_state,
        "enabled": unit.enabled,
        "active_since": _iso(unit.active_since),
        "memory_bytes": unit.memory_bytes,
        "cpu_seconds": unit.cpu_seconds,
        "restarts": unit.restarts,
    }


# --- from JSON (untrusted) -------------------------------------------------------------


def _keys(value: Any, field: str, keys: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ContractError(f"{field}: expected an object")
    if set(value) != keys:
        raise ContractError(f"{field}: unexpected or missing keys")
    return value


def _num(value: Any, field: str, *, integer: bool = False) -> float | int | None:
    if value is None:
        return None
    ok_types = int if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, ok_types):
        raise ContractError(f"{field}: expected a number")
    if not math.isfinite(value) or value < (-100 if field.endswith("celsius") else 0):
        raise ContractError(f"{field}: out of range")
    return value


def _word(value: Any, field: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value or len(value) > MAX_STATE:
        raise ContractError(f"{field}: expected a short word")
    if not value.replace("-", "").replace("_", "").isalnum():
        raise ContractError(f"{field}: expected a short word")
    return value


def _parse_unit(value: Any, field: str) -> UnitState | None:
    if value is None:
        return None
    keys = {"active_state", "sub_state", "enabled", "active_since"}
    keys |= {"memory_bytes", "cpu_seconds", "restarts"}
    doc = _keys(value, field, keys)
    since = doc["active_since"]
    return UnitState(
        active_state=_word(doc["active_state"], f"{field}.active_state"),
        sub_state=_word(doc["sub_state"], f"{field}.sub_state"),
        enabled=_word(doc["enabled"], f"{field}.enabled", nullable=True),
        active_since=None if since is None else parse_timestamp(since, f"{field}.active_since"),
        memory_bytes=_num(doc["memory_bytes"], f"{field}.memory_bytes", integer=True),
        cpu_seconds=_num(doc["cpu_seconds"], f"{field}.cpu_seconds"),
        restarts=_num(doc["restarts"], f"{field}.restarts", integer=True),
    )


def _parse_host(value: Any) -> HostState:
    fields = [
        "uptime_seconds",
        "load_1m",
        "memory_total_bytes",
        "memory_available_bytes",
        "disk_total_bytes",
        "disk_free_bytes",
        "temperature_celsius",
    ]
    doc = _keys(value, "host", set(fields))
    return HostState(**{f: _num(doc[f], f"host.{f}", integer=f.endswith("_bytes")) for f in fields})


_PIPELINE_KEYS = {"name", "unit_name", "unit", "status", "status_error", "status_detail"}
_TIMER_KEYS = {"timer_name", "timer"}


def _parse_pipeline(value: Any, field: str) -> PipelineReport:
    timed = isinstance(value, dict) and "timer_name" in value
    doc = _keys(value, field, _PIPELINE_KEYS | (_TIMER_KEYS if timed else set()))
    name = doc["name"]
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ContractError(f"{field}.name: expected a short lowercase name")
    unit_name = doc["unit_name"]
    if not isinstance(unit_name, str) or not UNIT_RE.fullmatch(unit_name):
        raise ContractError(f"{field}.unit_name: expected a systemd unit name")
    timer_name = doc.get("timer_name")
    if timed and (not isinstance(timer_name, str) or not TIMER_RE.fullmatch(timer_name)):
        raise ContractError(f"{field}.timer_name: expected a systemd timer name")
    error = doc["status_error"]
    if error is not None and error not in STATUS_ERRORS:
        raise ContractError(f"{field}.status_error: unexpected value")
    detail = doc["status_detail"]
    if detail is not None and (not isinstance(detail, str) or len(detail) > MAX_DETAIL):
        raise ContractError(f"{field}.status_detail: expected short text")
    status = None if doc["status"] is None else parse_status(doc["status"], expected_name=name)
    if (status is None) == (error is None):
        raise ContractError(f"{field}: exactly one of status and status_error must be set")
    return PipelineReport(
        name=name,
        unit_name=unit_name,
        unit=_parse_unit(doc["unit"], f"{field}.unit"),
        status=status,
        status_error=error,
        status_detail=detail,
        timer_name=timer_name,
        timer=_parse_unit(doc["timer"], f"{field}.timer") if timed else None,
    )


def parse_report(value: Any) -> Report:
    """Validate a report from the Pi. Raises ContractError."""
    doc = _keys(value, "report", {"report_version", "collected_at", "host", "pipelines"})
    if doc["report_version"] != REPORT_VERSION:
        raise ContractError(f"report.report_version: expected {REPORT_VERSION}")
    pipelines = doc["pipelines"]
    if not isinstance(pipelines, list) or len(pipelines) > MAX_PIPELINES:
        raise ContractError(f"report.pipelines: expected a list of at most {MAX_PIPELINES}")
    parsed = tuple(_parse_pipeline(p, f"report.pipelines[{i}]") for i, p in enumerate(pipelines))
    if len({p.name for p in parsed}) != len(parsed):
        raise ContractError("report.pipelines: duplicate names")
    return Report(
        collected_at=parse_timestamp(doc["collected_at"], "report.collected_at"),
        host=_parse_host(doc["host"]),
        pipelines=parsed,
    )
