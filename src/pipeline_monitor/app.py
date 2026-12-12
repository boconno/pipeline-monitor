"""The Mac app window (pywebview: a native WebKit view, no browser and no local server)."""

from __future__ import annotations

import contextlib
import sys
import threading
from datetime import UTC, datetime

from pipeline_monitor.chat import Chat, demo_turn, render_turns
from pipeline_monitor.dashboard import MIN_AGE, DashSnapshot, fetch_dashboards
from pipeline_monitor.data_view import DataSnapshot
from pipeline_monitor.demo import demo_dashboards, demo_report, demo_summaries
from pipeline_monitor.fetch import (
    DataNotSetUp,
    FetchError,
    fetch_report,
    fetch_summaries,
    load_cache,
    save_cache,
)
from pipeline_monitor.metrics import MetricsNotSetUp
from pipeline_monitor.settings import DEFAULT_REFRESH_MINUTES, Settings
from pipeline_monitor.view import Snapshot, page, render_body


class Api:
    """Methods the page calls through `window.pywebview.api`.

    pywebview exposes public attributes to the page, so all state is underscore-private.

    Data summaries (`self._data`) and dashboards (`self._dash`) live in memory only:
    never cached, saved or logged.
    """

    def __init__(
        self,
        settings: Settings | None,
        *,
        settings_error: str | None = None,
        demo: bool = False,
        fetch=fetch_report,
        fetch_data=fetch_summaries,
        fetch_dash=fetch_dashboards,
        chat: Chat | None = None,
        cache_load=load_cache,
        cache_save=save_cache,
    ) -> None:
        self._settings = settings
        self._settings_error = settings_error
        self._demo = demo
        self._fetch = fetch
        self._fetch_data = fetch_data
        self._fetch_dash = fetch_dash
        self._cache_save = cache_save
        self._lock = threading.Lock()
        self._data: DataSnapshot | None = None
        self._dash: DashSnapshot | None = None
        # The conversation lives here only: never cached, saved or logged.
        self._chat = chat or Chat(settings)
        if demo:
            self._load_demo()
        else:
            cached = cache_load()
            self._snap = Snapshot(
                cached.report if cached else None,
                cached.fetched_at if cached else None,
                settings_error,
            )

    def _load_demo(self) -> None:
        now = datetime.now(UTC)
        self._snap = Snapshot(demo_report(), now, None, demo=True)
        self._data = DataSnapshot(demo_summaries(now), now, None)
        self._dash = DashSnapshot(demo_dashboards(now), now, None)

    def render(self) -> str:
        return render_body(self._snap, data=self._data, dash=self._dash)

    def chat_render(self) -> str:
        return render_turns(self._chat.turns, demo=self._demo)

    def ask(self, question: str) -> str:
        """Answer one question (a few seconds to a minute) and return the whole chat."""
        if self._demo:
            self._chat.turns.append(demo_turn(str(question)[:1000], datetime.now(UTC)))
        else:
            turn = self._chat.ask(question)
            if turn.error:
                # The error names a problem, never a value; the question isn't logged.
                self.client_error(f"chat: {turn.error}")
        return self.chat_render()

    def chat_reset(self) -> str:
        self._chat.reset()
        return self.chat_render()

    def client_error(self, message: str) -> None:
        """A problem the page hit (its own messages only); goes to the app's log file."""
        text = "".join(c for c in str(message)[:300] if c.isprintable())
        print(f"{datetime.now(UTC):%Y-%m-%d %H:%M:%S}Z page: {text}", file=sys.stderr, flush=True)

    def refresh_minutes(self) -> int:
        return self._settings.refresh_minutes if self._settings else DEFAULT_REFRESH_MINUTES

    def refresh(self) -> str:
        if self._demo:
            self._load_demo()
            return self.render()
        if self._settings is None:
            self._snap = Snapshot(self._snap.report, self._snap.fetched_at, self._settings_error)
            return self.render()
        # One fetch at a time; a second caller just gets the result of the first.
        if not self._lock.acquire(blocking=False):
            with self._lock:
                return self.render()
        try:
            self._refresh_status()
            self._refresh_data()
            self._refresh_dash()
        finally:
            self._lock.release()
        return self.render()

    def _refresh_status(self) -> None:
        try:
            report = self._fetch(self._settings)
            now = datetime.now(UTC)
            self._snap = Snapshot(report, now, None)
            # The cache is a convenience; the window still shows the fresh report.
            # Statuses only: the data summaries never go in it.
            with contextlib.suppress(OSError):
                self._cache_save(report, now)
        except FetchError as exc:
            self._snap = Snapshot(self._snap.report, self._snap.fetched_at, str(exc))
            self.client_error(f"fetch failed: {exc}")

    def _refresh_data(self) -> None:
        """Summaries over the data key, into memory. A failure keeps the last good ones."""
        previous = self._data
        try:
            report = self._fetch_data(self._settings)
            self._data = DataSnapshot(report, datetime.now(UTC), None)
        except DataNotSetUp:
            self._data = DataSnapshot(None, None, None, off=True)
        except FetchError as exc:
            # The message names the problem, never a value (fetch.py builds it that way).
            keep = previous if previous is not None and not previous.off else None
            self._data = DataSnapshot(
                keep.report if keep else None, keep.fetched_at if keep else None, str(exc)
            )
            self.client_error(f"data fetch failed: {exc}")

    def _refresh_dash(self) -> None:
        """Dashboards from the metrics API, into memory, at most every MIN_AGE.
        A failure keeps the last good ones."""
        previous = self._dash
        now = datetime.now(UTC)
        fresh = previous is not None and previous.error is None and not previous.off
        if fresh and previous.fetched_at and now - previous.fetched_at < MIN_AGE:
            return
        try:
            self._dash = DashSnapshot(self._fetch_dash(self._settings), now, None)
        except MetricsNotSetUp:
            self._dash = DashSnapshot((), None, None, off=True)
        except FetchError as exc:
            keep = previous if previous is not None and not previous.off else None
            self._dash = DashSnapshot(
                keep.dashboards if keep else (), keep.fetched_at if keep else None, str(exc)
            )
            self.client_error(f"dashboard fetch failed: {exc}")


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
