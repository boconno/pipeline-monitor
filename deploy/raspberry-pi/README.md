# Raspberry Pi setup

Installs the `pipelines` and `pipeline-summaries` commands and the two logins the Mac
app uses: `monitor` (statuses) and `monitor-data` (data summaries). Nothing here
opens a port, changes `sshd_config` or `ufw`, or touches a pipeline's service, data or
user. `<user>@<pi>.local` is your normal login.

## What it creates

| Thing | Owner, mode | Purpose |
|---|---|---|
| `/opt/pipeline-monitor/lib/` | root, 0755 | the code (stdlib Python, run by `/usr/bin/python3 -I`) |
| `/usr/local/bin/pipelines` | root, 0755 | the command |
| `/etc/pipeline-monitor/pipelines.toml` | root, 0644 | which pipelines to watch (no secrets) |
| `/var/lib/pipeline-status/<name>/` | pipeline user : `pipeline-status`, 2750 | where each pipeline writes `status.json` |
| `monitor` user | no password, shell `/bin/sh` | reads status files; in group `pipeline-status` |
| `/var/lib/pipeline-monitor/.ssh/authorized_keys` | root : monitor, 0640 | one key, locked to `pipelines --json` |
| `/usr/local/bin/pipeline-summaries` | root, 0755 | prints the validated data summaries |
| `/var/lib/pipeline-summary/<name>/` | pipeline user : `pipeline-summary`, 2750 | where each pipeline writes `summary.json` (docs/summary-contract.md) |
| `monitor-data` user | no password, shell `/bin/sh` | reads summaries; in group `pipeline-summary` only |
| `/var/lib/pipeline-monitor-data/.ssh/authorized_keys` | root : monitor-data, 0640 | one key, locked to `pipeline-summaries --json` |

The key line is `restrict,command="/usr/local/bin/pipelines --json" ssh-ed25519 …`:
whatever the client asks for, sshd runs only that command, with no terminal and no
forwarding of any kind. The `monitor-data` key line is the same with
`pipeline-summaries --json`.

The two logins are kept apart on purpose: `monitor` can't read summaries (it isn't in
`pipeline-summary`), and `monitor-data` can't read statuses or anything else. A leaked
status key shows run times and counts; a leaked data key shows chart totals, never
records.

## 1. Make the monitor key (Mac)

A separate key just for the app. It has no passphrase so the app can connect on its own;
that's acceptable because the Pi only lets it read pipeline statuses.

```sh
ssh-keygen -t ed25519 -N "" -C pipeline-monitor -f ~/.ssh/pipeline_monitor_ed25519
```

## 2. Copy the code and the public key (Mac)

Commit first, then:

```sh
cd ~/projects/pipeline-monitor
git bundle create /tmp/pipeline-monitor.bundle main
scp /tmp/pipeline-monitor.bundle ~/.ssh/pipeline_monitor_ed25519.pub <user>@<pi>.local:
rm /tmp/pipeline-monitor.bundle
```

Only the `.pub` file goes to the Pi, never the private key.

## 3. Install (Pi)

```sh
git bundle list-heads ~/pipeline-monitor.bundle          # expect refs/heads/main
git clone -q -b main ~/pipeline-monitor.bundle ~/pipeline-monitor-src   # -b: the bundle has no HEAD
sudo ~/pipeline-monitor-src/deploy/raspberry-pi/setup.sh --key ~/pipeline_monitor_ed25519.pub
rm -rf ~/pipeline-monitor-src ~/pipeline-monitor.bundle ~/pipeline_monitor_ed25519.pub
```

*Safe to paste:* all of setup.sh's output. It ends with the `pipelines` table: names,
statuses, times and counts. Until a pipeline writes its status file (step 4 of the plan)
it shows `unknown` with "no status file yet". That's expected.

If it prints a NOTE about `AllowUsers`, stop there: the `monitor` user would need adding
to the SSH config, and that's a decision to make first.

## 4. Check (Pi)

