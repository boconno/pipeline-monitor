# pipeline-monitor

One place to check on every data pipeline running on the Raspberry Pi: a summary of all
of them, and details for each (run history, failed steps, dbt tests, freshness, auth,
memory and CPU), without SSHing in and without opening any ports.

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

## On the Pi

`sudo -u monitor pipelines` prints a table (status files are readable by the monitor's
group only); `pipelines --json` prints the validated status for the Mac
app. Setup: [`deploy/raspberry-pi/README.md`](deploy/raspberry-pi/README.md).
