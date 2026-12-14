from dataclasses import replace
from datetime import timedelta

from conftest import NOW

from pipeline_monitor.contract import parse_status
from pipeline_monitor.health import HostState, Level, UnitState, assess_host, assess_pipeline

RUNNING = UnitState(
    active_state="active",
    sub_state="running",
    enabled="enabled",
    active_since=NOW - timedelta(days=1),
    memory_bytes=300_000_000,
    cpu_seconds=100.0,
    restarts=0,
)


def assess(status_doc, *, unit=RUNNING, now=NOW):
    return assess_pipeline(unit=unit, status=parse_status(status_doc), status_error=None, now=now)


def test_healthy(status_doc):
    result = assess(status_doc)
    assert result.level is Level.OK
    assert result.reasons == ()


def test_daemon_down_fails(status_doc):
    result = assess(status_doc, unit=replace(RUNNING, active_state="failed", sub_state="failed"))
    assert result.level is Level.FAIL
    assert "daemon failed" in result.reasons


def test_daemon_not_enabled_warns(status_doc):
    result = assess(status_doc, unit=replace(RUNNING, enabled="disabled"))
    assert result.level is Level.WARN


def test_stale_after_interval_plus_grace(status_doc):
    finished = NOW - timedelta(hours=26, minutes=1)
    status_doc["runs"][0]["finished_at"] = finished.isoformat()
    status_doc["runs"][0]["started_at"] = (finished - timedelta(minutes=2)).isoformat()
    result = assess(status_doc)
    assert result.level is Level.FAIL
    assert result.reasons[0].startswith("stale: last success 26h ago")


def test_not_stale_inside_grace(status_doc):
    finished = NOW - timedelta(hours=25, minutes=59)
    status_doc["runs"][0]["finished_at"] = finished.isoformat()
    status_doc["runs"][0]["started_at"] = (finished - timedelta(minutes=2)).isoformat()
    assert assess(status_doc).level is Level.OK


def test_last_run_failed(status_doc):
    status_doc["runs"].pop(0)
    status_doc["runs"].insert(
        0,
        {
            "started_at": "2026-01-10T18:00:00+00:00",
            "finished_at": "2026-01-10T18:00:30+00:00",
            "status": "failure",
            "failed_step": "dbt_build",
            "error_type": "DbtBuildError",
        },
    )
    result = assess(status_doc)
    assert result.level is Level.FAIL
    assert "last run failed at dbt_build (DbtBuildError)" in result.reasons


def test_running_run_doesnt_hide_last_result(status_doc):
    status_doc["runs"].insert(
        0, {"started_at": "2026-01-10T21:59:00+00:00", "status": "running", "finished_at": None}
    )
    assert assess(status_doc).level is Level.OK


def test_dbt_warnings_warn(status_doc):
    status_doc["runs"][0]["dbt"]["warn"] = 1
    status_doc["runs"][0]["dbt"]["failed_tests"] = ["uncategorized_share"]
    result = assess(status_doc)
    assert result.level is Level.WARN
    assert "dbt: 1 warning(s)" in result.reasons


def test_auth_failing(status_doc):
    status_doc["auth"] = {
        "ok": False,
        "checked_at": "2026-01-10T18:00:03+00:00",
        "error_code": "ITEM_LOGIN_REQUIRED",
    }
    result = assess(status_doc)
    assert result.level is Level.FAIL
    assert "auth failing: ITEM_LOGIN_REQUIRED" in result.reasons


def test_no_runs_yet_is_unknown(status_doc):
    status_doc["runs"] = []
    assert assess(status_doc).level is Level.UNKNOWN


def test_missing_status_file_is_unknown():
    result = assess_pipeline(unit=RUNNING, status=None, status_error="missing", now=NOW)
    assert result.level is Level.UNKNOWN


def test_invalid_status_file_fails():
    result = assess_pipeline(unit=RUNNING, status=None, status_error="invalid", now=NOW)
    assert result.level is Level.FAIL
    assert result.reasons == ("status file invalid",)


def test_worst_reason_first(status_doc):
    status_doc["runs"][0]["dbt"]["warn"] = 1
    result = assess(status_doc, unit=replace(RUNNING, active_state="inactive", sub_state="dead"))
    assert result.level is Level.FAIL
    assert result.reasons[0] == "daemon inactive"


HOST = HostState(
    uptime_seconds=1000,
    load_1m=0.5,
    memory_total_bytes=4_000,
    memory_available_bytes=2_000,
    disk_total_bytes=100,
    disk_free_bytes=50,
    temperature_celsius=50.0,
)


def test_host_ok():
    assert assess_host(HOST).level is Level.OK


def test_host_warnings():
    result = assess_host(
        replace(HOST, memory_available_bytes=100, disk_free_bytes=5, temperature_celsius=80.0)
    )
    assert result.level is Level.WARN
    assert len(result.reasons) == 3


def test_host_unknowns_are_fine():
    empty = HostState(None, None, None, None, None, None, None)
    assert assess_host(empty).level is Level.OK


# --- timer jobs ------------------------------------------------------------------------

TIMER = UnitState(
    active_state="active",
    sub_state="waiting",
    enabled="enabled",
    active_since=NOW - timedelta(days=1),
    memory_bytes=None,
    cpu_seconds=None,
    restarts=None,
)
JOB_DONE = replace(RUNNING, active_state="inactive", sub_state="dead", enabled="static")


def assess_timed(status_doc, *, unit=JOB_DONE, timer=TIMER, now=NOW):
    return assess_pipeline(
        unit=unit,
        status=parse_status(status_doc),
        status_error=None,
        now=now,
        scheduled=True,
        timer=timer,
    )


def test_timer_job_inactive_between_runs_is_ok(status_doc):
    assert assess_timed(status_doc).level is Level.OK


def test_timer_job_running_now_is_ok(status_doc):
    unit = replace(JOB_DONE, active_state="activating", sub_state="start")
    assert assess_timed(status_doc, unit=unit).level is Level.OK


def test_timer_job_failed_service_fails(status_doc):
    result = assess_timed(status_doc, unit=replace(JOB_DONE, active_state="failed"))
    assert result.level is Level.FAIL
    assert "job failed" in result.reasons


def test_timer_job_stopped_timer_fails(status_doc):
    timer = replace(TIMER, active_state="inactive", sub_state="dead")
    result = assess_timed(status_doc, timer=timer)
    assert result.level is Level.FAIL
    assert "timer inactive" in result.reasons


def test_timer_job_timer_not_enabled_warns(status_doc):
    result = assess_timed(status_doc, timer=replace(TIMER, enabled="disabled"))
    assert result.level is Level.WARN
    assert result.reasons[0].startswith("timer disabled")


def test_timer_job_unknown_timer_state(status_doc):
    assert assess_timed(status_doc, timer=None).level is Level.UNKNOWN


def test_timer_job_still_goes_stale(status_doc):
    result = assess_timed(status_doc, now=NOW + timedelta(days=3))
    assert result.level is Level.FAIL
    assert any(r.startswith("stale") for r in result.reasons)
