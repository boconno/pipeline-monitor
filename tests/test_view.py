"""The app's HTML: structure, escaping, and what each view shows."""

import re
from dataclasses import replace
from datetime import timedelta

from conftest import NOW

from pipeline_monitor.demo import demo_report
from pipeline_monitor.report import parse_report, report_to_dict
from pipeline_monitor.view import CSP, Snapshot, fmt_duration, fmt_span, page, render_body


def body(**overrides) -> str:
    snap = Snapshot(demo_report(NOW), NOW - timedelta(minutes=3), None)
    return render_body(replace(snap, **overrides), NOW)


def test_summary_and_one_detail_per_pipeline():
    html = body()
    assert 'id="view-summary"' in html
    for name in ("cards", "sleep", "weather"):
        assert f'id="view-p-{name}" hidden' in html
        assert f'data-view="p-{name}"' in html


def test_health_shows_icon_and_word_not_just_color():
    html = body()
    assert re.search(r'class="badge fail"><span aria-hidden="true">✕</span> fail', html)
    assert re.search(r'class="badge unknown"><span aria-hidden="true">\?</span> unknown', html)


def test_reasons_are_listed():
    html = body()
    assert "auth failing: invalid_grant" in html
    assert "no status file yet" in html
    assert "dbt: 1 warning(s)" in html
    assert "last run failed at refresh_token (AuthError) (+2 more)" in html


def test_updated_time_and_refresh():
    html = body()
    assert "updated 3 min ago" in html
    assert 'data-action="refresh"' in html


def test_error_banner_keeps_old_data():
    html = body(error="the Pi isn't answering (is it on?)")
    assert 'role="alert"' in html
    assert "Showing what it reported 3 min ago" in html
    assert 'id="view-summary"' in html


def test_no_report_yet():
    html = render_body(Snapshot(None, None, "not set up yet"), NOW)
    assert "No report yet" in html and "not set up yet" in html


def test_demo_tag():
    assert "demo data" in body(demo=True)
    assert "demo data" not in body()


def test_detail_contents():
    html = body()
    cards = html[html.index('id="view-p-cards"') : html.index('id="view-p-sleep"')]
    for text in ("Daemon", "Freshness", "dbt (last success)", "Auth", "Run time", "Run history"):
        assert text in cards
    assert "RateLimitError" in cards
    assert "uncategorized_share" in cards
    assert "% of a core" in cards
    weather = html[html.index('id="view-p-weather"') :]
    assert "Status file" in weather and "missing" in weather


def test_text_from_the_pi_is_escaped():
    # The contract already blocks markup in most fields; status_detail and the fetch error
    # are free text, so they must be escaped.
    doc = report_to_dict(demo_report(NOW))
    doc["pipelines"][2]["status_detail"] = '<img src=x onerror="alert(1)">'
    snap = Snapshot(parse_report(doc), NOW, "<script>alert(2)</script>")
    html = render_body(snap, NOW)
    assert "<img" not in html and "<script>" not in html
    assert "&lt;img src=x" in html and "&lt;script&gt;" in html


def test_page_has_strict_csp():
    html = page(body())
    assert "default-src 'none'" in CSP
    assert CSP in html
    assert "http://" not in html and "https://" not in html


def test_format_helpers():
    assert fmt_duration(130) == "2m 10s"
    assert fmt_duration(42) == "42s"
    assert fmt_duration(None) == "–"
    assert fmt_span(30) == "30s"
    assert fmt_span(600) == "10 min"
    assert fmt_span(26 * 3600) == "26 h"
    assert fmt_span(5 * 86400) == "5 days"
