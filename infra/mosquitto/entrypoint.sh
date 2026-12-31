#!/bin/sh
# Builds the Mosquitto password file from environment variables at start-up,
# so no password (or hash) is ever committed to the repository.
#
# Robots registered on the setup screen get their own password. The backend writes
# only their PBKDF2 hashes to /fleet-accounts/robots.passwd (a shared volume); this
# script merges that file in and reloads the broker (SIGHUP) whenever it changes.
set -eu
: "${MQTT_BACKEND_PASSWORD:?missing}"
: "${MQTT_ROBOT_PASSWORD:?missing}"
ROBOT_IDS="${ROBOT_IDS:-AMR-01 AMR-02 AMR-03}"
ACCOUNTS=/fleet-accounts/robots.passwd
PASSWD=/mosquitto/config/passwd

mkdir -p /mosquitto/config /mosquitto/data
cp /fleet/mosquitto.conf /fleet/acl /mosquitto/config/
chown -R mosquitto:mosquitto /mosquitto/config /mosquitto/data

build_passwd() {
  umask 077
  tmp="$PASSWD.new"
  rm -f "$tmp"
  touch "$tmp"
  mosquitto_passwd -b "$tmp" backend "$MQTT_BACKEND_PASSWORD" 2>/dev/null
  for id in $ROBOT_IDS; do
    # a demo robot that was given its own password on the setup screen uses that one
    if [ -f "$ACCOUNTS" ] && grep -q "^$id:" "$ACCOUNTS"; then continue; fi
    mosquitto_passwd -b "$tmp" "$id" "$MQTT_ROBOT_PASSWORD" 2>/dev/null
  done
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
