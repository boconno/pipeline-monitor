"""HTML for the Mac app: a summary of every pipeline and a detail view for each.

Pure functions from a Snapshot to HTML, so the whole UI is testable without a window.
Every piece of text from the report goes through `esc()`; the page's Content Security
Policy forbids loading anything from anywhere.
"""

from __future__ import annotations

import html
import math
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pipeline_monitor.health import Level, assess_host
from pipeline_monitor.report import PipelineReport, Report, assess


@dataclass(frozen=True)
class Snapshot:
    report: Report | None
    fetched_at: datetime | None  # when `report` was fetched
    error: str | None  # the last fetch's failure, if it failed
    demo: bool = False


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


# --- formatting ------------------------------------------------------------------------


def fmt_span(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds / 60:.0f} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.0f} h"
    return f"{seconds / 86400:.0f} days"


def fmt_ago(value: datetime | None, now: datetime) -> str:
    if value is None:
        return "never"
    seconds = (now - value).total_seconds()
    return "just now" if seconds < 45 else f"{fmt_span(seconds)} ago"


def fmt_when(value: datetime | None, now: datetime) -> str:
    if value is None:
        return "–"
    local, today = value.astimezone(), now.astimezone().date()
    if local.date() == today:
        return local.strftime("today %H:%M")
    if local.date() == today - timedelta(days=1):
        return local.strftime("yesterday %H:%M")
    return local.strftime("%a %b %-d %H:%M")


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    minutes, secs = divmod(int(round(seconds)), 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def fmt_bytes(value: int | None) -> str:
    if value is None:
        return "–"
    if value >= 1e9:
        return f"{value / 1e9:.1f} GB"
    return f"{value / 1e6:.0f} MB"


# --- small parts -----------------------------------------------------------------------

_ICONS = {Level.OK: "✓", Level.WARN: "!", Level.FAIL: "✕", Level.UNKNOWN: "?"}
_RUN_CLASS = {"success": "ok", "failure": "fail", "canceled": "warn", "running": "run"}


def badge(level: Level) -> str:
    return (
        f'<span class="badge {level.label}"><span aria-hidden="true">{_ICONS[level]}</span>'
        f" {level.label}</span>"
    )


def reasons_list(reasons: tuple[str, ...]) -> str:
    if not reasons:
        return ""
    return '<ul class="reasons">' + "".join(f"<li>{esc(r)}</li>" for r in reasons) + "</ul>"


def run_strip(p: PipelineReport, now: datetime) -> str:
    """Last runs, oldest left, newest right: one square each, colored by result."""
    if p.status is None or not p.status.runs:
        return '<span class="muted">no runs</span>'
    cells = []
    for run in reversed(p.status.runs):
        tip = (
            f"{fmt_when(run.started_at, now)} · {run.status} · {fmt_duration(run.duration_seconds)}"
        )
        cells.append(f'<span class="cell {_RUN_CLASS[run.status]}" title="{esc(tip)}"></span>')
    finished = [r for r in p.status.runs if r.status != "running"]
    ok = sum(r.status == "success" for r in finished)
    rate = (
        f'<span class="rate" title="{ok} of {len(finished)} recent runs succeeded">'
        f"{ok / len(finished):.0%}</span>"
        if finished
        else ""
    )
    label = f"recent runs: {ok} of {len(finished)} succeeded"
    return f'<span class="strip" role="img" aria-label="{esc(label)}">{"".join(cells)}</span>{rate}'


def _assess(p: PipelineReport, now: datetime):
    return assess(p, now)


# --- summary ---------------------------------------------------------------------------


def _tile(label: str, value: str, sub: str = "") -> str:
    sub_html = f'<div class="tile-sub">{esc(sub)}</div>' if sub else ""
    return (
        f'<div class="tile"><div class="tile-label">{esc(label)}</div>'
        f'<div class="tile-value">{esc(value)}</div>{sub_html}</div>'
    )


def host_section(report: Report) -> str:
    h = report.host
    result = assess_host(h)
    mem = "–"
    if h.memory_available_bytes is not None and h.memory_total_bytes:
        mem = f"{h.memory_available_bytes / h.memory_total_bytes:.0%} free"
    disk = "–"
    if h.disk_free_bytes is not None and h.disk_total_bytes:
        disk = f"{h.disk_free_bytes / h.disk_total_bytes:.0%} free"
    tiles = [
        _tile(
            "Memory",
            mem,
            f"{fmt_bytes(h.memory_available_bytes)} of {fmt_bytes(h.memory_total_bytes)}",
        ),
        _tile("Disk", disk, f"{fmt_bytes(h.disk_free_bytes)} of {fmt_bytes(h.disk_total_bytes)}"),
        _tile(
            "Temperature",
            "–" if h.temperature_celsius is None else f"{h.temperature_celsius:.0f}°C",
        ),
        _tile("Load (1 min)", "–" if h.load_1m is None else f"{h.load_1m:.2f}"),
        _tile("Up for", "–" if h.uptime_seconds is None else fmt_span(h.uptime_seconds)),
    ]
    return (
        '<section class="card"><div class="card-head"><h2>Raspberry Pi</h2>'
        f"{badge(result.level)}</div>{reasons_list(result.reasons)}"
        f'<div class="tiles">{"".join(tiles)}</div></section>'
    )


def summary_view(report: Report, now: datetime, extra: str = "") -> str:
    rows = []
    for p in report.pipelines:
        result = _assess(p, now)
        last_success = p.status.last_success if p.status else None
        success_at = last_success.finished_at if last_success else None
        top = result.reasons[0] if result.reasons else "all good"
        if len(result.reasons) > 1:
            top += f" (+{len(result.reasons) - 1} more)"
        rows.append(
            f'<button class="row" data-view="p-{esc(p.name)}" '
            f'aria-label="{esc(p.name)}: {result.level.label}, open details">'
            f'<span class="row-name">{esc(p.name)}</span>'
            f"<span>{badge(result.level)}</span>"
            f'<span class="row-reason">{esc(top)}</span>'
            f"<span>{run_strip(p, now)}</span>"
            f'<span class="row-when">last success {esc(fmt_ago(success_at, now))}</span>'
            '<span class="chev" aria-hidden="true">›</span>'
            "</button>"
        )
    if not rows:
        rows.append('<p class="muted">No pipelines are configured on the Pi yet.</p>')
    return (
        '<section class="view" id="view-summary">'
        f"{host_section(report)}"
        '<section class="card"><div class="card-head"><h2>Pipelines</h2>'
        '<span class="muted small">recent runs: oldest → newest</span></div>'
        f'<div class="rows">{"".join(rows)}</div></section>'
        f"{extra}</section>"
    )


# --- detail ----------------------------------------------------------------------------


def _facts(pairs: list[tuple[str, str]]) -> str:
    return (
        '<dl class="facts">'
        + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in pairs)
        + "</dl>"
    )


