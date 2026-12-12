"""Dashboards from the metrics API: validation, the HTTP client, the ssh -W transport,
memory only, escaping. A fake API on 127.0.0.1 stands in for the Pi; all data is made up."""

import contextlib
import json
import socket
import sys
import textwrap
import threading
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pipeline_monitor import metrics as metrics_mod
from pipeline_monitor.app import Api
from pipeline_monitor.contract import ContractError
from pipeline_monitor.dashboard import (
    MIN_AGE,
    DashSnapshot,
    dashboard_view,
    dashboards_card,
    fetch_dashboards,
)
from pipeline_monitor.demo import demo_dashboards, demo_report
from pipeline_monitor.fetch import FetchError
from pipeline_monitor.metrics import (
    MetricsNotSetUp,
    parse_catalogue,
    parse_query_response,
    ssh_stdio_command,
)
from pipeline_monitor.settings import Settings

TODAY = date(2026, 3, 15)
PLANTED = 4242.42  # a value that must never reach a message, a log or a file
PLANTED_TEXT = "4242.42"


def catalogue_doc(**overrides):
    doc = {
        "schema_version": 1,
        "grains": ["day", "week", "month"],
        "metrics": [
            {
                "name": n,
                "domain": "spending",
                "unit": u,
                "label": label,
                "description": None,
                "dimensions": ["category"],
            }
            for n, u, label in [
                ("net_spend", "usd", "Net spend"),
                ("gross_spend", "usd", "Gross spend"),
                ("refunds", "usd", "Refunds"),
                ("purchases", "count", "Purchases"),
                ("avg_purchase", "usd", "Average purchase"),
            ]
        ],
    }
    doc.update(overrides)
    return doc


def answer(body: dict) -> dict:
    """What the API would send for a query: a few made-up points per metric."""
    grain = body["grain"]
    start = date.fromisoformat(body["start"])
    series = []
    for name in body["metrics"]:
        if "group_by" in body:
            first = start.replace(day=1) if grain == "month" else start  # a whole bucket
            points = [[first.isoformat(), k, PLANTED] for k in ("dining", "groceries")]
        elif grain == "month":
            months = [date(2026, m, 1) for m in (1, 2, 3)]
            points = [[m.isoformat(), None, PLANTED + i] for i, m in enumerate(months)]
        else:
            points = [[(start + timedelta(weeks=i)).isoformat(), None, PLANTED] for i in range(3)]
        series.append({"name": name, "grain": grain, "unit": "usd", "points": points})
    return {"schema_version": 1, "generated_at": "2026-03-15T12:00:00+00:00", "series": series}


class FakeApi:
    """A stdlib HTTP server on 127.0.0.1 answering like the metrics API."""

    def __init__(self, catalogue=None, query=answer, status=200):
        self.requests: list[tuple[str, str, dict | None]] = []
        self.connections = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                fake.connections += 1

            def log_message(self, *args):
                pass

            def _send(self, code, doc):
                data = json.dumps(doc).encode() if not isinstance(doc, bytes) else doc
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fake.requests.append(("GET", self.path, None))
                self._send(200, catalogue if catalogue is not None else catalogue_doc())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(("POST", self.path, body))
                if status != 200:
                    self._send(status, {"error": "unknown_metric", "field": "metrics"})
                else:
                    self._send(200, query(body))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @contextlib.contextmanager
    def connect(self, _settings):
        sock = socket.create_connection(self.server.server_address, timeout=5)
        try:
            yield sock
        finally:
            sock.close()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def settings(tmp_path):
    key = tmp_path / "metrics_key"
    key.write_text("not a real key")
    return Settings("monitor@testpi", tmp_path / "k", 5, tmp_path / "dk", key)


@pytest.fixture
def api():
    fake = FakeApi()
    yield fake
    fake.close()


# --- validation ------------------------------------------------------------------------


def test_catalogue_parses():
    cat = parse_catalogue(catalogue_doc())
    assert cat.domains() == ["spending"]
    assert [m.name for m in cat.for_domain("spending")][:2] == ["net_spend", "gross_spend"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(extra=1),
        lambda d: d.update(schema_version=2),
        lambda d: d.update(grains=["hour"]),
        lambda d: d["metrics"][0].update(unit="euros"),
        lambda d: d["metrics"][0].update(name="Net Spend"),
        lambda d: d["metrics"][0].update(domain="a b"),
        lambda d: d["metrics"][0].update(dimensions=["Category!"]),
        lambda d: d["metrics"][0].update(label="x" * 301),
        lambda d: d["metrics"][0].update(sql="select 1"),
    ],
)
def test_catalogue_is_strict(change):
    doc = catalogue_doc()
    change(doc)
    with pytest.raises(ContractError):
        parse_catalogue(doc)


def test_query_response_must_answer_what_was_asked():
    doc = answer({"metrics": ["net_spend"], "grain": "month", "start": "2026-01-01"})
    assert parse_query_response(doc, ["net_spend"])[0].name == "net_spend"
    with pytest.raises(ContractError, match="not the metrics asked for"):
        parse_query_response(doc, ["refunds"])


