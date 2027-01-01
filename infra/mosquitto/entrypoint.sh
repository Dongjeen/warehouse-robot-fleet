#!/bin/sh
# Builds the Mosquitto password file at start-up, so no password (or hash) is ever committed.
#
#   backend   password from .env (MQTT_BACKEND_PASSWORD), hashed here
#   robots    the backend writes only their PBKDF2 hashes to /fleet-accounts/robots.passwd
#             (a shared volume): demo robots get one derived from MQTT_DEMO_ROBOT_SECRET,
#             robots from the setup screen a random one. The broker never sees a robot's
#             plain password. The packaging-line PLC gateways (PKG-L1, ...) are in the same
#             file, with passwords derived from MQTT_DEMO_PLC_SECRET.
#
# This script merges robots.passwd in and reloads the broker (SIGHUP) whenever it changes.
# The TLS certificate and key come from the pki service (infra/pki/gen-certs.sh).
set -eu
: "${MQTT_BACKEND_PASSWORD:?missing}"
ACCOUNTS=/fleet-accounts/robots.passwd
PASSWD=/mosquitto/config/passwd

mkdir -p /mosquitto/config/certs /mosquitto/data
cp /fleet/mosquitto.conf /fleet/acl /mosquitto/config/
cp /pki/server.crt /pki/server.key /pki/ca.crt /mosquitto/config/certs/
chown -R mosquitto:mosquitto /mosquitto/config /mosquitto/data
chmod 0400 /mosquitto/config/certs/server.key

build_passwd() {
  umask 077
  tmp="$PASSWD.new"
  rm -f "$tmp"
  touch "$tmp"
  mosquitto_passwd -b "$tmp" backend "$MQTT_BACKEND_PASSWORD" 2>/dev/null
  if [ -f "$ACCOUNTS" ]; then
    # only well-formed robot lines; the backend account can never be overridden from here
    grep -E '^[A-Za-z0-9_-]{1,32}:\$7\$[0-9]+\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+$' "$ACCOUNTS" \
      | grep -v '^backend:' >> "$tmp" || true
  fi
  chown mosquitto:mosquitto "$tmp"
  chmod 0700 "$tmp"
  mv "$tmp" "$PASSWD"
}

fingerprint() { md5sum "$ACCOUNTS" 2>/dev/null || echo none; }

build_passwd
seen="$(fingerprint)"
mosquitto -c /mosquitto/config/mosquitto.conf &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null' TERM INT

while kill -0 "$pid" 2>/dev/null; do
  sleep 2
  now="$(fingerprint)"
  if [ "$now" != "$seen" ]; then
    seen="$now"
    build_passwd
    kill -HUP "$pid" 2>/dev/null || true
    echo "fleet: robot accounts changed, broker reloaded"
  fi
done
wait "$pid"
