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
DEFAULT_DATA_KEY = Path.home() / ".ssh" / "pipeline_monitor_data_ed25519"
DATA_USER = "monitor-data"
# The platform's metrics API (insights ADR 015): a login whose only key can forward to
# 127.0.0.1:8765 on the Pi.
DEFAULT_METRICS_KEY = Path.home() / ".ssh" / "metrics_tunnel_ed25519"
METRICS_USER = "metrics-tunnel"
# The chat's local model: any OpenAI-compatible server on this Mac's loopback (Ollama's
# port by default; llama.cpp or MLX on another port work the same way).
DEFAULT_CHAT_MODEL = "qwen3:8b"
DEFAULT_CHAT_PORT = 11434
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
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
    data_key: Path = DEFAULT_DATA_KEY  # for data summaries; locked to pipeline-summaries --json
    metrics_key: Path = DEFAULT_METRICS_KEY  # for dashboards; can only forward to the API
    chat_model: str = DEFAULT_CHAT_MODEL
    chat_port: int = DEFAULT_CHAT_PORT  # on 127.0.0.1 only

    @property
    def data_target(self) -> str:
        """monitor-data@<the same host>."""
        return f"{DATA_USER}@{self.target.split('@', 1)[1]}"

    @property
    def metrics_target(self) -> str:
        """metrics-tunnel@<the same host>."""
        return f"{METRICS_USER}@{self.target.split('@', 1)[1]}"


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
    known = {"target", "key", "refresh_minutes", "data_key", "metrics_key"}
    if unknown := set(raw) - known - {"chat_model", "chat_port"}:
        raise SettingsError(f"{path}: unknown keys {', '.join(sorted(unknown))}")
    if not isinstance(raw.get("target"), str):
        raise SettingsError(f"{path}: target is missing")
    key = raw.get("key", str(DEFAULT_KEY))
    data_key = raw.get("data_key", str(DEFAULT_DATA_KEY))
    metrics_key = raw.get("metrics_key", str(DEFAULT_METRICS_KEY))
    refresh = raw.get("refresh_minutes", DEFAULT_REFRESH_MINUTES)
    if not all(isinstance(k, str) for k in (key, data_key, metrics_key)):
        raise SettingsError(f"{path}: key, data_key and metrics_key must be paths")
    if isinstance(refresh, bool) or not isinstance(refresh, int) or not 1 <= refresh <= 1440:
        raise SettingsError(f"{path}: refresh_minutes must be between 1 and 1440")
    model = raw.get("chat_model", DEFAULT_CHAT_MODEL)
    port = raw.get("chat_port", DEFAULT_CHAT_PORT)
    if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
        raise SettingsError(f"{path}: chat_model must be a model name like qwen3:8b")
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise SettingsError(f"{path}: chat_port must be between 1024 and 65535")
    return Settings(
        validate_target(raw["target"]),
        Path(key).expanduser(),
        refresh,
        Path(data_key).expanduser(),
        Path(metrics_key).expanduser(),
        model,
        port,
    )


def save_settings(settings: Settings, path: Path = CONFIG_FILE) -> None:
    if not 1 <= settings.refresh_minutes <= 1440:
        raise SettingsError("refresh minutes must be between 1 and 1440")
    if not MODEL_RE.fullmatch(settings.chat_model) or not 1024 <= settings.chat_port <= 65535:
        raise SettingsError("chat model or port isn't valid")
    for key in (settings.key, settings.data_key, settings.metrics_key):
        if '"' in str(key) or "\\" in str(key):
            raise SettingsError("key paths can't contain quotes or backslashes")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = (
        "# pipeline-monitor (Mac app). Holds the Pi's address: keep it out of git.\n"
        f'target = "{validate_target(settings.target)}"\n'
        f'key = "{settings.key}"\n'
        f'data_key = "{settings.data_key}"\n'
        f'metrics_key = "{settings.metrics_key}"\n'
        f'chat_model = "{settings.chat_model}"\n'
        f"chat_port = {settings.chat_port}\n"
        f"refresh_minutes = {settings.refresh_minutes}\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(path, 0o600)