def nice_ceiling(value: float) -> float:
    """The smallest 1, 2, 2.5 or 5 x 10^k at or above `value`, for a clean axis top."""
    if value <= 0:
        return 1.0
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 2.5, 5, 10):
        if step * magnitude >= value:
            return step * magnitude
    return 10 * magnitude


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


@dataclass(frozen=True)
class Column:
    value: float | None  # None draws a "no value" marker at the baseline
    css: str  # ok, fail, warn, run or none
    tip: str  # lines separated by \n; the first is the value


def column_chart(
    title: str,
    columns: list[Column],
    *,
    tick: Callable[[float], str],
    legend: list[tuple[str, str]],
    note: str = "",
    counts: bool = False,
    axis: tuple[str, str] = ("older", "newest"),
    extra: str = "",
) -> str:
    """Columns from one baseline, oldest left, with a 0 / half / top axis and a tooltip
    per column (hover or keyboard focus). The run history table holds every value too."""
    top = nice_ceiling(max((c.value or 0 for c in columns), default=0))
    if counts:
        top = max(top, 2.0)  # whole numbers only: never a 0.5 tick for a count
    slots = []
    for c in columns:
        label = esc(c.tip.replace("\n", " · "))
        if c.value is None:
            mark = '<span class="nil" aria-hidden="true"></span>'
        else:
            height = 100 * c.value / top
            mark = f'<span class="bar {c.css}" style="height:{height:.1f}%"></span>'
            if c.value > 0 and height < 2:
                mark = f'<span class="bar {c.css}" style="height:2px"></span>'
        slots.append(
            f'<span class="slot" tabindex="0" data-tip="{esc(c.tip)}" aria-label="{label}">'
            f"{mark}</span>"
        )
    keys = "".join(f'<span class="key {css}"></span>{esc(name)}' for css, name in legend)
    ticks = "".join(
        f'<span class="tick" style="bottom:{pct}%">{esc(tick(top * pct / 100))}</span>'
        for pct in (0, 50, 100)
        if not (counts and pct == 50 and (top / 2) % 1)
    )
    note_html = f'<p class="small muted chart-note">{esc(note)}</p>' if note else ""
    return (
        f'<section class="card chart-card"><div class="card-head"><h3>{esc(title)}</h3>'
        f'<span class="legend">{keys}</span></div>'
        f'<div class="plot"><div class="yaxis">{ticks}</div>'
        f'<div class="cols" role="group" aria-label="{esc(title)}">{"".join(slots)}</div></div>'
        f'<div class="chart-axis"><span>{esc(axis[0])}</span><span>{esc(axis[1])}</span></div>'
        f"{note_html}{extra}</section>"
    )


def _when_line(r, now: datetime) -> str:
    return f"{fmt_when(r.started_at, now)} · {r.status}"


