# Plan

Goal: one place to check on every pipeline on the Pi (summary plus details per pipeline),
without SSHing in each time, and without opening any ports.

```
Pi                                              Mac
whoop run ─┐                                    Pipeline Monitor app (own window)
amex run  ─┼─> /var/lib/pipeline-status/        │  fetches on open + every 5 min
           │     <name>/status.json             │
systemd ───┤                                    │  restricted SSH key: the Pi runs
/proc ─────┴─> `pipelines --json` <─────────────┘  only `pipelines --json` for it
```

## Decisions

- **Pipelines report on themselves.** Each one writes a status file in a fixed, strict
  format (`docs/status-contract.md`). The monitor never reads a pipeline's data, logs or
  secrets, which keeps each project's boundary intact (whoop-pipeline's especially).
- **No new ports.** The Mac pulls the status over SSH using a dedicated key for a `monitor`
  user on the Pi. That key is locked to one command (`restrict,command=...` in
  `authorized_keys`): no shell, no terminal, no forwarding. If the key leaked, all it
  could do is read pipeline statuses. Key-only SSH and root login settings don't change.
- **The `monitor` user can't change its own keys:** its `.ssh` folder and
  `authorized_keys` are owned by root.
- **The Pi side is stdlib-only Python 3.11+**, run by the Pi's system Python. Nothing to
  install, and nothing to keep updated beyond the OS.
- **The Mac app is a local app with its own window** (pywebview: a native macOS web view,
  no browser and no local server). It validates everything it receives with the same
  contract code and escapes all text before showing it.
- **Which units to watch is configured on the Pi** (`/etc/pipeline-monitor/pipelines.toml`).
  whoop-pipeline's entry is added during whoop's own step, not before.

## Steps (each one a commit for review)

| # | Step | Repo | State |
|---|---|---|---|
| 1 | Repo, guardrails, status contract and health rules, tests | pipeline-monitor | done |
| 2 | Pi side: `pipelines` command, setup script for the `monitor` user and status folders | pipeline-monitor | done |
| 3 | Mac app: summary and per-pipeline views, fetch over the restricted key, `.app` launcher | pipeline-monitor | done |
| 4 | Status writer in amex-pipeline (Dagster run-status sensors), unit `ReadWritePaths` | amex-pipeline (branch `pipeline-monitor-status`) | done |
| 5 | Same for whoop-pipeline, in its own session (handoff: `docs/whoop-handoff.md`) | whoop-pipeline | next |
| 6 | Deploy: the user runs the setup on the Pi and installs the app | — | done for amex (2026-12-04) |

Deployed 2026-12-04: Pi side (`ee5ca82`), amex status writer (amex `696695f`), Mac app
installed in ~/Applications. Locked key verified: shell, commands and a TTY are refused.

## Charts (started 2026-12-09)

Goal: charts of each pipeline's health and of its data, in the same app. WHOOP is left out
for now (the user's choice).

- **Data stays on the Pi.** Pipelines write small summary files of totals there (never
  individual records). The Mac app fetches them with a second key, locked to one
  read-only command like the first, and draws them in memory only: no cache, no files,
  no logs on the Mac.
- The status contract and the `monitor` key don't change.

| # | Step | Repo | State |
|---|---|---|---|
| 7 | Health charts from the status files: success rate, run time, records per run, dbt problems | pipeline-monitor | done |
| 8 | Summary file contract, `pipeline-summaries --json` on the Pi, a second locked key (`monitor-data`) | pipeline-monitor | done (deployed 2026-12-09) |
| 9 | Summary writer: spend per day/week and category, per month | amex-pipeline | done (deployed 2026-12-09) |
| 10 | Summary writer: presence share and people tracked per hour | radar-activity | done (deployed 2026-12-09) |
| 11 | Data charts in the app (in memory only): stacked category columns, a category ranking, hourly heatmaps, columns | pipeline-monitor | done (deployed 2026-12-09) |
| 12 | Deploy steps 8-11 in one Pi session: pipeline-monitor `setup.sh --data-key`, then amex (fetch + `reset --hard` once) and radar updates | — | done (2026-12-09; amex summary confirmed after the 2026-12-10 13:00 run) |

Later, optional: alerts (email or push) for failures and staleness.

## Dashboards from the data platform (started 2026-12-12)

Goal: a page per domain (amex, then whoop and radar as they join) built on the
platform's metrics API, so the app shows the same numbers as the chatbot and website.
Design and decisions: the insights repo's ADRs 005 (serving layer) and 015 (Pi access).

- **One door to the data.** The app reads the API through `ssh -W` as `metrics-tunnel`,
  whose key can only forward to 127.0.0.1:8765. No new key on the Pi for this app, no
  local port, and the `monitor` and `monitor-data` keys don't change.
- **Driven by the catalogue:** tiles, a weekly chart, a category split and a monthly
  table for each domain the API lists.
- **Memory only**, like the data summaries; asked at most every 30 minutes.

| # | Step | Repo | State |
|---|---|---|---|
| 13 | Dashboard pages per domain from the metrics API (insights plan step 7) | pipeline-monitor | live 2026-12-12 |
| 14 | Chat: a local model (Ollama, qwen3:8b) whose only tools are the API's list and query; answers with charts and their lookups (insights plan step 8, ADR 009) | pipeline-monitor | live 2026-12-12 |
| 15 | Ratio metrics (shares, averages; `additive: false` in the API's catalogue) are never stacked, totalled or summed in dashboards or the chat. The chat compares weekdays with weekends per day (sums) or per month (ratios), and refuses an answer whose numbers had no lookup | pipeline-monitor | live 2026-12-12 |

## Timer jobs (2026-12-13)

| # | Step | Repo | State |
|---|---|---|---|
| 16 | Timer-driven jobs: optional `timer` key per pipeline; health checks the timer (active, enabled) and fails only a `failed` service, not one that is inactive between runs. First users: tv-daily, radar-transform (`docs/timer-jobs-handoff.md`) | pipeline-monitor | done (deployed 2026-12-13; both rows ok) |
