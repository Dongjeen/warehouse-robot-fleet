#!/bin/sh
# Security demo: robot AMR-02 tries to publish fake telemetry for AMR-01.
# The broker's ACL drops it, so the backend never sees it.
# Run from the repo root while `docker compose up` is running.
set -eu
. ./.env
docker compose exec -T mqtt sh -c "
mosquitto_sub -h localhost -u backend -P '$MQTT_BACKEND_PASSWORD' \
  -t 'wh/$SITE_ID/robots/AMR-01/telemetry' -W 4 > /tmp/seen.txt 2>/dev/null &
sleep 1
mosquitto_pub -h localhost -u AMR-02 -P '$MQTT_ROBOT_PASSWORD' \
  -t 'wh/$SITE_ID/robots/AMR-01/telemetry' -m 'SPOOFED_BY_AMR02'
sleep 4
echo \"real AMR-01 messages seen : \$(grep -c seq /tmp/seen.txt)\"
echo \"spoofed messages seen     : \$(grep -c SPOOFED /tmp/seen.txt)  (0 = blocked by ACL)\"
mosquitto_pub -h localhost -u intruder -P guess -t test -m hi 2>&1 | head -1 | sed 's/^/unknown account           : /'
"
