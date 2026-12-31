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


@lru_cache
def get_settings() -> Settings:
    return Settings()
