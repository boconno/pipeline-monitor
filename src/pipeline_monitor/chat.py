"""Ask about your data: a local model that can only ask the metrics API (insights ADR 009).

- The model runs on this Mac behind an OpenAI-compatible server on 127.0.0.1 (Ollama by
  default). Nothing leaves the Mac except metric queries through the tunnel.
- Its only tools: list the metric catalogue, and query metrics. It never sees rows,
  merchant text or SQL, and never writes SQL; every query is checked here against the
  catalogue and then again by the API.
- Numbers come from the API. Sums are computed in code and handed to the model, so it
  quotes rather than adds.
- Answers can carry charts, drawn by the dashboards' renderer from the same series.
- **Memory only:** the conversation, the answers and the series are never cached, saved
  or logged. "New chat" forgets them. Errors name a problem, never a value.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from pipeline_monitor.data_view import humanize, series_charts
from pipeline_monitor.fetch import FetchError
from pipeline_monitor.metrics import API_GRAINS, Catalogue, Client, Connect, ssh_connect
from pipeline_monitor.settings import Settings
from pipeline_monitor.summary import Series
from pipeline_monitor.view import esc

MAX_ROUNDS = 6  # tool calls per question before giving up
MAX_MODEL_POINTS = 120  # points handed to the model per lookup; beyond that, ask for less
MAX_QUESTION = 1000
MAX_ANSWER = 4000
MAX_CHARTS = 3
MAX_TURNS = 4  # earlier exchanges the model sees (the page keeps them all)
MAX_REPLY_TOKENS = 800  # a cap on each model reply, so a runaway can't run for minutes
MAX_WINDOW_DAYS = 3 * 366
MAX_LLM_BYTES = 1024 * 1024
LLM_TIMEOUT = 240
THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.S)

SYSTEM = """You answer questions about the user's own data, using only your tools.
Today is {today}. Dates to use:
{dates}
A month named without a year means its most recent one up to today.

Metrics you can query (name: unit, dimensions):
{catalogue}

Values of each dimension:
{values}

Rules:
- Get every number from query_metrics. Never guess or estimate a number.
- Don't say you will look something up: call the tool, then answer from its result.
- A value like groceries belongs to exactly one dimension above: group_by that dimension
  and read sum_by_<dimension>. Never answer about one value with another value's number.
- For "spend" or "spending", use net_spend unless asked about gross spend or refunds.
- Only use group_by when the question is about a split (a category, weekends).
- This month and this week aren't over yet: say so when comparing them with full ones.
- Only state what the numbers show. To compare groups (weekdays and weekends, or
  categories), use mean_per_<grain>_by_<dimension>: it allows for groups having
  different numbers of days or weeks. Say which you compared.
- Weekdays against weekends: grain day, over the last eight weeks or more unless the
  question names a period. For a ratio, use one grain covering the whole period
  instead and compare its two values; never average a ratio's points yourself.
- Use the coarsest grain that answers the question. For a total over a period, read
  sum_of_points. Ratios (marked "ratio" below: shares and averages) have no sums: ask
  at the grain of the period you need.
- If no metric covers the question, say "That isn't covered yet" and say which metric
  would answer it.
- Answer in one to three short sentences, with the key numbers. Amounts are US dollars.
- Set chart to true when a trend or a split would be clearer as a chart.
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_metrics",
            "description": "List the metrics you can query, with units and dimensions.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_metrics",
            "description": "Get one to four metrics by day, week or month over a date range, "
            "optionally split by one dimension.",
            "parameters": {
                "type": "object",
                "properties": {
                    "metrics": {"type": "array", "items": {"type": "string"}},
                    "grain": {"type": "string", "enum": list(API_GRAINS)},
                    "start": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
                    "end": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
                    "group_by": {"type": "string", "description": "a dimension, optional"},
                    "chart": {"type": "boolean", "description": "show this as a chart"},
                },
                "required": ["metrics", "grain", "start", "end"],
            },
        },
    },
]


class ChatError(Exception):
    """Why a question couldn't be answered. Never includes data values."""


# --- the model -------------------------------------------------------------------------

Llm = Callable[[list[dict]], dict]  # messages -> the assistant's message


