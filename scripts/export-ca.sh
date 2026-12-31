#!/bin/sh
# Copies the development CA certificate (public, no key) to ./ca.crt, so tools on your computer
# can talk to the broker over TLS, e.g.:
#   mosquitto_sub -h localhost -p 8883 --cafile ca.crt -u backend -P <MQTT_BACKEND_PASSWORD> -t 'wh/#' -v
#   MQTT Explorer: host localhost, port 8883, "Encryption (tls)" on, "Validate certificate" on, CA = ca.crt
set -eu
docker compose exec -T mqtt cat /pki/ca.crt > ca.crt
echo "wrote ca.crt ($(grep -c 'BEGIN CERTIFICATE' ca.crt) certificate)"
