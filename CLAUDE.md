# CLAUDE.md

Guidance for Claude Code in this repository.

## Project

One place to check on every data pipeline on the Raspberry Pi. Pipelines write a small
status file after each run (`docs/status-contract.md`); a stdlib-only `pipelines` command
on the Pi combines them with systemd and host state; a Mac app pulls that over a
restricted SSH key and shows a summary and per-pipeline details. Plan and progress:
`docs/plan.md`. Python with uv (`uv add`, `uv run`; never `pip install`).

## Commands

- Tests: `uv run pytest` · lint: `uv run ruff check . && uv run ruff format --check .`
- Secrets scan before commit: `uv run pre-commit run --all-files`
- Changes to `view.py` or `app.py`: also `PIPELINE_MONITOR_GUI=1 uv run pytest tests/test_gui.py`
  (a hidden real window; the static HTML tests can't see the pywebview bridge)

## Design rules

- `contract.py`, `health.py`, `report.py`, `collect.py` and `summary.py` run on the Pi's
  system Python: **stdlib only, Python 3.11 syntax.** `tests/test_stdlib_only.py` enforces it.
- The monitor reads status files, summary files, systemd and `/proc` only. It never reads
  a pipeline's data, database, logs or secrets folders.
- **Data summaries** (`docs/summary-contract.md`) are totals for charts, never records,
  and live on the Pi. The Mac app keeps them in memory only: never cache, save or log
  them, and never put them in the status cache.
- Two logins, kept apart: `monitor` reads statuses (group `pipeline-status`),
  `monitor-data` reads summaries (group `pipeline-summary`). Neither joins the other's group.
- Dashboards read the insights metrics API through `ssh -W` as `metrics-tunnel` (a login
  owned by the insights repo, its key limited to forwarding to 127.0.0.1:8765). Their
  answers follow the summaries' rule: memory only, never cached, saved or logged.
- The chat's model runs on this Mac's loopback only. Its tools are the API's list and
  query, nothing else: no SQL, no rows, no files. Numbers it quotes are computed in code.
  Questions and answers are memory only, and logs name errors, never questions or values.
- The contract is strict: unknown keys rejected, text fields are identifiers only. Don't
  loosen it to fit a pipeline; fix the pipeline's writer.
- Error messages name fields, never values from a file.
- The Mac app validates everything from the Pi with `contract.py` and escapes all text.

## Security

- Raspberry Pi: follow `~/.claude/CLAUDE.md` and the `pi-security` skill. The user runs
  every command on the Pi; give exact commands and say which output is safe to paste.
- Never touch whoop-pipeline's files, user or services from this repo. Its entry in the
  monitor config is added during whoop-pipeline's own step.
- No new ports, nothing bound beyond 127.0.0.1. The `monitor` and `monitor-data` keys are
  each locked to one command with `restrict`; never widen either.
- Develop and test against synthetic fixtures in `tests/fixtures/` only. Real status data
  fetched from the Pi stays out of git and out of this session.
- No user names, hostnames, IPs or emails in committed files: use `<user>@<pi>.local`.
