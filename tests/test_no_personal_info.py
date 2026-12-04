"""Committed files use placeholders (<user>@<pi>.local), never real hosts, IPs or emails."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]

IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
LOCAL_HOST = re.compile(r"\b[\w-]+\.local\b(?!\.)")  # not settings.local.json
ALLOWED_IPS = {"127.0.0.1", "0.0.0.0"}


def _tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if line and line != "uv.lock"]


def test_no_hosts_ips_or_emails():
    problems = []
    for path in _tracked_files():
        if not path.is_file():
            continue
        text = path.read_text(errors="ignore")
        for ip in IPV4.findall(text):
            if ip not in ALLOWED_IPS:
                problems.append(f"{path.name}: IP address")
        if EMAIL.search(text):
            problems.append(f"{path.name}: email address")
        if LOCAL_HOST.search(text):
            problems.append(f"{path.name}: .local hostname (use <pi>.local)")
    assert not problems, problems
