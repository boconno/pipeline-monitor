"""`pipelines`: one view of every pipeline on the Pi.

Reads only:
- each pipeline's status file (`<status_root>/<name>/status.json`, see docs/status-contract.md)
- `systemctl show` for each pipeline's daemon (and its timer, for a timer job)
- host counters from /proc, /sys and statvfs

    pipelines            a table for people
    pipelines --json     the validated report, for the Mac app

Never reads a pipeline's data, database, logs or secrets. Stdlib only, Python 3.11+: it
runs on the Pi's system Python.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pipeline_monitor.contract import NAME_RE, TIMER_RE, UNIT_RE, ContractError, parse_status
from pipeline_monitor.health import (
    HostState,
    Level,
    UnitState,
    assess_host,
)
from pipeline_monitor.report import PipelineReport, Report, assess, report_to_dict

DEFAULT_CONFIG = Path("/etc/pipeline-monitor/pipelines.toml")
DEFAULT_STATUS_ROOT = Path("/var/lib/pipeline-status")
DEFAULT_SUMMARY_ROOT = Path("/var/lib/pipeline-summary")
MAX_STATUS_BYTES = 256 * 1024
MAX_PIPELINES = 20
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

# systemd's "unset" for 64-bit counters
_UNSET = 2**64 - 1

Runner = Callable[[list[str]], str]


class ConfigError(Exception):
    pass


# --- config ----------------------------------------------------------------------------


@dataclass(frozen=True)
class PipelineConfig:
    name: str
    unit: str
    user: str  # the service user that writes the status folder
    timer: str | None = None  # for a oneshot job: the .timer that starts it


@dataclass(frozen=True)
class Config:
    status_root: Path
    pipelines: tuple[PipelineConfig, ...]
    summary_root: Path = DEFAULT_SUMMARY_ROOT  # data summaries: see docs/summary-contract.md


def load_config(path: Path) -> Config:
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path}") from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"config unreadable: {path} ({type(exc).__name__})") from None

    unknown = set(raw) - {"status_root", "summary_root", "pipeline"}
    if unknown:
        raise ConfigError(f"config: unknown keys {', '.join(sorted(unknown))}")
    roots = {}
    for key, default in (
        ("status_root", DEFAULT_STATUS_ROOT),
        ("summary_root", DEFAULT_SUMMARY_ROOT),
    ):
        value = raw.get(key, str(default))
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ConfigError(f"config: {key} must be an absolute path")
        roots[key] = Path(value)
    if roots["status_root"] == roots["summary_root"]:
        raise ConfigError("config: status_root and summary_root must differ")

    entries = raw.get("pipeline", [])
    if not isinstance(entries, list) or len(entries) > MAX_PIPELINES:
        raise ConfigError(f"config: expected at most {MAX_PIPELINES} [[pipeline]] tables")
    pipelines = []
    for i, entry in enumerate(entries):
        where = f"config: pipeline {i + 1}"
        if not isinstance(entry, dict) or not {"name", "unit", "user"} <= set(entry) <= {
            "name",
            "unit",
            "user",
            "timer",
        }:
            raise ConfigError(f"{where}: needs name, unit and user, and optionally timer")
        name, unit, user = entry["name"], entry["unit"], entry["user"]
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ConfigError(f"{where}: name must be short and lowercase")
        if not isinstance(unit, str) or not UNIT_RE.fullmatch(unit):
            raise ConfigError(f"{where}: unit must be a .service name")
        if not isinstance(user, str) or not USER_RE.fullmatch(user):
            raise ConfigError(f"{where}: user must be a system user name")
        timer = entry.get("timer")
        if timer is not None and (not isinstance(timer, str) or not TIMER_RE.fullmatch(timer)):
            raise ConfigError(f"{where}: timer must be a .timer name")
        pipelines.append(PipelineConfig(name, unit, user, timer))
    if len({p.name for p in pipelines}) != len(pipelines):
        raise ConfigError("config: pipeline names must be unique")
    return Config(roots["status_root"], tuple(pipelines), roots["summary_root"])


# --- status files ----------------------------------------------------------------------


def read_json_file(path: Path, max_bytes: int) -> tuple:
    """Returns (document, error, detail). Never raises for a bad or missing file, and never
    follows a symlink. `error` is one of report.STATUS_ERRORS; `detail` never holds a value
    from the file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, "missing", None
    except PermissionError:
        return None, "unreadable", "permission denied"
    except OSError:
        # ELOOP (a symlink) and friends: don't follow, don't trust.
        return None, "invalid", "not a regular file"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, "invalid", "not a regular file"
        if info.st_size > max_bytes:
            return None, "too_large", f"over {max_bytes // 1024} KiB"
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        return None, "unreadable", "read failed"
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        return None, "too_large", f"over {max_bytes // 1024} KiB"
    try:
        return json.loads(data), None, None
    except (ValueError, RecursionError):
        return None, "invalid", "not valid JSON"


