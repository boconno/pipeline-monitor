#!/usr/bin/env bash
# Install or update pipeline-monitor on the Pi. Safe to run again.
#
#   sudo ./deploy/raspberry-pi/setup.sh [--key <monitor public key>] [--data-key <monitor-data public key>]
#
# Run from a fresh clone of the repo. It:
#   - installs the code to /opt/pipeline-monitor/lib (root-owned), /usr/local/bin/pipelines
#     and /usr/local/bin/pipeline-summaries
#   - creates /etc/pipeline-monitor/pipelines.toml from the example if it doesn't exist
#   - creates the pipeline-status group and /var/lib/pipeline-status/<name>/ per pipeline
#   - creates the pipeline-summary group and /var/lib/pipeline-summary/<name>/ per pipeline
#   - creates the `monitor` user: no password, and (with --key) an SSH key that can run
#     only `pipelines --json`. Its .ssh folder is root-owned, so it can't add keys.
#   - creates the `monitor-data` user the same way, in pipeline-summary only, with (with
#     --data-key) a key that can run only `pipeline-summaries --json`.
#
# It does not change sshd_config, ufw, or any pipeline's service, data or user.
set -euo pipefail

LIB=/opt/pipeline-monitor/lib
BIN=/usr/local/bin/pipelines
CONF_DIR=/etc/pipeline-monitor
CONF="$CONF_DIR/pipelines.toml"
STATUS_GROUP=pipeline-status
MONITOR=monitor
MONITOR_HOME=/var/lib/pipeline-monitor
FORCED_COMMAND="$BIN --json"
SUMMARY_BIN=/usr/local/bin/pipeline-summaries
SUMMARY_ROOT=/var/lib/pipeline-summary
SUMMARY_GROUP=pipeline-summary
DATA_USER=monitor-data
DATA_HOME=/var/lib/pipeline-monitor-data
DATA_FORCED_COMMAND="$SUMMARY_BIN --json"
PI_MODULES=(__init__.py contract.py health.py report.py collect.py summary.py)

say() { printf '==> %s\n' "$*"; }
die() { printf 'setup.sh: %s\n' "$*" >&2; exit 1; }

KEY_FILE=""
DATA_KEY_FILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --key) KEY_FILE="${2:-}"; shift 2 ;;
    --data-key) DATA_KEY_FILE="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ $EUID -eq 0 ]] || die "run with sudo"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ -f "$REPO/src/pipeline_monitor/collect.py" ]] || die "run from a clone of the repo"

/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || die "needs Python 3.11 or newer at /usr/bin/python3"

# --- code ------------------------------------------------------------------------------
say "Installing code to $LIB"
staging="$(mktemp -d /opt/pipeline-monitor.new.XXXXXX)"
trap 'rm -rf "$staging"' EXIT
install -d -o root -g root -m 0755 "$staging/pipeline_monitor"
for module in "${PI_MODULES[@]}"; do
  install -o root -g root -m 0644 "$REPO/src/pipeline_monitor/$module" \
    "$staging/pipeline_monitor/$module"
done
install -d -o root -g root -m 0755 /opt/pipeline-monitor
rm -rf "$LIB.old"
[[ -d "$LIB" ]] && mv "$LIB" "$LIB.old"
mv "$staging" "$LIB"
chmod 0755 "$LIB"
rm -rf "$LIB.old"
trap - EXIT
install -o root -g root -m 0755 "$REPO/deploy/raspberry-pi/pipelines" "$BIN"
install -o root -g root -m 0755 "$REPO/deploy/raspberry-pi/pipeline-summaries" "$SUMMARY_BIN"

# --- config ----------------------------------------------------------------------------
install -d -o root -g root -m 0755 "$CONF_DIR"
if [[ ! -f "$CONF" ]]; then
  say "Creating $CONF from the example"
  install -o root -g root -m 0644 "$REPO/deploy/raspberry-pi/pipelines.toml.example" "$CONF"
else
  say "Keeping existing $CONF"
fi
writers="$("$BIN" --print-writers)" || die "fix $CONF first (see the message above)"

# --- status folders --------------------------------------------------------------------
getent group "$STATUS_GROUP" >/dev/null || {
  say "Creating group $STATUS_GROUP"
  groupadd --system "$STATUS_GROUP"
}
install -d -o root -g root -m 0755 /var/lib/pipeline-status
while read -r name user; do
  [[ -n "$name" ]] || continue
  if ! id -u "$user" >/dev/null 2>&1; then
    say "Skipping $name: user $user doesn't exist yet"
    continue
  fi
  dir="/var/lib/pipeline-status/$name"
  # setgid: files created inside get the pipeline-status group.
  install -d -o "$user" -g "$STATUS_GROUP" -m 2750 "$dir"
  say "Status folder ready: $dir (owner $user)"
done <<< "$writers"