def ollama(settings: Settings) -> Llm:
    """An OpenAI-compatible chat endpoint on 127.0.0.1 (never anywhere else)."""

    def call(messages: list[dict]) -> dict:
        body = json.dumps(
            {
                "model": settings.chat_model,
                "messages": messages,
                "tools": TOOLS,
                "temperature": 0.1,
                "max_tokens": MAX_REPLY_TOKENS,
                # No "thinking" text: it's slow (minutes) and fills a small context.
                "reasoning_effort": "none",
                "stream": False,
            }
        ).encode()
        conn = http.client.HTTPConnection("127.0.0.1", settings.chat_port, timeout=LLM_TIMEOUT)
        try:
            conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = response.read(MAX_LLM_BYTES + 1)
        except ConnectionRefusedError:
            raise ChatError(
                "the local model isn't running (start it with: brew services start ollama)"
            ) from None
        except TimeoutError:
            raise ChatError("the local model took too long to answer") from None
        except (OSError, http.client.HTTPException):
            raise ChatError("couldn't talk to the local model") from None
        finally:
            conn.close()
        if response.status == 404:
            raise ChatError(
                f"the model {settings.chat_model} isn't downloaded "
                f"(run: ollama pull {settings.chat_model})"
            )
        if response.status != 200 or len(data) > MAX_LLM_BYTES:
            raise ChatError(f"the local model refused the request ({response.status})")
        try:
            message = json.loads(data)["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ChatError("the local model sent an answer in an unexpected shape") from None
        if not isinstance(message, dict):
            raise ChatError("the local model sent an answer in an unexpected shape")
        return message

    return call


# --- the tools -------------------------------------------------------------------------


class ToolError(Exception):
    """A problem with the model's tool call, told back to the model so it can fix it."""


def _sum(series: Series) -> float:
    return round(sum(p.v for p in series.points), 2)


def _bucket_start(day: date, grain: str) -> date:
    if grain == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1)


