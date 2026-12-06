#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: ${0##*/} {node1|node2|node3|kubernetes}"
  echo "Run one upgrade at a time. Upgrade all Talos nodes before Kubernetes."
}

if [[ $# -eq 1 && ( $1 == -h || $1 == --help ) ]]; then
  usage
  exit 0
fi

if [[ $# -ne 1 ]]; then
  usage >&2
  exit 2
fi

case "$1" in
  node1|node2|node3|kubernetes) ;;
  *)
    usage >&2
    exit 2
    ;;
esac

target="$1"
job="upgrade-${target}-manual-$(date +%s)"
kube=(kubectl --context talos-homelab --namespace talos-maintenance)
query=("${kube[@]}" --request-timeout=10s)
nodes=(node1 node2 node3)

check_nodes() {
  local statuses name ready unschedulable
  statuses=$("${query[@]}" get nodes "${nodes[@]}" -o \
    'jsonpath={range .items[*]}{.metadata.name}{"\t"}{.status.conditions[?(@.type=="Ready")].status}{"\t"}{.spec.unschedulable}{"\n"}{end}') || return
  while IFS=$'\t' read -r name ready unschedulable; do
    if [[ $ready != True || $unschedulable == true ]]; then
      printf 'Node %s must be Ready and schedulable.\n' "$name" >&2
      return 1
    fi
  done <<< "$statuses"
}

# Job status may not have an active count yet when its pod is waiting to start.
jobs=$("${query[@]}" get jobs -o \
  'jsonpath={range .items[*]}{.metadata.name}{"\t"}{.status.conditions[?(@.status=="True")].type}{"\n"}{end}')
while IFS=$'\t' read -r name conditions; do
  if [[ $name == upgrade-* && " $conditions " != *" Complete "* && " $conditions " != *" Failed "* ]]; then
    printf 'Upgrade job %s is still running or waiting.\n' "$name" >&2
    exit 1
  fi
done <<< "$jobs"

check_nodes

# The shared maintenance lock in the job also protects against concurrent starts.
printf 'Submitting job %s. Interrupting this script does not cancel the job.\n' "$job"
"${query[@]}" create job "$job" --from="cronjob/upgrade-$target"

log_pid=
stop_logs() {
  if [[ -n $log_pid ]]; then
    kill "$log_pid" 2>/dev/null || true
    wait "$log_pid" 2>/dev/null || true
    log_pid=
  fi
}
trap stop_logs EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${kube[@]}" logs -f "job/$job" --pod-running-timeout=5m &
log_pid=$!

# The maintenance chart allows 54 minutes for the Job.
deadline=$((SECONDS + 3600))
while (( SECONDS < deadline )); do
  if status=$("${query[@]}" get job "$job" --ignore-not-found -o \
    'jsonpath={.metadata.name}{" "}{.status.conditions[?(@.status=="True")].type}'); then
    if [[ -z $status ]]; then
      printf 'Job %s disappeared. Check the maintenance namespace before retrying.\n' "$job" >&2
      exit 1
    fi
    conditions=${status#* }
    case " $conditions " in
      *" Complete "*)
        stop_logs
        printf 'Job %s completed.\n' "$job"
        "${query[@]}" get nodes "${nodes[@]}" -o wide
        check_nodes
        exit 0
        ;;
      *" Failed "*)
        stop_logs
        "${query[@]}" logs "job/$job" --tail=50 >&2 || true
        "${query[@]}" describe job "$job" >&2 || true
        printf 'Job %s failed. Check the output before starting another upgrade.\n' "$job" >&2
        exit 1
        ;;
    esac
  fi
  sleep 5
done

printf 'Timed out waiting for job %s. Check its status before retrying.\n' "$job" >&2
exit 1
