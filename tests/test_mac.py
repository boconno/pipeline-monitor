"""Mac side: settings, fetch over ssh (faked), cache, the app's API, the .app bundle."""

import json
import plistlib
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import NOW

from pipeline_monitor import cli
from pipeline_monitor.app import Api
from pipeline_monitor.demo import demo_report, demo_summaries
from pipeline_monitor.fetch import (
    Completed,
    FetchError,
    fetch_report,
    load_cache,
    save_cache,
    ssh_command,
)
from pipeline_monitor.report import report_to_dict
from pipeline_monitor.settings import Settings, SettingsError, load_settings, save_settings


@pytest.fixture
def settings(tmp_path):
    key = tmp_path / "monitor_key"
    key.write_text("not a real key")
    # A data key path in tmp: tests never pick up a real key from ~/.ssh.
    return Settings("monitor@testpi", key, 5, tmp_path / "data_key")


def ok_runner(report=None):
    payload = json.dumps(report_to_dict(report or demo_report(NOW))).encode()
    calls = []

    def run(argv):
        calls.append(argv)
        return Completed(0, payload, b"")

    run.calls = calls
    return run


# --- settings --------------------------------------------------------------------------


def test_settings_round_trip(tmp_path, settings):
    path = tmp_path / "cfg" / "config.toml"
    save_settings(settings, path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_settings(path) == settings


@pytest.mark.parametrize(
    "target",
    [
        "-oProxyCommand=evil",
        "monitor@-oProxyCommand=x",
        "monitor",
        "Monitor@pi",
        "a b@pi",
        "m@pi x",
    ],
)
def test_target_rejects_option_injection(target, tmp_path, settings):
    with pytest.raises(SettingsError):
        save_settings(Settings(target, settings.key, 5), tmp_path / "c.toml")


def test_settings_missing_says_how_to_fix(tmp_path):
    with pytest.raises(SettingsError, match="pipeline-monitor setup"):
        load_settings(tmp_path / "nope.toml")


def test_settings_bad_refresh(tmp_path, settings):
    with pytest.raises(SettingsError):
        save_settings(Settings(settings.target, settings.key, 0), tmp_path / "c.toml")


# --- fetch -----------------------------------------------------------------------------


def test_ssh_command_is_locked_down(settings):
    argv = ssh_command(settings)
    assert argv[0] == "/usr/bin/ssh"
    assert argv[-2:] == ["--", "monitor@testpi"]  # no remote command, ever
    joined = " ".join(argv)
    for option in (
        "IdentitiesOnly=yes",
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "ClearAllForwardings=yes",
        "RequestTTY=no",
    ):
        assert option in joined


def test_fetch_ok(settings):
    runner = ok_runner()
    report = fetch_report(settings, runner)
    assert [p.name for p in report.pipelines] == ["cards", "sleep", "weather"]
    assert runner.calls == [ssh_command(settings)]


def test_fetch_missing_key(tmp_path):
    with pytest.raises(FetchError, match="key is missing"):
        fetch_report(Settings("monitor@testpi", tmp_path / "none", 5), ok_runner())


@pytest.mark.parametrize(
    "stderr, message",
    [
        (b"ssh: Could not resolve hostname x: nodename nor servname", "home network"),
        (b"ssh: connect to host x port 22: Operation timed out", "isn't answering"),
        (b"ssh: connect to host x port 22: No route to host", "Local Network"),
        (b"ssh: connect to host x port 22: Host is down", "Local Network"),
        (b"monitor@x: Permission denied (publickey).", "rejected the monitor key"),
        (b"Host key verification failed.", "host key"),
        (b"something else entirely", "ssh failed"),
    ],
)
def test_fetch_ssh_failures_are_explained(settings, stderr, message):
    with pytest.raises(FetchError, match=message):
        fetch_report(settings, lambda argv: Completed(255, b"", stderr))


def test_fetch_remote_command_failure(settings):
    err = b"pipelines: config not found: /etc/pipeline-monitor/pipelines.toml\n"
    with pytest.raises(FetchError, match="config not found"):
        fetch_report(settings, lambda argv: Completed(2, b"", err))


def test_fetch_rejects_garbage(settings):
    with pytest.raises(FetchError, match="not valid JSON"):
        fetch_report(settings, lambda argv: Completed(0, b"<html>", b""))


def test_fetch_rejects_report_with_extra_fields(settings):
    doc = report_to_dict(demo_report(NOW))
    doc["pipelines"][0]["status"]["runs"][0]["merchant"] = "x"
    payload = json.dumps(doc).encode()
    with pytest.raises(FetchError, match="doesn't validate"):
        fetch_report(settings, lambda argv: Completed(0, payload, b""))


def test_fetch_rejects_oversized(settings):
    with pytest.raises(FetchError, match="oversized"):
        fetch_report(settings, lambda argv: Completed(0, b" " * (3 * 1024 * 1024), b""))


# --- cache -----------------------------------------------------------------------------


def test_cache_round_trip(tmp_path):
    path = tmp_path / "c" / "last.json"
    report = demo_report(NOW)
    save_cache(report, NOW, path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    cached = load_cache(path)
    assert cached.fetched_at == NOW
    assert report_to_dict(cached.report) == report_to_dict(report)


@pytest.mark.parametrize("content", ["", "{}", "[]", '{"fetched_at": "x", "report": {}}'])
def test_bad_cache_is_ignored(tmp_path, content):
    path = tmp_path / "last.json"
    path.write_text(content)
    assert load_cache(path) is None


def test_missing_cache_is_none(tmp_path):
    assert load_cache(tmp_path / "none.json") is None


# --- the app's API ---------------------------------------------------------------------


def make_api(settings, fetch, cached=None, fetch_data=None):
    saved = []
    api = Api(
        settings,
        fetch=fetch,
        fetch_data=fetch_data or (lambda s: demo_summaries(NOW)),
        cache_load=lambda: cached,
        cache_save=lambda report, when: saved.append(when),
    )
    return api, saved


def test_api_refresh_success(settings):
    api, saved = make_api(settings, lambda s: demo_report(NOW))
    assert "No report yet" in api.render()
    body = api.refresh()
    assert "cards" in body and "Couldn" not in body
    assert len(saved) == 1


def test_api_refresh_failure_keeps_last_report(settings):
    def broken(_):
        raise FetchError("the Pi isn't answering (is it on?)")

    from pipeline_monitor.fetch import Cached

    cached = Cached(demo_report(NOW), datetime.now(UTC) - timedelta(hours=2))
    api, saved = make_api(settings, broken, cached)
    body = api.refresh()
    assert "Couldn&#x27;t reach the Pi" in body or "Couldn't reach the Pi" in body
    assert "isn&#x27;t answering" in body
    assert "cards" in body  # still shows the last good data
    assert saved == []


def test_api_without_settings_explains(tmp_path):
    api = Api(None, settings_error="not set up yet", cache_load=lambda: None)
    assert "not set up yet" in api.refresh()


def test_api_demo_never_fetches():
    def no(_):
        raise AssertionError("demo must not connect")

    api = Api(None, demo=True, fetch=no, fetch_data=no)
    assert "demo data" in api.refresh()


def test_api_exposes_no_public_state(settings):
    api, _ = make_api(settings, lambda s: demo_report(NOW))
    public = {name for name in vars(api) if not name.startswith("_")}
    assert public == set()


# --- .app bundle -----------------------------------------------------------------------


def test_app_bundle(tmp_path):
    exe = tmp_path / "venv bin" / "pipeline-monitor"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    app = tmp_path / "Pipeline Monitor.app"
    cli.build_app_bundle(app, exe)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "launcher"
    assert "Raspberry Pi" in info["NSLocalNetworkUsageDescription"]  # or macOS blocks the LAN
    launcher = app / "Contents/MacOS/launcher"
    assert launcher.stat().st_mode & 0o111
    assert f"exec '{exe}' app" in launcher.read_text()  # quoted: the path has a space


def test_cli_setup(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    monkeypatch.setattr("pipeline_monitor.cli.CONFIG_FILE", path)
    monkeypatch.setattr("pipeline_monitor.settings.CONFIG_FILE", path)
    monkeypatch.setattr("pipeline_monitor.cli.save_settings", lambda s: save_settings(s, path))
    key = tmp_path / "k"
    data_key = tmp_path / "dk"
    argv = ["setup", "--host", "monitor@testpi", "--key", str(key), "--data-key", str(data_key)]
    assert cli.main(argv) == 0
    loaded = load_settings(path)
    assert loaded.target == "monitor@testpi" and loaded.data_key == data_key
    out = capsys.readouterr().out
    assert "no key at" in out and "no data key at" in out
    assert cli.main(["setup", "--host=-oProxyCommand=x"]) == 2


def test_repo_has_no_real_config():
    root = Path(__file__).parents[1]
    assert not (root / "config.toml").exists()