def test_query_response_reuses_the_summary_rules():
    doc = answer({"metrics": ["net_spend"], "grain": "month", "start": "2026-01-01"})
    doc["series"][0]["points"][0][1] = "Not An Identifier"
    with pytest.raises(ContractError) as exc:
        parse_query_response(doc, ["net_spend"])
    assert PLANTED_TEXT not in str(exc.value)


# --- the client and fetching -----------------------------------------------------------


def test_fetch_builds_every_domain_over_one_connection(settings, api):
    (d,) = fetch_dashboards(settings, connect=api.connect, today=TODAY)
    assert api.connections == 1
    assert d.domain == "spending"
    assert [s.name for s in d.monthly] == [m.name for m in d.metrics]
    assert d.weekly.grain == "week" and d.split_by == "category"
    posts = [body for method, _, body in api.requests if method == "POST"]
    # five metrics in chunks of four (the API's limit), then weekly, then the split
    assert [len(b["metrics"]) for b in posts] == [4, 1, 1, 1]
    assert posts[0]["start"] == "2025-03-01" and posts[0]["end"] == "2026-03-15"
    assert posts[-1] == {
        "metrics": ["net_spend"],
        "grain": "month",
        "start": "2025-10-01",
        "end": "2026-03-15",
        "group_by": "category",
    }
    assert date.fromisoformat(posts[2]["start"]).weekday() == 0


def test_api_refusal_names_the_code_only(settings):
    fake = FakeApi(status=400)
    try:
        with pytest.raises(FetchError, match=r"refused a query \(400 unknown_metric\)"):
            fetch_dashboards(settings, connect=fake.connect, today=TODAY)
    finally:
        fake.close()


@pytest.mark.parametrize(
    "query, message",
    [
        (lambda b: {"nope": PLANTED}, "doesn't validate"),
        (lambda b: {**answer(b), "series": []}, "doesn't validate"),
    ],
)
def test_bad_answers_are_refused_without_values(settings, query, message):
    fake = FakeApi(query=query)
    try:
        with pytest.raises(FetchError, match=message) as exc:
            fetch_dashboards(settings, connect=fake.connect, today=TODAY)
        assert PLANTED_TEXT not in str(exc.value)
    finally:
        fake.close()


def test_oversized_answer_is_refused(settings, monkeypatch):
    monkeypatch.setattr(metrics_mod, "MAX_RESPONSE_BYTES", 100)
    fake = FakeApi()
    try:
        with pytest.raises(FetchError, match="oversized"):
            fetch_dashboards(settings, connect=fake.connect, today=TODAY)
    finally:
        fake.close()


def test_no_metrics_key_means_off(settings, api):
    settings.metrics_key.unlink()
    with pytest.raises(MetricsNotSetUp):
        fetch_dashboards(settings, connect=api.connect, today=TODAY)
    assert api.connections == 0


# --- the ssh -W transport --------------------------------------------------------------


def test_ssh_command_is_stdio_to_the_api_only(settings):
    argv = ssh_stdio_command(settings)
    assert argv[argv.index("-W") + 1] == "127.0.0.1:8765"
    assert argv[argv.index("-F") + 1] == "/dev/null"  # no forwardings from ssh config
    assert argv[argv.index("-i") + 1] == str(settings.metrics_key)
    for option in ("IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=yes"):
        assert option in argv
    assert argv[-2:] == ["--", "metrics-tunnel@testpi"]
    assert "-L" not in argv and "-D" not in argv and "-R" not in argv  # nothing listens here


# A stand-in for `ssh -W`: answers one HTTP request on stdin/stdout, as the API would.
STDIO_API = textwrap.dedent(
    """
    import json, sys
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while stdin.readline() not in (b"\\r\\n", b""):
        pass
    body = json.dumps(json.loads(sys.argv[1])).encode()
    stdout.write(b"HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\n"
                 b"Content-Length: " + str(len(body)).encode() + b"\\r\\n\\r\\n" + body)
    stdout.flush()
    """
)


def test_ssh_connect_speaks_http_over_stdio(settings, monkeypatch):
    doc = json.dumps(catalogue_doc())
    monkeypatch.setattr(
        metrics_mod, "ssh_stdio_command", lambda s: [sys.executable, "-c", STDIO_API, doc]
    )
    with metrics_mod.ssh_connect(settings) as sock:
        cat = metrics_mod.Client(sock).catalogue()
    assert cat.domains() == ["spending"]


