"""The Mac app window (pywebview: a native WebKit view, no browser and no local server)."""

from __future__ import annotations

import contextlib
import sys
import threading
from datetime import UTC, datetime

from pipeline_monitor.demo import demo_report
from pipeline_monitor.fetch import FetchError, fetch_report, load_cache, save_cache
from pipeline_monitor.settings import DEFAULT_REFRESH_MINUTES, Settings
from pipeline_monitor.view import Snapshot, page, render_body


class Api:
    """Methods the page calls through `window.pywebview.api`.

    pywebview exposes public attributes to the page, so all state is underscore-private.
    """

    def __init__(
        self,
        settings: Settings | None,
        *,
        settings_error: str | None = None,
        demo: bool = False,
        fetch=fetch_report,
        cache_load=load_cache,
        cache_save=save_cache,
    ) -> None:
        self._settings = settings
        self._settings_error = settings_error
        self._demo = demo
        self._fetch = fetch
        self._cache_save = cache_save
        self._lock = threading.Lock()
        if demo:
            self._snap = Snapshot(demo_report(), datetime.now(UTC), None, demo=True)
        else:
            cached = cache_load()
            self._snap = Snapshot(
                cached.report if cached else None,
                cached.fetched_at if cached else None,
                settings_error,
            )

    def render(self) -> str:
        return render_body(self._snap)

    def client_error(self, message: str) -> None:
        """A problem the page hit (its own messages only); goes to the app's log file."""
        text = "".join(c for c in str(message)[:300] if c.isprintable())
        print(f"{datetime.now(UTC):%Y-%m-%d %H:%M:%S}Z page: {text}", file=sys.stderr, flush=True)

    def refresh_minutes(self) -> int:
        return self._settings.refresh_minutes if self._settings else DEFAULT_REFRESH_MINUTES

    def refresh(self) -> str:
        if self._demo:
            self._snap = Snapshot(demo_report(), datetime.now(UTC), None, demo=True)
            return self.render()
        if self._settings is None:
            self._snap = Snapshot(self._snap.report, self._snap.fetched_at, self._settings_error)
            return self.render()
        # One fetch at a time; a second caller just gets the result of the first.
        if not self._lock.acquire(blocking=False):
            with self._lock:
                return self.render()
        try:
            report = self._fetch(self._settings)
            now = datetime.now(UTC)
            self._snap = Snapshot(report, now, None)
            # The cache is a convenience; the window still shows the fresh report.
            with contextlib.suppress(OSError):
                self._cache_save(report, now)
        except FetchError as exc:
            self._snap = Snapshot(self._snap.report, self._snap.fetched_at, str(exc))
            self.client_error(f"fetch failed: {exc}")
        finally:
            self._lock.release()
        return self.render()


def run_app(api: Api) -> None:
    import webview  # imported here so the rest of the package (and the tests) don't need it

    webview.create_window(
        "Pipeline Monitor",
        html=page(api.render()),
        js_api=api,
        width=1040,
        height=760,
        min_size=(520, 420),
    )
    webview.start(private_mode=True)
