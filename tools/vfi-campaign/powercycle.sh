#!/usr/bin/env bash
# this script powercycles the host computer that's hosting the CMP 170HX
# (the DUT at 192.168.14.134; the outlet .234 comment was stale)
# just run it, no arguments
#
# after each cycle it waits up to ~60 s for the DUT to answer pings;
# if it doesn't, it retries the cycle, up to 3 retries, then errors out
#
# do NOT call the API yourself, only use the script

set -euo pipefail

BASE="https://ha.pdxhackerspace.org"
ENTITY="switch.outlet_2_1"
AUTH="Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJkMzI0N2ZmODNkZGM0Y2RhYTIzNjBmNGE3OWQwNmFhMCIsImlhdCI6MTc5NTE1MDI0OCwiZXhwIjoyMTEwNTEwMjQ4fQ.HtotQXq2CyxGNFRXpqG-t_Xhmy7BpOjdO5Q98sBOjMA"

DUT_IP="192.168.14.134"
MAX_RETRIES=3

state() {
  curl -fsS -H "$AUTH" "$BASE/api/states/$ENTITY" | grep -o '"state":"[^"]*"' | cut -d'"' -f4
}

fail() {
  echo "ERROR: $1" >&2
  exit 1
}

check_state() {
  local got
  got="$(state)"
  [ "$got" = "$1" ] || fail "$ENTITY expected $1 but is $got"
  echo "confirmed $ENTITY is $got"
}

wait_for_state() {
  echo "waiting for $ENTITY to be $1"
  local i
  for i in $(seq 1 15); do
    if [ "$(state)" = "$1" ]; then
      echo "confirmed $ENTITY is $1"
      return 0
    fi
    sleep 1
  done
  fail "$ENTITY did not reach $1"
}

service() {
  echo "calling $1 on $ENTITY"
  curl -fsS -X POST -H "$AUTH" -H "Content-Type: application/json" -d "{\"entity_id\":\"$ENTITY\"}" "$BASE/api/services/switch/$1" >/dev/null
}

dut_up() {
  ping -q -c1 -W2 "$DUT_IP" >/dev/null 2>&1
}

wait_for_dut() {
  echo "waiting up to 60 s for $DUT_IP to answer pings"
  local i
  for i in $(seq 1 60); do
    if dut_up; then
      echo "confirmed $DUT_IP is up (after $i s)"
      return 0
    fi
    sleep 1
  done
  return 1
}

cycle() {
  check_state on
  service turn_off
  wait_for_state off
  echo "sleeping 20s..."
  sleep 20
  service turn_on
  wait_for_state on
}

retries=0
while true; do
  cycle
  if wait_for_dut; then
    echo "powercycle complete"
    exit 0
  fi
  retries=$((retries + 1))
  if [ "$retries" -ge "$MAX_RETRIES" ]; then
    fail "$DUT_IP still not answering pings after $retries powercycle retries — needs bench attention (power button?)"
  fi
  echo "$DUT_IP did not come up after this cycle, retrying ($retries/$MAX_RETRIES)..."
done