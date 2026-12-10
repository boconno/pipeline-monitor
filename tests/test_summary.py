"""Data summaries: the strict contract, the report the Mac reads, and `pipeline-summaries`."""

import copy
import json
import os
from datetime import UTC, date, datetime

import pytest

from pipeline_monitor.collect import ConfigError, load_config
from pipeline_monitor.contract import ContractError
from pipeline_monitor.summary import (
    MAX_POINTS,
    SummaryEntry,
    SummaryReport,
    format_table,
    main,
    parse_summary,
    parse_summary_report,
    read_summary,
    summary_report_to_dict,
    summary_to_dict,
)

NOW = datetime(2026, 12, 9, 18, 0, tzinfo=UTC)

# Synthetic: made-up categories and numbers.
GOOD = {
    "schema_version": 1,
    "pipeline": "cards",
    "updated_at": "2026-12-09T18:02:11+00:00",
    "series": [
        {
            "name": "daily_spend_by_category",
            "grain": "day",
            "unit": "usd",
            "points": [
                ["2026-12-07", "groceries", 41.5],
                ["2026-12-07", "coffee", 6],
                ["2026-12-08", "groceries", 12.25],
            ],
        },
        {
            "name": "activity",
            "grain": "hour",
            "unit": "percent",
            "points": [["2026-12-09T13:00:00+00:00", None, 12.5]],
        },
        {
            "name": "monthly_total",
            "grain": "month",
            "unit": "usd",
            "points": [["2026-11-01", None, 900]],
        },
    ],
}


def doc(**changes):
    d = copy.deepcopy(GOOD)
    d.update(changes)
    return d


def series(**changes):
    s = copy.deepcopy(GOOD["series"][0])
    s.update(changes)
    return doc(series=[s])


def test_good_summary_parses():
    s = parse_summary(GOOD, expected_name="cards")
    daily, hourly, monthly = s.series
    assert daily.keys == ("coffee", "groceries")
    assert daily.points[0].t == date(2026, 12, 7) and daily.points[1].v == 6.0
    assert hourly.points[0].t == datetime(2026, 12, 9, 13, tzinfo=UTC)
    assert monthly.points[0].k is None


def test_round_trip():
    s = parse_summary(GOOD)
    assert parse_summary(json.loads(json.dumps(summary_to_dict(s)))) == s


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (doc(extra=1), "unknown keys extra"),
        (doc(schema_version=2), "schema_version"),
        (doc(pipeline="Cards!"), "pipeline"),
        (doc(updated_at="2026-12-09T18:00:00"), "UTC offset"),
        (doc(series=[GOOD["series"][0]] * 2), "unique"),
        (doc(series=[GOOD["series"][0]] * 9), "at most 8"),
        (series(name="Daily Spend"), "name"),
        (series(grain="year"), "grain"),
        (series(unit="eur"), "unit"),
        (series(colour="red"), "unknown keys colour"),
        (series(points=[["2026-12-07", "groceries"]]), "[time, key, value]"),
        (series(points=[["2026-12-07", "Whole Foods", 5]]), "category identifier"),
        (series(points=[["2026-12-07", "a" * 41, 5]]), "category identifier"),
        (series(points=[["2026-12-07", "groceries", "5"]]), "number"),
        (series(points=[["2026-12-07", "groceries", True]]), "number"),
        (series(points=[["2026-12-07", "groceries", float("nan")]]), "out of range"),
        (series(points=[["2026-12-07", "groceries", 2e9]]), "out of range"),
        (series(points=[["12/07/2026", "groceries", 5]]), "date"),
        (series(points=[["2026-12-07T00:00:00+00:00", "groceries", 5]]), "date"),
        (series(points=[["2026-12-07", "g", 1], ["2026-12-07", "g", 2]]), "duplicate"),
        (series(grain="week", points=[["2026-12-09", None, 1]]), "Monday"),
        (series(grain="month", points=[["2026-12-09", None, 1]]), "1st"),
        (series(points=[["2026-12-07", f"k{i}", 1] for i in range(51)]), "more than 50 keys"),
    ],
)
def test_contract_rejects(bad, message):
    with pytest.raises(ContractError, match=message.replace("[", r"\[").replace("]", r"\]")):
        parse_summary(bad)


def test_point_limit():
    points = [["2026-01-01T00:00:00+00:00", None, 1]]
    ok = series(grain="hour", points=points)
    parse_summary(ok)
    too_many = [[f"{2000 + i // 8760}-01-01", None, 1] for i in range(MAX_POINTS + 1)]
    with pytest.raises(ContractError, match="at most"):
        parse_summary(series(points=too_many))


def test_folder_name_must_match():
    with pytest.raises(ContractError, match="folder name"):
        parse_summary(GOOD, expected_name="other")


def test_errors_never_echo_values():
    secret = "corner_bistro_on_main_street"
    with pytest.raises(ContractError) as info:
        parse_summary(series(points=[["2026-12-07", secret.upper(), 5]]))
    assert secret not in str(info.value).lower()


# --- files and the command -------------------------------------------------------------


def _write(root, name, content, mode=0o640):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "summary.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    path.chmod(mode)
    return path


