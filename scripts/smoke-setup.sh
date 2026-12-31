#!/bin/sh
# End-to-end check of the setup flow against a running `docker compose up`:
#   1. the demo robots have applied layout v1
#   2. a new draft (one more charger) is validated and published as v2,
#      and every robot confirms v2 over MQTT (retained config + config/ack)
#   3. a robot registered through the API logs in to the broker with its own
#      password, and the old password stops working after a re-issue
# Used by CI; run it locally from the repo root:  ./scripts/smoke-setup.sh
set -eu
API=${API:-http://localhost:8000/api}
COMPOSE=${COMPOSE:-docker compose}
json() { python3 -c "import sys, json; d = json.load(sys.stdin); print($1)"; }
# the setup API needs the admin role; tokens last 15 minutes, plenty for this test
TOKEN=$(python3 scripts/fleet.py login admin)
curl() { command curl -H "Authorization: Bearer $TOKEN" "$@"; }
wait_for() {  # wait_for "<description>" "<shell test>"
  for _ in $(seq 1 30); do
    if sh -c "$2" >/dev/null 2>&1; then echo "ok  $1"; return 0; fi
    sleep 1
  done
  echo "FAIL $1"; exit 1
}

wait_for "demo robots applied layout v1" "curl -fs -H 'Authorization: Bearer $TOKEN' $API/setup/robots | python3 -c \"import sys,json; sys.exit(0 if all(r['config']['state']=='applied' for r in json.load(sys.stdin)) else 1)\""

draft=$(curl -fs -X POST "$API/setup/layouts" -H 'content-type: application/json' -d '{"from_published": true}' | json 'd["id"]')
curl -fs -X POST "$API/setup/layouts/$draft/zones" -H 'content-type: application/json' \
  -d '{"type": "charger", "name": "Charger 2", "rect": [0.8, 15, 2.4, 4]}' >/dev/null
ok=$(curl -fs -X POST "$API/setup/layouts/$draft/validate" | json 'd["ok"]')
[ "$ok" = "True" ] || { echo "FAIL validation"; exit 1; }
version=$(curl -fs -X POST "$API/setup/layouts/$draft/publish" | json 'd["version"]')
echo "ok  published v$version"
wait_for "every robot applied v$version" "curl -fs -H 'Authorization: Bearer $TOKEN' $API/setup/robots | python3 -c \"import sys,json; rs=json.load(sys.stdin); sys.exit(0 if all(r['config']['applied_layout_version']==$version for r in rs) else 1)\""

password=$(curl -fs -X POST "$API/setup/robots" -H 'content-type: application/json' \
  -d '{"id": "AMR-SMOKE", "max_speed_mps": 1.0, "home_charger_key": "CHG-1"}' | json 'd["credentials"]["password"]')
sleep 3  # broker reloads its password file within ~2 s
$COMPOSE run -d --name sim-smoke -e SIM_ROBOT_ID=AMR-SMOKE -e SIM_ROBOT_PASSWORD="$password" simulator >/dev/null 2>&1
trap 'docker rm -f sim-smoke >/dev/null 2>&1 || true' EXIT
wait_for "registered robot is online with its own password" "curl -fs -H 'Authorization: Bearer $TOKEN' $API/robots/AMR-SMOKE | python3 -c \"import sys,json; sys.exit(0 if json.load(sys.stdin)['status']!='offline' else 1)\""
wait_for "registered robot applied v$version" "curl -fs -H 'Authorization: Bearer $TOKEN' $API/setup/robots | python3 -c \"import sys,json; r=[x for x in json.load(sys.stdin) if x['id']=='AMR-SMOKE'][0]; sys.exit(0 if r['config']['applied_layout_version']==$version else 1)\""

curl -fs -X POST "$API/setup/robots/AMR-SMOKE/credentials" >/dev/null
sleep 3
if $COMPOSE exec -T mqtt mosquitto_pub -h localhost -p 8883 --cafile /pki/ca.crt -u AMR-SMOKE -P "$password" \
    -t "wh/site01/robots/AMR-SMOKE/events" -m '{}' 2>/dev/null; then
  echo "FAIL old password still accepted"; exit 1
fi
echo "ok  old password refused after re-issue"
echo "setup smoke test passed"
