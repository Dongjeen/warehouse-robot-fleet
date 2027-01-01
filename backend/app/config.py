from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://fleet:fleet@localhost:5432/fleet"
    db_null_pool: bool = False
    mqtt_host: str = "localhost"
    mqtt_port: int = 8883
    mqtt_username: str = "backend"
    mqtt_backend_password: str = ""
    # CA certificate that signed the broker's TLS certificate. Empty = plain MQTT (only for
    # running the backend outside Docker against a broker without TLS).
    mqtt_ca_file: str = ""
    # Secret the demo robots' own passwords are derived from (see setup/mqtt_accounts.py).
    mqtt_demo_robot_secret: str = ""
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

    # ---- login (phase 5)
    # Signs the access tokens (HS256). At least 32 characters; the backend refuses to start without it.
    jwt_secret: str = ""
    access_token_ttl_s: int = 15 * 60  # short: a stolen access token is useful for 15 minutes at most
    refresh_token_ttl_s: int = 12 * 3600  # one shift; every refresh rotates it
    # Refresh cookie gets the Secure flag (send over HTTPS only). Turn on behind HTTPS.
    cookie_secure: bool = False
    # Browsers may open the live WebSocket only from these origins (blocks cross-site WebSocket hijacking).
    allowed_origins: str = "http://localhost:8080,http://127.0.0.1:8080"
    password_iterations: int = 600_000  # PBKDF2-SHA256, OWASP 2023 recommendation
    login_max_failures: int = 5  # wrong passwords per user name within the window below
    login_max_failures_per_client: int = 30  # from one client address, for any user names
    login_window_s: int = 15 * 60
    # Users created on first start (only if they don't exist yet). Empty = not created.
    fleet_admin_password: str = ""
    fleet_operator_password: str = ""
    fleet_viewer_password: str = ""

    # ---- orders (phase 4) and signed WMS calls (phase 5)
    # Keys the WMS signs its requests with: "key-id:secret[,key-id:secret]" (two = rotation).
    wms_hmac_keys: str = ""
    # Secret the backend signs its webhooks with (key id "fleet"). The WMS checks it.
    wms_webhook_secret: str = ""
    wms_max_body_bytes: int = 64 * 1024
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

    # ---- operations (phase 6): alerts, charging rules, pause
    ops_every_s: float = 1.0  # how often the alert and charging rules run
    silent_alert_after_s: float = 30.0  # "no response" alert after this much silence
    task_delay_factor: float = 1.5  # a task is late after factor x (route time + dwell) + grace
    task_delay_grace_s: float = 30.0
    task_dwell_s: float = 15.0  # time at the rack slot and the drop-off together
    hold_resend_s: float = 3.0  # a held robot that still moves gets the pause again (and vice versa)
    trip_timeout_s: float = 300.0  # a charger or waiting trip that never arrives is sent again

    # ---- packaging lines (phase 8): PLC tags, OEE, stops
    # Secret the demo PLC gateways' broker passwords are derived from (separate from the robots').
    mqtt_demo_plc_secret: str = ""
    lines_file: str = "/app/layout/lines.json"  # demo lines, registered on first start
    plant_tz: str = "UTC"  # the plant's time zone, for shift boundaries
    shift_starts: str = "06:00,14:00,22:00"  # local start of each shift
    line_max_gap_s: float = 5.0  # a longer gap between two tag messages counts as no data
    line_offline_after_s: float = 10.0  # no tags for this long -> "no data" stop
    line_max_clock_skew_s: float = 120.0  # tags stamped further from the server clock are refused
    line_rules_every_s: float = 2.0
    line_down_alert_s: float = 180.0  # an unplanned stop longer than this opens an alert
    line_silent_alert_s: float = 30.0
    line_reject_alert_pct: float = 3.0  # reject rate over the last 10 minutes
    line_reject_min_units: int = 100


@lru_cache
def get_settings() -> Settings:
    return Settings()
