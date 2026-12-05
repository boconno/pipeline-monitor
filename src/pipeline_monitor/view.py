"""HTML for the Mac app: a summary of every pipeline and a detail view for each.

Pure functions from a Snapshot to HTML, so the whole UI is testable without a window.
Every piece of text from the report goes through `esc()`; the page's Content Security
Policy forbids loading anything from anywhere.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pipeline_monitor.health import Level, assess_host, assess_pipeline
from pipeline_monitor.report import PipelineReport, Report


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
    return f'<span class="strip" role="img" aria-label="recent runs">{"".join(cells)}</span>'


def _assess(p: PipelineReport, now: datetime):
    return assess_pipeline(unit=p.unit, status=p.status, status_error=p.status_error, now=now)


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


def summary_view(report: Report, now: datetime) -> str:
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
        "</section>"
    )


# --- detail ----------------------------------------------------------------------------


def _facts(pairs: list[tuple[str, str]]) -> str:
    return (
        '<dl class="facts">'
        + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in pairs)
        + "</dl>"
    )


def _duration_chart(p: PipelineReport, now: datetime) -> str:
    runs = [r for r in reversed(p.status.runs) if r.duration_seconds is not None]
    if not runs:
        return ""
    longest = max(r.duration_seconds for r in runs) or 1
    bars = []
    for r in runs:
        height = max(3.0, 100 * r.duration_seconds / longest)
        tip = f"{fmt_when(r.started_at, now)} · {r.status} · {fmt_duration(r.duration_seconds)}"
        bars.append(
            f'<span class="bar-slot" title="{esc(tip)}">'
            f'<span class="bar {_RUN_CLASS[r.status]}" style="height:{height:.1f}%"></span></span>'
        )
    return (
        '<section class="card"><div class="card-head"><h3>Run time</h3>'
        '<span class="legend"><span class="key ok-bar"></span>success '
        '<span class="key fail"></span>failed</span></div>'
        f'<div class="chart"><div class="chart-max">{esc(fmt_duration(longest))}</div>'
        f'<div class="bars">{"".join(bars)}</div></div>'
        '<div class="chart-axis"><span>older</span><span>newest</span></div></section>'
    )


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


def detail_view(p: PipelineReport, now: datetime) -> str:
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
    if u is None:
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
        parts.append("</div></section>")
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
    parts.append(_duration_chart(p, now))
    parts.append(_history_table(p, now) if s.runs else "")
    parts.append("</section>")
    return "".join(parts)


# --- whole body ------------------------------------------------------------------------


def render_body(snap: Snapshot, now: datetime | None = None) -> str:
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
    return (
        "".join(top)
        + summary_view(report, now)
        + "".join(detail_view(p, now) for p in report.pipelines)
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
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #121211; --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --muted: #9a9993;
    --line: #2c2c2a; --axis: #383835; --ring: rgba(255,255,255,.10);
    --good-text: #0ca30c; --warning-text: #fab219; --critical-text: #ef6b6b; --run: #3987e5;
    --hover: rgba(255,255,255,.05);
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 13px/1.45 -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
  font-variant-numeric: tabular-nums; -webkit-user-select: text; }
#app { max-width: 980px; margin: 0 auto; padding: 18px 22px 40px; }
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
.grid .card { margin-bottom: 14px; }
.facts { display: grid; grid-template-columns: auto 1fr; gap: 3px 12px; margin: 0; }
.facts dt { color: var(--muted); white-space: nowrap; }
.facts dd { margin: 0; overflow-wrap: anywhere; }
.tests { margin: 4px 0 0; padding-left: 18px; }
code { font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; }
.legend { display: flex; gap: 6px; align-items: center; font-size: 12px; color: var(--text-2); }
.key { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-left: 8px; }
.key.ok-bar { background: var(--run); }
.chart { position: relative; border-bottom: 1px solid var(--axis); padding-top: 16px; }
.chart-max { position: absolute; top: 0; left: 0; font-size: 11px; color: var(--muted); }
.bars { display: flex; align-items: flex-end; gap: 2px; height: 110px;
  border-top: 1px dashed var(--line); }
.bar-slot { flex: 1; height: 100%; display: flex; align-items: flex-end; }
.bar-slot:hover { background: var(--hover); }
.bar { width: 100%; border-radius: 4px 4px 0 0; background: var(--run); }
.bar.fail { background: var(--critical); } .bar.warn { background: var(--warning); }
.chart-axis { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted);
  margin-top: 4px; }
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
  if (viewEl) { show(viewEl.dataset.view); return; }
  if (event.target.closest("[data-action=refresh]")) refresh();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") show("summary");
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
        f'<main id="app">{body}</main>'
        f"<script>{JS}</script></body></html>"
    )
