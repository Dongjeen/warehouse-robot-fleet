#!/bin/sh
# Security demo for an interview: robot AMR-02 tries to publish fake telemetry for AMR-01.
# The broker's ACL drops it, so the backend never sees it. Everything runs over TLS (8883).
# Run from the repo root while `docker compose up` is running. The full automated version
# (MQTT, login, WMS signatures, audit log) is scripts/smoke-security.py.
set -eu
pw() { python3 -c "import importlib.util as u; s=u.spec_from_file_location('d','shared/fleet_schemas/demo_credentials.py'); m=u.module_from_spec(s); s.loader.exec_module(m); print(m.demo_password('$(grep '^MQTT_DEMO_ROBOT_SECRET=' .env | cut -d= -f2-)', '$1'))"; }
BACKEND=$(grep '^MQTT_BACKEND_PASSWORD=' .env | cut -d= -f2-)
SITE=$(grep '^SITE_ID=' .env | cut -d= -f2-)
AMR02=$(pw AMR-02)
TLS="-h localhost -p 8883 --cafile /pki/ca.crt"
docker compose exec -T mqtt sh -c "
mosquitto_sub $TLS -u backend -P '$BACKEND' -t 'wh/$SITE/robots/AMR-01/telemetry' -W 4 > /tmp/seen.txt 2>/dev/null &
sleep 1
mosquitto_pub $TLS -u AMR-02 -P '$AMR02' -t 'wh/$SITE/robots/AMR-01/telemetry' -m 'SPOOFED_BY_AMR02'
sleep 4
echo \"real AMR-01 messages seen : \$(grep -c seq /tmp/seen.txt)\"
echo \"spoofed messages seen     : \$(grep -c SPOOFED /tmp/seen.txt)  (0 = blocked by ACL)\"
mosquitto_pub $TLS -u AMR-01 -P '$AMR02' -t test -m hi 2>&1 | head -1 | sed 's/^/AMR-02 password as AMR-01 : /'
mosquitto_pub -h localhost -p 8883 -u backend -P '$BACKEND' -t test -m hi 2>&1 | head -1 | sed 's/^/without TLS               : /'
"