def health_tiles(p: PipelineReport) -> str:
    runs = [r for r in p.status.runs if r.status != "running"]
    if not runs:
        return ""
    ok = [r for r in runs if r.status == "success"]
    tiles = [
        _tile("Success rate", f"{len(ok) / len(runs):.0%}", f"{len(ok)} of {len(runs)} runs"),
        _tile(
            "Typical run time",
            fmt_duration(_median([r.duration_seconds for r in ok if r.duration_seconds])),
            "median of successful runs",
        ),
    ]
    counts = [r.rows_synced for r in ok if r.rows_synced is not None]
    if counts:
        tiles.append(
            _tile("Records per run", f"{_median(counts):,.0f}", f"median · {sum(counts):,} in all")
        )
    return f'<div class="tiles health">{"".join(tiles)}</div>'


def health_charts(p: PipelineReport, now: datetime) -> str:
    runs = [r for r in reversed(p.status.runs) if r.status != "running"]
    if not runs:
        return ""
    charts = []

    charts.append(
        column_chart(
            "Run time",
            [
                Column(
                    r.duration_seconds,
                    "run" if r.status == "success" else _RUN_CLASS[r.status],
                    f"{fmt_duration(r.duration_seconds)}\n{_when_line(r, now)}",
                )
                for r in runs
            ],
            tick=lambda v: fmt_duration(v) if v else "0",
            legend=[("run", "success"), ("fail", "failed"), ("warn", "canceled")],
        )
    )

    if any(r.rows_synced is not None for r in runs):
        charts.append(
            column_chart(
                "Records per run",
                [
                    Column(
                        r.rows_synced,
                        "run",
                        (f"{r.rows_synced:,} records" if r.rows_synced is not None else "no count")
                        + f"\n{_when_line(r, now)}",
                    )
                    for r in runs
                ],
                tick=lambda v: f"{v:,.0f}",
                legend=[],
                counts=True,
                note="A dot on the baseline: the run reported no count (usually a failed run).",
            )
        )

    if any(r.dbt is not None for r in runs):
        cols = []
        for r in runs:
            if r.dbt is None:
                cols.append(Column(None, "none", f"no dbt results\n{_when_line(r, now)}"))
                continue
            d = r.dbt
            bad = d.warned + d.errored
            css = "fail" if d.errored else ("warn" if d.warned else "run")
            cols.append(
                Column(
                    bad,
                    css,
                    f"{d.errored} errors, {d.warned} warnings\n{d.passed} passing\n"
                    f"{_when_line(r, now)}",
                )
            )
        charts.append(
            column_chart(
                "dbt tests not passing",
                cols,
                tick=lambda v: f"{v:,.0f}",
                legend=[("warn", "warnings only"), ("fail", "with errors")],
                counts=True,
                note="Empty means every test passed.",
            )
        )
    return "".join(charts)


def _history_table(p: PipelineReport, now: datetime) -> str:
    rows = []
    for r in p.status.runs:
        dbt = "–" if r.dbt is None else f"{r.dbt.passed} / {r.dbt.warned} / {r.dbt.errored}"
        problem = " · ".join(x for x in (r.failed_step, r.error_type) if x) or ""
        rows.append(
            "<tr>"
            f"<td>{esc(fmt_when(r.started_at, now))}</td>"
            f'<td><span class="dot {_RUN_CLASS[r.status]}"></span>{esc(r.status)}</td>'
            f"<td>{esc(fmt_duration(r.duration_seconds))}</td>"
            f"<td>{esc(r.trigger)}</td>"
            f'<td class="num">{esc("–" if r.rows_synced is None else r.rows_synced)}</td>'
            f'<td class="num">{esc(dbt)}</td>'
            f"<td>{esc(problem)}</td>"
            "</tr>"
        )
    return (
        '<section class="card"><h3>Run history</h3><div class="table-wrap"><table>'
        "<thead><tr><th>Started</th><th>Result</th><th>Took</th><th>Trigger</th>"
        '<th class="num">Rows</th><th class="num">dbt P / W / E</th><th>Problem</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div></section>"
    )


