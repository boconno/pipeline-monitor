"""HTML for the data charts: each pipeline's published totals (docs/summary-contract.md).

The summaries arrive validated and live only in the app's memory; nothing here writes or
logs them. Every piece of text goes through `esc()`. Charts are picked by shape:

- keyed series (categories) by day, week or month: stacked columns of the top categories
  (the rest folded into "Other"); the first such series also gets each category's total
  over its period
- unkeyed hourly series: a day x hour heatmap in local time
- unkeyed series by day, week or month: columns

Each chart has a tooltip per mark and a table view, so no value depends on hover or color.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pipeline_monitor.summary import Series, SummaryEntry, SummaryReport
from pipeline_monitor.view import Column, column_chart, esc, fmt_ago, nice_ceiling

TOP_CATEGORIES = 5  # stacked slots 1-5; the rest fold into "Other"
TOP_RANKED = 10
HEATMAP_DAYS = 14
OTHER = "other"


@dataclass(frozen=True)
class DataSnapshot:
    report: SummaryReport | None
    fetched_at: datetime | None
    error: str | None  # the last fetch's failure, if it failed
    off: bool = False  # no data key on this Mac: charts are switched off


# --- formatting ------------------------------------------------------------------------


def humanize(name: str) -> str:
    text = name.replace("_", " ")
    return text[:1].upper() + text[1:]


def fmt_value(value: float, unit: str) -> str:
    if unit == "usd":
        sign = "-" if value < 0 else ""
        v = abs(value)
        return f"{sign}${v:,.0f}" if v >= 100 else f"{sign}${v:,.2f}"
    if unit == "percent":
        return f"{value:.0f}%"
    if unit in ("minutes", "hours"):
        return f"{value:,.0f} {'min' if unit == 'minutes' else 'h'}"
    return f"{value:,.1f}" if abs(value) < 10 else f"{value:,.0f}"


def fmt_tick(value: float, unit: str) -> str:
    if unit == "usd":
        return f"${value / 1000:,.0f}K" if value >= 10_000 else f"${value:,.0f}"
    if unit == "percent":
        return f"{value:.0f}%"
    return f"{value:,.0f}" if value >= 10 or value == int(value) else f"{value:,.1f}"


def fmt_bucket(t: date, grain: str) -> str:
    if grain == "month":
        return t.strftime("%b %Y")
    if grain == "week":
        return "week of " + t.strftime("%b %-d")
    return t.strftime("%a %b %-d")


# --- time buckets ----------------------------------------------------------------------


def _next(t: date, grain: str) -> date:
    if grain == "day":
        return t + timedelta(days=1)
    if grain == "week":
        return t + timedelta(days=7)
    return (t.replace(day=28) + timedelta(days=4)).replace(day=1)  # next month's 1st


def buckets(series: Series) -> list[date]:
    """Every bucket from the first point to the last, so a missing one shows as zero."""
    times = sorted({p.t for p in series.points})
    if not times:
        return []
    out, t = [], times[0]
    while t <= times[-1] and len(out) < 5000:
        out.append(t)
        t = _next(t, series.grain)
    return out


def _table(headers: list[str], rows: list[list[str]], num_from: int = 1) -> str:
    head = "".join(
        f'<th class="num">{esc(h)}</th>' if i >= num_from else f"<th>{esc(h)}</th>"
        for i, h in enumerate(headers)
    )
    body = "".join(
        "<tr>"
        + "".join(
            f'<td class="num">{esc(c)}</td>' if i >= num_from else f"<td>{esc(c)}</td>"
            for i, c in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    return (
        '<details class="data-table"><summary>Show as a table</summary><div class="table-wrap">'
        f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div></details>"
    )


# --- chart forms -----------------------------------------------------------------------


def _plain_columns(series: Series, title: str | None = None) -> str:
    by_time = {p.t: p.v for p in series.points}
    times = buckets(series)
    unit = series.unit
    columns = [
        Column(
            by_time.get(t, 0.0),
            "run",
            f"{fmt_value(by_time.get(t, 0.0), unit)}\n{fmt_bucket(t, series.grain)}",
        )
        for t in times
    ]
    table = _table(
        ["When", humanize(unit if unit != "usd" else "amount")],
        [[fmt_bucket(t, series.grain), fmt_value(by_time.get(t, 0.0), unit)] for t in times],
    )
    first, last = (fmt_bucket(times[0], series.grain), fmt_bucket(times[-1], series.grain))
    return column_chart(
        title or humanize(series.name),
        columns,
        tick=lambda v: fmt_tick(v, unit),
        legend=[],
        axis=(first, last),
        extra=table,
    )


def _category_order(series: Series) -> list[str]:
    totals: dict[str, float] = defaultdict(float)
    for p in series.points:
        totals[p.k or OTHER] += p.v
    return sorted(totals, key=lambda k: (-totals[k], k))


def _stacked(series: Series, title: str | None = None) -> str:
    """Stacked columns: the top categories in fixed slots, everything else as Other."""
    order = _category_order(series)
    top = order[:TOP_CATEGORIES]
    slot = {k: f"s{i + 1}" for i, k in enumerate(top)}
    cells: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for p in series.points:
        key = p.k if p.k in slot else OTHER
        cells[p.t][key] += p.v
    names = [*top, *([OTHER] if len(order) > len(top) else [])]
    times = buckets(series)
    unit = series.unit
    # Refunds can make a bucket negative: the stack shows spending (positive parts) only,
    # and the tooltip and table give the exact net values.
    totals = {t: sum(max(v, 0) for v in cells[t].values()) for t in times}
    top_value = nice_ceiling(max(totals.values(), default=0))
    slots = []
    for t in times:
        parts, lines = [], []
        net = sum(cells[t].values())
        lines.append(f"{fmt_value(net, unit)} in all")
        lines.append(fmt_bucket(t, series.grain))
        for name in names:
            value = cells[t].get(name, 0.0)
            if value:
                lines.append(f"{humanize(name)}: {fmt_value(value, unit)}")
            if value > 0:
                css = slot.get(name, "other")
                parts.append(
                    f'<span class="seg {css}" style="height:{100 * value / top_value:.2f}%"></span>'
                )
        tip = "\n".join(lines)
        slots.append(
            f'<span class="slot stack" tabindex="0" data-tip="{esc(tip)}" '
            f'aria-label="{esc(tip.replace(chr(10), " · "))}">{"".join(parts)}</span>'
        )
    legend = "".join(
        f'<span class="key {slot.get(n, "other")}"></span>{esc(humanize(n))}' for n in names
    )
    ticks = "".join(
        f'<span class="tick" style="bottom:{pct}%">'
        f"{esc(fmt_tick(top_value * pct / 100, unit))}</span>"
        for pct in (0, 50, 100)
    )
    table = _table(
        ["When", *[humanize(n) for n in names], "Net"],
        [
            [
                fmt_bucket(t, series.grain),
                *[fmt_value(cells[t].get(n, 0.0), unit) for n in names],
                fmt_value(sum(cells[t].values()), unit),
            ]
            for t in times
        ],
    )
    title = title or humanize(series.name)
    return (
        f'<section class="card chart-card"><div class="card-head"><h3>{esc(title)}</h3></div>'
        f'<div class="legend wrap">{legend}</div>'
        f'<div class="plot"><div class="yaxis">{ticks}</div>'
        f'<div class="cols" role="group" aria-label="{esc(title)}">{"".join(slots)}</div></div>'
        f'<div class="chart-axis"><span>{esc(fmt_bucket(times[0], series.grain))}</span>'
        f"<span>{esc(fmt_bucket(times[-1], series.grain))}</span></div>"
        f"{table}</section>"
    )


def _ranking(series: Series, title: str | None = None, *, as_totals: bool = True) -> str:
    """Each category's total over the whole period, largest first: one hue, labeled ends."""
    totals: dict[str, float] = defaultdict(float)
    for p in series.points:
        totals[p.k or OTHER] += p.v
    order = sorted(totals, key=lambda k: (-totals[k], k))
    shown = order[:TOP_RANKED]
    rest = order[TOP_RANKED:]
    rows = [(k, totals[k]) for k in shown]
    if rest:
        rows.append((f"{len(rest)} more", sum(totals[k] for k in rest)))
    longest = max((v for _, v in rows), default=0) or 1
    times = sorted({p.t for p in series.points})
    span = f"{fmt_bucket(times[0], series.grain)} to {fmt_bucket(times[-1], series.grain)}"
    unit = series.unit
    bars = "".join(
        '<div class="rank-row" tabindex="0" '
        f'data-tip="{esc(fmt_value(v, unit))}&#10;{esc(humanize(k))}">'
        f'<span class="rank-name">{esc(humanize(k))}</span>'
        f'<span class="rank-track"><span class="rank-bar" '
        f'style="width:{max(0.0, 100 * v / longest):.1f}%"></span></span>'
        f'<span class="rank-value">{esc(fmt_value(v, unit))}</span></div>'
        for k, v in rows
    )
    title = f"{title or humanize(series.name)}" + (": totals" if as_totals else "")
    return (
        f'<section class="card chart-card"><div class="card-head"><h3>{esc(title)}</h3>'
        f'<span class="muted small">{esc(span)}</span></div>'
        f'<div class="ranking" role="group" aria-label="{esc(title)}">{bars}</div></section>'
    )