@pytest.mark.parametrize(
    "stderr, message",
    [
        ("Permission denied (publickey).", "rejected the metrics key"),
        ("ssh: Could not resolve hostname testpi", "can't find the Pi"),
        ("channel 0: open failed: connect failed: Connection refused", "API on the Pi isn't"),
        ("channel 0: open failed: administratively prohibited", "doesn't let the metrics key"),
        ("ssh: connect to host testpi port 22: Connection refused", "refused the connection"),
    ],
)
def test_ssh_failures_are_explained(settings, monkeypatch, stderr, message):
    script = f"import sys; sys.stderr.write({stderr!r}); sys.exit(255)"
    monkeypatch.setattr(metrics_mod, "ssh_stdio_command", lambda s: [sys.executable, "-c", script])
    with pytest.raises(FetchError, match=message), metrics_mod.ssh_connect(settings) as sock:
        metrics_mod.Client(sock).catalogue()


# --- the app: memory only, refresh pacing ----------------------------------------------


def make_api(settings, fetch_dash, saved):
    return Api(
        settings,
        fetch=lambda s: demo_report(),
        fetch_data=lambda s: (_ for _ in ()).throw(FetchError("no data here")),
        fetch_dash=fetch_dash,
        cache_load=lambda: None,
        cache_save=lambda report, now: saved.append(report),
    )


def test_dashboards_stay_in_memory(settings, api, tmp_path, capsys):
    saved = []
    app = make_api(settings, lambda s: fetch_dashboards(s, connect=api.connect, today=TODAY), saved)
    html = app.refresh()
    assert "view-dash-spending" in html and "$4,242" in html
    # The status cache gets the status report only, never dashboard values.
    assert saved and PLANTED_TEXT not in repr(saved)
    assert "4,242" not in capsys.readouterr().err
    assert not list(tmp_path.glob("**/*.json"))


def test_refresh_is_paced_and_failures_keep_the_last_answer(settings, capsys):
    calls = []
    dashboards = demo_dashboards(datetime(2026, 3, 15, 12, tzinfo=UTC))

    def fetch(s):
        calls.append(1)
        if len(calls) == 2:
            raise FetchError("the metrics API didn't answer")
        return dashboards

    app = make_api(settings, fetch, [])
    app.refresh()
    app.refresh()  # within MIN_AGE: no new fetch
    assert len(calls) == 1
    app._dash = DashSnapshot(app._dash.dashboards, app._dash.fetched_at - MIN_AGE, None)
    html = app.refresh()  # due again; it fails
    assert len(calls) == 2
    assert "Couldn't update: the metrics API didn&#x27;t answer" in html
    assert app._dash.dashboards == dashboards  # kept
    assert "dashboard fetch failed" in capsys.readouterr().err
    app.refresh()  # after a failure, try again straight away
    assert len(calls) == 3 and app._dash.error is None


def test_no_metrics_key_switches_dashboards_off(settings):
    def fetch(s):
        raise MetricsNotSetUp("no key")

    html = make_api(settings, fetch, []).refresh()
    assert "Off: there's no metrics key on this Mac" in html
    assert "view-dash-" not in html


def test_demo_has_a_dashboard():
    html = Api(None, demo=True).render()
    assert 'data-view="dash-spending"' in html and 'id="view-dash-spending"' in html


# --- the view --------------------------------------------------------------------------


def test_view_escapes_labels_and_shows_month_change(settings):
    doc = catalogue_doc()
    doc["metrics"][0]["label"] = "<img src=x onerror=alert(1)>"
    fake = FakeApi(catalogue=doc)
    try:
        dashboards = fetch_dashboards(settings, connect=fake.connect, today=TODAY)
    finally:
        fake.close()
    now = datetime(2026, 3, 15, 12, tzinfo=UTC)
    html = dashboard_view(dashboards[0], DashSnapshot(dashboards, now, None), now)
    assert "<img" not in html and "&lt;img src=x" in html
    # Last full month is February; January is one less, so the change is tiny.
    assert "Feb 2026" in html and "→ 0% vs the month before" in html
    assert "Every metric by month" in html
    assert dashboards_card(DashSnapshot(dashboards, now, None)).count('class="row dash"') == 1


def test_ratio_splits_are_never_stacked_or_totalled(settings):
    doc = catalogue_doc()
    for m in doc["metrics"]:
        m["additive"] = m["name"] != "net_spend" and False  # every metric a ratio
    fake = FakeApi(catalogue=doc)
    try:
        dashboards = fetch_dashboards(settings, connect=fake.connect, today=TODAY)
    finally:
        fake.close()
    now = datetime(2026, 3, 15, 12, tzinfo=UTC)
    html = dashboard_view(dashboards[0], DashSnapshot(dashboards, now, None), now)
    assert ": totals" not in html and "they don&#x27;t add up" not in html
    assert "they don't add up" in html and "Net spend by category, by month" in html


def test_additive_is_optional_but_strict():
    doc = catalogue_doc()
    assert parse_catalogue(doc).metrics[0].additive is True
    doc["metrics"][0]["additive"] = "yes"
    with pytest.raises(ContractError, match="additive"):
        parse_catalogue(doc)


def test_domain_labels():
    from pipeline_monitor.dashboard import domain_label

    assert domain_label("tv") == "TV" and domain_label("amex") == "Amex"
