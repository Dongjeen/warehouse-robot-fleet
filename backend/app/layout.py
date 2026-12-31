import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .config import get_settings


@dataclass(frozen=True)
class Layout:
    raw: dict[str, Any]

    @property
    def version(self) -> int:
        return int(self.raw["version"])

    @property
    def width_m(self) -> float:
        return float(self.raw["width_m"])

    @property
    def height_m(self) -> float:
        return float(self.raw["height_m"])

    @property
    def robot_ids(self) -> set[str]:
        return {r["id"] for r in self.raw["robots"]}

    def contains(self, x: float, y: float) -> bool:
        return 0 <= x <= self.width_m and 0 <= y <= self.height_m

    def public(self) -> dict[str, Any]:
        """Layout for the browser: map geometry and robot list, without simulator details."""
        data = {k: v for k, v in self.raw.items() if k != "robots"}
        data["robots"] = [{k: v for k, v in r.items() if k not in ("route", "start")} for r in self.raw["robots"]]
        return data


def load_layout(path: str) -> Layout:
    with open(path, encoding="utf-8") as f:
        return Layout(json.load(f))


@lru_cache
def get_layout() -> Layout:
    return load_layout(get_settings().layout_file)
