"""Broker passwords of the demo robots (AMR-01..03 from the layout file).

One secret (MQTT_DEMO_ROBOT_SECRET) gives each demo robot a different password:

    password = base64url( HMAC-SHA256(secret, "mqtt-robot-password:" + robot_id) )[:32]

Knowing AMR-02's password tells you nothing about AMR-01's, so the broker's per-robot ACL
really separates them. Only the backend (which stores the hashes) and the simulator (which
plays all three robots) know the secret; a real robot would be given only its own password.
Robots registered on the setup screen get a random password instead.
"""

import base64
import hashlib
import hmac


def demo_password(secret: str, robot_id: str) -> str:
    mac = hmac.new(secret.encode(), f"mqtt-robot-password:{robot_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")[:32]


def plc_password(secret: str, line_id: str) -> str:
    """Broker password of a packaging-line PLC gateway (phase 8), from MQTT_DEMO_PLC_SECRET.

    A separate secret from the robots' on purpose: the gateway sits on the plant network next to
    the machines, and taking it over must not give away any robot's password (and the other way
    round)."""
    mac = hmac.new(secret.encode(), f"mqtt-plc-password:{line_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")[:32]
