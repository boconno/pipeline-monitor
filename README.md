# pipeline-monitor

A small Mac app that shows the health of every data pipeline running on my home
Raspberry Pi, such as [whoop-pipeline](https://github.com/boconno/whoop-pipeline),
[amex-pipeline](https://github.com/boconno/amex-pipeline) and
[radar-activity](https://github.com/boconno/radar-activity). It gives a summary of all of
them, plus details for each: run history, failed steps, dbt test results, how fresh the
data is, whether logins are still valid, and memory and CPU use.

**How it works:** each pipeline writes a small status file in a fixed format (names,
counts and times, never its data), and optionally a file of chart totals. On the Pi, a
`pipelines` command collects those files and adds systemd and resource info. The Mac app
fetches that report over SSH, using dedicated keys that can each run only one command. So
there's no web server, no open port, and the monitor never sees a pipeline's raw data or
secrets.

**Built with:** Python, uv, pywebview, SSH, systemd.

How it fits together, and what's done: [`docs/plan.md`](docs/plan.md).
What a pipeline must write: [`docs/status-contract.md`](docs/status-contract.md).

## Development

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pre-commit install        # gitleaks and lint on every commit
```

## On the Mac

```sh
uv run pipeline-monitor app --demo                         # try it with synthetic data
uv run pipeline-monitor setup --host monitor@<pi>.local    # once the Pi side is set up
uv run pipeline-monitor install-app                        # adds "Pipeline Monitor" to ~/Applications
uv run pipeline-monitor status                             # the same report, in the terminal
```

The app opens its own window, shows the last report straight away, then fetches a fresh
one (and again every 5 minutes, or with Refresh / ⌘R). If the Pi can't be reached, it
says why and keeps showing the last report with its age. Settings live in
`~/.config/pipeline-monitor/config.toml`; the last report is cached (0600) in
`~/Library/Application Support/pipeline-monitor/`.

**Local Network permission.** macOS blocks apps from the home network until you allow
it. The app runs uv's Python, so the setting is listed as **python3.13** in System
Settings > Privacy & Security > Local Network. Turn it on, then quit and reopen the app.
Until then the app says it can't reach the Pi, while `pipeline-monitor status` in
Terminal (which has its own permission) works. A new Python from uv may need it again.

## Dashboards

Each domain on the personal data platform (amex spending first) gets its own page,
built from the [insights](https://github.com/boconno/insights) metrics API: last month's
totals with the change from the month before, a weekly chart, a split by category, and
a table of every metric by month. The pages follow the API's catalogue, so a new metric
or domain shows up without a change here.

- **How it connects:** `ssh -W` to the API at 127.0.0.1:8765 on the Pi, as the
  `metrics-tunnel` login. Nothing listens on a port on this Mac, and that login's key can
  forward to the API's address only: no shell, no commands (insights ADR 015).
- **Key:** `~/.ssh/metrics_tunnel_ed25519` by default (`setup --metrics-key` to change
  it); installed on the Pi by insights' `setup.sh --tunnel-key`. With no key, the
  dashboards say they're off and everything else works as before.
- **Memory only:** answers are validated (unknown keys refused, the summary contract's
  rules for every series) and never cached, saved or logged. The app asks at most every
  30 minutes, since the data changes once a day.

## Chat

**Ask** (top right) opens a chat about your data. A model on this Mac answers by looking
up metrics from the same API as the dashboards, and can show a chart with its answer
(insights ADR 009).

- **The model:** [Ollama](https://ollama.com) with `qwen3:8b`, running on this Mac only
  (`brew install ollama && brew services start ollama && ollama pull qwen3:8b`). Any
  OpenAI-compatible server on 127.0.0.1 works: set `chat_model` and `chat_port` in the
  config file.
- **What it can do:** list metrics and query them, nothing else. Every query is checked
  against the catalogue here and again by the API. It never sees rows or merchant names,
  and never writes SQL.
- **Accuracy:** sums, per-day means and date ranges are computed in code and handed to
  the model; under each answer you see exactly what it looked up.
- **Memory only:** questions, answers and charts are never saved or logged. New chat, or
  closing the app, forgets them.

## On the Pi

`sudo -u monitor pipelines` prints a table (status files are readable by the monitor's
group only); `pipelines --json` prints the validated status for the Mac
app. Setup: [`deploy/raspberry-pi/README.md`](deploy/raspberry-pi/README.md).
