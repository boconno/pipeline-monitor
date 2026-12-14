"""The status-file contract every pipeline writes and the monitor reads.

Each pipeline writes `<status_root>/<name>/status.json` after every run. The format is
documented in docs/status-contract.md. Validation is strict on purpose:

- Unknown keys are rejected, so a pipeline can't start leaking extra fields.
- Text fields are identifiers only (step names, exception class names, error codes,
  dbt test names): no spaces, so there is nowhere to put a message, an amount, a merchant
  or a health value.

Stdlib only, Python 3.11+: this module runs on the Pi's system Python.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

SCHEMA_VERSION = 1
MAX_RUNS = 30
MAX_FAILED_TESTS = 50

RUN_STATUSES = frozenset({"success", "failure", "canceled", "running"})
TRIGGERS = frozenset({"schedule", "manual", "retry", "unknown"})

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:/\-]{0,127}$")
UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@_.\-]{0,120}\.service$")
TIMER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@_.\-]{0,120}\.timer$")


class ContractError(ValueError):
    """A status document doesn't match the contract. Messages name fields, never values."""


@dataclass(frozen=True)
class DbtSummary:
    passed: int
    warned: int
    errored: int
    skipped: int
    failed_tests: tuple[str, ...]


@dataclass(frozen=True)
class Run:
    started_at: datetime
    finished_at: datetime | None
    status: str
    trigger: str
    failed_step: str | None
    error_type: str | None
    rows_synced: int | None
    dbt: DbtSummary | None

    @property
    def duration_seconds(self) -> float | None:
        if self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()


@dataclass(frozen=True)
class AuthState:
    ok: bool
    checked_at: datetime
    error_code: str | None


@dataclass(frozen=True)
class PipelineStatus:
    pipeline: str
    updated_at: datetime
    expected_interval_hours: float
    auth: AuthState | None
    runs: tuple[Run, ...]  # newest first

    @property
    def last_finished(self) -> Run | None:
        return next((r for r in self.runs if r.status != "running"), None)

    @property
    def last_success(self) -> Run | None:
        return next((r for r in self.runs if r.status == "success"), None)

    @property
    def running(self) -> Run | None:
        return next((r for r in self.runs if r.status == "running"), None)


# --- field helpers ---------------------------------------------------------------------


def _obj(value: Any, field: str, required: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict):
        raise ContractError(f"{field}: expected an object")
    keys = set(value)
    if missing := required - keys:
        raise ContractError(f"{field}: missing {', '.join(sorted(missing))}")
    if unknown := keys - required - optional:
        # Key names come from the file: only echo short, identifier-like ones.
        shown = sorted(k for k in unknown if IDENT_RE.fullmatch(k) and len(k) <= 40)[:5]
        hidden = len(unknown) - len(shown)
        names = ", ".join(shown + ([f"{hidden} other(s)"] if hidden else []))
        raise ContractError(f"{field}: unknown keys {names}")
    return value


def _int(value: Any, field: str, *, minimum: int = 0, maximum: int = 10**9) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError(f"{field}: expected an integer")
    if not minimum <= value <= maximum:
        raise ContractError(f"{field}: out of range")
    return value


def _bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ContractError(f"{field}: expected true or false")
    return value


def _ident(value: Any, field: str, *, nullable: bool = True) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not IDENT_RE.fullmatch(value):
        raise ContractError(f"{field}: expected an identifier (letters, digits, _.:/-)")
    return value


def _choice(value: Any, field: str, allowed: frozenset[str]) -> str:
    if value not in allowed:
        raise ContractError(f"{field}: expected one of {', '.join(sorted(allowed))}")
    return value


