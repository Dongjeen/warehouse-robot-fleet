import re
from dataclasses import dataclass

ROBOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
KINDS = {"telemetry", "status", "events", "cmd", "cmd/ack", "config", "config/ack"}


def robot_topic(site: str, robot_id: str, kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"unknown topic kind: {kind}")
    return f"wh/{site}/robots/{robot_id}/{kind}"


@dataclass(frozen=True)
class TopicInfo:
    site: str
    robot_id: str
    kind: str


def parse_topic(topic: str) -> TopicInfo | None:
    """Split 'wh/site01/robots/AMR-01/telemetry' into its parts. None if it doesn't fit."""
    parts = topic.split("/")
    if len(parts) < 5 or parts[0] != "wh" or parts[2] != "robots":
        return None
    kind = "/".join(parts[4:])
    if kind not in KINDS or not ROBOT_ID_RE.match(parts[3]):
        return None
    return TopicInfo(site=parts[1], robot_id=parts[3], kind=kind)