```sh
sudo -u monitor pipelines        # status files are readable by the monitor's group only
id monitor
sudo ls -la /var/lib/pipeline-monitor/.ssh
sudo cut -c1-60 /var/lib/pipeline-monitor/.ssh/authorized_keys
sudo ufw status
```

*Safe to paste:* all of it. Expect `monitor` in group `pipeline-status`; `.ssh` owned by
root; the key line starting `restrict,command="/usr/local/bin/pipelines --json"`; `ufw`
unchanged.

## 5. Test the locked key (Mac)

```sh
ssh -i ~/.ssh/pipeline_monitor_ed25519 -o IdentitiesOnly=yes monitor@<pi>.local | head -c 80; echo
ssh -i ~/.ssh/pipeline_monitor_ed25519 -o IdentitiesOnly=yes monitor@<pi>.local 'id; ls /'
ssh -i ~/.ssh/pipeline_monitor_ed25519 -o IdentitiesOnly=yes -t monitor@<pi>.local
```

All three should print the same JSON report (the first one cut short) instead of a shell,
`id` output or a file listing. *Safe to paste:* the first 80 characters.

## Adding the data key (once, for the data charts)

Skip this if `setup.sh` was already run with `--data-key`.

**Mac:** a second key, only for summaries:

```sh
ssh-keygen -t ed25519 -N "" -C pipeline-monitor-data -f ~/.ssh/pipeline_monitor_data_ed25519
```

Then make and copy a bundle as in step 2, sending `~/.ssh/pipeline_monitor_data_ed25519.pub`
instead of the monitor key, and install as in step 3 with
`sudo ~/pipeline-monitor-src/deploy/raspberry-pi/setup.sh --data-key ~/pipeline_monitor_data_ed25519.pub`
(the monitor key and config stay as they are). Remove the copied `.pub`, bundle and clone
afterwards as in step 3.

**Pi, check** (safe to paste, all of it):

```sh
id monitor
id monitor-data
sudo -u monitor-data pipeline-summaries
sudo -u monitor ls /var/lib/pipeline-summary/amex >/dev/null 2>&1 && echo READABLE || echo blocked
sudo ls -la /var/lib/pipeline-monitor-data/.ssh
sudo cut -c1-70 /var/lib/pipeline-monitor-data/.ssh/authorized_keys
```

Expect `monitor` without `pipeline-summary`; `monitor-data` in `monitor-data` and
`pipeline-summary` only; the table saying `missing` for each pipeline until its summary
writer ships; `blocked` for the `monitor` check (`READABLE` means the separation is broken: stop there); `.ssh` owned
by root; and the key line starting `restrict,command="/usr/local/bin/pipeline-summaries --json"`.

**Mac, test the locked key:**

```sh
ssh -i ~/.ssh/pipeline_monitor_data_ed25519 -o IdentitiesOnly=yes monitor-data@<pi>.local 'id; ls /' | head -c 60; echo
```

It should print the start of the JSON (`{"report_version":1,...`) instead of `id` output or
a file listing. *Safe to paste:* those 60 characters, as long as no pipeline writes a
summary yet. Once one does, the JSON holds real totals: don't paste it.

To cut off the data key at once: `sudo rm /var/lib/pipeline-monitor-data/.ssh/authorized_keys`.

## Updating

Repeat steps 2 and 3 without the key: `sudo .../setup.sh` keeps the existing key and
config. To change which pipelines are watched: `sudo -e /etc/pipeline-monitor/pipelines.toml`,
then rerun `setup.sh` so new pipelines get their status folders.

A job started by a systemd timer needs `timer = "<job>.timer"` in its entry (see
`pipelines.toml.example`); without it the row shows fail ("daemon inactive") between runs.
Restart the Mac app (or update it) before adding a `timer` key: older app versions reject
reports that carry one.

## Removing access

To cut the Mac app off at once: `sudo rm /var/lib/pipeline-monitor/.ssh/authorized_keys`.
