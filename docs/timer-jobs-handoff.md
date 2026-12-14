# Handoff: support timer-driven pipelines (from tv-watch-log, 2026-12-12)

Written from a tv-watch-log session. **Done 2026-12-13 (plan step 16):** pipelines.toml
takes an optional `timer = "<job>.timer"`, and health then follows the suggestion below.
Affected entries on the Pi: `tv-daily` (`tv-daily.timer`) and `radar-transform`
(`radar-transform.timer`).

## Problem

`health.py` reports **fail** whenever a pipeline's unit isn't `active/running`
("daemon inactive"), and **warn** when the unit isn't enabled at boot. That fits always-on
daemons (amex, radar, whoop, insights, tv-collector) but not a job started by a systemd
timer: `tv-daily.service` is `Type=oneshot`, started by `tv-daily.timer` at 04:30. It is
inactive almost all day and is never enabled itself (the timer is), so its row shows
fail even when every run succeeds.

The `pipeline-monitor-onboarding` skill already says "for a timer-based job, its
`.service`; health then comes from the status file, since the unit is usually inactive",
but the code doesn't do that yet. `unit` must end in `.service` (`UNIT_RE`), so the entry
can't point at the timer instead.

Seen on the Pi after adding `tv-daily` (`unit = "tv-daily.service"`, `user = "tvwatch"`):

```
tv-daily      fail    dead          -                  -         -          -
  - daemon inactive
```

## Suggested change (to decide in pipeline-monitor)

- An optional `timer = "tv-daily.timer"` key in `pipelines.toml` (or `kind = "timer"`).
- For such entries: the daemon check looks at the **timer** (active and enabled), not
  the service; the service being `inactive` (or `activating` while it runs) is normal,
  and `failed` stays a fail. Health otherwise comes from the status file, as today
  (last run, interval + 2 h staleness, dbt, auth).
- Contract and stdlib-only rules unchanged (`collect.py`, `health.py` run on the Pi's
  system Python).
- Then update the onboarding skill's wording to match, and tell tv-watch-log to add
  `timer = "tv-daily.timer"` to its entry (its deploy README step 4).

Until then `tv-daily` shows fail on the dashboard between runs; read its LAST RUN column
instead.