def parse_timestamp(value: Any, field: str) -> datetime:
    """ISO 8601 with a UTC offset. Naive timestamps are rejected: they're ambiguous."""
    if not isinstance(value, str) or len(value) > 40:
        raise ContractError(f"{field}: expected an ISO 8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ContractError(f"{field}: expected an ISO 8601 timestamp") from None
    if parsed.tzinfo is None:
        raise ContractError(f"{field}: timestamp needs a UTC offset")
    return parsed


def _timestamp_or_none(value: Any, field: str) -> datetime | None:
    return None if value is None else parse_timestamp(value, field)


# --- documents -------------------------------------------------------------------------


def _parse_dbt(value: Any, field: str) -> DbtSummary | None:
    if value is None:
        return None
    doc = _obj(value, field, {"pass", "warn", "error", "skip"}, {"failed_tests"})
    tests = doc.get("failed_tests", [])
    if not isinstance(tests, list) or len(tests) > MAX_FAILED_TESTS:
        raise ContractError(f"{field}.failed_tests: expected a list of at most {MAX_FAILED_TESTS}")
    return DbtSummary(
        passed=_int(doc["pass"], f"{field}.pass"),
        warned=_int(doc["warn"], f"{field}.warn"),
        errored=_int(doc["error"], f"{field}.error"),
        skipped=_int(doc["skip"], f"{field}.skip"),
        failed_tests=tuple(
            _ident(t, f"{field}.failed_tests[{i}]", nullable=False) for i, t in enumerate(tests)
        ),
    )


def _parse_run(value: Any, field: str) -> Run:
    doc = _obj(
        value,
        field,
        {"started_at", "status"},
        {"finished_at", "trigger", "failed_step", "error_type", "rows_synced", "dbt"},
    )
    status = _choice(doc["status"], f"{field}.status", RUN_STATUSES)
    run = Run(
        started_at=parse_timestamp(doc["started_at"], f"{field}.started_at"),
        finished_at=_timestamp_or_none(doc.get("finished_at"), f"{field}.finished_at"),
        status=status,
        trigger=_choice(doc.get("trigger", "unknown"), f"{field}.trigger", TRIGGERS),
        failed_step=_ident(doc.get("failed_step"), f"{field}.failed_step"),
        error_type=_ident(doc.get("error_type"), f"{field}.error_type"),
        rows_synced=(
            None
            if doc.get("rows_synced") is None
            else _int(doc["rows_synced"], f"{field}.rows_synced")
        ),
        dbt=_parse_dbt(doc.get("dbt"), f"{field}.dbt"),
    )
    if (run.finished_at is None) != (status == "running"):
        raise ContractError(f"{field}: finished_at must be set unless the run is running")
    if run.finished_at is not None and run.finished_at < run.started_at:
        raise ContractError(f"{field}: finished_at is before started_at")
    return run


def _parse_auth(value: Any, field: str) -> AuthState | None:
    if value is None:
        return None
    doc = _obj(value, field, {"ok", "checked_at"}, {"error_code"})
    return AuthState(
        ok=_bool(doc["ok"], f"{field}.ok"),
        checked_at=parse_timestamp(doc["checked_at"], f"{field}.checked_at"),
        error_code=_ident(doc.get("error_code"), f"{field}.error_code"),
    )


def parse_status(value: Any, *, expected_name: str | None = None) -> PipelineStatus:
    """Validate one pipeline's status document. Raises ContractError."""
    doc = _obj(
        value,
        "status",
        {"schema_version", "pipeline", "updated_at", "expected_interval_hours", "runs"},
        {"auth"},
    )
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ContractError(f"status.schema_version: expected {SCHEMA_VERSION}")
    name = doc["pipeline"]
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ContractError("status.pipeline: expected a short lowercase name")
    if expected_name is not None and name != expected_name:
        raise ContractError("status.pipeline: doesn't match the folder it was read from")
    interval = doc["expected_interval_hours"]
    if isinstance(interval, bool) or not isinstance(interval, int | float) or not interval > 0:
        raise ContractError("status.expected_interval_hours: expected a positive number")
    if interval > 24 * 31:
        raise ContractError("status.expected_interval_hours: out of range")
    runs = doc["runs"]
    if not isinstance(runs, list) or len(runs) > MAX_RUNS:
        raise ContractError(f"status.runs: expected a list of at most {MAX_RUNS}")
    parsed_runs = tuple(_parse_run(r, f"status.runs[{i}]") for i, r in enumerate(runs))
    starts = [r.started_at for r in parsed_runs]
    if starts != sorted(starts, reverse=True):
        raise ContractError("status.runs: expected newest first")
    return PipelineStatus(
        pipeline=name,
        updated_at=parse_timestamp(doc["updated_at"], "status.updated_at"),
        expected_interval_hours=float(interval),
        auth=_parse_auth(doc.get("auth"), "status.auth"),
        runs=parsed_runs,
    )


# --- serialization (only validated fields ever leave the Pi) -----------------------------


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def status_to_dict(status: PipelineStatus) -> dict[str, Any]:
    def run_dict(run: Run) -> dict[str, Any]:
        dbt = run.dbt
        return {
            "started_at": _iso(run.started_at),
            "finished_at": _iso(run.finished_at),
            "status": run.status,
            "trigger": run.trigger,
            "failed_step": run.failed_step,
            "error_type": run.error_type,
            "rows_synced": run.rows_synced,
            "dbt": None
            if dbt is None
            else {
                "pass": dbt.passed,
                "warn": dbt.warned,
                "error": dbt.errored,
                "skip": dbt.skipped,
                "failed_tests": list(dbt.failed_tests),
            },
        }

    auth = status.auth
    return {
        "schema_version": SCHEMA_VERSION,
        "pipeline": status.pipeline,
        "updated_at": _iso(status.updated_at),
        "expected_interval_hours": status.expected_interval_hours,
        "auth": None
        if auth is None
        else {"ok": auth.ok, "checked_at": _iso(auth.checked_at), "error_code": auth.error_code},
        "runs": [run_dict(r) for r in status.runs],
    }
