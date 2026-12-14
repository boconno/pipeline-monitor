import json
import os
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

import pytest
from conftest import NOW

from pipeline_monitor.collect import (
    MAX_STATUS_BYTES,
    ConfigError,
    collect,
    format_table,
    load_config,
    main,
    read_host,
    read_status,
    read_unit,
    worst_level,
)
from pipeline_monitor.health import HostState, Level
from pipeline_monitor.report import parse_report, report_to_dict

SYSTEMCTL_RUNNING = """\
ActiveState=active
SubState=running
UnitFileState=enabled
ActiveEnterTimestamp=@1768000000
MemoryCurrent=314572800
CPUUsageNSec=415040000000
NRestarts=0
"""

SYSTEMCTL_UNSET = """\
ActiveState=inactive
SubState=dead
UnitFileState=disabled
ActiveEnterTimestamp=
MemoryCurrent=[not set]
CPUUsageNSec=18446744073709551615
NRestarts=0
"""

SYSTEMCTL_TIMER_WAITING = """\
ActiveState=active
SubState=waiting
UnitFileState=enabled
ActiveEnterTimestamp=@1768000000
MemoryCurrent=[not set]
CPUUsageNSec=[not set]
NRestarts=[not set]
"""

SYSTEMCTL_ONESHOT_DONE = """\
ActiveState=inactive
SubState=dead
UnitFileState=static
ActiveEnterTimestamp=@1768000000
MemoryCurrent=[not set]
CPUUsageNSec=18446744073709551615
NRestarts=0
"""

HOST = HostState(86400.0, 0.4, 4_000_000_000, 2_000_000_000, 64_000_000_000, 40_000_000_000, 48.0)


def fake_runner(outputs: dict[str, str]):
    calls = []

    def run(argv):
        calls.append(argv)
        unit = argv[2]
        if unit not in outputs:
            raise subprocess.CalledProcessError(1, argv)
        return outputs[unit]

    run.calls = calls
    return run


@pytest.fixture
def setup(tmp_path, status_doc):
    root = tmp_path / "status"
    (root / "example").mkdir(parents=True)
    (root / "example" / "status.json").write_text(json.dumps(status_doc))
    config = tmp_path / "pipelines.toml"
    config.write_text(
        f'status_root = "{root}"\n'
        "[[pipeline]]\n"
        'name = "example"\nunit = "example-daemon.service"\nuser = "example"\n'
        "[[pipeline]]\n"
        'name = "other"\nunit = "other-daemon.service"\nuser = "other"\n'
    )
    return root, config


# --- config ----------------------------------------------------------------------------


def test_load_config(setup):
    root, config = setup
    loaded = load_config(config)
    assert loaded.status_root == root
    assert [p.name for p in loaded.pipelines] == ["example", "other"]