def _date(value: Any, field_name: str) -> date:
    if not isinstance(value, str):
        raise ToolError(f"{field_name} must be a YYYY-MM-DD date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ToolError(f"{field_name} must be a YYYY-MM-DD date") from None


Query = Callable[..., list[Series]]  # Client.query's signature


class Tools:
    """The model's tools: the catalogue, and checked queries.

    Each query opens its own API connection: the model can think for a minute between
    lookups, longer than the API keeps an idle connection open."""

    def __init__(self, query: Query, catalogue: Catalogue, today: date | None = None):
        self._query = query
        self._today = today or date.today()
        self._catalogue = catalogue
        self._metrics = {m.name: m for m in catalogue.metrics}
        self.charts: list[Series] = []
        self.lookups: list[Lookup] = []

    def list_metrics(self) -> dict:
        return {
            "metrics": [
                {
                    "name": m.name,
                    "label": m.label,
                    "unit": m.unit,
                    "dimensions": list(m.dimensions),
                    **({"description": m.description} if m.description else {}),
                }
                for m in self._catalogue.metrics
            ],
            "grains": list(self._catalogue.grains),
        }

    def query_metrics(self, args: dict) -> dict:
        allowed = {"metrics", "grain", "start", "end", "group_by", "chart"}
        if unknown := set(args) - allowed:
            raise ToolError(f"unknown arguments: {', '.join(sorted(unknown))}")
        names = args.get("metrics")
        if isinstance(names, str):
            names = [names]
        if not isinstance(names, list) or not 1 <= len(names) <= 4:
            raise ToolError("metrics must be a list of one to four metric names")
        if missing := [n for n in names if n not in self._metrics]:
            known = ", ".join(self._metrics)
            raise ToolError(f"unknown metrics {missing}; known metrics: {known}")
        grain = args.get("grain")
        if grain not in self._catalogue.grains:
            raise ToolError(f"grain must be one of {list(self._catalogue.grains)}")
        start, end = _date(args.get("start"), "start"), _date(args.get("end"), "end")
        if end < start:
            raise ToolError("end is before start")
        if end - start > timedelta(days=MAX_WINDOW_DAYS):
            raise ToolError("the range is longer than three years")
        group_by = args.get("group_by") or None
        if group_by is not None and not all(group_by in self._metrics[n].dimensions for n in names):
            dims = sorted({d for n in names for d in self._metrics[n].dimensions})
            raise ToolError(f"group_by must be one of {dims}")
        additive = all(self._metrics[n].additive for n in names)
        if group_by and grain == "day" and not additive:
            # A ratio's daily values can't be averaged into a period's value (days
            # differ in size); a month's value per group is exact.
            raise ToolError("to split a ratio, use grain month (or week)")
        if group_by == "is_weekend" and grain != "day" and additive:
            # A week or month holds 5 weekdays and 2 weekend days: totals or means per
            # bucket compare unequal spans. Per day is the only fair comparison.
            raise ToolError(
                "to compare weekdays with weekends, use grain day (eight weeks or more)"
            )
        try:
            series = self._query(names, grain, start, end, group_by=group_by)
        except FetchError as exc:
            raise ToolError(str(exc)) from None
        except (OSError, http.client.HTTPException):
            raise ToolError("the metrics API connection dropped; try again") from None
        self.lookups.append(Lookup(tuple(names), grain, start, end, group_by))
        many = sum(len(s.points) for s in series) > MAX_MODEL_POINTS
        ratios = any(not self._metrics[n].additive for n in names)
        if many and (not group_by or ratios):  # without sums, the points are all there is
            raise ToolError("too many points: use a coarser grain or a shorter range")
        if args.get("chart") is True:
            self.charts.extend(series)
        out = []
        for s in series:
            item: dict[str, Any] = {"metric": s.name, "unit": s.unit, "grain": s.grain}
            if many:
                # Too many to hand over one by one; the sums below cover every point.
                item["points"] = "left out (too many); the sums cover them all"
            else:
                item["points"] = [
                    [p.t.isoformat(), p.k, p.v] if group_by else [p.t.isoformat(), p.v]
                    for p in s.points
                ]
            additive = self._metrics[s.name].additive
            if not additive:
                # A share or average: adding its points is meaningless.
                item["note"] = (
                    "a ratio: don't add or average these points; for one value over a "
                    "whole period, query again with a grain that covers it"
                )
            else:
                item["sum_of_points"] = _sum(s)
            if group_by and additive:
                totals: dict[str, float] = {}
                counts: dict[str, int] = {}
                for p in s.points:
                    k = p.k or "other"
                    totals[k] = totals.get(k, 0.0) + p.v
                    counts[k] = counts.get(k, 0) + 1
                order = sorted(totals, key=lambda k: -totals[k])
                item[f"sum_by_{group_by}"] = {k: round(totals[k], 2) for k in order}
                # Per period in which the group had data: fair across groups of
                # different sizes (5 weekdays against 2 weekend days).
                item[f"mean_per_{s.grain}_by_{group_by}"] = {
                    k: round(totals[k] / counts[k], 2) for k in order
                }
            out.append(item)
        if not any(s.points for s in series):
            return {"series": out, "note": "no data in that range"}
        result: dict[str, Any] = {"series": out}
        if grain != "day" and end >= _bucket_start(self._today, grain):
            # Said in the data itself: small models skip the same rule in the prompt.
            result["warning"] = (
                f"the latest {grain} isn't over: it only runs to {self._today}, so it is "
                f"not comparable with a full {grain}. Say this in the answer."
            )
        return result

    def call(self, name: str, raw_args: Any) -> dict:
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                raise ToolError("arguments must be JSON") from None
        if not isinstance(raw_args, dict):
            raise ToolError("arguments must be an object")
        if name == "list_metrics":
            return self.list_metrics()
        if name == "query_metrics":
            return self.query_metrics(raw_args)
        raise ToolError(f"unknown tool {name}; use list_metrics or query_metrics")


# --- one conversation ------------------------------------------------------------------


@dataclass(frozen=True)
class Lookup:
    """What one query asked for, shown under the answer so a wrong lookup is visible."""

    metrics: tuple[str, ...]
    grain: str
    start: date
    end: date
    group_by: str | None

    def describe(self) -> str:
        what = ", ".join(humanize(m).lower() for m in self.metrics)
        split = f" by {humanize(self.group_by).lower()}" if self.group_by else ""
        return f"{what}{split}, per {self.grain}, {self.start:%b %-d %Y} to {self.end:%b %-d %Y}"


@dataclass
class Turn:
    question: str
    answer: str | None = None
    charts: list[Series] = field(default_factory=list)
    error: str | None = None
    tools_used: int = 0
    lookups: list[Lookup] = field(default_factory=list)


UNSOURCED = (
    "Those numbers didn't come from query_metrics in this question. Call query_metrics "
    "now and answer only from its result."
)


def clean_answer(text: Any) -> str:
    """The model's words only: no hidden reasoning, no markdown emphasis (shown as text)."""
    if not isinstance(text, str):
        return ""
    text = THINK_RE.sub("", text).replace("**", "").replace("__", "")
    return text.strip()[:MAX_ANSWER]


def dimension_values(client: Client, catalogue: Catalogue, today: date) -> dict[str, list[str]]:
    """Each dimension's value names (e.g. the categories), from the last year of data.
    Names only: the amounts in these answers are dropped here."""
    values: dict[str, list[str]] = {}
    for m in catalogue.metrics:
        for d in m.dimensions:
            if d in values:
                continue
            (series,) = client.query([m.name], "month", today - timedelta(days=365), today, d)
            values[d] = sorted({p.k for p in series.points if p.k})
    return values


def date_hints(today: date) -> str:
    """Exact ranges for the phrases people use, so the model doesn't do date sums."""
    this_month = today.replace(day=1)
    last_end = this_month - timedelta(days=1)
    last_start = last_end.replace(day=1)
    monday = today - timedelta(days=today.weekday())
    return "\n".join(
        [
            f"- this month: {this_month} to {today}",
            f"- last month: {last_start} to {last_end}",
            f"- this week: {monday} to {today}",
            f"- last week: {monday - timedelta(days=7)} to {monday - timedelta(days=1)}",
            f"- this year: {today.replace(month=1, day=1)} to {today}",
            f"- last year: {today.year - 1}-01-01 to {today.year - 1}-12-31",
        ]
    )


def describe_catalogue(catalogue: Catalogue) -> str:
    return "\n".join(
        f"- {m.name}: {m.unit}{'' if m.additive else ' (ratio)'}, "
        f"by {', '.join(m.dimensions) or 'nothing'}"
        + (f" ({m.description})" if m.description else "")
        for m in catalogue.metrics
    )


class Chat:
    """The conversation, in memory only. One question at a time."""

    def __init__(
        self,
        settings: Settings | None,
        *,
        llm: Llm | None = None,
        connect: Connect = ssh_connect,
        today: Callable[[], date] = date.today,
    ):
        self._settings = settings
        self._llm = llm or (ollama(settings) if settings else None)
        self._connect = connect
        self._today = today
        self._lock = threading.Lock()
        self.turns: list[Turn] = []
        self._values: dict[str, list[str]] | None = None  # dimension -> value names

    def reset(self) -> None:
        with self._lock:
            self.turns = []

    def _history(self) -> list[dict]:
        messages: list[dict] = []
        for t in self.turns[-MAX_TURNS:]:
            if t.answer:
                messages += [
                    {"role": "user", "content": t.question},
                    {"role": "assistant", "content": t.answer},
                ]
        return messages

    def ask(self, question: str) -> Turn:
        question = "".join(c for c in str(question) if c.isprintable() or c == "\n").strip()
        question = question[:MAX_QUESTION]
        turn = Turn(question)
        if not question:
            turn.error = "type a question first"
            return turn
        if not self._lock.acquire(blocking=False):
            turn.error = "still answering the last question"
            return turn
        try:
            if self._settings is None or self._llm is None:
                turn.error = "the app isn't set up yet"
            elif not self._settings.metrics_key.exists():
                turn.error = "there's no metrics key on this Mac, so there's no data to ask"
            else:
                self._answer(turn)
            self.turns.append(turn)
            return turn
        finally:
            self._lock.release()

    def _answer(self, turn: Turn) -> None:
        try:
            with self._connect(self._settings) as sock:
                client = Client(sock)
                catalogue = client.catalogue()
                if self._values is None:
                    self._values = dimension_values(client, catalogue, self._today())
        except FetchError as exc:
            turn.error = f"couldn't reach the metrics API: {exc}"
            return
        except (OSError, http.client.HTTPException):
            turn.error = "couldn't reach the metrics API"
            return
        values = "\n".join(f"- {d}: {', '.join(v)}" for d, v in self._values.items())
        system = SYSTEM.format(
            today=self._today().isoformat(),
            dates=date_hints(self._today()),
            catalogue=describe_catalogue(catalogue),
            values=values or "- (none)",
        )
        messages = [{"role": "system", "content": system}, *self._history()]
        messages.append({"role": "user", "content": turn.question})
        tools = Tools(self._query, catalogue, self._today())
        nudged = False
        try:
            for _ in range(MAX_ROUNDS):
                reply = self._llm(messages)
                calls = reply.get("tool_calls") or []
                if not calls:
                    answer = clean_answer(reply.get("content")) or None
                    if answer and not tools.lookups and re.search(r"\d", answer):
                        # Numbers without a lookup this turn are made up (often copied
                        # from an earlier answer's pattern). One nudge, then refuse.
                        if not nudged:
                            nudged = True
                            messages += [
                                {"role": "assistant", "content": answer},
                                {"role": "user", "content": UNSOURCED},
                            ]
                            continue
                        turn.error = "the model answered without looking the numbers up"
                        break
                    turn.answer = answer
                    if turn.answer is None:
                        turn.error = "the model gave an empty answer; try asking again"
                    break
                messages.append(
                    {
                        "role": "assistant",
                        "content": reply.get("content") or "",
                        "tool_calls": calls,
                    }
                )
                for call in calls:
                    turn.tools_used += 1
                    messages.append(self._run_tool(tools, call))
            else:
                turn.error = "the model kept asking for data without answering; try a narrower one"
        except ChatError as exc:
            turn.error = str(exc)
        turn.charts = tools.charts[:MAX_CHARTS]
        turn.lookups = tools.lookups

    def _query(self, *args, **kwargs) -> list[Series]:
        with self._connect(self._settings) as sock:
            return Client(sock).query(*args, **kwargs)

    @staticmethod
    def _run_tool(tools: Tools, call: Any) -> dict:
        call_id = call.get("id", "") if isinstance(call, dict) else ""
        fn = call.get("function", {}) if isinstance(call, dict) else {}
        name = fn.get("name") if isinstance(fn, dict) else None
        try:
            result = tools.call(str(name), fn.get("arguments", {}))
        except ToolError as exc:
            result = {"error": str(exc)}
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(result, separators=(",", ":")),
        }


