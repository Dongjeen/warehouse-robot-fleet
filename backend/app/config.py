from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://fleet:fleet@localhost:5432/fleet"
    db_null_pool: bool = False
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_username: str = "backend"
    mqtt_backend_password: str = ""
    site_id: str = "site01"
    layout_file: str = "/app/layout/warehouse.json"  # seed for an empty database
    # robots.passwd for the broker, on a volume shared with the mosquitto container
    mqtt_accounts_file: str = "/var/lib/fleet/mqtt/robots.passwd"

    # A robot that sends nothing for this long is shown as offline.
    offline_after_s: float = 10.0
    # Keep one telemetry sample per robot every N seconds (for history graphs).
    sample_every_s: float = 5.0
    # Push at most one position per robot per this interval to browsers.
    ws_min_interval_s: float = 0.9

    # ---- orders (phase 4)
    # Key the WMS sends in the X-API-Key header (phase 5 adds an HMAC signature).
    wms_api_key: str = ""
    # Where order status changes are POSTed. Empty = no webhook.
    wms_webhook_url: str = ""
    assign_every_s: float = 1.0
    ack_timeout_s: float = 3.0  # no cmd/ack within this -> send the same command again
    cmd_resends: int = 2  # ... at most this many times, then give the order to another robot
    max_attempts: int = 3  # failed or timed-out tasks before the order is marked failed
    task_timeout_s: float = 600.0  # a task that takes longer than this is failed
    cmd_ttl_s: float = 60.0  # robots refuse a command older than this (expires_at)
    robot_cooldown_s: float = 60.0  # no new work for a robot that never answered a command
    battery_pct_per_m: float = 0.1  # battery used per meter driven (simulator: ~0.12 %/s at 1.2 m/s)


@lru_cache
def get_settings() -> Settings:
    return Settings()
