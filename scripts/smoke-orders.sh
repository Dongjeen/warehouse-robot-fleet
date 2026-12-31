#!/bin/sh
# End-to-end check of orders against a running `docker compose up`:
#   1. the WMS API refuses a missing key and an unknown location code
#   2. the same order sent twice is stored once (201, then 200 + Idempotent-Replayed),
#      and the same id with different content is refused (409)
#   3. the fake WMS sends 10 orders; the 3 simulated robots deliver all 11
#   4. the fake WMS received a "completed" webhook for every order
# Used by CI (with SIM_TIME_SCALE=5 so it takes about a minute). Locally, from the repo root:
#   WMS_AUTO_ORDERS_EVERY_S=0 SIM_TIME_SCALE=5 docker compose up -d --build --wait
#   ./scripts/smoke-orders.sh
set -eu
API=${API:-http://localhost:8000/api}
WMS=${WMS:-http://localhost:8090}
KEY=$(grep '^WMS_API_KEY=' .env | cut -d= -f2-)
TIMEOUT=${TIMEOUT:-300}
json() { python3 -c "import sys, json; d = json.load(sys.stdin); print($1)"; }
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
fail() { echo "FAIL $1"; exit 1; }

order='{"wms_order_id": "SMOKE-1", "location_code": "A-03-02", "priority": 9}'
[ "$(code -X POST "$API/wms/orders" -H 'content-type: application/json' -d "$order")" = 401 ] || fail "no key accepted"
echo "ok  no API key -> 401"
[ "$(code -X POST "$API/wms/orders" -H 'content-type: application/json' -H "X-API-Key: $KEY" \
  -d '{"wms_order_id": "SMOKE-X", "location_code": "Z-99-99"}')" = 422 ] || fail "unknown location accepted"
echo "ok  unknown location -> 422"

[ "$(code -X POST "$API/wms/orders" -H 'content-type: application/json' -H "X-API-Key: $KEY" -d "$order")" = 201 ] || fail "first send"
replay=$(curl -s -D - -o /dev/null -X POST "$API/wms/orders" -H 'content-type: application/json' -H "X-API-Key: $KEY" -d "$order")
echo "$replay" | grep -q "^HTTP/1.1 200" || fail "second send is not 200"
echo "$replay" | grep -qi "^idempotent-replayed: true" || fail "second send not marked as a replay"
echo "ok  same order twice -> stored once"
[ "$(code -X POST "$API/wms/orders" -H 'content-type: application/json' -H "X-API-Key: $KEY" \
  -d '{"wms_order_id": "SMOKE-1", "location_code": "B-01-01"}')" = 409 ] || fail "changed order accepted"
echo "ok  same id, different content -> 409"

sent=$(curl -fs -X POST "$WMS/send?count=10" | json 'sum(o["http_status"] == 201 for o in d)')
[ "$sent" = 10 ] || fail "fake WMS sent $sent of 10 orders"
echo "ok  fake WMS sent 10 orders"

start=$(date +%s)
while :; do
  stats=$(curl -fs "$API/orders/stats")
  done_n=$(echo "$stats" | json 'd["by_status"]["completed"]')
  open_n=$(echo "$stats" | json 'd["open"]')
  bad_n=$(echo "$stats" | json 'd["by_status"]["failed"] + d["by_status"]["cancelled"]')
  [ "$bad_n" = 0 ] || { curl -s "$API/orders?limit=20"; fail "$bad_n orders failed"; }
  if [ "$done_n" -ge 11 ] && [ "$open_n" = 0 ]; then break; fi
  [ $(( $(date +%s) - start )) -lt "$TIMEOUT" ] || { echo "$stats"; fail "orders not done after ${TIMEOUT}s"; }
  sleep 3
done
echo "ok  all 11 orders completed in $(( $(date +%s) - start ))s"

for _ in $(seq 1 20); do  # webhooks are retried, give the last ones a moment
  if curl -fs "$WMS/orders" | python3 -c "import sys,json; d=json.load(sys.stdin); sys.exit(0 if len(d)>=11 and all(o['status']=='completed' for o in d) else 1)"; then
    echo "ok  fake WMS got a completed webhook for every order"
    echo "orders smoke test passed"
    exit 0
  fi
  sleep 1
done
curl -s "$WMS/orders"; fail "webhooks missing"
