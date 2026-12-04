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

## On the Pi

`pipelines` prints a table; `pipelines --json` prints the validated status for the Mac
app. Setup: [`deploy/raspberry-pi/README.md`](deploy/raspberry-pi/README.md).