def test_missing_config(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


@pytest.mark.parametrize(
    "body, message",
    [
        ('[[pipeline]]\nname = "Bad Name"\nunit = "x.service"\nuser = "x"\n', "name"),
        ('[[pipeline]]\nname = "x"\nunit = "x; rm -rf /"\nuser = "x"\n', "unit"),
        ('[[pipeline]]\nname = "x"\nunit = "x.service"\nuser = "root;"\n', "user"),
        ('[[pipeline]]\nname = "x"\nunit = "x.service"\n', "needs name, unit and user"),
        (
            '[[pipeline]]\nname = "x"\nunit = "x.service"\nuser = "x"\nextra = "y"\n',
            "needs name, unit and user",
        ),
        (
            '[[pipeline]]\nname = "x"\nunit = "x.service"\nuser = "x"\ntimer = "x.service"\n',
            "timer",
        ),
        ('status_root = "relative"\n', "absolute"),
        ("extra = 1\n", "unknown"),
        (
            '[[pipeline]]\nname = "x"\nunit = "x.service"\nuser = "x"\n'
            '[[pipeline]]\nname = "x"\nunit = "y.service"\nuser = "y"\n',
            "unique",
        ),
    ],
)
def test_bad_config(tmp_path, body, message):
    path = tmp_path / "c.toml"
    path.write_text(body)
    with pytest.raises(ConfigError, match=message):
        load_config(path)


# --- status files ----------------------------------------------------------------------


def test_read_status_ok(setup):
    root, _ = setup
    status, error, detail = read_status(root, "example")
    assert status is not None and error is None and detail is None


def test_read_status_missing(setup):
    root, _ = setup
    assert read_status(root, "other") == (None, "missing", None)


def test_read_status_invalid_json(setup):
    root, _ = setup
    (root / "example" / "status.json").write_text("{not json")
    assert read_status(root, "example")[1:] == ("invalid", "not valid JSON")


def test_read_status_contract_violation_names_field_not_value(setup, status_doc):
    root, _ = setup
    status_doc["runs"][1]["error_type"] = "card 4111 declined at SomeStore"
    (root / "example" / "status.json").write_text(json.dumps(status_doc))
    status, error, detail = read_status(root, "example")
    assert status is None and error == "invalid"
    assert "error_type" in detail and "4111" not in detail and "SomeStore" not in detail


def test_read_status_wrong_pipeline_name(setup, status_doc):
    root, _ = setup
    status_doc["pipeline"] = "other"
    (root / "example" / "status.json").write_text(json.dumps(status_doc))
    assert read_status(root, "example")[1] == "invalid"


def test_read_status_refuses_symlinks(setup, tmp_path):
    root, _ = setup
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    path = root / "example" / "status.json"
    path.unlink()
    path.symlink_to(target)
    assert read_status(root, "example")[:2] == (None, "invalid")


def test_read_status_refuses_huge_files(setup):
    root, _ = setup
    (root / "example" / "status.json").write_bytes(b" " * (MAX_STATUS_BYTES + 1))
    assert read_status(root, "example")[1] == "too_large"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_read_status_unreadable(setup):
    root, _ = setup
    path = root / "example" / "status.json"
    path.chmod(0)
    try:
        assert read_status(root, "example")[1] == "unreadable"
    finally:
        path.chmod(0o600)


def test_read_status_deeply_nested_json(setup):
    root, _ = setup
    (root / "example" / "status.json").write_text("[" * 100_000 + "]" * 100_000)
    assert read_status(root, "example")[1] == "invalid"


# --- systemd ---------------------------------------------------------------------------


def test_read_unit_running():
    runner = fake_runner({"x.service": SYSTEMCTL_RUNNING})
    unit = read_unit("x.service", runner)
    assert unit.running and unit.enabled == "enabled"
    assert unit.memory_bytes == 314572800
    assert unit.cpu_seconds == 415.0
    assert unit.active_since.year == 2026
    assert runner.calls[0][:3] == ["systemctl", "show", "x.service"]


def test_read_unit_unset_values():
    unit = read_unit("x.service", fake_runner({"x.service": SYSTEMCTL_UNSET}))
    assert not unit.running
    assert unit.memory_bytes is None and unit.cpu_seconds is None and unit.active_since is None


def test_read_unit_failure_is_none():
    assert read_unit("x.service", fake_runner({})) is None


def test_read_unit_ignores_odd_values():
    out = SYSTEMCTL_RUNNING.replace("SubState=running", "SubState=<script>")
    assert read_unit("x.service", fake_runner({"x.service": out})).sub_state == "unknown"


# --- host ------------------------------------------------------------------------------

Vfs = namedtuple("Vfs", "f_blocks f_bavail f_frsize")


def test_read_host(tmp_path):
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/uptime").write_text("12345.67 40000.00\n")
    (tmp_path / "proc/loadavg").write_text("0.42 0.30 0.25 1/300 1234\n")
    (tmp_path / "proc/meminfo").write_text(
        "MemTotal:        3884000 kB\nMemFree:  100 kB\nMemAvailable:    2000000 kB\n"
    )
    (tmp_path / "sys/class/thermal/thermal_zone0").mkdir(parents=True)
    (tmp_path / "sys/class/thermal/thermal_zone0/temp").write_text("48312\n")
    host = read_host(tmp_path, statvfs=lambda _: Vfs(1000, 250, 4096))
    assert host.uptime_seconds == 12345.67
    assert host.load_1m == 0.42
    assert host.memory_total_bytes == 3884000 * 1024
    assert host.memory_available_bytes == 2000000 * 1024
    assert host.temperature_celsius == 48.3
    assert (host.disk_total_bytes, host.disk_free_bytes) == (4096000, 1024000)


def test_read_host_tolerates_missing_and_garbage(tmp_path):
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/uptime").write_text("nan\n")
    (tmp_path / "proc/loadavg").write_text("\n")

    def no_vfs(_):
        raise OSError

    host = read_host(tmp_path, statvfs=no_vfs)
    assert host == HostState(None, None, None, None, None, None, None)


# --- the whole report ------------------------------------------------------------------


def _report(setup):
    _, config = setup
    runner = fake_runner(
        {"example-daemon.service": SYSTEMCTL_RUNNING, "other-daemon.service": SYSTEMCTL_UNSET}
    )
    return collect(load_config(config), now=NOW, runner=runner, host=HOST)


def test_collect(setup):
    report = _report(setup)
    example, other = report.pipelines
    assert example.status is not None and example.unit.running
    assert other.status is None and other.status_error == "missing" and not other.unit.running


def test_report_round_trip(setup):
    doc = report_to_dict(_report(setup))
    parsed = parse_report(json.loads(json.dumps(doc)))
    assert report_to_dict(parsed) == doc


def test_report_rejects_extra_fields(setup):
    doc = report_to_dict(_report(setup))
    doc["pipelines"][0]["unit"]["cmdline"] = "something"
    with pytest.raises(ValueError):
        parse_report(doc)


def test_report_rejects_status_and_error_together(setup):
    doc = report_to_dict(_report(setup))
    doc["pipelines"][0]["status_error"] = "missing"
    with pytest.raises(ValueError, match="exactly one"):
        parse_report(doc)


def test_report_rejects_non_finite_numbers(setup):
    doc = report_to_dict(_report(setup))
    doc["host"]["load_1m"] = float("nan")
    with pytest.raises(ValueError):
        parse_report(doc)


def test_table(setup):
    report = _report(setup)
    table = format_table(report, NOW)
    rows = {line.split()[0]: line.split() for line in table.splitlines() if line.strip()}
    assert rows["example"][1] == "ok"
    assert rows["other"][1:3] == ["fail", "dead"]
    assert "  - daemon inactive" in table
    assert "48/0/0" in table
    assert worst_level(report, NOW) is Level.FAIL


def test_main_json(setup, capsys, monkeypatch):
    _, config = setup
    monkeypatch.setattr(
        "pipeline_monitor.collect.run_command", fake_runner({"example-daemon.service": ""})
    )
    assert main(["--config", str(config), "--json"]) == 0
    report = parse_report(json.loads(capsys.readouterr().out))
    assert [p.name for p in report.pipelines] == ["example", "other"]


def test_main_bad_config(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "missing.toml")]) == 2
    assert "config not found" in capsys.readouterr().err


