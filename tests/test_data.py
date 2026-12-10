"""Data charts on the Mac: the data key, fetching summaries, memory-only state, the charts."""

import json
import re
from datetime import UTC, datetime

import pytest
from conftest import NOW

from pipeline_monitor.app import Api
from pipeline_monitor.data_view import (
    DataSnapshot,
    buckets,
    data_section,
    fmt_tick,
    fmt_value,
    humanize,
)
from pipeline_monitor.demo import demo_report, demo_summaries
from pipeline_monitor.fetch import (
    Completed,
    DataNotSetUp,
    FetchError,
    fetch_summaries,
    ssh_command,
)
from pipeline_monitor.report import Report
from pipeline_monitor.settings import Settings, load_settings, save_settings
from pipeline_monitor.summary import parse_summary, summary_report_to_dict
from pipeline_monitor.view import Snapshot, render_body


@pytest.fixture
def settings(tmp_path):
    key, data_key = tmp_path / "monitor_key", tmp_path / "data_key"
    key.write_text("not a real key")
    data_key.write_text("not a real key")
    return Settings("monitor@testpi", key, 5, data_key)


def runner(payload: bytes, code: int = 0, stderr: bytes = b""):
    calls = []

    def run(argv):
        calls.append(argv)
        return Completed(code, payload, stderr)

    run.calls = calls
    return run


def summaries_payload():
    return json.dumps(summary_report_to_dict(demo_summaries(NOW))).encode()


# --- settings and ssh ------------------------------------------------------------------


def test_data_target_and_round_trip(tmp_path, settings):
    assert settings.data_target == "monitor-data@testpi"
    path = tmp_path / "c.toml"
    save_settings(settings, path)
    assert load_settings(path) == settings


def test_old_config_without_data_key_still_loads(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('target = "monitor@testpi"\nkey = "/tmp/k"\n')
    loaded = load_settings(path)
    assert loaded.data_key.name == "pipeline_monitor_data_ed25519"


def test_data_ssh_command_uses_only_the_data_key(settings):
    argv = ssh_command(settings, data=True)
    assert argv[-2:] == ["--", "monitor-data@testpi"]  # no remote command, ever
    assert argv[argv.index("-i") + 1] == str(settings.data_key)
    assert "IdentitiesOnly=yes" in argv and "BatchMode=yes" in argv
    assert str(settings.key) not in argv


# --- fetch -----------------------------------------------------------------------------


def test_fetch_summaries_ok(settings):
    run = runner(summaries_payload())
    report = fetch_summaries(settings, run)
    assert [e.name for e in report.pipelines] == ["cards", "sleep", "weather"]
    assert run.calls[0][-1] == "monitor-data@testpi"


def test_no_data_key_means_off(settings, tmp_path):
    off = Settings(settings.target, settings.key, 5, tmp_path / "missing")
    with pytest.raises(DataNotSetUp):
        fetch_summaries(off, runner(b"{}"))


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (runner(b"", 255, b"Permission denied (publickey)."), "rejected the data key"),
        (runner(b"", 255, b"Could not resolve hostname"), "can't find the Pi"),
        (runner(b"", 1, b"pipeline-summaries: config not found\n"), "config not found"),
        (runner(b"not json"), "not valid JSON"),
        (runner(json.dumps({"report_version": 1}).encode()), "missing"),
    ],
)
def test_fetch_summaries_failures(settings, result, message):
    with pytest.raises(FetchError, match=message):
        fetch_summaries(settings, result)


def test_fetch_failure_never_quotes_values(settings):
    doc = summary_report_to_dict(demo_summaries(NOW))
    doc["pipelines"][0]["summary"]["series"][0]["points"][0][1] = "Corner Bistro On Main"
    with pytest.raises(FetchError) as info:
        fetch_summaries(settings, runner(json.dumps(doc).encode()))
    assert "bistro" not in str(info.value).lower()


# --- the app keeps data in memory only -------------------------------------------------


def make_api(settings, fetch_data, fetch=lambda s: demo_report(NOW)):
    saved = []
    api = Api(
        settings,
        fetch=fetch,
        fetch_data=fetch_data,
        cache_load=lambda: None,
        cache_save=lambda report, when: saved.append(report),
    )
    return api, saved


def test_refresh_shows_data_and_caches_statuses_only(settings, tmp_path):
    api, saved = make_api(settings, lambda s: demo_summaries(NOW))
    body = api.refresh()
    assert "Weekly spend by category" in body and "Presence share" in body
    assert len(saved) == 1 and all(isinstance(r, Report) for r in saved)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data_key", "monitor_key"]


def test_data_failure_keeps_last_data_and_status(settings):
    calls = {"n": 0}

    def flaky(_):
        calls["n"] += 1
        if calls["n"] > 1:
            raise FetchError("the Pi isn't answering (is it on?)")
        return demo_summaries(NOW)

    api, _ = make_api(settings, flaky)
    api.refresh()
    body = api.refresh()
    assert "Couldn't fetch data" in body and "Showing what it sent last time" in body
    assert "Weekly spend by category" in body
    assert "Couldn&#x27;t reach the Pi" not in body  # the status side is fine


