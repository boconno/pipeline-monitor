"""Static checks on the Pi deployment files (they can't run here: they need root and a Pi)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pipeline_monitor.collect import load_config

DEPLOY = Path(__file__).parents[1] / "deploy" / "raspberry-pi"
SETUP = DEPLOY / "setup.sh"
WRAPPER = DEPLOY / "pipelines"
SUMMARY_WRAPPER = DEPLOY / "pipeline-summaries"
SCRIPTS = [SETUP, WRAPPER, SUMMARY_WRAPPER]


@pytest.mark.parametrize("script", SCRIPTS)
def test_scripts_parse(script):
    shell = "bash" if script.suffix == ".sh" else "sh"
    subprocess.run([shell, "-n", str(script)], check=True)


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
@pytest.mark.parametrize("script", SCRIPTS)
def test_shellcheck(script):
    subprocess.run(["shellcheck", str(script)], check=True)


def test_scripts_are_executable():
    for script in SCRIPTS:
        assert script.stat().st_mode & 0o111, f"{script.name} must be executable"


def test_example_config_is_valid():
    config = load_config(DEPLOY / "pipelines.toml.example")
    assert [p.name for p in config.pipelines] == ["amex"]


def test_example_config_doesnt_reach_into_whoop():
    # whoop-pipeline adds its own entry from its own project.
    config = load_config(DEPLOY / "pipelines.toml.example")
    assert all(not p.name.startswith("whoop") for p in config.pipelines)


def test_both_keys_are_restricted():
    text = SETUP.read_text()
    assert 'FORCED_COMMAND="$BIN --json"' in text
    assert 'DATA_FORCED_COMMAND="$SUMMARY_BIN --json"' in text
    assert re.search(r"printf 'restrict,command=\"%s\" ", text), "key line must start restrict"
    # Only one place writes key lines, and both keys go through it with their own command.
    assert text.count("printf 'restrict,command=") == 1
    assert 'install_key "$KEY_FILE" "$MONITOR" "$MONITOR_HOME" "$FORCED_COMMAND"' in text
    assert 'install_key "$DATA_KEY_FILE" "$DATA_USER" "$DATA_HOME" "$DATA_FORCED_COMMAND"' in text
    # Neither login owns its own keys.
    assert 'install -d -o root -g "$MONITOR" -m 0750 "$MONITOR_HOME/.ssh"' in text
    assert 'install -d -o root -g "$DATA_USER" -m 0750 "$DATA_HOME/.ssh"' in text
    assert 'install -o root -g "$user" -m 0640 "$tmp" "$home/.ssh/authorized_keys"' in text


def test_status_and_data_logins_stay_separate():
    text = SETUP.read_text()
    # monitor-data gets exactly the summary group (usermod --groups replaces the list).
    assert 'usermod --groups "$SUMMARY_GROUP" "$DATA_USER"' in text
    assert 'gpasswd --delete "$MONITOR" "$SUMMARY_GROUP"' in text
    assert "STATUS_GROUP=pipeline-status" in text and "SUMMARY_GROUP=pipeline-summary" in text
    assert "SUMMARY_ROOT=/var/lib/pipeline-summary" in text
    assert 'install -d -o "$user" -g "$SUMMARY_GROUP" -m 2750 "$dir"' in text


def test_setup_leaves_ssh_and_firewall_alone():
    code = "\n".join(
        line for line in SETUP.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    for forbidden in ("sshd_config", "ufw ", "systemctl restart", "systemctl stop"):
        assert forbidden not in code
    for protected in ("/opt/whoop-pipeline", "/etc/whoop-pipeline", "/var/lib/whoop-pipeline"):
        assert protected not in code


def test_setup_installs_every_pi_module():
    from test_stdlib_only import PI_MODULES

    text = SETUP.read_text()
    for module in PI_MODULES:
        assert module in text


@pytest.mark.parametrize(
    ("wrapper", "module"),
    [(WRAPPER, "collect"), (SUMMARY_WRAPPER, "summary")],
)
def test_wrappers_run_isolated(wrapper, module):
    text = wrapper.read_text()
    assert "/usr/bin/python3 -I" in text
    assert "/opt/pipeline-monitor/lib" in text
    assert f"from pipeline_monitor.{module} import main" in text