def test_main_print_writers(setup, capsys):
    _, config = setup
    assert main(["--config", str(config), "--print-writers"]) == 0
    assert capsys.readouterr().out.splitlines() == ["example example", "other other"]


def test_runs_under_isolated_python(setup):
    """The Pi runs it with `python3 -I`: no site-packages, no current dir on sys.path."""
    _, config = setup
    src = Path(__file__).parents[1] / "src"
    code = (
        f"import sys; sys.path.insert(0, {str(src)!r}); "
        "from pipeline_monitor.collect import main; sys.exit(main())"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, "--config", str(config), "--print-writers"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("example example")


def test_table_explains_permission_denied(setup):
    from dataclasses import replace

    report = _report(setup)
    denied = replace(
        report.pipelines[0],
        status=None,
        status_error="unreadable",
        status_detail="permission denied",
    )
    table = format_table(replace(report, pipelines=(denied,)), NOW)
    assert "sudo -u monitor pipelines" in table
    assert "sudo -u monitor" not in format_table(report, NOW)


# --- timer jobs ------------------------------------------------------------------------


@pytest.fixture
def timer_setup(tmp_path, status_doc):
    root = tmp_path / "status"
    (root / "example").mkdir(parents=True)
    (root / "example" / "status.json").write_text(json.dumps(status_doc))
    config = tmp_path / "pipelines.toml"
    config.write_text(
        f'status_root = "{root}"\n'
        "[[pipeline]]\n"
        'name = "example"\nunit = "example-job.service"\nuser = "example"\n'
        'timer = "example-job.timer"\n'
    )
    return root, config


def _timer_report(timer_setup, outputs):
    _, config = timer_setup
    return collect(load_config(config), now=NOW, runner=fake_runner(outputs), host=HOST)


def test_load_config_timer(timer_setup):
    _, config = timer_setup
    (p,) = load_config(config).pipelines
    assert p.timer == "example-job.timer"


def test_timer_job_between_runs_is_ok(timer_setup):
    report = _timer_report(
        timer_setup,
        {
            "example-job.service": SYSTEMCTL_ONESHOT_DONE,
            "example-job.timer": SYSTEMCTL_TIMER_WAITING,
        },
    )
    (p,) = report.pipelines
    assert p.timer_name == "example-job.timer" and p.timer.sub_state == "waiting"
    table = format_table(report, NOW)
    row = next(line.split() for line in table.splitlines() if line.startswith("example"))
    assert row[1:4] == ["ok", "timer", "waiting"]
    assert worst_level(report, NOW) is Level.OK


def test_timer_job_with_stopped_timer_fails(timer_setup):
    stopped = SYSTEMCTL_TIMER_WAITING.replace("=active", "=inactive").replace("waiting", "dead")
    report = _timer_report(
        timer_setup,
        {"example-job.service": SYSTEMCTL_ONESHOT_DONE, "example-job.timer": stopped},
    )
    assert "  - timer inactive" in format_table(report, NOW)
    assert worst_level(report, NOW) is Level.FAIL


def test_timer_job_report_round_trip(timer_setup):
    report = _timer_report(
        timer_setup,
        {
            "example-job.service": SYSTEMCTL_ONESHOT_DONE,
            "example-job.timer": SYSTEMCTL_TIMER_WAITING,
        },
    )
    doc = report_to_dict(report)
    assert doc["pipelines"][0]["timer_name"] == "example-job.timer"
    parsed = parse_report(json.loads(json.dumps(doc)))
    assert report_to_dict(parsed) == doc


def test_daemon_report_has_no_timer_keys(setup):
    # Older Mac apps reject unknown keys, so daemons' entries must not change.
    doc = report_to_dict(_report(setup))
    assert "timer_name" not in doc["pipelines"][0]


def test_report_rejects_bad_timer_name(timer_setup):
    doc = report_to_dict(_timer_report(timer_setup, {}))
    doc["pipelines"][0]["timer_name"] = "x.service"
    with pytest.raises(ValueError, match="timer_name"):
        parse_report(doc)


def test_report_rejects_timer_without_name(timer_setup):
    doc = report_to_dict(_timer_report(timer_setup, {}))
    del doc["pipelines"][0]["timer_name"]
    with pytest.raises(ValueError, match="unexpected or missing keys"):
        parse_report(doc)