def detail_view(p: PipelineReport, now: datetime, data=None) -> str:
    result = _assess(p, now)
    parts = [
        f'<section class="view" id="view-p-{esc(p.name)}" hidden>',
        '<button class="back" data-view="summary">‹ All pipelines</button>',
        f'<div class="detail-head"><h2>{esc(p.name)}</h2>{badge(result.level)}</div>',
        reasons_list(result.reasons),
        '<div class="grid">',
    ]

    u = p.unit
    daemon = [("Service", p.unit_name)]
    if p.timer_name is not None:
        t = p.timer
        schedule = [("Timer", p.timer_name)]
        if t is None:
            schedule.append(("Timer state", "unavailable"))
        else:
            schedule += [
                ("Timer state", f"{t.active_state} ({t.sub_state})"),
                ("At boot", "yes" if t.enabled == "enabled" else (t.enabled or "–")),
            ]
        schedule += [
            ("Job", p.unit_name),
            ("Job state", "unavailable" if u is None else f"{u.active_state} ({u.sub_state})"),
        ]
        parts.append(f'<section class="card"><h3>Schedule</h3>{_facts(schedule)}</section>')
    elif u is None:
        daemon.append(("State", "unavailable"))
    else:
        daemon += [
            ("State", f"{u.active_state} ({u.sub_state})"),
            ("At boot", "yes" if u.enabled == "enabled" else (u.enabled or "–")),
            ("Since", fmt_when(u.active_since, now)),
            ("Memory", fmt_bytes(u.memory_bytes)),
        ]
        if u.cpu_seconds is not None and u.active_since is not None:
            alive = max(1.0, (now - u.active_since).total_seconds())
            daemon.append(("CPU (avg)", f"{100 * u.cpu_seconds / alive:.1f}% of a core"))
        daemon.append(("Restarts", "–" if u.restarts is None else str(u.restarts)))
    if p.timer_name is None:
        parts.append(f'<section class="card"><h3>Daemon</h3>{_facts(daemon)}</section>')

    s = p.status
    if s is None:
        detail = f" ({p.status_detail})" if p.status_detail else ""
        parts.append(
            '<section class="card"><h3>Status file</h3>'
            f"<p>{esc(p.status_error or 'unavailable')}{esc(detail)}</p>"
            '<p class="muted small">The pipeline writes this after each run. '
            "See docs/status-contract.md.</p></section>"
        )
        parts.append("</div>")
        parts.append(_data(p.name, data, now))
        parts.append("</section>")
        return "".join(parts)

    success = s.last_success
    due = None
    if success is not None and success.finished_at is not None:
        due = success.finished_at + timedelta(hours=s.expected_interval_hours)
    fresh = [
        ("Last success", fmt_ago(success.finished_at if success else None, now)),
        ("At", fmt_when(success.finished_at if success else None, now)),
        ("Expected every", f"{s.expected_interval_hours:g} h"),
        ("Next due", fmt_when(due, now)),
        ("Status written", fmt_ago(s.updated_at, now)),
    ]
    parts.append(f'<section class="card"><h3>Freshness</h3>{_facts(fresh)}</section>')

    if success is not None and success.dbt is not None:
        d = success.dbt
        tests = "".join(f"<li><code>{esc(t)}</code></li>" for t in d.failed_tests)
        parts.append(
            '<section class="card"><h3>dbt (last success)</h3>'
            + _facts(
                [
                    ("Passed", str(d.passed)),
                    ("Warnings", str(d.warned)),
                    ("Errors", str(d.errored)),
                    ("Skipped", str(d.skipped)),
                ]
            )
            + (
                f'<p class="small muted">Not passing:</p><ul class="tests">{tests}</ul>'
                if tests
                else ""
            )
            + "</section>"
        )

    if s.auth is not None:
        a = s.auth
        auth = [
            ("Connection", "working" if a.ok else "failing"),
            ("Checked", fmt_ago(a.checked_at, now)),
        ]
        if a.error_code:
            auth.append(("Error code", a.error_code))
        parts.append(f'<section class="card"><h3>Auth</h3>{_facts(auth)}</section>')

    parts.append("</div>")
    parts.append(health_tiles(p))
    parts.append(health_charts(p, now))
    parts.append(_history_table(p, now) if s.runs else "")
    parts.append(_data(p.name, data, now))
    parts.append("</section>")
    return "".join(parts)


def _data(name: str, data, now: datetime) -> str:
    if data is None:
        return ""
    from pipeline_monitor.data_view import data_section  # it imports this module

    return data_section(name, data, now)


# --- whole body ------------------------------------------------------------------------


def render_body(snap: Snapshot, now: datetime | None = None, data=None, dash=None) -> str:
    """`data`: a data_view.DataSnapshot (summaries in memory), or None for no data section.
    `dash`: a dashboard.DashSnapshot (metrics API answers in memory), or None for none."""
    now = now or datetime.now(UTC)
    report = snap.report

    if report is None:
        overall = Level.UNKNOWN
    else:
        levels = [assess_host(report.host).level] + [
            _assess(p, now).level for p in report.pipelines
        ]
        overall = max(levels)

    updated = fmt_ago(snap.fetched_at, now)
    top = [
        '<header class="top">',
        f"<h1>Pipelines {badge(overall)}</h1>",
        '<div class="top-right">',
        '<span class="tag">demo data</span>' if snap.demo else "",
        f'<span class="muted small">updated {esc(updated)}</span>',
        '<button class="refresh" data-view="chat">Ask</button>',
        '<button class="refresh" data-action="refresh">Refresh</button>',
        "</div></header>",
    ]
    if snap.error:
        old = f" Showing what it reported {fmt_ago(snap.fetched_at, now)}." if report else ""
        top.append(
            f'<div class="banner" role="alert"><strong>Couldn\'t reach the Pi:</strong> '
            f"{esc(snap.error)}.{esc(old)}</div>"
        )
    if report is None:
        top.append(
            '<section class="view" id="view-summary"><section class="card">'
            "<p>No report yet.</p></section></section>"
        )
        return "".join(top)
    from pipeline_monitor.dashboard import dashboard_views, dashboards_card  # imports us

    return (
        "".join(top)
        + summary_view(report, now, dashboards_card(dash))
        + "".join(detail_view(p, now, data) for p in report.pipelines)
        + dashboard_views(dash, now)
    )