def read_status(status_root: Path, name: str) -> tuple:
    """Returns (status, error, detail). Never raises for a bad or missing file."""
    doc, error, detail = read_json_file(status_root / name / "status.json", MAX_STATUS_BYTES)
    if error:
        return None, error, detail
    try:
        return parse_status(doc, expected_name=name), None, None
    except ContractError as exc:
        return None, "invalid", str(exc)[:200]


# --- systemd ---------------------------------------------------------------------------

_UNIT_PROPERTIES = [
    "ActiveState",
    "SubState",
    "UnitFileState",
    "ActiveEnterTimestamp",
    "MemoryCurrent",
    "CPUUsageNSec",
    "NRestarts",
]


def run_command(argv: list[str]) -> str:
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0"},
    )
    return result.stdout


def _counter(value: str | None) -> int | None:
    if value is None or not value.isdigit():
        return None
    number = int(value)
    return None if number == _UNSET else number


def read_unit(unit: str, runner: Runner = run_command) -> UnitState | None:
    try:
        out = runner(
            [
                "systemctl",
                "show",
                unit,
                "--timestamp=unix",
                "--property=" + ",".join(_UNIT_PROPERTIES),
            ]
        )
    except (OSError, subprocess.SubprocessError):
        return None
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if "ActiveState" not in props:
        return None

    since = None
    stamp = props.get("ActiveEnterTimestamp", "")
    if stamp.startswith("@") and stamp[1:].isdigit() and int(stamp[1:]) > 0:
        since = datetime.fromtimestamp(int(stamp[1:]), tz=UTC)
    cpu_ns = _counter(props.get("CPUUsageNSec"))

    def word(key: str) -> str | None:
        value = props.get(key) or None
        if value is None or len(value) > 32 or not value.replace("-", "").isalnum():
            return None
        return value

    return UnitState(
        active_state=word("ActiveState") or "unknown",
        sub_state=word("SubState") or "unknown",
        enabled=word("UnitFileState"),
        active_since=since,
        memory_bytes=_counter(props.get("MemoryCurrent")),
        cpu_seconds=None if cpu_ns is None else round(cpu_ns / 1e9, 1),
        restarts=_counter(props.get("NRestarts")),
    )


# --- host ------------------------------------------------------------------------------


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text()
    except OSError:
        return None


def _first_number(text: str | None) -> float | None:
    try:
        value = float(text.split()[0]) if text else None
    except (ValueError, IndexError):
        return None
    return value if value is not None and math.isfinite(value) and value >= -100 else None


def read_host(root: Path = Path("/"), statvfs: Callable = os.statvfs) -> HostState:
    uptime = _first_number(_read_text(root / "proc/uptime"))
    load = _first_number(_read_text(root / "proc/loadavg"))
    millidegrees = _first_number(_read_text(root / "sys/class/thermal/thermal_zone0/temp"))
    temp = None if millidegrees is None else round(millidegrees / 1000, 1)

    mem_total = mem_available = None
    if text := _read_text(root / "proc/meminfo"):
        fields = {}
        for line in text.splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                fields[key] = int(parts[0]) * 1024  # kB
        mem_total, mem_available = fields.get("MemTotal"), fields.get("MemAvailable")

    disk_total = disk_free = None
    try:
        vfs = statvfs(str(root))
        disk_total, disk_free = vfs.f_blocks * vfs.f_frsize, vfs.f_bavail * vfs.f_frsize
    except OSError:
        pass

    return HostState(
        uptime_seconds=uptime,
        load_1m=load,
        memory_total_bytes=mem_total,
        memory_available_bytes=mem_available,
        disk_total_bytes=disk_total,
        disk_free_bytes=disk_free,
        temperature_celsius=temp,
    )


# --- collect and print -----------------------------------------------------------------


