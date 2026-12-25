#!/bin/sh
# Bounded local resource measurements from an operator-created synthetic stack.
set -fu
export LC_ALL=C
fail() { printf '%s\n' 'Invalid or unavailable synthetic monitoring prerequisite.' >&2; exit 2; }

[ "$#" -eq 2 ] && [ "$1" = "--synthetic-project" ] || fail
project=$2
# A separate namespace makes accidental production sampling less likely.
# The operator must still ensure that the project contains synthetic data only.
case "$project" in
    brewstack-probe-?*) ;;
    *) fail ;;
esac
case "$project" in
    *[!a-z0-9_-]*) fail ;;
esac
[ "${#project}" -le 63 ] || fail
for cmd in docker timeout awk sleep; do command -v "$cmd" >/dev/null 2>&1 || fail; done

# Use only fixed output projections; suppress Docker diagnostic text.
find_id() {
    ids=$(timeout 8 docker ps --all --no-trunc --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$1" --format '{{.ID}}' 2>/dev/null) || return 1
    printf '%s\n' "$ids" | awk '
      NR == 1 && length($0) == 64 && $0 !~ /[^0-9a-f]/ { id=$0; next }
      { invalid=1 }
      END { if (NR != 1 || invalid || !id) exit 1; print id }'
}

sample() {
    id=$(find_id "$1") || return 1
    state=$(timeout 8 docker inspect --type container --format \
        '{{.State.Status}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' \
        "$id" 2>/dev/null) || return 1
    [ "$state" = "running $project $1" ] || return 1
    raw=$(timeout 8 docker stats --no-stream --format '{{.CPUPerc}}|{{.MemUsage}}' "$id" 2>/dev/null) || return 1
    # Report bytes, not localized units. Reject missing, multiple or malformed
    # rows and unrealistic values; no raw fields escape this parser.
    printf '%s\n' "$raw" | awk -F '|' '
      function bytes(s, n, unit, factor) {
        if (s !~ /^[0-9]+([.][0-9]+)?(B|kB|KB|MB|GB|TB|KiB|MiB|GiB|TiB)$/ || length(s)>20) return -1
        unit=s; sub(/^[0-9.]+/, "", unit)
        n=s; sub(/[A-Za-z]+$/, "", n)
        if (unit == "B") factor=1
        else if (unit == "kB" || unit == "KB") factor=1000
        else if (unit == "MB") factor=1000000
        else if (unit == "GB") factor=1000000000
        else if (unit == "TB") factor=1000000000000
        else if (unit == "KiB") factor=1024
        else if (unit == "MiB") factor=1048576
        else if (unit == "GiB") factor=1073741824
        else if (unit == "TiB") factor=1099511627776
        else return -1
        return n*factor
      }
      NR == 1 && NF == 2 && $1 ~ /^[0-9]+([.][0-9]+)?%$/ && length($1)<=12 {
        cpu=$1; sub(/%$/, "", cpu)
        if (split($2, m, " / ") != 2) { invalid=1; next }
        used=bytes(m[1]); limit=bytes(m[2])
        if (cpu+0>10000 || used<0 || limit<=0 || used>17592186044416 || limit>17592186044416) invalid=1
        next
      }
      { invalid=1 }
      END {
        if (NR != 1 || invalid || limit<=0) exit 1
        printf "%.3f\t%.0f\t%.0f\n", cpu, used, limit
      }'
}

# Fixed three rounds, no workload generated and no container mutation. A
# docker stats snapshot is only a point-in-time resource observation.
printf 'service\tround\tstatus\tcpu_percent\tmemory_bytes\tmemory_limit_bytes\n'
round=1
result=0
while [ "$round" -le 3 ]; do
    for service in brewcrm brewforecast brewforecast-worker brew-proxy; do
        if metrics=$(sample "$service"); then
            printf '%s\t%s\tobserved\t%s\n' "$service" "$round" "$metrics"
        else
            printf '%s\t%s\tunverified\t-\t-\t-\n' "$service" "$round"
            result=1
        fi
    done
    round=$((round + 1))
    [ "$round" -gt 3 ] || sleep 1
done
exit "$result"