# --- page shell ------------------------------------------------------------------------

CSS = """
:root {
  color-scheme: light dark;
  --bg: #f4f4f1; --surface: #fcfcfb; --text: #0b0b0b; --text-2: #52514e; --muted: #6f6e69;
  --line: #e1e0d9; --axis: #c3c2b7; --ring: rgba(11,11,11,.10);
  --good: #0ca30c; --good-text: #006300; --warning: #fab219; --warning-text: #8a5a00;
  --critical: #d03b3b; --critical-text: #b02a2a; --unknown: #8a8984; --run: #2a78d6;
  --hover: rgba(11,11,11,.04);
  --seq: #2370cd;
  --s1: #257de0; --s2: #f47230; --s3: #00b894; --s4: #f2a600; --s5: #ee7fac;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #121211; --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --muted: #9a9993;
    --line: #2c2c2a; --axis: #383835; --ring: rgba(255,255,255,.10);
    --good-text: #0ca30c; --warning-text: #fab219; --critical-text: #ef6b6b; --run: #3987e5;
    --hover: rgba(255,255,255,.05);
    --seq: #338ced;
    --s1: #338ced; --s2: #e76624; --s3: #00a888; --s4: #d28e05; --s5: #e24d8b;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 13px/1.45 -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
  font-variant-numeric: tabular-nums; -webkit-user-select: text; }
#app { max-width: 980px; margin: 0 auto; padding: 18px 22px 40px; }
#view-chat { max-width: 980px; margin: -22px auto 0; padding: 0 22px 40px; }
h1 { font-size: 20px; margin: 0; display: flex; gap: 10px; align-items: center; }
h2 { font-size: 15px; margin: 0; }
h3 { font-size: 12px; margin: 0 0 8px; color: var(--text-2); text-transform: uppercase;
  letter-spacing: .04em; font-weight: 600; }
.top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
.top-right { display: flex; gap: 10px; align-items: center; }
.muted { color: var(--muted); } .small { font-size: 12px; }
.tag { font-size: 11px; padding: 2px 8px; border-radius: 99px; border: 1px solid var(--axis);
  color: var(--text-2); }
button { font: inherit; color: inherit; cursor: pointer; }
.refresh, .back { background: var(--surface); border: 1px solid var(--ring); border-radius: 6px;
  padding: 4px 12px; }
.refresh:hover, .back:hover { background: var(--hover); }
.refresh[disabled] { opacity: .6; cursor: progress; }
.back { margin-bottom: 12px; }
#client-problem { max-width: 936px; margin: 14px auto 0; }
.banner { background: var(--surface); border: 1px solid var(--critical); border-left-width: 4px;
  border-radius: 6px; padding: 8px 12px; margin-bottom: 14px; }
.card { background: var(--surface); border: 1px solid var(--ring); border-radius: 10px;
  padding: 14px 16px; margin-bottom: 14px; }
.card-head { display: flex; justify-content: space-between; align-items: center; gap: 10px;
  margin-bottom: 10px; }
.card-head h3 { margin: 0; }
.badge { display: inline-flex; gap: 4px; align-items: center; font-size: 12px; font-weight: 600;
  padding: 1px 8px; border-radius: 99px; border: 1px solid currentColor; white-space: nowrap; }
.badge.ok { color: var(--good-text); } .badge.warn { color: var(--warning-text); }
.badge.fail { color: var(--critical-text); } .badge.unknown { color: var(--muted); }
.reasons { margin: 0 0 10px; padding-left: 18px; color: var(--text-2); }
.tiles { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; }
.tile { border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; }
.tile-label { font-size: 11px; color: var(--muted); }
.tile-value { font-size: 18px; font-weight: 600; }
.tile-sub { font-size: 11px; color: var(--text-2); }
.rows { display: flex; flex-direction: column; }
.row.dash { grid-template-columns: 110px 1fr 14px; }
.chat-top { display: flex; justify-content: space-between; }
#chat-log { display: flex; flex-direction: column; gap: 10px; margin: 10px 0; }
.msg { border: 1px solid var(--line); border-radius: 10px; padding: 8px 12px; max-width: 85%; }
.msg p { margin: 4px 0; }
.msg.user { align-self: flex-end; white-space: pre-wrap; background: var(--line); }
.msg.bot { align-self: flex-start; max-width: 100%; width: 100%; box-sizing: border-box; }
.msg.problem { color: var(--critical-text); }
.chat-form { display: flex; gap: 8px; align-items: flex-end; }
.chat-form textarea { flex: 1; font: inherit; color: inherit; background: none; resize: vertical;
  border: 1px solid var(--line); border-radius: 8px; padding: 8px; }
.tiles.dash { grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); margin-bottom: 14px; }
.row { display: grid; grid-template-columns: 110px 86px 1fr auto 140px 14px; gap: 12px;
  align-items: center; text-align: left; background: none; border: 0;
  border-top: 1px solid var(--line); padding: 10px 6px; border-radius: 0; }
.row:first-child { border-top: 0; }
.row:hover { background: var(--hover); }
.row-name { font-weight: 600; }
.row-reason { color: var(--text-2); overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; }
.row-when { color: var(--muted); font-size: 12px; text-align: right; }
.chev { color: var(--muted); font-size: 16px; }
.strip { display: inline-flex; gap: 2px; }
.cell { width: 7px; height: 14px; border-radius: 2px; background: var(--unknown); }
.ok { --c: var(--good); } .fail { --c: var(--critical); } .warn { --c: var(--warning); }
.run { --c: var(--run); }
.cell, .dot, .key { background: var(--c, var(--unknown)); }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
.detail-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.detail-head h2 { font-size: 20px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px;
  margin-bottom: 0; }
.grid .card { margin-bottom: 14px; min-width: 0; }
.facts { display: grid; grid-template-columns: auto 1fr; gap: 3px 12px; margin: 0; }
.facts dt { color: var(--muted); white-space: nowrap; }
.facts dd { margin: 0; overflow-wrap: anywhere; }
.tests { margin: 4px 0 0; padding-left: 18px; }
.tests code { overflow-wrap: anywhere; }
code { font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; }
.legend { display: flex; gap: 6px; align-items: center; font-size: 12px; color: var(--text-2); }
.key { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-left: 8px; }
.tiles.health { grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); margin-bottom: 14px; }
.tiles.health .tile { background: var(--surface); border-color: var(--ring); }
.tiles.health .tile-value { font-variant-numeric: normal; }
.plot { display: grid; grid-template-columns: 44px 1fr; height: 120px; }
.yaxis { position: relative; border-right: 1px solid var(--line); margin-right: 6px; }
.tick { position: absolute; right: 6px; transform: translateY(50%); font-size: 11px;
  color: var(--muted); white-space: nowrap; }
.cols { display: flex; align-items: flex-end; height: 100%; position: relative;
  border-bottom: 1px solid var(--axis);
  background: linear-gradient(var(--line), var(--line)) 0 0 / 100% 1px no-repeat,
    linear-gradient(var(--line), var(--line)) 0 50% / 100% 1px no-repeat; }
.slot { flex: 1; height: 100%; display: flex; align-items: flex-end; justify-content: center;
  padding: 0 1px; outline: none; border-radius: 3px; }
.slot:hover, .slot:focus-visible { background: var(--hover); }
.slot:focus-visible { box-shadow: inset 0 0 0 2px var(--run); }
.bar { width: 100%; max-width: 24px; border-radius: 4px 4px 0 0; background: var(--c); }
.slot:hover .bar, .slot:focus-visible .bar { filter: brightness(1.12); }
.bar.run, .key.run { --c: var(--run); }
.nil { width: 6px; height: 6px; border-radius: 50%; margin-bottom: -3px;
  background: var(--surface); box-shadow: 0 0 0 1.5px var(--unknown); }
.chart-axis { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted);
  margin: 4px 0 0 44px; }
.chart-note { margin: 6px 0 0; }
#tip { position: fixed; z-index: 10; pointer-events: none; background: var(--surface);
  border: 1px solid var(--ring); border-radius: 6px; padding: 6px 9px; font-size: 12px;
  box-shadow: 0 4px 14px rgba(0,0,0,.12); max-width: 260px; }
#tip .tip-value { font-weight: 600; color: var(--text); }
#tip .tip-sub { color: var(--text-2); }
.rate { font-size: 12px; color: var(--text-2); margin-left: 8px; }
.data { margin-top: 26px; }
.data-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 8px; }
.data-head h2 { font-size: 17px; }
.data-problem { background: var(--surface); border: 1px solid var(--warning);
  border-left-width: 4px; border-radius: 6px; padding: 6px 10px; }
.legend.wrap { flex-wrap: wrap; margin: -4px 0 8px; }
.s1 { --c: var(--s1); } .s2 { --c: var(--s2); } .s3 { --c: var(--s3); }
.s4 { --c: var(--s4); } .s5 { --c: var(--s5); } .other { --c: var(--unknown); }
.slot.stack { flex-direction: column-reverse; justify-content: flex-start; align-items: center;
  gap: 2px; }
.seg { display: block; width: 100%; max-width: 24px; background: var(--c); flex: none; }
.slot.stack .seg:last-child { border-radius: 4px 4px 0 0; }
.slot.stack:hover .seg, .slot.stack:focus-visible .seg { filter: brightness(1.12); }
.ranking { display: flex; flex-direction: column; gap: 4px; }
.rank-row { display: grid; grid-template-columns: 150px 1fr 80px; gap: 10px; align-items: center;
  padding: 2px 4px; border-radius: 4px; outline: none; }
.rank-row:hover, .rank-row:focus-visible { background: var(--hover); }
.rank-name { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rank-track { height: 12px; }
.rank-bar { display: block; height: 100%; border-radius: 0 4px 4px 0; background: var(--run);
  min-width: 2px; }
.rank-value { text-align: right; font-variant-numeric: tabular-nums; }
.heatmap { display: grid; grid-template-columns: 86px repeat(24, 1fr); gap: 2px;
  align-items: center; }
.hm-day, .hm-hour { font-size: 11px; color: var(--muted); white-space: nowrap; }
.hm-cell { height: 16px; border-radius: 2px; outline: none; }
.hm-cell.none { box-shadow: inset 0 0 0 1px var(--line); }
.hm-cell:hover, .hm-cell:focus-visible { box-shadow: inset 0 0 0 2px var(--text); }
.hm-legend { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--muted); }
.hm-ramp { width: 90px; height: 8px; border-radius: 2px;
  background: linear-gradient(to right, var(--line), var(--seq)); }
.data-table { margin-top: 8px; font-size: 12px; }
.data-table summary { cursor: pointer; color: var(--text-2); }
.data-table table { margin-top: 6px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-weight: 600; color: var(--muted); font-size: 11px;
  border-bottom: 1px solid var(--axis); padding: 4px 8px; }
td { border-bottom: 1px solid var(--line); padding: 5px 8px; white-space: nowrap; }
.num { text-align: right; }
tr:hover td { background: var(--hover); }
@media (max-width: 760px) {
  .tiles { grid-template-columns: repeat(2, 1fr); }
  .row { grid-template-columns: 1fr auto; }
  .row-reason, .row-when, .chev, .row > span:nth-child(4) { display: none; }
}
"""