# --- the page --------------------------------------------------------------------------


def _paragraphs(text: str) -> str:
    return "".join(f"<p>{esc(p)}</p>" for p in text.split("\n") if p.strip())


def render_turns(turns: list[Turn], demo: bool = False) -> str:
    if not turns:
        hint = (
            "Ask about your data, for example: “How much did I spend on groceries last "
            "month?” or “Show my weekly spending since September.” Answers come from a "
            "model on this Mac that can only look up metrics; nothing is saved."
        )
        if demo:
            hint += " (Demo: answers are made up, and no model runs.)"
        return f'<p class="muted chat-hint">{esc(hint)}</p>'
    parts = []
    for t in turns:
        parts.append(f'<div class="msg user">{_paragraphs(t.question)}</div>')
        if t.error:
            parts.append(
                '<div class="msg bot problem" role="status">'
                f"Couldn't answer: {esc(t.error)}.</div>"
            )
            continue
        body = _paragraphs(t.answer or "")
        charts = "".join(series_charts(s, rank=False, title=humanize(s.name)) for s in t.charts)
        if t.lookups:
            items = "".join(f"<li>{esc(x.describe())}</li>" for x in t.lookups)
            note = f'<div class="muted small lookups">Looked up:<ul>{items}</ul></div>'
        else:
            note = '<p class="muted small">No data looked up for this answer.</p>'
        parts.append(f'<div class="msg bot">{body}{charts}{note}</div>')
    return "".join(parts)


def demo_turn(question: str, now: datetime) -> Turn:
    """A canned answer for `app --demo`: no model, no data."""
    from pipeline_monitor.demo import demo_dashboards

    weekly = demo_dashboards(now)[0].weekly
    return Turn(
        question,
        "In the demo there's no model to ask: this is a made-up answer with the demo's "
        "weekly spending chart.",
        [weekly] if weekly else [],
        tools_used=1,
    )
