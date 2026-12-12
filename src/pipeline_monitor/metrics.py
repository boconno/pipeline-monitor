"""Talk to the platform's metrics API (insights docs/api-contract.md) from the Mac.

The API listens on 127.0.0.1:8765 on the Pi. We reach it with `ssh -W`, which connects
ssh's stdin/stdout to that port, so nothing listens on a port on this Mac. The key's
login (`metrics-tunnel`) can forward to that one address and do nothing else.

Responses hold real totals: they are validated and returned for the app to keep in
memory only. **Never cached, saved or logged.** Errors name the problem, never a value.
Series are validated with the summary contract's own rules (same shape, same limits).
"""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import socket
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

from pipeline_monitor.contract import ContractError, _obj
from pipeline_monitor.fetch import SSH, TIMEOUT_SECONDS, FetchError, _explain_ssh_failure
from pipeline_monitor.settings import Settings
from pipeline_monitor.summary import KEY_RE, SERIES_RE, UNITS, Series, _parse_series

API_ADDRESS = "127.0.0.1:8765"
SCHEMA_VERSION = 1
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_METRICS = 100
MAX_TEXT = 300
ERROR_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
API_GRAINS = ("day", "week", "month")


class MetricsNotSetUp(FetchError):
    """No metrics key on this Mac: dashboards are off, which isn't an error to shout about."""


@dataclass(frozen=True)
class MetricInfo:
    name: str
    domain: str
    unit: str
    label: str | None
    description: str | None
    dimensions: tuple[str, ...]
    additive: bool = True  # False for ratios: points can't be added up or stacked


@dataclass(frozen=True)
class Catalogue:
    grains: tuple[str, ...]
    metrics: tuple[MetricInfo, ...]

    def domains(self) -> list[str]:
        return sorted({m.domain for m in self.metrics})

    def for_domain(self, domain: str) -> list[MetricInfo]:
        return [m for m in self.metrics if m.domain == domain]


# --- validation ------------------------------------------------------------------------


def _text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        raise ContractError(f"{field}: expected text of at most {MAX_TEXT} characters")
    return value


def parse_catalogue(doc: Any) -> Catalogue:
    doc = _obj(doc, "catalogue", {"schema_version", "grains", "metrics"})
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ContractError("catalogue.schema_version: unsupported")
    grains = doc["grains"]
    if not isinstance(grains, list) or not set(grains) <= set(API_GRAINS):
        raise ContractError("catalogue.grains: unknown grain")
    raw = doc["metrics"]
    if not isinstance(raw, list) or len(raw) > MAX_METRICS:
        raise ContractError(f"catalogue.metrics: expected a list of at most {MAX_METRICS}")
    metrics = []
    for i, item in enumerate(raw):
        where = f"catalogue.metrics[{i}]"
        m = _obj(
            item,
            where,
            {"name", "domain", "unit", "label", "description", "dimensions"},
            {"additive"},
        )
        if not isinstance(m["name"], str) or not SERIES_RE.fullmatch(m["name"]):
            raise ContractError(f"{where}.name: expected a lowercase identifier")
        if not isinstance(m["domain"], str) or not KEY_RE.fullmatch(m["domain"]):
            raise ContractError(f"{where}.domain: expected a lowercase identifier")
        if m["unit"] not in UNITS:
            raise ContractError(f"{where}.unit: unknown unit")
        dims = m["dimensions"]
        if not isinstance(dims, list) or not all(
            isinstance(d, str) and KEY_RE.fullmatch(d) for d in dims
        ):
            raise ContractError(f"{where}.dimensions: expected identifiers")
        additive = m.get("additive", True)
        if not isinstance(additive, bool):
            raise ContractError(f"{where}.additive: expected true or false")
        metrics.append(
            MetricInfo(
                m["name"],
                m["domain"],
                m["unit"],
                _text(m["label"], f"{where}.label"),
                _text(m["description"], f"{where}.description"),
                tuple(dims),
                additive,
            )
        )
    return Catalogue(tuple(grains), tuple(metrics))