def _heatmap(series: Series, title: str | None = None) -> str:
    """Rows are local days (newest at the bottom), columns the 24 local hours."""
    values: dict[tuple[date, int], float] = {}
    for p in series.points:
        local = p.t.astimezone()
        values[(local.date(), local.hour)] = p.v
    days = sorted({d for d, _ in values})[-HEATMAP_DAYS:]
    shown = {k: v for k, v in values.items() if k[0] in days}
    unit = series.unit
    top = 100.0 if unit == "percent" else nice_ceiling(max(shown.values(), default=0))
    rows = []
    for d in days:
        cells = []
        for h in range(24):
            v = shown.get((d, h))
            label = f"{d:%a %b %-d}, {h:02d}:00"
            if v is None:
                cells.append(
                    f'<span class="hm-cell none" data-tip="no data&#10;{esc(label)}"></span>'
                )
                continue
            pct = max(0.0, min(100.0, 100 * v / top))
            cells.append(
                f'<span class="hm-cell" tabindex="0" '
                f'style="background:color-mix(in oklab, var(--seq) {pct:.0f}%, var(--line))" '
                f'data-tip="{esc(fmt_value(v, unit))}&#10;{esc(label)}"></span>'
            )
        rows.append(f'<span class="hm-day">{esc(f"{d:%a %b %-d}")}</span>{"".join(cells)}')
    hours = "".join(
        f'<span class="hm-hour">{h:02d}</span>' if h % 6 == 0 else "<span></span>"
        for h in range(24)
    )
    legend = (
        f'<span class="hm-legend"><span>{esc(fmt_tick(0, unit))}</span>'
        '<span class="hm-ramp"></span>'
        f"<span>{esc(fmt_tick(top, unit))}</span></span>"
    )
    table = _table(
        ["Hour", humanize(series.name)],
        [[f"{d:%a %b %-d}, {h:02d}:00", fmt_value(v, unit)] for (d, h), v in sorted(shown.items())],
    )
    title = title or humanize(series.name)
    return (
        f'<section class="card chart-card"><div class="card-head"><h3>{esc(title)}</h3>'
        f"{legend}</div>"
        f'<div class="heatmap" role="group" aria-label="{esc(title)} by hour">'
        f"{''.join(rows)}<span></span>{hours}</div>"
        f'<p class="small muted chart-note">Each square is one hour, in this Mac\'s time zone. '
        f"Outlined: no data that hour.</p>{table}</section>"
    )


