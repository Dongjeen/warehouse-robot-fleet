# Warehouse Robot Fleet · 가상 창고 로봇 관제 시스템

[![CI](https://github.com/Dongjeen/warehouse-robot-fleet/actions/workflows/ci.yml/badge.svg)](https://github.com/Dongjeen/warehouse-robot-fleet/actions/workflows/ci.yml)

Virtual AMR (autonomous mobile robot) fleet for a warehouse: simulated robots publish their state over **MQTT**, a **FastAPI** backend validates and stores it in **PostgreSQL**, and a **React** dashboard shows every robot moving on the warehouse map in real time.

실제 로봇 없이 노트북 한 대로, 가상 로봇들이 **MQTT**로 상태를 보내고 **FastAPI** 백엔드가 검증·저장한 뒤 **React** 웹 지도에 실시간으로 그리는 창고 로봇 관제 시스템입니다.

![Live dashboard: three robots moving on the warehouse map](docs/demo.gif)

> **Status / 진행 상황:** Phase 1 of 8 — live telemetry and map. Commissioning screens, order assignment from a WMS, TLS and roles come next ([roadmap](#roadmap--개발-계획)).
> 8단계 중 1단계(실시간 텔레메트리와 지도)까지 완료. 세팅 화면, WMS 주문 배정, TLS·권한은 다음 단계입니다.

---

## Architecture · 구조

```mermaid
flowchart LR
  subgraph Robots["Simulator (paho-mqtt)"]
    R1[AMR-01]
    R2[AMR-02]
    R3[AMR-03]
  end
  R1 & R2 & R3 -- "telemetry 1 Hz · status (LWT)" --> B[(Mosquitto<br/>auth + ACL)]
  B -- subscribe wh/site01/robots/+/# --> API[FastAPI backend<br/>aiomqtt · Pydantic]
  API --> DB[(PostgreSQL<br/>robot_state · samples · events)]
  API -- "WebSocket /ws/live" --> UI[React dashboard<br/>SVG map]
  UI -- "REST /api/*" --> API
```

- **Robots only talk to the broker; the browser only talks to the backend.** Broker credentials never reach the browser, and the simulator can later be swapped for a real robot SDK without touching the UI.
  로봇은 브로커하고만, 브라우저는 백엔드하고만 통신합니다. 브로커 계정이 브라우저로 나가지 않고, 시뮬레이터를 실제 로봇 SDK로 바꿔도 화면은 그대로입니다.
- **One message contract** (`shared/fleet_schemas`) is imported by both the simulator and the backend.
  MQTT 메시지 형식은 `shared/fleet_schemas` 한 곳에서 정의하고 시뮬레이터와 백엔드가 같이 씁니다.

| Part · 부분 | Tech · 기술 |
| --- | --- |
| Robot simulator · 가상 로봇 | Python 3.12, paho-mqtt 2.2 (`CallbackAPIVersion.VERSION2`) |
| Broker · 브로커 | Eclipse Mosquitto 2 — no anonymous access, per-account passwords, topic ACL |
| Backend · 백엔드 | FastAPI, aiomqtt 2.5.1 (pinned), Pydantic 2, SQLAlchemy 2 (async, psycopg 3), Alembic |
| Database · DB | PostgreSQL 16 |
| Dashboard · 대시보드 | React 19, TypeScript, Vite, SVG map in meters |
| Run · 실행 | Docker Compose, GitHub Actions CI |

## Quick start · 실행 방법

Requirements: Docker Desktop (or Docker Engine with Compose v2). 필요한 것: Docker Desktop.

```bash
git clone https://github.com/Dongjeen/warehouse-robot-fleet.git
cd warehouse-robot-fleet
cp .env.example .env          # local passwords; .env is git-ignored · 로컬 비밀번호 파일
docker compose up --build
```

| Open · 주소 | What · 내용 |
| --- | --- |
| http://localhost:8080 | Live dashboard · 실시간 대시보드 |
| http://localhost:8000/docs | API docs (Swagger) · API 문서 |
| `localhost:1883` | MQTT broker (e.g. MQTT Explorer, user `backend`) · MQTT 브로커 |

Stop with `Ctrl+C`, or `docker compose down` (add `-v` to wipe the database). 종료는 `Ctrl+C` 또는 `docker compose down` (`-v`를 붙이면 DB도 지웁니다).

Try these · 해 볼 것:

```bash
docker compose stop simulator     # robots turn grey "Offline" (Last Will) · 로봇이 오프라인으로 바뀜
docker compose start simulator    # they come back · 다시 온라인
SIM_DRAIN_MULTIPLIER=8 docker compose up -d simulator   # fast battery drain → low-battery alerts · 배터리 경고 확인
./scripts/acl-demo.sh             # AMR-02 tries to spoof AMR-01's telemetry → blocked · 남의 토픽 쓰기 차단 시연
```

## MQTT topics · 토픽

All topics follow `wh/{site}/robots/{robot_id}/...`. 모든 토픽은 한 가지 틀을 씁니다.

| Topic end | Direction | QoS | Retain | Payload |
| --- | --- | --- | --- | --- |
| `telemetry` | robot → server | 0 | no | position, heading, speed, battery, status, `seq` — every second |
| `status` | robot → server | 1 | yes | `online` on connect, `offline` as Last Will |
| `events` | robot → server | 1 | no | task progress (used from phase 4) |
| `cmd`, `config` | server → robot | 1 | no / yes | commands and layout config (phase 3–4) |

```json
{"ts": "2027-01-05T09:12:03.120Z", "seq": 18233, "x": 12.5, "y": 4.0, "heading_deg": 90,
 "speed_mps": 1.2, "battery_pct": 67.4, "status": "moving", "task_id": null}
```

How the backend handles telemetry · 백엔드 처리 규칙:

1. **Validate** with Pydantic: unknown fields, battery outside 0–100, unknown status → rejected and logged as an event (rate-limited so a broken robot can't flood the table).
   Pydantic으로 검사하고, 틀린 메시지는 버리고 이벤트로 남깁니다(같은 오류는 묶어서 기록).
2. **Check** the robot is registered and the position is inside the map. 등록된 로봇인지, 지도 안 좌표인지 확인.
3. **Drop stale messages**: a lower `seq` with an older timestamp is an out-of-order message; a lower `seq` with a newer timestamp is a robot restart and is accepted.
   `seq`가 거꾸로 오면 늦게 도착한 메시지로 보고 무시하되, 로봇 재시작(시간은 더 최신)은 받아들입니다.
4. **Store** the latest state (one row per robot) and a thinned history sample every 5 s. 최신 상태는 로봇당 한 줄, 이력은 5초마다 한 줄.
5. **Push** to browsers over WebSocket, at most once per second per robot (immediately on a status change). 화면에는 로봇당 초당 한 번, 상태가 바뀌면 바로 보냅니다.
6. **Detect offline robots** two ways: the broker's Last Will, and a watchdog for robots silent for 10 s.
   오프라인은 두 가지로 감지합니다: 브로커의 유언 메시지(LWT)와 10초 무응답 감시.

## Security in phase 1 · 1단계 보안

- Anonymous MQTT is off; every robot logs in with its own username (its robot id). 익명 접속 차단, 로봇마다 자기 ID로 로그인.
- Topic ACL: a robot can only write and read under its own id, and only the `backend` account may publish commands. See [`infra/mosquitto/acl`](infra/mosquitto/acl).
  토픽 ACL로 로봇은 자기 ID 아래 토픽만 쓰고 읽을 수 있고, 명령은 `backend` 계정만 보낼 수 있습니다.
- The Mosquitto password file is generated at start-up from `.env`; no passwords or hashes are in Git. 비밀번호 파일은 시작할 때 `.env`로 만들고 Git에는 올리지 않습니다.
- Ports are bound to `127.0.0.1` only. 포트는 내 컴퓨터(127.0.0.1)에서만 열립니다.

Not yet (phase 5): TLS on 8883, per-robot passwords, JWT login with roles, HMAC-signed WMS calls, audit log.
아직 안 한 것(5단계): TLS, 로봇별 개별 비밀번호, JWT 로그인·역할, WMS HMAC 서명, 감사 로그.

## Project structure · 폴더 구조

```text
warehouse-robot-fleet/
├─ simulator/          # virtual robots (paho-mqtt) · 가상 로봇
├─ backend/            # FastAPI, MQTT ingest, Alembic migrations, tests · 백엔드
├─ frontend/           # React + TS dashboard, nginx · 대시보드
├─ shared/
│  ├─ fleet_schemas/   # MQTT message models + topic helpers · 공용 메시지 모델
│  └─ layout/          # warehouse.json: map, zones, robots (phase 1) · 창고 레이아웃
├─ infra/mosquitto/    # broker config, ACL, password bootstrap · 브로커 설정
├─ scripts/            # demos · 시연 스크립트
└─ docker-compose.yml
```

Map coordinates are meters with the origin at the top-left (x → right, y → down), so the SVG viewBox is the warehouse itself.
좌표는 미터 단위이고 원점은 왼쪽 위입니다. SVG 좌표가 곧 창고 좌표라 변환이 필요 없습니다.

## Development · 개발

```bash
# backend tests · 백엔드 테스트
cd backend && python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt ../shared && pytest

# dashboard with hot reload (backend running on :8000) · 대시보드 개발 서버
cd frontend && npm install && npm run dev   # http://localhost:5173
```

## Roadmap · 개발 계획

1. ✅ **Skeleton · 뼈대** — Compose, broker, DB, backend, CI
2. ✅ **Live telemetry · 실시간 텔레메트리** — 3 simulated robots, state storage, WebSocket, live map
3. ⬜ **Commissioning UI · 세팅 화면** — upload a floor plan, set scale, draw racks/chargers/no-go zones, map WMS location codes (CSV import), register robots, validate and publish layout versions over retained `config`
4. ⬜ **Orders & assignment · 주문과 배정** — fake WMS, `POST /api/wms/orders` (idempotent), A* path cost, assignment loop with row locking, ack timeout and re-assignment, WMS webhook
5. ⬜ **Security · 보안** — TLS 8883, per-robot credentials, JWT roles, HMAC, audit log, automated "spoofing is blocked" test
6. ⬜ **Operations · 운영 기능** — alerts, charging rules, maintenance mode, robot detail page, fleet pause
7. ⬜ **Azure deployment · 배포** — Container Apps, Azure Database for PostgreSQL, Key Vault, Event Grid MQTT broker
8. ⬜ **Optional · 선택** — packaging-line dashboard from virtual PLC signals

## Limits · 한계

Simulated robots follow fixed waypoint loops (no SLAM, no collision avoidance yet), one warehouse, and the dashboard has no login in phase 1.
가상 로봇은 정해진 경로만 돌고(SLAM·충돌 회피 없음), 창고는 하나이며, 1단계 대시보드에는 아직 로그인이 없습니다.