def collect(
    config: Config,
    *,
    now: datetime,
    runner: Runner = run_command,
    host: HostState | None = None,
) -> Report:
    pipelines = []
    for p in config.pipelines:
        status, error, detail = read_status(config.status_root, p.name)
        pipelines.append(
            PipelineReport(
                name=p.name,
                unit_name=p.unit,
                unit=read_unit(p.unit, runner),
                status=status,
                status_error=error,
                status_detail=detail,
                timer_name=p.timer,
                timer=None if p.timer is None else read_unit(p.timer, runner),
            )
        )
    return Report(
        collected_at=now,
        host=host if host is not None else read_host(),
        pipelines=tuple(pipelines),
    )


def _local(value: datetime | None) -> str:
    return "-" if value is None else value.astimezone().strftime("%m-%d %H:%M")


def _span(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds >= 86400 * 2:
        return f"{seconds / 86400:.0f}d"
    if seconds >= 3600:
        return f"{seconds / 3600:.0f}h"
    return f"{seconds / 60:.0f}m"


def _ago(value: datetime | None, now: datetime) -> str:
    return "" if value is None else _span((now - value).total_seconds())


def _gb(value: int | None) -> str:
    return "?" if value is None else f"{value / 1e9:.1f} GB"


def format_table(report: Report, now: datetime) -> str:
    h = report.host
    host_health = assess_host(h)
    bits = []
    if h.uptime_seconds is not None:
        bits.append(f"up {_span(h.uptime_seconds)}")
    if h.load_1m is not None:
        bits.append(f"load {h.load_1m:.2f}")
    if h.memory_available_bytes is not None:
        bits.append(f"mem {_gb(h.memory_available_bytes)} free")
    if h.disk_free_bytes is not None:
        bits.append(f"disk {_gb(h.disk_free_bytes)} free")
    if h.temperature_celsius is not None:
        bits.append(f"{h.temperature_celsius:.0f}°C")
    lines = [f"Pi        {host_health.level.label:<7} " + " · ".join(bits)]
    lines.extend(f"  - {reason}" for reason in host_health.reasons)
    lines.append("")

    header = ("PIPELINE", "HEALTH", "DAEMON", "LAST SUCCESS", "LAST RUN", "DBT P/W/E", "AUTH")
    rows = [header]
    notes: dict[str, tuple[str, ...]] = {}
    for p in report.pipelines:
        result = assess(p, now)
        notes[p.name] = result.reasons
        if p.timer_name is None:
            daemon = "?" if p.unit is None else p.unit.sub_state
        elif p.unit is not None and p.unit.active_state in ("activating", "active", "failed"):
            daemon = p.unit.active_state  # the job is running now, or its last run failed
        else:
            daemon = "?" if p.timer is None else f"timer {p.timer.sub_state}"
        success = last = dbt = auth = "-"
        if p.status is not None:
            s = p.status.last_success
            if s is not None and s.finished_at is not None:
                success = f"{_local(s.finished_at)} ({_ago(s.finished_at, now)})"
            if p.status.running is not None:
                last = "running"
            elif p.status.last_finished is not None:
                last = p.status.last_finished.status
            if s is not None and s.dbt is not None:
                dbt = f"{s.dbt.passed}/{s.dbt.warned}/{s.dbt.errored}"
            if p.status.auth is not None:
                auth = "ok" if p.status.auth.ok else (p.status.auth.error_code or "failing")
        rows.append((p.name, result.level.label, daemon, success, last, dbt, auth))

    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    for i, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())
        if i and (reasons := notes[row[0]]):
            lines.extend(f"  - {reason}" for reason in reasons)
    if not report.pipelines:
        lines.append("(no pipelines configured in the monitor config)")
    if any(p.status_detail == "permission denied" for p in report.pipelines):
        lines.append("")
        lines.append(
            "Status files are readable only by the pipeline-status group. "
            "Run: sudo -u monitor pipelines"
        )
    return "\n".join(lines)


def worst_level(report: Report, now: datetime) -> Level:
    levels = [assess_host(report.host).level]
    levels += [assess(p, now).level for p in report.pipelines]
    return max(levels)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pipelines", description="Show the health of every pipeline on this machine."
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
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
        print(f"pipelines: {exc}", file=sys.stderr)
        return 2

    if args.print_writers:
        for p in config.pipelines:
            print(p.name, p.user)
        return 0

    now = datetime.now(UTC)
    report = collect(config, now=now)
    if args.json:
        json.dump(report_to_dict(report), sys.stdout, separators=(",", ":"))
        sys.stdout.write("\n")
        return 0
    print(format_table(report, now))
    return 1 if worst_level(report, now) is Level.FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
