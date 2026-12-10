#!/bin/sh
set -eu

ready_file=/run/nymvpn/ready
initialized_file=/run/nymvpn/initialized
access_code_file=${NYMVPN_ACCESS_CODE_FILE:-/run/secrets/nymvpn/access-code}
pod_cidr=${NYMVPN_POD_CIDR:-}
state_dir=${NYMVPN_STATE_DIR:-/var/lib/nym-vpnd/mainnet}
daemon_log=${NYMVPN_DAEMON_LOG:-/var/log/nym-vpnd/nym-vpnd.log}

is_connected() {
  printf '%s\n' "$1" | grep -Eqi '^State:[[:space:]]+Connected([[:space:]]|$)'
}

should_reconnect() {
  printf '%s\n' "$1" | grep -Eqi '^State:[[:space:]]+(Disconnected|Error)([[:space:]:]|$)'
}

rotation_due() {
  [ "$1" -ge 60 ]
}

next_gateway_from_list() {
  current=$1
  printf '%s\n' "$2" | awk -v current="$current" '
    length($1) >= 40 {
      if (first == "") first = $1
      if (found) { print $1; printed = 1; exit }
      if ($1 == current) found = 1
    }
    END { if (!printed && first != "") print first }
  '
}

sqlite_is_healthy() {
  db=$1
  [ -f "$db" ] || return 0
  result=$(sqlite3 -init /dev/null -batch -noheader -list "$db" 'PRAGMA integrity_check;' 2>/dev/null || true)
  [ "$result" = ok ]
}

quarantine_corrupted_dbs() {
  dir=${1:-$state_dir}
  [ -d "$dir" ] || return 0
  quarantine_dir=
  for name in credentials_database.db pending_credential_requests.db wireguard_keys.db stats.db; do
    db="$dir/$name"
    [ -f "$db" ] || continue
    if ! sqlite_is_healthy "$db"; then
      if [ -z "$quarantine_dir" ]; then
        quarantine_dir="$dir/quarantine-$(date -u +%Y%m%dT%H%M%SZ)"
        mkdir -p "$quarantine_dir"
      fi
      printf '%s\n' "quarantining malformed NymVPN database: $name -> $quarantine_dir" >&2
      mv -f "$db" "$quarantine_dir/"
      [ ! -e "${db}-wal" ] || mv -f "${db}-wal" "$quarantine_dir/"
      [ ! -e "${db}-shm" ] || mv -f "${db}-shm" "$quarantine_dir/"
    fi
  done
  old_dirs=$(ls -1dt "$dir"/quarantine-* 2>/dev/null | awk 'NR > 3' || true)
  if [ -n "$old_dirs" ]; then
    printf '%s\n' "$old_dirs" | while IFS= read -r old_dir; do
      [ -n "$old_dir" ] && rm -rf "$old_dir"
    done
  fi
}

daemon_has_db_corruption() {
  [ -f "$daemon_log" ] && grep -Fq 'database disk image is malformed' "$daemon_log"
}

if [ "${1:-}" = self-test ]; then
  is_connected 'State: Connected'
  ! is_connected 'State: Disconnected'
  ! is_connected 'State: Connecting wg, resolving api addresses, try #0'
  should_reconnect 'State: Error: unavailable'
  should_reconnect 'State: Disconnected'
  ! should_reconnect 'State: Connecting wg, awaiting account readiness, try #0'
  rotation_due 60
  ! rotation_due 59

  gw1='1111111111111111111111111111111111111111111'
  gw2='2222222222222222222222222222222222222222222'
  gw3='3333333333333333333333333333333333333333333'
  gw_list=$(printf '%s\n%s\n%s\n' "$gw1" "$gw2" "$gw3")
  [ "$(next_gateway_from_list '' "$gw_list")" = "$gw1" ]
  [ "$(next_gateway_from_list "$gw1" "$gw_list")" = "$gw2" ]
  [ "$(next_gateway_from_list "$gw2" "$gw_list")" = "$gw3" ]
  [ "$(next_gateway_from_list "$gw3" "$gw_list")" = "$gw1" ]

  test_dir=$(mktemp -d)
  trap 'rm -rf "$test_dir"' EXIT
  printf 'identity\n' > "$test_dir/mnemonic.json"
  sqlite3 -init /dev/null "$test_dir/wireguard_keys.db" 'CREATE TABLE t(id INTEGER);'
  printf 'corrupt-sqlite-bytes' > "$test_dir/credentials_database.db"
  printf 'stale-wal' > "$test_dir/credentials_database.db-wal"
  quarantine_corrupted_dbs "$test_dir"
  test -f "$test_dir/mnemonic.json"
  test -f "$test_dir/wireguard_keys.db"
  test ! -e "$test_dir/credentials_database.db"
  test ! -e "$test_dir/credentials_database.db-wal"
  ls -d "$test_dir"/quarantine-*/credentials_database.db >/dev/null
  exit
