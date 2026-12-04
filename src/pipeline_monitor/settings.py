"""Mac-side settings: where the Pi is and which key to use.

Stored in ~/.config/pipeline-monitor/config.toml (0600). It holds the Pi's address, so it
never goes in git.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "pipeline-monitor"
CONFIG_FILE = CONFIG_DIR / "config.toml"
CACHE_DIR = Path.home() / "Library" / "Application Support" / "pipeline-monitor"
DEFAULT_KEY = Path.home() / ".ssh" / "pipeline_monitor_ed25519"
DEFAULT_REFRESH_MINUTES = 5

# monitor@host: a plain user name and a plain host name, nothing ssh could read as an option.
TARGET_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    target: str  # monitor@<pi>.local
    key: Path
    refresh_minutes: int = DEFAULT_REFRESH_MINUTES


def validate_target(target: str) -> str:
    if not TARGET_RE.fullmatch(target):
        raise SettingsError("host must look like monitor@<pi>.local")
    return target


def load_settings(path: Path = CONFIG_FILE) -> Settings:
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise SettingsError(
            "not set up yet: run `pipeline-monitor setup --host monitor@<pi>.local`"
        ) from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SettingsError(f"can't read {path} ({type(exc).__name__})") from None
    if unknown := set(raw) - {"target", "key", "refresh_minutes"}:
        raise SettingsError(f"{path}: unknown keys {', '.join(sorted(unknown))}")
    if not isinstance(raw.get("target"), str):
        raise SettingsError(f"{path}: target is missing")
    key = raw.get("key", str(DEFAULT_KEY))
    refresh = raw.get("refresh_minutes", DEFAULT_REFRESH_MINUTES)
    if not isinstance(key, str):
        raise SettingsError(f"{path}: key must be a path")
    if isinstance(refresh, bool) or not isinstance(refresh, int) or not 1 <= refresh <= 1440:
        raise SettingsError(f"{path}: refresh_minutes must be between 1 and 1440")
    return Settings(validate_target(raw["target"]), Path(key).expanduser(), refresh)


def save_settings(settings: Settings, path: Path = CONFIG_FILE) -> None:
    if not 1 <= settings.refresh_minutes <= 1440:
        raise SettingsError("refresh minutes must be between 1 and 1440")
    if '"' in str(settings.key) or "\\" in str(settings.key):
        raise SettingsError("key path can't contain quotes or backslashes")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = (
        "# pipeline-monitor (Mac app). Holds the Pi's address: keep it out of git.\n"
        f'target = "{validate_target(settings.target)}"\n'
        f'key = "{settings.key}"\n'
        f"refresh_minutes = {settings.refresh_minutes}\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(path, 0o600)
