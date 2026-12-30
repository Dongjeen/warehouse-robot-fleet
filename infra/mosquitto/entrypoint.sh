#!/bin/sh
# Builds the Mosquitto password file from environment variables at start-up,
# so no password (or hash) is ever committed to the repository.
set -eu
: "${MQTT_BACKEND_PASSWORD:?missing}"
: "${MQTT_ROBOT_PASSWORD:?missing}"
ROBOT_IDS="${ROBOT_IDS:-AMR-01 AMR-02 AMR-03}"

mkdir -p /mosquitto/config /mosquitto/data
cp /fleet/mosquitto.conf /fleet/acl /mosquitto/config/
PASSWD=/mosquitto/config/passwd
umask 077
rm -f "$PASSWD"
touch "$PASSWD"
mosquitto_passwd -b "$PASSWD" backend "$MQTT_BACKEND_PASSWORD"
for id in $ROBOT_IDS; do
  mosquitto_passwd -b "$PASSWD" "$id" "$MQTT_ROBOT_PASSWORD"
done
chown -R mosquitto:mosquitto /mosquitto/config /mosquitto/data
chmod 0700 "$PASSWD"
exec mosquitto -c /mosquitto/config/mosquitto.conf