fi

if [ "${1:-}" = startup ]; then
  test -f "$initialized_file"
  nym-vpnc info >/dev/null
  exit
fi

default_route=$(ip -4 route show default | head -n 1)
lan_gateway=$(printf '%s\n' "$default_route" | awk '{ for (i = 1; i <= NF; i++) if ($i == "via") print $(i + 1) }')
lan_interface=$(printf '%s\n' "$default_route" | awk '{ for (i = 1; i <= NF; i++) if ($i == "dev") print $(i + 1) }')
test -n "$lan_gateway"
test -n "$lan_interface"

ensure_pod_route() {
  [ -z "$pod_cidr" ] || ip -4 route replace "$pod_cidr" via "$lan_gateway" dev "$lan_interface"
}

if [ "${1:-}" = check ]; then
  test -f "$ready_file"
  nym-vpnc status 2>/dev/null | grep -qi connected
  [ -z "$pod_cidr" ] || ip -4 route show "$pod_cidr" | grep -q "dev $lan_interface"
  exit
fi

mkdir -p /run/nymvpn
rm -f "$initialized_file" "$ready_file" "$daemon_log"

quarantine_corrupted_dbs "$state_dir"

# The RPC socket is private to this container; Kubernetes shares the network
# namespace with the application, not this filesystem.
if [ "${NYMVPN_DAEMON_VERBOSE:-0}" = 1 ]; then
  nym-vpnd -v run-as-service --disable-client-verification &
else
  nym-vpnd run-as-service --disable-client-verification &
fi
daemon_pid=$!
connect_pid=

start_connect() {
  (nym-vpnc connect || true) &
  connect_pid=$!
}

stop_connect() {
  if [ -n "$connect_pid" ] && kill -0 "$connect_pid" 2>/dev/null; then
    kill "$connect_pid" 2>/dev/null || true
    wait "$connect_pid" 2>/dev/null || true
  fi
  connect_pid=
}

cleanup() {
  rm -f "$initialized_file" "$ready_file"
  stop_connect
  kill "$daemon_pid" 2>/dev/null || true
  wait "$daemon_pid" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

until nym-vpnc info >/dev/null 2>&1; do
  kill -0 "$daemon_pid"
  sleep 1
done

if [ ! -s "$state_dir/access_code.json" ] \
  && [ ! -s "$state_dir/mnemonic.json" ]; then
  test -s "$access_code_file"
  nym-vpnc account set "$(cat "$access_code_file")"
fi

nym-vpnc tunnel set --two-hop on
nym-vpnc tunnel set --ipv6 off
entry_country=${NYMVPN_ENTRY_COUNTRY:-FR}
exit_country=${NYMVPN_EXIT_COUNTRY:-CH}
nym-vpnc gateway set --entry-country "$entry_country"
nym-vpnc lan set allow

exit_gateway_id=
select_exit_gateway() {
  gateway_ids=$(nym-vpnc gateway list-filtered wg \
    --country "$exit_country" --min-score medium --table-style blank 2>/dev/null \
    | awk 'length($1) >= 40 { print $1 }' || true)
  next_gateway_id=$(next_gateway_from_list "$exit_gateway_id" "$gateway_ids")
  if [ -n "$next_gateway_id" ]; then
    nym-vpnc gateway set --exit-id "$next_gateway_id"
    exit_gateway_id=$next_gateway_id
    return 0
  fi
  nym-vpnc gateway set --exit-country "$exit_country"
  exit_gateway_id=
}

rotate_gateway() {
  reason=$1
  printf '%s\n' "rotating NymVPN exit gateway in $exit_country ($reason)" >&2
  stop_connect
  timeout 10 nym-vpnc disconnect 2>/dev/null || true
  select_exit_gateway || true
  printf '%s\n' "selected NymVPN exit gateway: ${exit_gateway_id:-country-random}" >&2
  start_connect
  attempt_started=$(date +%s)
}

select_exit_gateway
start_connect
ensure_pod_route
touch "$initialized_file"
attempt_started=$(date +%s)

while kill -0 "$daemon_pid" 2>/dev/null; do
  now=$(date +%s)
  status=$(nym-vpnc status 2>/dev/null || true)
  if is_connected "$status"; then
    ensure_pod_route
    touch "$ready_file"
    attempt_started=$now
  else
    rm -f "$ready_file"
    ensure_pod_route
    if daemon_has_db_corruption; then
      printf '%s\n' "detected malformed NymVPN database in daemon log; restarting to recover" >&2
      exit 1
    elif should_reconnect "$status"; then
      rotate_gateway "state"
    elif rotation_due "$((now - attempt_started))"; then
      rotate_gateway "timeout"
    fi
  fi
  sleep 10
done

wait "$daemon_pid"
