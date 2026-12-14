"""Turn a pipeline's state into one health level plus short reasons.

Shared by the `pipelines` command on the Pi and the Mac app, so both always agree.
Stdlib only, Python 3.11+.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum

from pipeline_monitor.contract import PipelineStatus

# A daily pipeline gets this much slack past its interval before it counts as stale.
STALE_GRACE = timedelta(hours=2)
LOW_MEMORY_FRACTION = 0.10
LOW_DISK_FRACTION = 0.10
HOT_CELSIUS = 75.0


class Level(IntEnum):
    """Ordered so that max() gives the worst."""

    OK = 0
    UNKNOWN = 1
    WARN = 2
    FAIL = 3

    @property
    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class UnitState:
    """What systemd says about a unit: a pipeline's daemon, job or timer."""

    active_state: str  # active, inactive, failed, activating, ...
    sub_state: str  # running, dead, ...
    enabled: str | None  # enabled, disabled, ...
    active_since: datetime | None
    memory_bytes: int | None
    cpu_seconds: float | None
    restarts: int | None

    @property
    def running(self) -> bool:
        return self.active_state == "active" and self.sub_state == "running"


@dataclass(frozen=True)
class Assessment:
    level: Level
    reasons: tuple[str, ...]


def _hours(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    return f"{hours:.0f}h" if hours >= 1 else f"{delta.total_seconds() / 60:.0f}m"


def assess_pipeline(
    *,
    unit: UnitState | None,
    status: PipelineStatus | None,
    status_error: str | None,
    now: datetime,
    scheduled: bool = False,
    timer: UnitState | None = None,
) -> Assessment:
    """`scheduled` marks a job started by a systemd timer: its service is a oneshot that
    is inactive between runs, so the timer is what must be active and enabled."""
    findings: list[tuple[Level, str]] = []

    if scheduled:
        if timer is None:
            findings.append((Level.UNKNOWN, "timer state unavailable"))
        elif timer.active_state != "active":
            findings.append((Level.FAIL, f"timer {timer.active_state}"))
        elif timer.enabled not in (None, "enabled"):
            findings.append((Level.WARN, f"timer {timer.enabled} (won't start after a reboot)"))
        # Between runs the service is inactive, and activating or active while it runs:
        # all normal. Only a failed service is a problem.
        if unit is None:
            findings.append((Level.UNKNOWN, "job state unavailable"))
        elif unit.active_state == "failed":
            findings.append((Level.FAIL, "job failed"))
    elif unit is None:
        findings.append((Level.UNKNOWN, "daemon state unavailable"))
    elif not unit.running:
        findings.append((Level.FAIL, f"daemon {unit.active_state}"))
    elif unit.enabled not in (None, "enabled"):
        findings.append((Level.WARN, f"daemon {unit.enabled} (won't start after a reboot)"))

    if status is None:
        if status_error == "missing":
            findings.append((Level.UNKNOWN, "no status file yet"))
        else:
            findings.append((Level.FAIL, f"status file {status_error or 'unreadable'}"))
        return _combine(findings)

    last = status.last_finished
    if last is not None and last.status == "failure":
        where = f" at {last.failed_step}" if last.failed_step else ""
        what = f" ({last.error_type})" if last.error_type else ""
        findings.append((Level.FAIL, f"last run failed{where}{what}"))
    elif last is not None and last.status == "canceled":
        findings.append((Level.WARN, "last run was canceled"))

    allowed = timedelta(hours=status.expected_interval_hours) + STALE_GRACE
    success = status.last_success
    if success is None:
        findings.append((Level.FAIL if status.runs else Level.UNKNOWN, "no successful run yet"))
    elif success.finished_at is not None and now - success.finished_at > allowed:
        age = _hours(now - success.finished_at)
        findings.append((Level.FAIL, f"stale: last success {age} ago"))

    if success is not None and success.dbt is not None:
        if success.dbt.errored:
            findings.append((Level.FAIL, f"dbt: {success.dbt.errored} error(s)"))
        elif success.dbt.warned:
            findings.append((Level.WARN, f"dbt: {success.dbt.warned} warning(s)"))

    if status.auth is not None and not status.auth.ok:
        code = f": {status.auth.error_code}" if status.auth.error_code else ""
        findings.append((Level.FAIL, f"auth failing{code}"))

    return _combine(findings)


@dataclass(frozen=True)
class HostState:
    uptime_seconds: float | None
    load_1m: float | None
    memory_total_bytes: int | None
    memory_available_bytes: int | None
    disk_total_bytes: int | None
    disk_free_bytes: int | None
    temperature_celsius: float | None


def assess_host(host: HostState) -> Assessment:
    findings: list[tuple[Level, str]] = []
    mem_total, mem_free = host.memory_total_bytes, host.memory_available_bytes
    if mem_total and mem_free is not None and mem_free / mem_total < LOW_MEMORY_FRACTION:
        findings.append((Level.WARN, "memory low"))
    disk_total, disk_free = host.disk_total_bytes, host.disk_free_bytes
    if disk_total and disk_free is not None and disk_free / disk_total < LOW_DISK_FRACTION:
        findings.append((Level.WARN, "disk almost full"))
    if host.temperature_celsius is not None and host.temperature_celsius >= HOT_CELSIUS:
        findings.append((Level.WARN, f"running hot ({host.temperature_celsius:.0f}°C)"))
    return _combine(findings)


def _combine(findings: list[tuple[Level, str]]) -> Assessment:
    if not findings:
        return Assessment(Level.OK, ())
    findings.sort(key=lambda f: f[0], reverse=True)
    return Assessment(max(f[0] for f in findings), tuple(reason for _, reason in findings))