def parse_query_response(doc: Any, expected: list[str]) -> list[Series]:
    doc = _obj(doc, "response", {"schema_version", "generated_at", "series"})
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ContractError("response.schema_version: unsupported")
    raw = doc["series"]
    if not isinstance(raw, list):
        raise ContractError("response.series: expected a list")
    series = [_parse_series(s, f"response.series[{i}]") for i, s in enumerate(raw)]
    if [s.name for s in series] != expected:
        raise ContractError("response.series: not the metrics asked for")
    return series


# --- transport -------------------------------------------------------------------------


def ssh_stdio_command(settings: Settings) -> list[str]:
    """ssh connecting its stdin/stdout to the API on the Pi (no local port, no shell)."""
    return [
        SSH,
        "-F",
        "/dev/null",  # no forwardings or other options from ssh config files
        "-i",
        str(settings.metrics_key),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "RequestTTY=no",
        "-T",
        "-W",
        API_ADDRESS,
        "--",
        settings.metrics_target,
    ]


def _explain_forward_failure(stderr: bytes) -> str:
    """ssh got in but couldn't open the forward: say which end is at fault."""
    text = stderr.decode("utf-8", "replace").lower()
    if "administratively prohibited" in text:
        return "the Pi doesn't let the metrics key forward to the API (check its permitopen)"
    if "open failed" in text or "stdio forwarding failed" in text:
        return "the metrics API on the Pi isn't running (insights-api)"
    return _explain_ssh_failure(stderr, "metrics key")


Connect = Callable[[Settings], contextlib.AbstractContextManager[socket.socket]]


@contextlib.contextmanager
def ssh_connect(settings: Settings) -> Iterator[socket.socket]:
    """A socket whose other end is the API on the Pi, through `ssh -W`."""
    ours, theirs = socket.socketpair()
    try:
        proc = subprocess.Popen(
            ssh_stdio_command(settings),
            stdin=theirs,
            stdout=theirs,
            stderr=subprocess.PIPE,
        )
    except OSError:
        ours.close()
        theirs.close()
        raise FetchError("couldn't start ssh") from None
    theirs.close()
    ours.settimeout(TIMEOUT_SECONDS)
    try:
        yield ours
    except (OSError, http.client.HTTPException):
        ours.close()
        try:
            _, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            stderr = b""
        if proc.returncode not in (None, 0):
            raise FetchError(_explain_forward_failure(stderr or b"")) from None
        raise FetchError("the metrics API didn't answer") from None
    finally:
        ours.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if proc.stderr is not None:
            proc.stderr.close()


class Client:
    """HTTP/1.1 with keep-alive over one connection; validates every response."""

    def __init__(self, sock: socket.socket):
        self._conn = http.client.HTTPConnection("metrics-api", timeout=TIMEOUT_SECONDS)
        self._conn.sock = sock

    def _request(self, method: str, path: str, body: dict | None = None) -> Any:
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        self._conn.request(method, path, body=payload, headers=headers)
        response = self._conn.getresponse()
        data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise FetchError("the metrics API sent an oversized answer")
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            raise FetchError("the metrics API sent something that isn't JSON") from None
        if response.status != 200:
            code = doc.get("error") if isinstance(doc, dict) else None
            code = code if isinstance(code, str) and ERROR_RE.fullmatch(code) else "unknown"
            raise FetchError(f"the metrics API refused a query ({response.status} {code})")
        return doc

    def catalogue(self) -> Catalogue:
        try:
            return parse_catalogue(self._request("GET", "/v1/metrics"))
        except ContractError as exc:
            raise FetchError(f"the metrics catalogue doesn't validate ({exc})") from None

    def query(
        self,
        metrics: list[str],
        grain: str,
        start: date,
        end: date,
        group_by: str | None = None,
    ) -> list[Series]:
        body: dict[str, Any] = {
            "metrics": metrics,
            "grain": grain,
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
        if group_by:
            body["group_by"] = group_by
        try:
            return parse_query_response(self._request("POST", "/v1/query", body), metrics)
        except ContractError as exc:
            raise FetchError(f"a metrics answer doesn't validate ({exc})") from None