def test_read_summary_states(tmp_path):
    _write(tmp_path, "cards", GOOD)
    assert read_summary(tmp_path, "cards").summary is not None
    assert read_summary(tmp_path, "nope").error == "missing"
    _write(tmp_path, "broken", "{not json")
    assert read_summary(tmp_path, "broken").error == "invalid"
    _write(tmp_path, "wrong", doc(pipeline="cards"))
    assert read_summary(tmp_path, "wrong").detail == "pipeline: doesn't match its folder name"
    (tmp_path / "linked").mkdir()
    os.symlink(tmp_path / "cards" / "summary.json", tmp_path / "linked" / "summary.json")
    assert read_summary(tmp_path, "linked").error == "invalid"
    _write(tmp_path, "huge", " " * (1024 * 1024 + 1))
    assert read_summary(tmp_path, "huge").error == "too_large"


def _config(tmp_path, summary_root):
    path = tmp_path / "pipelines.toml"
    path.write_text(
        f'status_root = "{tmp_path / "status"}"\n'
        f'summary_root = "{summary_root}"\n'
        '[[pipeline]]\nname = "cards"\nunit = "cards.service"\nuser = "cards"\n'
        '[[pipeline]]\nname = "sleep"\nunit = "sleep.service"\nuser = "sleep"\n'
    )
    return path


def test_json_output_is_a_valid_report(tmp_path, capsys):
    root = tmp_path / "summaries"
    _write(root, "cards", GOOD)
    assert main(["--json", "--config", str(_config(tmp_path, root))]) == 0
    report = parse_summary_report(json.loads(capsys.readouterr().out))
    cards, sleep = report.pipelines
    assert cards.summary.series[0].name == "daily_spend_by_category"
    assert sleep.summary is None and sleep.error == "missing"


def test_table_shows_no_values(tmp_path, capsys):
    root = tmp_path / "summaries"
    _write(root, "cards", GOOD)
    assert main(["--config", str(_config(tmp_path, root))]) == 0
    out = capsys.readouterr().out
    assert "daily_spend_by_category (day, usd): 3 points, 2 keys, 2026-12-07 to 2026-12-08" in out
    assert "sleep: missing" in out
    for value in ("41.5", "12.25", "groceries", "coffee", "900"):
        assert value not in out


def test_print_writers(tmp_path, capsys):
    assert main(["--print-writers", "--config", str(_config(tmp_path, tmp_path / "s"))]) == 0
    assert capsys.readouterr().out.split() == ["cards", "cards", "sleep", "sleep"]


def test_report_parser_is_strict():
    report = parse_summary_report(
        summary_report_to_dict(
            parse_summary_report(
                {
                    "report_version": 1,
                    "collected_at": NOW.isoformat(),
                    "pipelines": [
                        {"name": "cards", "summary": GOOD, "error": None, "detail": None}
                    ],
                }
            )
        )
    )
    assert report.pipelines[0].summary.pipeline == "cards"
    base = {"report_version": 1, "collected_at": NOW.isoformat(), "pipelines": []}
    for bad in (
        base | {"extra": 1},
        base | {"report_version": 2},
        base | {"pipelines": [{"name": "cards", "summary": None, "error": None, "detail": None}]},
        base
        | {"pipelines": [{"name": "cards", "summary": GOOD, "error": "missing", "detail": None}]},
        base | {"pipelines": [{"name": "cards", "summary": None, "error": "gone", "detail": None}]},
        base
        | {"pipelines": [{"name": "x", "summary": None, "error": "missing", "detail": "d" * 201}]},
    ):
        with pytest.raises(ContractError):
            parse_summary_report(bad)


def test_table_without_pipelines():
    from pipeline_monitor.summary import SummaryReport

    assert "no pipelines configured" in format_table(SummaryReport(NOW, ()))


# --- config ----------------------------------------------------------------------------


def test_config_summary_root(tmp_path):
    config = load_config(_config(tmp_path, tmp_path / "summaries"))
    assert config.summary_root == tmp_path / "summaries"
    default = tmp_path / "default.toml"
    default.write_text("")
    assert str(load_config(default).summary_root) == "/var/lib/pipeline-summary"


@pytest.mark.parametrize(
    "text",
    ['summary_root = "relative"', "summary_root = 5", 'status_root = "/x"\nsummary_root = "/x"'],
)
def test_config_rejects_bad_summary_root(tmp_path, text):
    path = tmp_path / "bad.toml"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config(path)


def test_table_shows_hourly_ranges_in_local_time(monkeypatch):
    # The case seen on the Pi: 20:00 EST is already the next day in UTC.
    import time

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        doc = {
            "schema_version": 1,
            "pipeline": "radar",
            "updated_at": "2026-12-10T02:00:00Z",
            "series": [
                {
                    "name": "presence_share",
                    "grain": "hour",
                    "unit": "percent",
                    "points": [["2026-12-10T01:00:00Z", None, 40]],
                },
                {
                    "name": "monthly_spend",
                    "grain": "month",
                    "unit": "usd",
                    "points": [["2026-11-01", None, 1], ["2026-12-01", None, 2]],
                },
            ],
        }
        report = SummaryReport(NOW, (SummaryEntry("radar", parse_summary(doc), None, None),))
        table = format_table(report)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    assert "updated 2026-12-09 21:00" in table
    assert "2026-12-09 20:00 to 2026-12-09 20:00" in table
    assert "2026-11-01 to 2026-12-01" in table