# --- summary folders (data totals; a separate group from the status files) -------------
getent group "$SUMMARY_GROUP" >/dev/null || {
  say "Creating group $SUMMARY_GROUP"
  groupadd --system "$SUMMARY_GROUP"
}
install -d -o root -g root -m 0755 "$SUMMARY_ROOT"
while read -r name user; do
  [[ -n "$name" ]] || continue
  id -u "$user" >/dev/null 2>&1 || continue  # already reported above
  dir="$SUMMARY_ROOT/$name"
  install -d -o "$user" -g "$SUMMARY_GROUP" -m 2750 "$dir"
  say "Summary folder ready: $dir (owner $user)"
done <<< "$writers"

# --- monitor user ----------------------------------------------------------------------
if ! id -u "$MONITOR" >/dev/null 2>&1; then
  say "Creating user $MONITOR"
  # A real shell is needed for sshd to run the forced command; the key below can't
  # run anything else, and there is no password to log in with.
  useradd --system --user-group --groups "$STATUS_GROUP" \
    --home-dir "$MONITOR_HOME" --no-create-home --shell /bin/sh "$MONITOR"
else
  usermod --append --groups "$STATUS_GROUP" "$MONITOR"
fi
# '*' = no password at all (as opposed to '!', a locked account, which some sshd
# setups refuse even for key logins).
usermod --password '*' "$MONITOR"
install -d -o root -g root -m 0755 "$MONITOR_HOME"
install -d -o root -g "$MONITOR" -m 0750 "$MONITOR_HOME/.ssh"

# install_key <public key file> <user> <home> <forced command> <comment>
install_key() {
  local file="$1" user="$2" home="$3" command="$4" comment="$5" key_type key_body tmp
  [[ -f "$file" ]] || die "key file not found: $file"
  [[ "$(grep -c . "$file")" -eq 1 ]] || die "key file must hold exactly one key"
  read -r key_type key_body _ < "$file"
  [[ "$key_type" == "ssh-ed25519" ]] || die "expected an ssh-ed25519 public key"
  [[ "$key_body" =~ ^[A-Za-z0-9+/]+=*$ ]] || die "that doesn't look like a public key"
  say "Installing the $user key (it can only run: $command)"
  tmp="$(mktemp)"
  printf 'restrict,command="%s" %s %s %s\n' "$command" "$key_type" "$key_body" "$comment" > "$tmp"
  install -o root -g "$user" -m 0640 "$tmp" "$home/.ssh/authorized_keys"
  rm -f "$tmp"
}

if [[ -n "$KEY_FILE" ]]; then
  install_key "$KEY_FILE" "$MONITOR" "$MONITOR_HOME" "$FORCED_COMMAND" pipeline-monitor
elif [[ ! -f "$MONITOR_HOME/.ssh/authorized_keys" ]]; then
  say "No --key given: the Mac app can't connect until you rerun with --key"
fi
# The status login must never read data summaries.
if id -nG "$MONITOR" | tr ' ' '\n' | grep -qx "$SUMMARY_GROUP"; then
  gpasswd --delete "$MONITOR" "$SUMMARY_GROUP" >/dev/null
fi

# --- monitor-data user (reads data summaries only) -------------------------------------
if ! id -u "$DATA_USER" >/dev/null 2>&1; then
  say "Creating user $DATA_USER"
  useradd --system --user-group --groups "$SUMMARY_GROUP" \
    --home-dir "$DATA_HOME" --no-create-home --shell /bin/sh "$DATA_USER"
fi
# Exactly its own group plus pipeline-summary: never pipeline-status or anything else.
usermod --groups "$SUMMARY_GROUP" "$DATA_USER"
usermod --password '*' "$DATA_USER"
install -d -o root -g root -m 0755 "$DATA_HOME"
install -d -o root -g "$DATA_USER" -m 0750 "$DATA_HOME/.ssh"
if [[ -n "$DATA_KEY_FILE" ]]; then
  install_key "$DATA_KEY_FILE" "$DATA_USER" "$DATA_HOME" "$DATA_FORCED_COMMAND" pipeline-monitor-data
elif [[ ! -f "$DATA_HOME/.ssh/authorized_keys" ]]; then
  say "No --data-key given: the app can't fetch data summaries until you rerun with --data-key"
fi

# --- checks ----------------------------------------------------------------------------
if sshd -T 2>/dev/null | grep -qiE '^(allowusers|allowgroups) '; then
  say "NOTE: sshd has AllowUsers/AllowGroups set. $MONITOR and $DATA_USER must be allowed there to"
  say "      connect; that's an SSH config change, so decide on it separately."
fi

say "Done. Output of 'pipelines' as the monitor user:"
sudo -u "$MONITOR" "$BIN" || true
say "Output of 'pipeline-summaries' as $DATA_USER (names, counts and date ranges only):"
sudo -u "$DATA_USER" "$SUMMARY_BIN" || true
