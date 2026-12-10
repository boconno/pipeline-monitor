# Summary file contract (schema version 1)

Besides its status file, a pipeline may publish a few **totals for charts**: daily spend
per category, activity per hour, and so on. The data stays on the Pi. The Mac app fetches
the summaries over a second locked key and draws them **in memory only**: no cache, no
files, no logs on the Mac. Validation lives in `src/pipeline_monitor/summary.py`.

## Where

```
/var/lib/pipeline-summary/           root:root                 0755
└── <name>/                          <pipeline user>:pipeline-summary  2750 (setgid)
    └── summary.json                 <pipeline user>:pipeline-summary  0640
```

- A separate tree and group from the status files. The `monitor` login (statuses) is not
  in `pipeline-summary`; the `monitor-data` login (summaries) is in nothing else.
- Each pipeline writes only its own folder: add it to the service's `ReadWritePaths=`.
- Same writing rules as the status file: `os.fchmod(fd, 0o640)` (the services run with
  `UMask=0077`), write `summary.json.tmp`, `fsync`, then `os.replace`.
- Write it after each successful run, from the pipeline's own marts.

## What may go in it

**Totals only, never records.** Sums, counts, averages or shares per time bucket and
category. Never a single transaction, merchant name, description, account, ID, token, or
free text. A key is a **category from a fixed list the pipeline owns** (`groceries`,
`coffee`), never a merchant or a person, even when one would fit the identifier pattern.

```json
{
  "schema_version": 1,
  "pipeline": "amex",
  "updated_at": "2026-12-09T18:02:11+00:00",
  "series": [
    {
      "name": "daily_spend_by_category",
      "grain": "day",
      "unit": "usd",
      "points": [
        ["2026-12-07", "groceries", 41.5],
        ["2026-12-07", "coffee", 6.0]
      ]
    }
  ]
}
```

| Field | Rules |
|---|---|
| `schema_version` | `1` |
| `pipeline` | lowercase name, matches the folder name |
| `updated_at` | ISO 8601 **with** a UTC offset |
| `series` | at most 8, unique names |
| `series[].name` | lowercase identifier (`a-z`, `0-9`, `_`), at most 48 characters |
| `series[].grain` | `hour`, `day`, `week` or `month` |
| `series[].unit` | `usd`, `count`, `minutes`, `hours` or `percent` |
| `series[].points` | at most 5,000 `[time, key, value]` triples, no repeated (time, key) |
| time | `hour`: a timestamp with offset. `day`: `YYYY-MM-DD`. `week`: the Monday. `month`: the 1st |
| key | a category identifier (lowercase, at most 40 characters), or `null` for a single line; at most 50 distinct per series |
| value | a finite number, at most 10⁹ either way |

Unknown keys anywhere are rejected. The file is at most 1 MiB.

## `pipeline-summaries`

```
pipeline-summaries           a table of names, point counts and date ranges (no values)
pipeline-summaries --json    the validated summaries, re-serialized (what the Mac reads)
```

`--json` prints what the validator produced, not the file itself, so nothing outside the
contract can pass through. The table is safe to paste; the JSON is not.

## Changing the contract

Same as the status contract: optional fields can be added once the app ships first;
anything else is a new `schema_version`.
