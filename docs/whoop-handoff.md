# Handoff: add the status file to whoop-pipeline

For a Claude Code session started **in `~/projects/whoop-pipeline`**. That project's own
rules and `CLAUDE.md` apply; nothing here overrides them. This session (pipeline-monitor)
deliberately didn't read or change any whoop-pipeline file.

## Goal

After every daily run, whoop-pipeline writes `/var/lib/pipeline-status/whoop/status.json`
in the contract described in `~/projects/pipeline-monitor/docs/status-contract.md`, so
the pipeline-monitor dashboard can show it.

## Reference implementation

amex-pipeline did the same on branch `pipeline-monitor-status`:

- `src/amex_pipeline/orchestration/status.py`: three run-status sensors (success, failure,
  canceled; `DefaultSensorStatus.RUNNING`, 120 s interval) that build the run's entry from
  Dagster's records, merge it with the last 30 runs and write atomically at 0640. It only
  writes when `AMEX_STATUS_DIR` is set, and a write error is logged by type and never
  fails the pipeline.
- `tests/test_status.py`, including `test_pipeline_monitor_accepts_the_file`, which runs
  pipeline-monitor's real validator when the repo sits next to it.
- `safe_errors` puts the API error code in the Failure metadata, so auth failures can be
  told apart.
- Deploy: `<PREFIX>_STATUS_DIR=/var/lib/pipeline-status/whoop` in `settings.env`, and
  `ReadWritePaths=-/var/lib/pipeline-status/whoop` (note the `-`) in both units.

## What differs for whoop

- `pipeline`: `"whoop"`. `expected_interval_hours`: 24.
- `rows_synced`: the count of records fetched in that run (counts only).
- `auth`: ok after a successful WHOOP API call; failing (with the OAuth error code, e.g.
  `invalid_grant`) only for errors that need the user to re-authorize. Never the token.
- Health data is more sensitive than card data: keep the same rule. Identifiers, counts,
  times and statuses only, and drop anything that isn't an identifier.

## Monitor config (on the Pi, during whoop's deploy)

Add to `/etc/pipeline-monitor/pipelines.toml` with `sudo -e`, then rerun pipeline-monitor's
`setup.sh` so the folder is created with the `whoop` user as owner:

```toml
[[pipeline]]
name = "whoop"
unit = "whoop-dagster-daemon.service"
user = "whoop"
```

Order: monitor config and `setup.sh` first, then whoop's own update (it restarts the
daemon, which makes the folder writable inside the sandbox). Remember the Pi's 09:00
America/New_York whoop run: deploy well away from it.
