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


@pytest.mark.parametrize("script", [SETUP, WRAPPER])
def test_scripts_parse(script):
    shell = "bash" if script.suffix == ".sh" else "sh"
    subprocess.run([shell, "-n", str(script)], check=True)


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
@pytest.mark.parametrize("script", [SETUP, WRAPPER])
def test_shellcheck(script):
    subprocess.run(["shellcheck", str(script)], check=True)


def test_scripts_are_executable():
    for script in (SETUP, WRAPPER):
        assert script.stat().st_mode & 0o111, f"{script.name} must be executable"


def test_example_config_is_valid():
    config = load_config(DEPLOY / "pipelines.toml.example")
    assert [p.name for p in config.pipelines] == ["amex"]


def test_example_config_doesnt_reach_into_whoop():
    # whoop-pipeline adds its own entry from its own project.
    config = load_config(DEPLOY / "pipelines.toml.example")
    assert all(not p.name.startswith("whoop") for p in config.pipelines)


def test_monitor_key_is_restricted():
    text = SETUP.read_text()
    assert 'FORCED_COMMAND="$BIN --json"' in text
    assert re.search(r"printf 'restrict,command=\"%s\" ", text), "key line must start restrict"
    # The monitor user must not own its own keys.
    assert 'install -d -o root -g "$MONITOR" -m 0750 "$MONITOR_HOME/.ssh"' in text
    assert '-o root -g "$MONITOR" -m 0640' in text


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


def test_wrapper_runs_isolated():
    text = WRAPPER.read_text()
    assert "/usr/bin/python3 -I" in text
    assert "/opt/pipeline-monitor/lib" in text
