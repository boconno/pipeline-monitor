# Raspberry Pi setup

Installs the `pipelines` command and the `monitor` login the Mac app uses. Nothing here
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

The key line is `restrict,command="/usr/local/bin/pipelines --json" ssh-ed25519 …`:
whatever the client asks for, sshd runs only that command, with no terminal and no
forwarding of any kind.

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

## Updating

Repeat steps 2 and 3 without the key: `sudo .../setup.sh` keeps the existing key and
config. To change which pipelines are watched: `sudo -e /etc/pipeline-monitor/pipelines.toml`,
then rerun `setup.sh` so new pipelines get their status folders.

## Removing access

To cut the Mac app off at once: `sudo rm /var/lib/pipeline-monitor/.ssh/authorized_keys`.
