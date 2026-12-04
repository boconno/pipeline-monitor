import pytest

from pipeline_monitor.contract import (
    MAX_RUNS,
    ContractError,
    parse_status,
    status_to_dict,
)


def test_fixture_is_valid(status_doc):
    status = parse_status(status_doc, expected_name="example")
    assert status.pipeline == "example"
    assert status.last_success.rows_synced == 4
    assert status.last_success.duration_seconds == 130
    assert status.runs[1].failed_step == "plaid_sync"
    assert status.running is None


def test_round_trip_is_stable(status_doc):
    once = status_to_dict(parse_status(status_doc))
    assert status_to_dict(parse_status(once)) == once


def test_unknown_top_level_key_is_rejected(status_doc):
    status_doc["notes"] = "anything"
    with pytest.raises(ContractError, match="unknown keys notes"):
        parse_status(status_doc)


def test_unknown_run_key_is_rejected(status_doc):
    status_doc["runs"][0]["amount_total"] = 123.45
    with pytest.raises(ContractError, match="unknown keys"):
        parse_status(status_doc)


@pytest.mark.parametrize(
    "field",
    ["failed_step", "error_type"],
)
def test_free_text_is_rejected(status_doc, field):
    status_doc["runs"][1][field] = "Could not reach api for card ending 1234"
    with pytest.raises(ContractError, match="identifier"):
        parse_status(status_doc)


def test_free_text_error_message_never_echoed(status_doc):
    secret = "SECRET-VALUE-123 at merchant"
    status_doc["runs"][1]["error_type"] = secret
    with pytest.raises(ContractError) as excinfo:
        parse_status(status_doc)
    assert "SECRET" not in str(excinfo.value)


def test_free_text_failed_test_name_rejected(status_doc):
    status_doc["runs"][0]["dbt"]["failed_tests"] = ["not null on amount 42.10"]
    with pytest.raises(ContractError):
        parse_status(status_doc)


def test_naive_timestamp_rejected(status_doc):
    status_doc["updated_at"] = "2026-01-10T18:02:11"
    with pytest.raises(ContractError, match="UTC offset"):
        parse_status(status_doc)


def test_wrong_folder_name_rejected(status_doc):
    with pytest.raises(ContractError, match="folder"):
        parse_status(status_doc, expected_name="other")


def test_schema_version_checked(status_doc):
    status_doc["schema_version"] = 2
    with pytest.raises(ContractError, match="schema_version"):
        parse_status(status_doc)


def test_too_many_runs_rejected(status_doc):
    status_doc["runs"] = [status_doc["runs"][0]] * (MAX_RUNS + 1)
    with pytest.raises(ContractError, match="at most"):
        parse_status(status_doc)


def test_runs_must_be_newest_first(status_doc):
    status_doc["runs"].reverse()
    with pytest.raises(ContractError, match="newest first"):
        parse_status(status_doc)


def test_running_run_has_no_finish(status_doc):
    status_doc["runs"][0]["status"] = "running"
    with pytest.raises(ContractError, match="finished_at"):
        parse_status(status_doc)
    status_doc["runs"][0]["finished_at"] = None
    assert parse_status(status_doc).running is not None


def test_finish_before_start_rejected(status_doc):
    status_doc["runs"][0]["finished_at"] = "2026-01-10T17:00:00+00:00"
    with pytest.raises(ContractError, match="before"):
        parse_status(status_doc)


@pytest.mark.parametrize("value", [True, -1, "4", 4.5])
def test_counts_must_be_non_negative_ints(status_doc, value):
    status_doc["runs"][0]["rows_synced"] = value
    with pytest.raises(ContractError):
        parse_status(status_doc)


@pytest.mark.parametrize("value", [0, -24, True, "24", 10_000])
def test_interval_must_be_sane(status_doc, value):
    status_doc["expected_interval_hours"] = value
    with pytest.raises(ContractError):
        parse_status(status_doc)


def test_auth_is_optional(status_doc):
    del status_doc["auth"]
    assert parse_status(status_doc).auth is None


@pytest.mark.parametrize("value", [[], "x", 3, None])
def test_top_level_must_be_object(value):
    with pytest.raises(ContractError):
        parse_status(value)
