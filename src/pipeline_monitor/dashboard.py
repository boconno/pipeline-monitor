"""Per-domain dashboards from the platform's metrics API (insights docs/api-contract.md).

The page for each domain is built from the API's catalogue, so a new metric or domain
on the Pi shows up here without a change to this app:

- tiles: each metric's last full month, and the change from the month before
- the domain's first metric by week, over about six months
- that metric split by its first dimension (e.g. category), by month, plus a ranking
- a table of every metric by month

Responses hold real totals. They live in the app's memory only: never cached, saved or
logged. Every piece of text goes through `esc()`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pipeline_monitor.data_view import (
    _ranking,
    _table,
    fmt_bucket,
    fmt_value,
    humanize,
    series_charts,
)
from pipeline_monitor.metrics import (
    Catalogue,
    Client,
    Connect,
    MetricInfo,
    MetricsNotSetUp,
    ssh_connect,
)
from pipeline_monitor.settings import Settings
from pipeline_monitor.summary import Series
from pipeline_monitor.view import _tile, esc, fmt_ago

MONTHS = 13  # this month and the 12 before it
WEEKS = 26
SPLIT_MONTHS = 6
QUERY_CHUNK = 4  # the API's limit on metrics per query
MIN_AGE = timedelta(minutes=30)  # the data changes once a day; don't ask every 5 minutes


@dataclass(frozen=True)
class Dashboard:
    domain: str
    metrics: tuple[MetricInfo, ...]
    monthly: tuple[Series, ...]  # one per metric, in catalogue order
    weekly: Series | None  # the first metric by week
    split: Series | None  # the first metric with a dimension, grouped by its first one
    split_by: str | None


@dataclass(frozen=True)
class DashSnapshot:
    dashboards: tuple[Dashboard, ...]
    fetched_at: datetime | None
    error: str | None
    off: bool = False  # no metrics key on this Mac


# --- fetching --------------------------------------------------------------------------


def _months_back(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


def _query_all(client: Client, names: list[str], grain: str, start: date, end: date):
    out: list[Series] = []
    for i in range(0, len(names), QUERY_CHUNK):
        out += client.query(names[i : i + QUERY_CHUNK], grain, start, end)
    return out


def build_dashboard(client: Client, catalogue: Catalogue, domain: str, today: date) -> Dashboard:
    metrics = catalogue.for_domain(domain)
    names = [m.name for m in metrics]
    monthly = _query_all(client, names, "month", _months_back(today, MONTHS - 1), today)
    weekly = None
    if "week" in catalogue.grains:
        start = today - timedelta(days=today.weekday()) - timedelta(weeks=WEEKS - 1)
        weekly = client.query(names[:1], "week", start, today)[0]
    split, split_by = None, None
    first = next((m for m in metrics if m.dimensions), None)
    if first is not None:
        split_by = first.dimensions[0]
        start = _months_back(today, SPLIT_MONTHS - 1)
        split = client.query([first.name], "month", start, today, group_by=split_by)[0]
    return Dashboard(domain, tuple(metrics), tuple(monthly), weekly, split, split_by)


def fetch_dashboards(
    settings: Settings, connect: Connect = ssh_connect, today: date | None = None
) -> tuple[Dashboard, ...]:
    """Every domain's dashboard over one connection. The caller keeps them in memory only."""
    if not settings.metrics_key.exists():
        raise MetricsNotSetUp("dashboards aren't set up on this Mac (no metrics key)")
    today = today or date.today()
    with connect(settings) as sock:
        client = Client(sock)
        catalogue = client.catalogue()
        return tuple(build_dashboard(client, catalogue, d, today) for d in catalogue.domains())


# --- rendering -------------------------------------------------------------------------


def _label(m: MetricInfo) -> str:
    return m.label or humanize(m.name)


def _change(now: float, before: float) -> str:
    if before == 0:
        return "no change to compare" if now == 0 else "new this month"
    pct = (now - before) / abs(before) * 100
    arrow = "↑" if pct > 0.5 else "↓" if pct < -0.5 else "→"
    return f"{arrow} {abs(pct):.0f}% vs the month before"


def tiles(d: Dashboard, today: date) -> str:
    this_month = today.replace(day=1)
    last, before = _months_back(today, 1), _months_back(today, 2)
    out = []
    for m, s in zip(d.metrics, d.monthly, strict=True):
        values = {p.t: p.v for p in s.points if p.t < this_month}
        if last not in values:
            out.append(_tile(_label(m), "–", "no data last month"))
            continue
        out.append(
            _tile(
                f"{_label(m)}, {fmt_bucket(last, 'month')}",
                fmt_value(values[last], m.unit),
                _change(values[last], values.get(before, 0.0)),
            )
        )
    return f'<div class="tiles dash">{"".join(out)}</div>'


