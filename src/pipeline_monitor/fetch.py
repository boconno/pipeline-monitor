"""Fetch from the Pi over the two restricted keys.

- The monitor key: the Pi runs only `pipelines --json` for it. The last good report is
  cached on disk (statuses only: names, counts, times).
- The data key: the Pi runs only `pipeline-summaries --json` for it. Summaries hold real
  totals, so they are **never cached, saved or logged**: `fetch_summaries` returns them
  for the app to keep in memory.

Whatever we ask for, the Pi runs its one command, so the command line sends nothing but
connection options. Everything that comes back is validated before it's used.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pipeline_monitor.contract import ContractError
from pipeline_monitor.report import Report, parse_report, report_to_dict
from pipeline_monitor.settings import CACHE_DIR, Settings
from pipeline_monitor.summary import SummaryReport, parse_summary_report

SSH = "/usr/bin/ssh"
MAX_REPORT_BYTES = 2 * 1024 * 1024
MAX_SUMMARIES_BYTES = 24 * 1024 * 1024  # up to 20 pipelines x 1 MiB, as JSON
TIMEOUT_SECONDS = 30
CACHE_FILE = CACHE_DIR / "last_report.json"


class FetchError(Exception):
    """Short, human-readable reason the fetch failed. Never includes report contents."""


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: bytes
    stderr: bytes


Runner = Callable[[list[str]], Completed]


def ssh_command(settings: Settings, *, data: bool = False) -> list[str]:
    key, target = (
        (settings.data_key, settings.data_target) if data else (settings.key, settings.target)
    )
    return [
        SSH,
        "-i",
        str(key),
        "-o",
        "IdentitiesOnly=yes",  # only the monitor key, never your normal one
        "-o",
        "BatchMode=yes",  # never prompt; fail instead
        "-o",
        "StrictHostKeyChecking=yes",  # the Pi must already be in known_hosts
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "RequestTTY=no",
        "-T",
        "--",
        target,
    ]


def run_ssh(argv: list[str]) -> Completed:
    try:
        result = subprocess.run(argv, capture_output=True, timeout=TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise FetchError(f"the Pi didn't answer within {TIMEOUT_SECONDS} seconds") from None
    except OSError:
        raise FetchError("couldn't start ssh") from None
    return Completed(result.returncode, result.stdout, result.stderr)


def _explain_ssh_failure(stderr: bytes, key_name: str = "monitor key") -> str:
    text = stderr.decode("utf-8", "replace").lower()
    if "could not resolve" in text:
        return "can't find the Pi on the network (are you on the home network?)"
    if "no route" in text or "host is down" in text:
        # On macOS this is usually the Local Network permission, not the Pi: the
        # connection fails at once, while ssh from Terminal (its own permission) works.
        return (
            "this Mac can't reach the Pi: if ssh works from Terminal, turn on Local Network "
            "for python3.13 in System Settings > Privacy & Security; otherwise, is the Pi on?"
        )
    if "timed out" in text or "unreachable" in text:
        return "the Pi isn't answering (is it on?)"
    if "connection refused" in text:
        return "the Pi refused the connection (is SSH running?)"
    if "host key verification failed" in text:
        return "the Pi's host key isn't known or has changed: check known_hosts"
    if "permission denied" in text:
        if key_name == "metrics key":
            return "the Pi rejected the metrics key (was insights' setup.sh run with --tunnel-key?)"
        flag = "--data-key" if key_name == "data key" else "--key"
        return f"the Pi rejected the {key_name} (was setup.sh run with {flag}?)"
    if "no such identity" in text or "no such file" in text:
        return f"the {key_name} file is missing on this Mac"
    return "ssh failed"


def fetch_report(settings: Settings, runner: Runner = run_ssh) -> Report:
    if not settings.key.exists():
        raise FetchError(f"the monitor key is missing: {settings.key}")
    result = runner(ssh_command(settings))
    if result.returncode == 255:
        raise FetchError(_explain_ssh_failure(result.stderr))
    if result.returncode != 0:
        # The Pi's `pipelines` failed; its stderr names the problem (e.g. a config error).
        first = result.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise FetchError(
            "the Pi's pipelines command failed" + (f": {first[0][:150]}" if first else "")
        )
    if len(result.stdout) > MAX_REPORT_BYTES:
        raise FetchError("the Pi sent an oversized report")
    try:
        return parse_report(json.loads(result.stdout))
    except (ValueError, RecursionError, ContractError) as exc:
        detail = str(exc)[:150] if isinstance(exc, ContractError) else "not valid JSON"
        raise FetchError(f"the Pi sent a report that doesn't validate ({detail})") from None


class DataNotSetUp(FetchError):
    """No data key on this Mac yet: data charts are off, which isn't an error to shout about."""


def fetch_summaries(settings: Settings, runner: Runner = run_ssh) -> SummaryReport:
    """Data summaries, validated. The caller keeps them in memory only."""
    if not settings.data_key.exists():
        raise DataNotSetUp("data charts aren't set up on this Mac (no data key)")
    result = runner(ssh_command(settings, data=True))
    if result.returncode == 255:
        raise FetchError(_explain_ssh_failure(result.stderr, "data key"))
    if result.returncode != 0:
        # Only the first line of the Pi's stderr: pipeline-summaries never prints values there.
        first = result.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise FetchError(
            "the Pi's pipeline-summaries command failed" + (f": {first[0][:150]}" if first else "")
        )
    if len(result.stdout) > MAX_SUMMARIES_BYTES:
        raise FetchError("the Pi sent oversized summaries")
    try:
        return parse_summary_report(json.loads(result.stdout))
    except (ValueError, RecursionError, ContractError) as exc:
        # The contract's messages name fields, never values.
        detail = str(exc)[:150] if isinstance(exc, ContractError) else "not valid JSON"
        raise FetchError(f"the Pi sent summaries that don't validate ({detail})") from None


# --- cache (statuses only; never summaries) ---------------------------------------------


@dataclass(frozen=True)
class Cached:
    report: Report
    fetched_at: datetime


def save_cache(report: Report, fetched_at: datetime, path: Path = CACHE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    doc = {"fetched_at": fetched_at.isoformat(), "report": report_to_dict(report)}
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(doc, handle)
    os.replace(tmp, path)


def load_cache(path: Path = CACHE_FILE) -> Cached | None:
    """The last good report, or None if there isn't a valid one."""
    try:
        if path.stat().st_size > MAX_REPORT_BYTES:
            return None
        doc = json.loads(path.read_text())
        fetched = datetime.fromisoformat(doc["fetched_at"])
        if fetched.tzinfo is None:
            return None
        return Cached(parse_report(doc["report"]), fetched.astimezone(UTC))
    except (OSError, ValueError, KeyError, TypeError, RecursionError, ContractError):
        return None
