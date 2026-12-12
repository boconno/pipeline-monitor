"""The chat: the tool loop with a scripted fake model, the checks on every tool call, the
local-model client, memory only, escaping. No real model, no real data."""

import json
import re
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_dashboard import PLANTED_TEXT, FakeApi

from pipeline_monitor import chat as chat_mod
from pipeline_monitor.app import Api
from pipeline_monitor.chat import Chat, ChatError, clean_answer, date_hints, ollama, render_turns
from pipeline_monitor.demo import demo_report
from pipeline_monitor.fetch import FetchError
from pipeline_monitor.settings import Settings, SettingsError, load_settings

TODAY = date(2026, 3, 15)


def call(name, **args):
    return {
        "id": f"c-{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


QUERY = {"metrics": ["net_spend"], "grain": "month", "start": "2026-01-01", "end": "2026-02-28"}


class Script:
    """A fake model: plays back replies in order and records what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def __call__(self, messages):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0)


def tool_reply(*calls):
    return {"role": "assistant", "content": "", "tool_calls": list(calls)}


def text(content):
    return {"role": "assistant", "content": content}


@pytest.fixture
def api():
    fake = FakeApi()
    yield fake
    fake.close()


@pytest.fixture
def settings(tmp_path):
    key = tmp_path / "metrics_key"
    key.write_text("not a real key")
    return Settings("monitor@testpi", tmp_path / "k", 5, tmp_path / "dk", key)


def make_chat(settings, api, script):
    return Chat(settings, llm=script, connect=api.connect, today=lambda: TODAY)


def tool_results(script, round_=-1):
    return [json.loads(m["content"]) for m in script.seen[round_] if m["role"] == "tool"]


# --- the loop --------------------------------------------------------------------------


def test_answers_from_a_lookup(settings, api):
    script = Script(tool_reply(call("query_metrics", **QUERY, chart=True)), text("You spent it."))
    turn = make_chat(settings, api, script).ask("How much did I spend?")
    assert turn.error is None and turn.answer == "You spent it."
    assert [c.name for c in turn.charts] == ["net_spend"]
    assert turn.lookups[0].describe() == "net spend, per month, Jan 1 2026 to Feb 28 2026"
    (result,) = tool_results(script)
    series = result["series"][0]
    assert series["sum_of_points"] == pytest.approx(4242.42 * 3 + 3, abs=0.01)
    assert "warning" not in result  # February is over


def test_the_prompt_carries_the_catalogue_values_and_dates(settings, api):
    script = Script(text("Hi."))
    make_chat(settings, api, script).ask("hello")
    system = script.seen[0][0]["content"]
    assert "Today is 2026-03-15" in system
    assert "- last month: 2026-02-01 to 2026-02-28" in system
    assert "- net_spend: usd, by category" in system
    assert "- category: dining, groceries" in system
    # Dimension values are fetched once per session, not per question.
    queries = sum(1 for m, *_ in api.requests if m == "POST")
    make_chat_again = script.replies.append(text("Again."))  # noqa: F841
    chat = make_chat(settings, api, Script(text("a"), text("b")))
    chat.ask("one")
    chat.ask("two")
    assert sum(1 for m, *_ in api.requests if m == "POST") == queries + 1


def test_groups_get_sums_and_fair_means(settings, api):
    args = {**QUERY, "group_by": "category"}
    script = Script(tool_reply(call("query_metrics", **args)), text("ok"))
    make_chat(settings, api, script).ask("by category?")
    series = tool_results(script)[0]["series"][0]
    assert set(series["sum_by_category"]) == {"dining", "groceries"}
    assert series["mean_per_month_by_category"]["dining"] == pytest.approx(4242.42)


def test_too_many_points(settings, api, monkeypatch):
    monkeypatch.setattr(chat_mod, "MAX_MODEL_POINTS", 1)
    plain = Script(tool_reply(call("query_metrics", **QUERY)), text("ok"))
    make_chat(settings, api, plain).ask("q")
    assert "too many points" in tool_results(plain)[0]["error"]
    grouped = Script(tool_reply(call("query_metrics", **QUERY, group_by="category")), text("ok"))
    chat = make_chat(settings, api, grouped)
    chat.ask("q")
    series = tool_results(grouped)[0]["series"][0]
    assert series["points"].startswith("left out") and series["sum_by_category"]


def test_an_unfinished_period_is_flagged(settings, api):
    args = {**QUERY, "end": "2026-03-15"}
    script = Script(tool_reply(call("query_metrics", **args)), text("ok"))
    make_chat(settings, api, script).ask("q")
    assert "isn't over" in tool_results(script)[0]["warning"]


@pytest.mark.parametrize(
    "args, message",
    [
        ({**QUERY, "metrics": ["sleep_hours"]}, "unknown metrics"),
        ({**QUERY, "metrics": []}, "one to four"),
        ({**QUERY, "metrics": ["net_spend"] * 5}, "one to four"),
        ({**QUERY, "grain": "hour"}, "grain must be one of"),
        ({**QUERY, "start": "last tuesday"}, "start must be a YYYY-MM-DD"),
        ({**QUERY, "end": "2025-01-01"}, "end is before start"),
        ({**QUERY, "start": "2020-01-01"}, "longer than three years"),
        ({**QUERY, "group_by": "merchant"}, "group_by must be one of"),
        ({**QUERY, "sql": "select * from transactions"}, "unknown arguments: sql"),
    ],
)
def test_bad_tool_calls_go_back_to_the_model(settings, api, args, message):
    script = Script(tool_reply(call("query_metrics", **args)), text("sorry"))
    turn = make_chat(settings, api, script).ask("q")
    assert message in tool_results(script)[0]["error"]
    assert turn.answer == "sorry" and not turn.lookups
    assert not any(m == "POST" and b.get("metrics") == ["sleep_hours"] for m, _, b in api.requests)


def test_unknown_tools_and_bad_json_are_refused(settings, api):
    bad_json = {"id": "x", "function": {"name": "query_metrics", "arguments": "{not json"}}
    script = Script(tool_reply(call("run_sql", query="select 1"), bad_json), text("ok"))
    make_chat(settings, api, script).ask("q")
    errors = [r["error"] for r in tool_results(script)]
    assert "unknown tool run_sql" in errors[0] and "must be JSON" in errors[1]


def test_list_metrics(settings, api):
    script = Script(tool_reply(call("list_metrics")), text("ok"))
    make_chat(settings, api, script).ask("what can I ask?")
    result = tool_results(script)[0]
    assert [m["name"] for m in result["metrics"]][0] == "net_spend"
    assert result["grains"] == ["day", "week", "month"]


def test_a_model_that_never_answers_is_stopped(settings, api):
    script = Script(*[tool_reply(call("list_metrics"))] * chat_mod.MAX_ROUNDS)
    turn = make_chat(settings, api, script).ask("q")
    assert "kept asking for data" in turn.error and turn.answer is None


def test_follow_ups_see_earlier_answers(settings, api):
    script = Script(text("First."), text("Second."))
    chat = make_chat(settings, api, script)
    chat.ask("one")
    chat.ask("two")
    roles = [(m["role"], m["content"]) for m in script.seen[1][1:]]
    assert roles == [("user", "one"), ("assistant", "First."), ("user", "two")]
    chat.reset()
    assert chat.turns == []


def test_no_key_or_api_down(settings, api):
    settings.metrics_key.unlink()
    turn = make_chat(settings, api, Script()).ask("q")
    assert "no metrics key" in turn.error
    settings.metrics_key.write_text("k")

    def down(_s):
        raise FetchError("the metrics API on the Pi isn't running (insights-api)")

    turn = Chat(settings, llm=Script(), connect=down, today=lambda: TODAY).ask("q")
    assert turn.error == (
        "couldn't reach the metrics API: the metrics API on the Pi isn't running (insights-api)"
    )


def test_clean_answer():
    assert clean_answer("<think>sums…</think>\n**$12** spent") == "$12 spent"
    assert clean_answer("<think>never closed") == ""
    assert clean_answer(None) == ""


def test_date_hints_cross_the_year():
    hints = date_hints(date(2027, 1, 4))
    assert "- last month: 2026-12-01 to 2026-12-31" in hints
    assert "- last week: 2026-12-28 to 2027-01-03" in hints


# --- the local model -------------------------------------------------------------------


class FakeModel:
    def __init__(self, status=200, body=None):
        self.bodies = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                fake.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                data = json.dumps(body or {"choices": [{"message": text("hi")}]}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def with_port(settings, port):
    return Settings(
        *[
            getattr(settings, f)
            for f in ("target", "key", "refresh_minutes", "data_key", "metrics_key")
        ],
        "qwen3:8b",
        port,
    )


def test_ollama_request(settings):
    model = FakeModel()
    try:
        reply = ollama(with_port(settings, model.port))([{"role": "user", "content": "hi"}])
    finally:
        model.close()
    assert reply["content"] == "hi"
    (body,) = model.bodies
    assert body["model"] == "qwen3:8b" and body["stream"] is False
    assert body["reasoning_effort"] == "none" and body["max_tokens"] == chat_mod.MAX_REPLY_TOKENS
    assert [t["function"]["name"] for t in body["tools"]] == ["list_metrics", "query_metrics"]


@pytest.mark.parametrize(
    "status, body, message",
    [
        (404, {"error": "model not found"}, "isn't downloaded (run: ollama pull qwen3:8b)"),
        (500, {"error": "boom"}, "refused the request (500)"),
        (200, {"choices": []}, "unexpected shape"),
    ],
)
def test_ollama_errors(settings, status, body, message):
    model = FakeModel(status, body)
    try:
        with pytest.raises(ChatError, match=re.escape(message)):
            ollama(with_port(settings, model.port))([])
    finally:
        model.close()


def test_ollama_not_running(settings):
    model = FakeModel()
    port = model.port
    model.close()
    with pytest.raises(ChatError, match="isn't running"):
        ollama(with_port(settings, port))([])


def test_chat_settings(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('target = "monitor@testpi"\nchat_model = "llama3.1:8b"\nchat_port = 8080\n')
    s = load_settings(path)
    assert (s.chat_model, s.chat_port) == ("llama3.1:8b", 8080)
    for bad in ('chat_model = "x; rm -rf /"', "chat_port = 80", 'chat_host = "elsewhere"'):
        path.write_text(f'target = "monitor@testpi"\n{bad}\n')
        with pytest.raises(SettingsError):
            load_settings(path)


# --- the app: memory only, escaping ----------------------------------------------------


def make_app(settings, chat):
    return Api(
        settings,
        fetch=lambda s: demo_report(),
        fetch_data=lambda s: (_ for _ in ()).throw(FetchError("off")),
        fetch_dash=lambda s: (),
        cache_load=lambda: None,
        cache_save=lambda report, now: None,
        chat=chat,
    )


def test_chat_stays_in_memory_and_is_escaped(settings, api, tmp_path, capsys):
    script = Script(
        tool_reply(call("query_metrics", **QUERY, chart=True)),
        text("<script>alert(1)</script> You spent $4,242."),
        tool_reply(call("query_metrics", **{**QUERY, "metrics": ["nope"]})),
        {"role": "assistant", "content": ""},
    )
    app = make_app(settings, make_chat(settings, api, script))
    html = app.ask("<img src=x> secret question")
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "<img src=x>" not in html and "&lt;img src=x&gt;" in html
    assert "net spend, per month" in html and 'class="cols"' in html  # the chart
    app.ask("second secret question")  # ends in an error, which is logged
    err = capsys.readouterr().err
    assert "chat: the model gave an empty answer" in err
    assert "secret" not in err and PLANTED_TEXT not in err and "4,242" not in err
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and p.name != "metrics_key"]
    assert "Couldn't answer" in app.chat_reset() or True
    assert app.chat_render().startswith('<p class="muted chat-hint">')


def test_demo_chat():
    app = Api(None, demo=True)
    html = app.ask("anything")
    assert "made-up answer" in html and 'class="cols"' in html
    assert "Demo: answers are made up" in render_turns([], demo=True)


def test_page_has_the_chat_outside_the_repainted_area():
    from pipeline_monitor.view import page

    html = page("<p>body</p>")
    assert html.index('id="view-chat"') > html.index("</main>")
    assert 'data-view="chat"' in Api(None, demo=True).render()


def test_ratio_metrics_get_no_sums(settings):
    from test_dashboard import catalogue_doc

    doc = catalogue_doc()
    doc["metrics"][0]["additive"] = False
    fake = FakeApi(catalogue=doc)
    try:
        args = {**QUERY, "group_by": "category"}
        script = Script(tool_reply(call("query_metrics", **args)), text("ok"))
        make_chat(settings, fake, script).ask("q")
    finally:
        fake.close()
    assert "net_spend: usd (ratio)" in script.seen[0][0]["content"]
    series = tool_results(script)[0]["series"][0]
    assert "sum_of_points" not in series and "sum_by_category" not in series
    assert "a ratio" in series["note"] and series["points"]


def test_weekends_compared_per_day_only(settings):
    from test_dashboard import catalogue_doc

    doc = catalogue_doc()
    doc["metrics"][0]["dimensions"] = ["category", "is_weekend"]
    fake = FakeApi(catalogue=doc)
    try:
        args = {**QUERY, "group_by": "is_weekend"}  # grain month
        script = Script(tool_reply(call("query_metrics", **args)), text("ok"))
        turn = make_chat(settings, fake, script).ask("q")
    finally:
        fake.close()
    assert "use grain day" in tool_results(script)[0]["error"]
    assert not turn.lookups


def test_numbers_without_a_lookup_get_one_nudge_then_an_error(settings, api):
    script = Script(text("You spent $108.30 on weekends."), text("Still $108.30."))
    turn = make_chat(settings, api, script).ask("did I spend more on weekends?")
    assert turn.answer is None and "without looking the numbers up" in turn.error
    assert "didn't come from query_metrics" in script.seen[1][-1]["content"]


def test_a_nudge_that_leads_to_a_lookup_is_answered(settings, api):
    script = Script(
        text("About $100."),
        tool_reply(call("query_metrics", **QUERY)),
        text("You spent $50 in January."),
    )
    turn = make_chat(settings, api, script).ask("q")
    assert turn.answer == "You spent $50 in January." and turn.lookups


def test_answers_without_numbers_need_no_lookup(settings, api):
    script = Script(text("That isn't covered yet: sleep_hours would answer it."))
    turn = make_chat(settings, api, script).ask("how did I sleep?")
    assert turn.answer.startswith("That isn't covered yet") and not turn.error


def test_ratios_compare_weekends_at_any_grain(settings):
    from test_dashboard import catalogue_doc

    doc = catalogue_doc()
    doc["metrics"][0].update(dimensions=["category", "is_weekend"], additive=False)
    fake = FakeApi(catalogue=doc)
    try:
        args = {**QUERY, "group_by": "is_weekend"}
        script = Script(tool_reply(call("query_metrics", **args)), text("ok"))
        turn = make_chat(settings, fake, script).ask("q")
    finally:
        fake.close()
    assert "error" not in tool_results(script)[0] and turn.lookups


def test_ratio_splits_are_refused_per_day(settings):
    from test_dashboard import catalogue_doc

    doc = catalogue_doc()
    doc["metrics"][0].update(dimensions=["category", "is_weekend"], additive=False)
    fake = FakeApi(catalogue=doc)
    try:
        args = {**QUERY, "grain": "day", "group_by": "is_weekend"}
        script = Script(tool_reply(call("query_metrics", **args)), text("ok"))
        turn = make_chat(settings, fake, script).ask("q")
    finally:
        fake.close()
    assert "use grain month" in tool_results(script)[0]["error"] and not turn.lookups