def monthly_table(d: Dashboard) -> str:
    months = sorted({p.t for s in d.monthly for p in s.points}, reverse=True)
    values = [{p.t: p.v for p in s.points} for s in d.monthly]
    rows = [
        [fmt_bucket(t, "month")]
        + [
            fmt_value(v[t], m.unit) if t in v else "–"
            for m, v in zip(d.metrics, values, strict=True)
        ]
        for t in months
    ]
    return (
        '<section class="card"><div class="card-head"><h3>Every metric by month</h3>'
        '<span class="muted small">newest first</span></div>'
        + _table(["Month"] + [_label(m) for m in d.metrics], rows).replace(
            "<details ", "<details open ", 1
        )
        + "</section>"
    )


DOMAIN_LABELS = {"tv": "TV"}


def domain_label(domain: str) -> str:
    return DOMAIN_LABELS.get(domain) or humanize(domain)


def ratio_split(s: Series, title: str, today: date) -> str:
    """A split share or average: never stacked or totalled (its values don't add up).
    The latest full month as a ranking of values, and every month in a table."""
    this_month = today.replace(day=1)
    full = sorted({p.t for p in s.points if p.t < this_month})
    parts = []
    if full:
        latest = full[-1]
        month = Series(s.name, s.grain, s.unit, tuple(p for p in s.points if p.t == latest))
        parts.append(_ranking(month, f"{title}, {fmt_bucket(latest, 'month')}", as_totals=False))
    keys = sorted({p.k or "other" for p in s.points})
    values = {(p.t, p.k or "other"): p.v for p in s.points}
    months = sorted({p.t for p in s.points}, reverse=True)
    rows = [
        [fmt_bucket(t, "month")]
        + [fmt_value(values[(t, k)], s.unit) if (t, k) in values else "–" for k in keys]
        for t in months
    ]
    table = _table(["Month"] + [humanize(k) for k in keys], rows)
    parts.append(
        f'<section class="card"><div class="card-head"><h3>{esc(title)}, by month</h3>'
        "<span class=\"muted small\">each group's own value; they don't add up</span></div>"
        + table.replace("<details ", "<details open ", 1)
        + "</section>"
    )
    return "".join(parts)


def dashboard_view(d: Dashboard, snap: DashSnapshot, now: datetime) -> str:
    today = now.astimezone().date()
    parts = [
        f'<section class="view" id="view-dash-{esc(d.domain)}" hidden>',
        '<button class="back" data-view="summary">‹ All pipelines</button>',
        f'<div class="detail-head"><h2>{esc(domain_label(d.domain))}</h2></div>',
        '<p class="muted small">From the metrics API on the Pi, kept in memory only. '
        f"Updated {esc(fmt_ago(snap.fetched_at, now))}. The newest column is the period so "
        "far.</p>",
    ]
    if snap.error:
        parts.append(
            f'<p class="data-problem" role="status">Couldn\'t update: {esc(snap.error)}. '
            "Showing the last answer.</p>"
        )
    parts.append(tiles(d, today))
    label = {m.name: _label(m) for m in d.metrics}
    if d.weekly is not None:
        parts.append(series_charts(d.weekly, title=f"{label[d.weekly.name]} by week"))
    if d.split is not None and d.split_by is not None:
        by = humanize(d.split_by).lower()
        title = f"{label[d.split.name]} by {by}"
        info = next(m for m in d.metrics if m.name == d.split.name)
        if info.additive:
            parts.append(series_charts(d.split, title=f"{title}, by month"))
        else:
            parts.append(ratio_split(d.split, title, today))
    parts.append(monthly_table(d))
    parts.append("</section>")
    return "".join(parts)


def dashboards_card(snap: DashSnapshot | None) -> str:
    """The summary page's way in: one button per domain, or why there are none."""
    if snap is None:
        return ""
    head = '<section class="card"><div class="card-head"><h2>Dashboards</h2>'
    if snap.off:
        return (
            f'{head}</div><p class="muted">Off: there\'s no metrics key on this Mac. See the '
            "Mac README, 'Dashboards'.</p></section>"
        )
    body = []
    if snap.error:
        body.append(f'<p class="data-problem" role="status">{esc(snap.error)}.</p>')
    for d in snap.dashboards:
        body.append(
            f'<button class="row dash" data-view="dash-{esc(d.domain)}" '
            f'aria-label="{esc(domain_label(d.domain))} dashboard">'
            f'<span class="row-name">{esc(domain_label(d.domain))}</span>'
            f'<span class="row-reason">{len(d.metrics)} metrics</span>'
            '<span class="chev" aria-hidden="true">›</span></button>'
        )
    if not snap.dashboards and not snap.error:
        body.append('<p class="muted">Loading…</p>' if snap.fetched_at is None else "")
    return (
        f'{head}<span class="muted small">metrics from the platform API</span></div>'
        f'<div class="rows">{"".join(body)}</div></section>'
    )


def dashboard_views(snap: DashSnapshot | None, now: datetime) -> str:
    if snap is None:
        return ""
    return "".join(dashboard_view(d, snap, now) for d in snap.dashboards)
