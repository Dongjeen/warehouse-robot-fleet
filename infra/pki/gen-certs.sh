#!/bin/sh
# Development PKI for MQTT over TLS. Runs as the `pki` service before the broker starts.
#
#   /ca      (volume pki-ca, only this container)    ca.key + ca.crt   the private CA
#   /broker  (volume pki-broker, broker only)        server.key + server.crt + ca.crt
#   /public  (volume pki-public, every client)       ca.crt only
#
# Nothing here is ever committed: keys are made on your machine on the first `docker compose up`
# and stay in Docker volumes. Clients (backend, simulator, MQTT Explorer) trust only this CA,
# so a broker certificate from anywhere else is refused. The CA key never leaves the pki-ca
# volume; the broker can't sign new certificates, and a robot only gets the public ca.crt.
#
# The server certificate is renewed when it is missing, expires within 30 days or its host
# names changed. `docker compose down -v` throws everything away (a new CA on the next start).
set -eu
umask 077
SANS="DNS:mqtt,DNS:localhost,IP:127.0.0.1${MQTT_TLS_EXTRA_SANS:+,$MQTT_TLS_EXTRA_SANS}"
BROKER_UID=1883   # the mosquitto user in the eclipse-mosquitto image
mkdir -p /ca /broker /public

if [ ! -s /ca/ca.key ] || [ ! -s /ca/ca.crt ]; then
  echo "pki: new development CA"
  openssl ecparam -name prime256v1 -genkey -noout -out /ca/ca.key
  openssl req -x509 -new -key /ca/ca.key -sha256 -days 3650 -subj "/O=warehouse-robot-fleet/CN=Fleet Dev CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out /ca/ca.crt
  rm -f /broker/server.crt   # signed by the old CA: make a new one
fi

need_server=0
if [ ! -s /broker/server.key ] || [ ! -s /broker/server.crt ]; then
  need_server=1
elif ! openssl x509 -in /broker/server.crt -noout -checkend $((30 * 24 * 3600)) >/dev/null; then
  echo "pki: server certificate expires within 30 days"; need_server=1
elif [ "$(cat /broker/sans 2>/dev/null)" != "$SANS" ]; then
  echo "pki: host names changed"; need_server=1
elif ! openssl verify -CAfile /ca/ca.crt /broker/server.crt >/dev/null 2>&1; then
  need_server=1
fi

if [ "$need_server" = 1 ]; then
  echo "pki: new broker certificate for $SANS"
  openssl ecparam -name prime256v1 -genkey -noout -out /broker/server.key
  openssl req -new -key /broker/server.key -subj "/O=warehouse-robot-fleet/CN=mqtt" -out /tmp/server.csr
  printf '%s\n' "basicConstraints=critical,CA:FALSE" "keyUsage=critical,digitalSignature" \
    "extendedKeyUsage=serverAuth" "subjectAltName=$SANS" > /tmp/ext.cnf
  # 397 days: the longest lifetime browsers accept for a server certificate
  openssl x509 -req -in /tmp/server.csr -CA /ca/ca.crt -CAkey /ca/ca.key -CAcreateserial -sha256 -days 397 \
    -extfile /tmp/ext.cnf -out /broker/server.crt
  printf '%s' "$SANS" > /broker/sans
fi

cp /ca/ca.crt /broker/ca.crt
cp /ca/ca.crt /public/ca.crt
chown "$BROKER_UID:$BROKER_UID" /broker/server.key /broker/server.crt /broker/ca.crt
chmod 0400 /broker/server.key
chmod 0444 /broker/server.crt /broker/ca.crt /public/ca.crt
chmod 0755 /public /broker
echo "pki: ready ($(openssl x509 -in /broker/server.crt -noout -enddate))"