JS = """
let current = "summary";
function show(view) {
  const target = document.getElementById("view-" + view) ? view : "summary";
  current = target;
  for (const el of document.querySelectorAll(".view")) {
    el.hidden = el.id !== "view-" + target;
  }
  window.scrollTo(0, 0);
}
function paint(body) {
  const keep = current;
  hideTip();
  document.getElementById("app").innerHTML = body;
  current = keep;
  for (const el of document.querySelectorAll(".view")) {
    el.hidden = el.id !== "view-" + current;
  }
  if (!document.getElementById("view-" + current)) show("summary");
}
function problem(message) {
  // Shown outside #app so a repaint can't hide it; also sent to the app's log.
  const box = document.getElementById("client-problem");
  box.textContent = message;
  box.hidden = false;
  try { window.pywebview.api.client_error(message); } catch (e) { /* no bridge to log to */ }
}
function clearProblem() { document.getElementById("client-problem").hidden = true; }
async function refresh() {
  const button = document.querySelector("[data-action=refresh]");
  if (button) { button.disabled = true; button.textContent = "Refreshing…"; }
  try {
    paint(await window.pywebview.api.refresh());
    clearProblem();
  } catch (e) {
    problem("Refresh failed inside the app (" + (e && e.name || "error") + "). " +
            "Details: ~/Library/Logs/pipeline-monitor.log");
    if (button) { button.disabled = false; button.textContent = "Refresh"; }
  }
}
document.addEventListener("click", (event) => {
  const viewEl = event.target.closest("[data-view]");
  if (viewEl) {
    show(viewEl.dataset.view);
    if (viewEl.dataset.view === "chat") document.getElementById("chat-input").focus();
    return;
  }
  if (event.target.closest("[data-action=refresh]")) refresh();
  if (event.target.closest("[data-action=chat-reset]")) resetChat();
});
// The chat: answers come back as HTML built (and escaped) in Python.
let asking = false;
function chatLog(html) {
  const log = document.getElementById("chat-log");
  log.innerHTML = html;
  const last = log.lastElementChild;
  if (last) last.scrollIntoView({block: "end"});
}
async function ask(event) {
  event.preventDefault();
  const box = document.getElementById("chat-input");
  const text = box.value.trim();
  if (!text || asking) return;
  asking = true;
  const send = document.getElementById("chat-send");
  send.disabled = true; send.textContent = "Thinking…";
  const log = document.getElementById("chat-log");
  const hint = log.querySelector(".chat-hint");
  if (hint) hint.remove();
  const mine = document.createElement("div");
  mine.className = "msg user";
  mine.textContent = text;
  log.appendChild(mine);
  mine.scrollIntoView({block: "end"});
  try {
    chatLog(await window.pywebview.api.ask(text));
    box.value = "";
  } catch (e) {
    problem("The chat failed inside the app (" + (e && e.name || "error") + "). " +
            "Details: ~/Library/Logs/pipeline-monitor.log");
  } finally {
    asking = false;
    send.disabled = false; send.textContent = "Ask";
    box.focus();
  }
}
async function resetChat() {
  if (asking) return;
  try { chatLog(await window.pywebview.api.chat_reset()); } catch (e) { /* stays as is */ }
}
document.getElementById("chat-form").addEventListener("submit", ask);
document.getElementById("chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) ask(event);
});
// One tooltip for every chart column: the value first, then when and how the run went.
// Text goes in with textContent only.
function showTip(el, x, y) {
  const tip = document.getElementById("tip");
  tip.replaceChildren();
  el.dataset.tip.split("\\n").forEach((line, i) => {
    const row = document.createElement("div");
    row.className = i === 0 ? "tip-value" : "tip-sub";
    row.textContent = line;
    tip.appendChild(row);
  });
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  const left = Math.min(x + 12, window.innerWidth - box.width - 8);
  const top = y - box.height - 12 < 8 ? y + 16 : y - box.height - 12;
  tip.style.left = Math.max(8, left) + "px";
  tip.style.top = top + "px";
}
function hideTip() { document.getElementById("tip").hidden = true; }
document.addEventListener("pointermove", (event) => {
  const el = event.target.closest && event.target.closest("[data-tip]");
  if (el) showTip(el, event.clientX, event.clientY); else hideTip();
});
document.addEventListener("focusin", (event) => {
  const el = event.target.closest && event.target.closest("[data-tip]");
  if (!el) { hideTip(); return; }
  const r = el.getBoundingClientRect();
  showTip(el, r.left + r.width / 2, r.top);
});
document.addEventListener("focusout", hideTip);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && event.target.id !== "chat-input") show("summary");
  if ((event.metaKey || event.ctrlKey) && event.key === "r") { event.preventDefault(); refresh(); }
});
let started = false;
async function boot() {
  if (started || !(window.pywebview && window.pywebview.api && window.pywebview.api.refresh)) {
    return;
  }
  started = true;
  try {
    paint(await window.pywebview.api.render());
    chatLog(await window.pywebview.api.chat_render());
    refresh();
    const minutes = await window.pywebview.api.refresh_minutes();
    setInterval(refresh, minutes * 60 * 1000);
    // Re-render every 30 s so "5 min ago" stays true between fetches.
    setInterval(async () => {
      try { paint(await window.pywebview.api.render()); } catch (e) { /* next tick */ }
    }, 30 * 1000);
  } catch (e) {
    problem("The app couldn't start its refresh loop (" + (e && e.name || "error") + ").");
  }
}
window.addEventListener("pywebviewready", boot);
boot();  // in case the bridge was ready before this script ran
setTimeout(() => {
  if (!started) {
    problem("The app's bridge to Python didn't start, so it can't refresh. " +
            "Details: ~/Library/Logs/pipeline-monitor.log");
  }
}, 8000);
"""

