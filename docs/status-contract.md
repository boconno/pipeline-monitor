# Status file contract (schema version 1)

Every pipeline on the Pi writes one small JSON file after each run. The monitor reads these
files and nothing else from the pipeline: it never opens a pipeline's data, database, logs
or secrets. Validation lives in `src/pipeline_monitor/contract.py`.

## Where

```
/var/lib/pipeline-status/            root:root               0755
└── <name>/                          <pipeline user>:pipeline-status  2750 (setgid)
    └── status.json                  <pipeline user>:pipeline-status  0640
```

- Each pipeline writes only its own folder. Add it to the service's `ReadWritePaths=`.
- The folder is setgid, so new files get the `pipeline-status` group. The services run with
  `UMask=0077`, so the writer must set the mode itself (`os.fchmod(fd, 0o640)`).
- Write atomically: write `status.json.tmp` in the same folder, `fsync`, then
  `os.replace` it onto `status.json`.

## What may go in it

Names, counts, times and statuses. **Never** amounts, merchants, descriptions, health
values, dates of personal events, IDs, tokens or free-text error messages. The validator
enforces this: unknown keys are rejected, and every text field must be an identifier (no
spaces), so an error message or a value has nowhere to go.

```json
{
  "schema_version": 1,
  "pipeline": "amex",
  "updated_at": "2026-12-04T18:02:11+00:00",
  "expected_interval_hours": 24,
  "auth": { "ok": true, "checked_at": "2026-12-04T18:00:03+00:00", "error_code": null },
  "runs": [
    {
      "started_at": "2026-12-04T18:00:00+00:00",
      "finished_at": "2026-12-04T18:02:10+00:00",
      "status": "success",
      "trigger": "schedule",
      "failed_step": null,
      "error_type": null,
      "rows_synced": 4,
      "dbt": { "pass": 48, "warn": 0, "error": 0, "skip": 0, "failed_tests": [] }
    }
  ]
}
```

| Field | Rules |
|---|---|
| `schema_version` | `1` |
| `pipeline` | lowercase name, matches the folder name |
| `updated_at` | when the file was written; ISO 8601 **with** a UTC offset |
| `expected_interval_hours` | how often it should succeed (24 for daily); stale after this + 2 h |
| `auth` | optional. `ok`, `checked_at`, and `error_code` (an API code such as `ITEM_LOGIN_REQUIRED`, never a message) |
| `runs` | newest first, at most 30. Drop the oldest when adding a run |
| `runs[].status` | `success`, `failure`, `canceled`, or `running` (`finished_at` is null only while running) |
| `runs[].trigger` | `schedule`, `manual`, `retry`, or `unknown` |
| `runs[].failed_step` | the step (Dagster asset or op name) that failed |
| `runs[].error_type` | the exception's class name, e.g. `PlaidAuthError` |
| `runs[].rows_synced` | how many records the run fetched (a count only) |
| `runs[].dbt` | test result counts, plus the names of failing or warning tests |

## Health rules

`src/pipeline_monitor/health.py`, shared by the Pi command and the Mac app:

| Level | When |
|---|---|
| **fail** | daemon not running; last run failed; no success within the interval + 2 h; dbt errors; auth failing; status file invalid |
| **warn** | daemon not enabled at boot; last run canceled; dbt warnings |
| **unknown** | no status file yet; no runs yet |
| **ok** | none of the above |

The Pi itself gets a warning for low memory or disk (under 10% free) or a temperature
of 75 °C or more.

## Changing the contract

Add optional fields without bumping the version; the monitor must ship first, since it
rejects unknown keys. Anything else is a new `schema_version`, supported side by side
until every pipeline has moved.
