# Warehouse Robot Fleet · 가상 창고 로봇 관제 시스템

[![CI](https://github.com/Dongjeen/warehouse-robot-fleet/actions/workflows/ci.yml/badge.svg)](https://github.com/Dongjeen/warehouse-robot-fleet/actions/workflows/ci.yml)

Virtual AMR (autonomous mobile robot) fleet for a warehouse: simulated robots publish their state over **MQTT**, a **FastAPI** backend validates and stores it in **PostgreSQL**, and a **React** dashboard shows every robot moving on the warehouse map in real time. A **commissioning (setup) screen** brings a new site online: floor plan and scale, racks and stop points, WMS location codes, robot registration with per-robot credentials, then a validated, versioned layout pushed to every robot.

실제 로봇 없이 노트북 한 대로, 가상 로봇들이 **MQTT**로 상태를 보내고 **FastAPI** 백엔드가 검증·저장한 뒤 **React** 웹 지도에 실시간으로 그리는 창고 로봇 관제 시스템입니다. **세팅(커미셔닝) 화면**에서 도면과 축척, 선반·정차 지점, WMS 로케이션 코드, 로봇 등록(로봇별 접속 정보)을 정하고, 검증을 통과한 레이아웃을 버전으로 배포해 모든 로봇에 내려보냅니다.

![Live dashboard: three robots moving on the warehouse map](docs/demo.gif)

> **Status / 진행 상황:** Phases 1–3 of 8 — live telemetry and map, plus the commissioning screens. Order assignment from a WMS, TLS and roles come next ([roadmap](#roadmap--개발-계획)).
> 8단계 중 3단계(실시간 지도 + 세팅 화면)까지 완료. WMS 주문 배정, TLS·권한은 다음 단계입니다.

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
  Setup["Setup screen<br/>(commissioning)"] -- "REST /api/setup/*" --> API
  API -- "retained config per robot" --> B
  B -- "config/ack" --> API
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
| Setup screen · 세팅 화면 | React SVG editor in meters (draw, drag, resize, polygons, grid snap) — no extra libraries |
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
| http://localhost:8080/#/setup | Setup screen · 세팅 화면 |
| http://localhost:8000/docs | API docs (Swagger) · API 문서 |
| `localhost:1883` | MQTT broker (e.g. MQTT Explorer, user `backend`) · MQTT 브로커 |

Stop with `Ctrl+C`, or `docker compose down` (add `-v` to wipe the database). 종료는 `Ctrl+C` 또는 `docker compose down` (`-v`를 붙이면 DB도 지웁니다).

Try these · 해 볼 것:

```bash
docker compose stop simulator     # robots turn grey "Offline" (Last Will) · 로봇이 오프라인으로 바뀜
docker compose start simulator    # they come back · 다시 온라인
SIM_DRAIN_MULTIPLIER=8 docker compose up -d simulator   # fast battery drain → low-battery alerts · 배터리 경고 확인
./scripts/acl-demo.sh             # AMR-02 tries to spoof AMR-01's telemetry → blocked · 남의 토픽 쓰기 차단 시연
./scripts/smoke-setup.sh          # whole setup flow end to end (also runs in CI) · 세팅 전체 흐름 자동 테스트
```

On first start the database is empty, so the backend imports [`shared/layout/warehouse.json`](shared/layout/warehouse.json) as published layout **v1** and registers the three demo robots. From then on the database is the source of truth.
처음 켜면 DB가 비어 있으므로 `warehouse.json`을 배포된 레이아웃 v1로 가져오고 데모 로봇 3대를 등록합니다. 그 뒤로는 DB가 기준입니다.

## Setup screen · 세팅 화면

Bringing robots into a warehouse is mostly matching the building to the company's systems: where the racks are, which WMS location code is which shelf, which robot is allowed on the network. The setup screen turns that into five steps. Every change goes into **one draft**; the robots keep running on the published version until the draft passes validation and is published as the next version.
로봇 도입의 대부분은 건물과 회사 시스템을 맞추는 일입니다(선반 위치, WMS 로케이션 코드와 실제 칸의 짝, 어떤 로봇을 네트워크에 들일지). 세팅 화면은 이것을 5단계로 만듭니다. 모든 수정은 **초안 하나**에 쌓이고, 검증을 통과해 다음 버전으로 배포될 때까지 로봇은 기존 버전으로 계속 일합니다.

![Setup screen, step 2: drawing racks, a charger, a pickup point and a no-go polygon](docs/setup-zones.png)

| Step · 단계 | What you do · 하는 일 |
| --- | --- |
| 1. Floor plan · 도면 | Upload a PNG/JPEG, click two points and type their real distance → meters per pixel. Or draw on an empty grid of a given size. 도면을 올리고 두 점을 찍어 실제 거리를 넣으면 축척이 정해집니다. |
| 2. Zones · 구역 | Draw racks, pickup and drop-off points, chargers (drag, or click for a default size) and no-go **polygons**. Drag to move, corner handle to resize, everything snaps to the grid. 선반·픽업·드롭·충전소·진입 금지 다각형을 그리고 끌어서 옮깁니다. |
| 3. WMS locations · 로케이션 | Each rack is split into **bays × levels**. Give every slot a WMS code like `A-03-02` (rack A, bay 03, level 02): type it in the grid, import a CSV (`location_code,rack,bay,level`), or fill empty slots from the rack letter. Dots on the map are the robot stop points. 선반은 칸(베이 × 단)으로 나뉘고, 칸마다 WMS 코드를 넣습니다(직접 입력, CSV, 자동 채우기). |
| 4. Robots · 로봇 | Register a robot (id, model, speed limit, payload, battery warning/return levels, home charger). Its **own MQTT password is shown once**, with a ready command to start a virtual robot using it. 로봇을 등록하면 전용 MQTT 비밀번호가 한 번만 표시됩니다. |
| 5. Validate & publish · 검증과 배포 | Nine checks; errors block publishing (below). Publish → version number goes up, each robot gets its config and confirms it; the screen shows "Applied v2 / Waiting" per robot. 검사를 통과해야 배포되고, 로봇별 적용 여부가 실시간으로 보입니다. |

![Step 3: rack slots mapped to WMS codes](docs/setup-locations.png)

**Checks before publishing · 배포 전 검사** — errors block publishing, warnings don't:

| Check | Level |
| --- | --- |
| Map size and scale are set (a floor plan needs a scale) | error |
| Every zone is inside the map; shapes are valid (polygon edges don't cross) | error |
| At least one charger | error |
| Racks, no-go areas and stop points don't overlap | error |
| Every rack slot has a WMS code in the right format | error |
| Every rack stop point, pickup and drop-off point is **reachable from a charger** (breadth-first search on an occupancy grid; racks and no-go areas plus 0.25 m clearance are blocked) | error |
| At least one drop-off point (orders need one in phase 4) | warning |
| Each robot's home charger exists | warning |

![Step 5: all checks pass, layout v2 published, every robot confirmed it](docs/setup-publish.png)

Try it · 해 보기: open **Setup → Start draft from v1**, draw a charger, then **Validate & publish**. On the **Live map** the new zone appears and the robot list shows the same layout version. Register a robot in step 4 and paste the command it shows:
세팅 → "Start draft from v1" → 충전소 하나 그리기 → 검증과 배포. 4단계에서 로봇을 등록하고 화면에 나온 명령을 붙여 넣으면 새 가상 로봇이 자기 비밀번호로 접속해 충전소에 섭니다.

```bash
docker compose run -d --name sim-AMR-04 -e SIM_ROBOT_ID=AMR-04 -e SIM_ROBOT_PASSWORD='<shown once>' simulator
docker rm -f sim-AMR-04           # stop it again · 끄기
```

### Design decisions · 설계 결정

- **Layouts are versioned, not edited in place.** A published layout is read-only; a draft is a full copy (zones, slots, codes) and publishing gives it the next number and archives the previous one, in one transaction. Robots never see a half-edited map, and `audit_log` records who published which version.
  레이아웃은 고치지 않고 새 버전을 만듭니다. 배포된 버전은 읽기 전용이고, 초안은 전체 복사본입니다. 로봇은 반쯤 고친 지도를 보지 않습니다.
- **Config is a retained MQTT message per robot**, `wh/{site}/robots/{id}/config`. A robot that is offline during publishing gets the latest version the moment it connects. Each config has a `config_id` (hash of everything the robot uses); the robot echoes it on `config/ack`, so "applied" means *this exact config*, not just "some message arrived". Changing one robot's speed limit re-sends only that robot's config.
  설정은 로봇별 보관(retained) 메시지라 늦게 켜진 로봇도 바로 받습니다. 로봇은 받은 `config_id`를 돌려줘서 "정확히 이 설정을 적용했다"를 확인합니다.
- **Per-robot passwords without a broker restart.** The plain password is generated, shown once and never stored; the backend keeps a PBKDF2-SHA512 hash in Mosquitto's own `$7$` format and writes `robots.passwd` to a volume shared with the broker. The broker's entrypoint merges it and sends itself `SIGHUP` when it changes. Re-issuing a password makes the old one fail on the next login (the smoke test checks this).
  비밀번호는 한 번만 보여주고 해시만 저장합니다. 브로커는 재시작 없이 계정 파일을 다시 읽습니다. 재발급하면 옛 비밀번호로는 새로 접속할 수 없습니다.
- **Slots are bay × level.** The WMS code format `A-03-02` has three parts, so a slot is rack letter, bay along the rack and level up the rack; all levels of a bay share one stop point in the aisle, 0.6 m in front of the rack face on the chosen side. (The first design draft used level × side; a bay number fits the three-part code better.)
  코드 형식이 세 부분이라 칸은 선반 글자·베이·단으로 정했습니다. 같은 베이의 모든 단은 통로의 같은 정차 지점을 씁니다.
- **Uploads are checked by content.** Floor plans are accepted only when the first bytes say PNG or JPEG (SVG is refused because it can carry script), at most 8 MB, and served with `nosniff` and a strict CSP.
  도면은 파일 내용(앞부분 바이트)으로 PNG/JPEG만 받습니다. SVG는 스크립트를 담을 수 있어 받지 않습니다.

## MQTT topics · 토픽

All topics follow `wh/{site}/robots/{robot_id}/...`. 모든 토픽은 한 가지 틀을 씁니다.

| Topic end | Direction | QoS | Retain | Payload |
| --- | --- | --- | --- | --- |
| `telemetry` | robot → server | 0 | no | position, heading, speed, battery, status, `seq` — every second |
| `status` | robot → server | 1 | yes | `online` on connect, `offline` as Last Will |
| `events` | robot → server | 1 | no | task progress (used from phase 4) |
| `config` | server → robot | 1 | **yes** | published layout version + this robot's settings (speed, battery levels, home charger pose), with a `config_id` |
| `config/ack` | robot → server | 1 | no | `config_id` and layout version the robot applied |
| `cmd`, `cmd/ack` | server ↔ robot | 1 | no | commands (phase 4) |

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

## Security so far · 지금까지의 보안

- Anonymous MQTT is off; every robot logs in with its own username (its robot id). 익명 접속 차단, 로봇마다 자기 ID로 로그인.
- Robots registered on the setup screen get their **own password** (shown once, only the hash is stored, broker reloads without a restart). The three demo robots still share the bootstrap password from `.env`. 세팅 화면에서 등록한 로봇은 전용 비밀번호를 받습니다. 데모 로봇 3대만 `.env`의 공용 비밀번호를 씁니다.
- Setup actions (publish, register, re-issue, delete) are written to `audit_log`. 배포·등록·재발급·삭제는 감사 로그에 남습니다.
- Topic ACL: a robot can only write and read under its own id, and only the `backend` account may publish commands. See [`infra/mosquitto/acl`](infra/mosquitto/acl).
  토픽 ACL로 로봇은 자기 ID 아래 토픽만 쓰고 읽을 수 있고, 명령은 `backend` 계정만 보낼 수 있습니다.
- The Mosquitto password file is generated at start-up from `.env`; no passwords or hashes are in Git. 비밀번호 파일은 시작할 때 `.env`로 만들고 Git에는 올리지 않습니다.
- Ports are bound to `127.0.0.1` only. 포트는 내 컴퓨터(127.0.0.1)에서만 열립니다.

Not yet (phase 5): TLS on 8883, JWT login with roles (the setup API is admin-only by then; until phase 5 it is reachable only on 127.0.0.1), HMAC-signed WMS calls, X.509 certificates for robots.
아직 안 한 것(5단계): TLS, JWT 로그인·역할(그때까지 세팅 API는 127.0.0.1에서만 열림), WMS HMAC 서명, 로봇 인증서.

## Project structure · 폴더 구조

```text
warehouse-robot-fleet/
├─ simulator/          # virtual robots (paho-mqtt) · 가상 로봇
├─ backend/            # FastAPI, MQTT ingest, Alembic migrations, tests · 백엔드
│  └─ app/setup/       # commissioning: geometry, slots, CSV, validation, configs, API · 세팅 화면 백엔드
├─ frontend/           # React + TS dashboard and setup screen (src/setup), nginx · 대시보드·세팅 화면
├─ shared/
│  ├─ fleet_schemas/   # MQTT message models + topic helpers · 공용 메시지 모델
│  └─ layout/          # warehouse.json: seed layout v1 + demo robot routes · 첫 레이아웃과 데모 경로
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
# + API tests against a real PostgreSQL · 실제 DB로 API 테스트
docker run -d --name pgtest -p 127.0.0.1:5433:5432 -e POSTGRES_USER=fleet -e POSTGRES_PASSWORD=fleet postgres:16-alpine
TEST_DATABASE_URL=postgresql+psycopg://fleet:fleet@127.0.0.1:5433/fleet pytest

# dashboard with hot reload (backend running on :8000) · 대시보드 개발 서버
cd frontend && npm install && npm run dev   # http://localhost:5173
```

## Roadmap · 개발 계획

1. ✅ **Skeleton · 뼈대** — Compose, broker, DB, backend, CI
2. ✅ **Live telemetry · 실시간 텔레메트리** — 3 simulated robots, state storage, WebSocket, live map
3. ✅ **Commissioning UI · 세팅 화면** — floor plan and scale, racks/stop points/no-go polygons, WMS location codes (CSV import), robot registration with per-robot credentials, 9 validation checks, versioned publish over retained `config` with per-robot `config/ack`
4. ⬜ **Orders & assignment · 주문과 배정** — fake WMS, `POST /api/wms/orders` (idempotent), A* path cost, assignment loop with row locking, ack timeout and re-assignment, WMS webhook
5. ⬜ **Security · 보안** — TLS 8883, per-robot credentials, JWT roles, HMAC, audit log, automated "spoofing is blocked" test
6. ⬜ **Operations · 운영 기능** — alerts, charging rules, maintenance mode, robot detail page, fleet pause
7. ⬜ **Azure deployment · 배포** — Container Apps, Azure Database for PostgreSQL, Key Vault, Event Grid MQTT broker
8. ⬜ **Optional · 선택** — packaging-line dashboard from virtual PLC signals

## Limits · 한계

The demo robots follow fixed waypoint loops and newly registered robots park at their home charger until phase 4 gives them orders (no SLAM, no collision avoidance yet). One warehouse, one draft at a time, map origin fixed at the plan's top-left corner, and no login until phase 5.
데모 로봇은 정해진 경로만 돌고, 새로 등록한 로봇은 4단계에서 주문을 받기 전까지 충전소에 서 있습니다(SLAM·충돌 회피 없음). 창고는 하나, 초안도 한 번에 하나, 원점은 도면 왼쪽 위로 고정이며, 5단계 전까지 로그인이 없습니다.