# The chat sits outside #app, so the 30-second repaint never wipes a half-typed question.
CHAT_SHELL = (
    '<section class="view chat" id="view-chat" hidden>'
    '<div class="chat-top"><button class="back" data-view="summary">‹ All pipelines</button>'
    '<button class="back" data-action="chat-reset">New chat</button></div>'
    "<h2>Ask about your data</h2>"
    '<div id="chat-log" aria-live="polite"></div>'
    '<form id="chat-form" class="chat-form">'
    '<textarea id="chat-input" rows="2" maxlength="1000" '
    'placeholder="How much did I spend on dining last month?" aria-label="Your question">'
    "</textarea>"
    '<button id="chat-send" class="refresh" type="submit">Ask</button></form>'
    '<p class="muted small">A model on this Mac answers by looking up metrics from the Pi. '
    "Nothing is saved: closing the app or New chat forgets it all.</p>"
    "</section>"
)

# 'unsafe-eval' is required by pywebview's own bridge, which builds the Python-calling
# functions with `new Function(...)` (webview/js/api.js). Without it the bridge never
# appears and the window can't refresh. Nothing can be fetched or loaded from anywhere
# (default-src 'none'), and every piece of text in the page is escaped.
CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline' 'unsafe-eval'; img-src data:"
)


def page(body: str) -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        "<title>Pipeline Monitor</title>"
        f"<style>{CSS}</style></head><body>"
        '<div id="client-problem" class="banner" role="alert" hidden></div>'
        '<div id="tip" role="tooltip" hidden></div>'
        f'<main id="app">{body}</main>'
        f"{CHAT_SHELL}"
        f"<script>{JS}</script></body></html>"
    )