def test_data_off_without_key(settings):
    def off(_):
        raise DataNotSetUp("no data key")

    api, _ = make_api(settings, off)
    assert "Data charts are off" in api.refresh()


def test_status_failure_still_fetches_data(settings):
    def down(_):
        raise FetchError("the Pi isn't answering (is it on?)")

    api, _ = make_api(settings, lambda s: demo_summaries(NOW), fetch=down)
    api.refresh()
    assert api._data.report is not None


def test_a_bug_in_fetching_still_releases_the_lock(settings):
    def boom(_):
        raise RuntimeError("bug")

    api, _ = make_api(settings, lambda s: demo_summaries(NOW), fetch=boom)
    with pytest.raises(RuntimeError):
        api.refresh()
    assert api._lock.acquire(blocking=False)


# --- the charts ------------------------------------------------------------------------


def body(data=None):
    snap = Snapshot(demo_report(NOW), NOW, None)
    return render_body(snap, NOW, data=data)


def section(html, name, nxt=None):
    start = html.index(f'id="view-p-{name}"')
    end = html.index(f'id="view-p-{nxt}"') if nxt else len(html)
    return html[start:end]


def test_no_data_section_without_data():
    assert '<section class="data">' not in body()


def test_spending_charts():
    html = body(DataSnapshot(demo_summaries(NOW), NOW, None))
    cards = section(html, "cards", "sleep")
    for title in (
        "Daily spend by category",
        "Weekly spend by category",
        "Daily spend by category: totals",
        "Monthly spend",
    ):
        assert f"<h3>{title}</h3>" in cards
    # Five category slots plus Other, never a sixth hue.
    assert {"s1", "s2", "s3", "s4", "s5", "other"} <= set(re.findall(r'class="seg (\w+)"', cards))
    assert "s6" not in cards
    assert cards.count(": totals</h3>") == 1  # one ranking per pipeline
    # A table under each time chart (2 stacked, 1 columns); rankings print every value.
    assert cards.count("Show as a table") == 3
    assert "kept in memory only" in cards


def test_hourly_heatmap():
    html = body(DataSnapshot(demo_summaries(NOW), NOW, None))
    sleep = section(html, "sleep", "weather")
    assert "<h3>Presence share</h3>" in sleep and "<h3>People tracked</h3>" in sleep
    assert sleep.count('class="hm-cell"') + sleep.count('class="hm-cell none"') == 2 * 14 * 24
    assert "color-mix(in oklab, var(--seq)" in sleep


def test_pipeline_without_summary():
    html = body(DataSnapshot(demo_summaries(NOW), NOW, None))
    assert "doesn't publish data summaries yet" in section(html, "weather")


def test_every_mark_carries_its_value():
    html = body(DataSnapshot(demo_summaries(NOW), NOW, None))
    data = html[html.index('<section class="data">') :]
    marks = re.findall(r'class="(?:slot stack|slot|rank-row|hm-cell)"[^>]*>', data)
    assert marks and all("data-tip=" in m for m in marks)


def test_data_fetch_error_is_shown_not_raised():
    html = body(DataSnapshot(None, None, "the Pi isn't answering"))
    assert "Couldn't fetch data: the Pi isn&#x27;t answering" in html  # Pi text escaped


def test_buckets_fill_gaps():
    s = parse_summary(
        {
            "schema_version": 1,
            "pipeline": "x",
            "updated_at": NOW.isoformat(),
            "series": [
                {
                    "name": "m",
                    "grain": "month",
                    "unit": "usd",
                    "points": [["2025-11-01", None, 1], ["2026-02-01", None, 2]],
                }
            ],
        }
    ).series[0]
    assert [b.isoformat() for b in buckets(s)] == [
        "2025-11-01",
        "2025-12-01",
        "2026-01-01",
        "2026-02-01",
    ]


def test_formatting():
    assert humanize("daily_spend_by_category") == "Daily spend by category"
    assert fmt_value(1234.5, "usd") == "$1,234" or fmt_value(1234.5, "usd") == "$1,235"
    assert fmt_value(12.5, "usd") == "$12.50" and fmt_value(-12.5, "usd") == "-$12.50"
    assert fmt_value(66.66, "percent") == "67%"
    assert fmt_value(1.25, "count") == "1.2" or fmt_value(1.25, "count") == "1.3"
    assert fmt_tick(20_000, "usd") == "$20K" and fmt_tick(500, "usd") == "$500"


def test_data_section_never_contains_markup_from_data():
    # Keys are contract identifiers, but escape anyway: build a snapshot by hand.
    report = demo_summaries(NOW)
    html = data_section("cards", DataSnapshot(report, NOW, "<b>x</b>"), datetime.now(UTC))
    assert "<b>" not in html and "&lt;b&gt;" in html