def series_charts(series: Series, *, rank: bool = True, title: str | None = None) -> str:
    """`title` replaces the series name as the charts' heading (still escaped)."""
    if not series.points:
        return (
            f'<section class="card"><h3>{esc(title or humanize(series.name))}</h3>'
            '<p class="muted">No data yet.</p></section>'
        )
    if series.grain == "hour":
        return _heatmap(series, title)
    if series.keys:
        return _stacked(series, title) + (_ranking(series, title) if rank else "")
    return _plain_columns(series, title)


# --- the section on a pipeline's page --------------------------------------------------


def _entry(data: DataSnapshot, name: str) -> SummaryEntry | None:
    if data.report is None:
        return None
    return next((e for e in data.report.pipelines if e.name == name), None)


def data_section(name: str, data: DataSnapshot | None, now: datetime) -> str:
    head = '<div class="data-head"><h2>Data</h2>'
    note = '<span class="muted small">totals from the Pi, kept in memory only</span></div>'
    if data is None:
        return ""
    if data.off:
        return (
            f'<section class="data">{head}{note}<section class="card"><p class="muted">'
            "Data charts are off: there's no data key on this Mac. See the Pi deploy "
            "README, 'Adding the data key'.</p></section></section>"
        )
    parts = [f'<section class="data">{head}{note}']
    if data.error:
        parts.append(
            f'<p class="data-problem" role="status">Couldn\'t fetch data: {esc(data.error)}.'
            + (" Showing what it sent last time." if data.report else "")
            + "</p>"
        )
    entry = _entry(data, name)
    if entry is None:
        if data.report is not None:
            parts.append(
                '<section class="card"><p class="muted">Not in the data yet.</p></section>'
            )
    elif entry.summary is None:
        if entry.error == "missing":
            parts.append(
                '<section class="card"><p class="muted">This pipeline doesn\'t publish data '
                "summaries yet.</p></section>"
            )
        else:
            detail = f" ({entry.detail})" if entry.detail else ""
            parts.append(
                f'<section class="card"><p>Its summary file is {esc(entry.error)}{esc(detail)}.'
                '</p><p class="muted small">See docs/summary-contract.md.</p></section>'
            )
    else:
        s = entry.summary
        parts.append(f'<p class="muted small">Published {esc(fmt_ago(s.updated_at, now))}.</p>')
        # One ranking per pipeline, under its first category series: the same categories
        # over a similar period would repeat the same numbers.
        ranked = False
        for x in s.series:
            parts.append(series_charts(x, rank=not ranked))
            ranked = ranked or (bool(x.keys) and x.grain != "hour")
    parts.append("</section>")
    return "".join(parts)
