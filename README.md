# Warehouse Robot Fleet · 가상 창고 로봇 관제 시스템

[![CI](https://github.com/Dongjeen/warehouse-robot-fleet/actions/workflows/ci.yml/badge.svg)](https://github.com/Dongjeen/warehouse-robot-fleet/actions/workflows/ci.yml)

Virtual AMR (autonomous mobile robot) fleet for a warehouse: simulated robots publish their state over **MQTT**, a **FastAPI** backend validates and stores it in **PostgreSQL**, and a **React** dashboard shows every robot moving on the warehouse map in real time. A **commissioning (setup) screen** brings a new site online: floor plan and scale, racks and stop points, WMS location codes, robot registration with per-robot credentials, then a validated, versioned layout pushed to every robot. A **(fake) WMS sends orders**; the backend turns each location code into a stop point, gives the job to the robot with the shortest **A\* path** that has enough battery, follows it through acks and progress events, **re-assigns** it when a robot fails or never answers, and reports every status change back to the WMS by **webhook**. Everything is **secured end to end**: MQTT over TLS with a private CA and per-robot accounts, JWT login with roles on the dashboard, HMAC-signed WMS requests and webhooks, and a tamper-evident audit log, with an automated attack test in CI. **Operations** tools keep the fleet running day to day: alerts (low battery, no response for 30 s, late orders), charging rules, maintenance mode, a page per robot, and a pause button for one robot or the whole fleet. A **packaging-line dashboard** reads virtual **PLC** signals (PackML tags over MQTT) from two lines and shows **OEE** (availability × performance × quality), where the time went, a stop timeline, a Pareto of stop reasons and rejects by cause; operators give unexplained stops their real reason, and the dashboard can never send anything to a machine.

실제 로봇 없이 노트북 한 대로, 가상 로봇들이 **MQTT**로 상태를 보내고 **FastAPI** 백엔드가 검증·저장한 뒤 **React** 웹 지도에 실시간으로 그리는 창고 로봇 관제 시스템입니다. **세팅(커미셔닝) 화면**에서 도면과 축척, 선반·정차 지점, WMS 로케이션 코드, 로봇 등록(로봇별 접속 정보)을 정하고, 검증을 통과한 레이아웃을 버전으로 배포해 모든 로봇에 내려보냅니다. **가짜 WMS가 주문을 보내면** 백엔드가 로케이션 코드를 정차 지점으로 바꾸고, **A\* 경로 거리**가 가장 짧고 배터리가 충분한 로봇에게 작업을 주며, 응답(ack)과 진행 이벤트를 따라가다 로봇이 실패하거나 대답하지 않으면 **다른 로봇에 재배정**하고, 모든 상태 변화를 **웹훅**으로 WMS에 돌려줍니다. 자체 CA로 MQTT를 TLS로 암호화하고 로봇마다 계정을 따로 주며, 대시보드는 JWT 로그인과 역할로, WMS 요청과 웹훅은 HMAC 서명으로 지키고, 감사 로그는 변조를 알아챌 수 있게 했습니다. 위조 요청이 막히는지는 CI의 공격 테스트가 매번 확인합니다. **운영 기능**으로 경고(배터리 부족, 30초 무응답, 늦어지는 주문), 충전 규칙, 정비 모드, 로봇별 상세 화면, 로봇 한 대 또는 전체 일시정지를 제공합니다. **포장 라인 대시보드**는 포장 라인 2개의 가상 **PLC 신호**(MQTT로 오는 PackML 태그)를 읽어 **OEE**(가동률 × 성능 × 품질), 시간 손실, 정지 타임라인, 정지 사유 파레토, 원인별 불량을 보여 줍니다. 사유 없이 멈춘 정지는 운영자가 사유를 입력하고, 대시보드에서 기계로는 아무것도 보낼 수 없습니다.

![Live dashboard: orders from the fake WMS, each robot driving its A* route to a rack slot and on to a pack station](docs/demo.gif)

> **Status / 진행 상황:** Done: phases 1–6 and 8 — live telemetry and map, the commissioning screens, WMS orders with robot assignment, security (TLS, login and roles, signed WMS calls, audit log), operations (alerts, charging rules, maintenance, pause) and the packaging-line OEE dashboard. Phase 7 (Azure deployment) is skipped for now so the project costs nothing to run; everything runs locally with Docker Compose ([roadmap](#roadmap--개발-계획)).
> 1–6단계와 8단계(실시간 지도 + 세팅 화면 + WMS 주문 배정 + 보안 + 운영 기능 + 포장 라인 OEE 대시보드) 완료. 7단계 Azure 배포는 비용이 들어 지금은 하지 않았고, 모두 Docker Compose로 로컬에서 실행됩니다.

---

## Architecture · 구조

```mermaid
flowchart LR
  subgraph Robots["Simulator (paho-mqtt)"]
    R1[AMR-01]
    R2[AMR-02]
    R3[AMR-03]
  end
  R1 & R2 & R3 -- "MQTT over TLS 8883<br/>telemetry 1 Hz · status (LWT) · events · acks" --> B[(Mosquitto<br/>TLS · per-robot accounts · ACL)]
  PKI["pki (one-shot)<br/>dev CA + broker cert"] -.-> B
  B -- "subscribe wh/site01/robots/+/#<br/>and wh/site01/lines/+/#" --> API[FastAPI backend<br/>aiomqtt · Pydantic<br/>dispatcher · A*]
  API --> DB[(PostgreSQL<br/>robots · layouts · orders · tasks<br/>webhook outbox · users · audit log<br/>line minutes · line stops)]
  API -- "WebSocket /ws/live<br/>(token as first message)" --> UI[React dashboard<br/>login · live map · orders · audit]
  UI -- "REST /api/* + JWT (role)" --> API
  Setup["Setup screen<br/>(admin only)"] -- "REST /api/setup/*" --> API
  API -- "retained config · cmd assign_task / cancel_task" --> B
  WMS["Fake WMS<br/>(own service)"] -- "POST /api/wms/orders<br/>HMAC-signed, idempotent" --> API
  API -- "webhook: order status (HMAC-signed)" --> WMS
  PLC["PLC gateway (sim)<br/>PKG-L1 · PKG-L2"] -- "MQTT over TLS<br/>PackML tags 1 Hz · status (LWT)<br/>write-only account" --> B
  UI -- "REST /api/lines (OEE, stops)" --> API
```

- **Robots only talk to the broker; the browser only talks to the backend.** Broker credentials never reach the browser, and the simulator can later be swapped for a real robot SDK without touching the UI.
  로봇은 브로커하고만, 브라우저는 백엔드하고만 통신합니다. 브로커 계정이 브라우저로 나가지 않고, 시뮬레이터를 실제 로봇 SDK로 바꿔도 화면은 그대로입니다.
- **One message contract** (`shared/fleet_schemas`) is imported by both the simulator and the backend.
  MQTT 메시지 형식은 `shared/fleet_schemas` 한 곳에서 정의하고 시뮬레이터와 백엔드가 같이 씁니다.

| Part · 부분 | Tech · 기술 |
| --- | --- |
| Robot simulator · 가상 로봇 | Python 3.12, paho-mqtt 2.2 (`CallbackAPIVersion.VERSION2`) |
| Broker · 브로커 | Eclipse Mosquitto 2 — TLS only (8883), no anonymous access, per-robot passwords, topic ACL |
| Security · 보안 | private CA made by OpenSSL at start-up, PyJWT (HS256), PBKDF2 passwords, HMAC-SHA256 request signing, hash-chained audit log with a PostgreSQL append-only trigger |
| Backend · 백엔드 | FastAPI, aiomqtt 2.5.1 (pinned), Pydantic 2, SQLAlchemy 2 (async, psycopg 3), Alembic |
| Setup screen · 세팅 화면 | React SVG editor in meters (draw, drag, resize, polygons, grid snap) — no extra libraries |
| Orders · 주문 배정 | A\* on the layout's occupancy grid (8 directions, no corner cutting, string-pulled), PostgreSQL row locks + partial unique indexes, transactional outbox for webhooks |
| Fake WMS · 가짜 WMS | small FastAPI service (`wms/`): sends orders, receives webhooks, shows them on a page |
| Packaging lines · 포장 라인 | virtual PLC gateway (`plc/`, paho-mqtt) sending OMAC PackML-style tags; OEE, stops and rejects per minute in PostgreSQL; zoneinfo for shift boundaries |
| Database · DB | PostgreSQL 16 |
| Dashboard · 대시보드 | React 19, TypeScript, Vite, SVG map in meters |
| Run · 실행 | Docker Compose, GitHub Actions CI |

## Quick start · 실행 방법

Requirements: Docker Desktop (or Docker Engine with Compose v2). 필요한 것: Docker Desktop.

```bash
git clone https://github.com/Dongjeen/warehouse-robot-fleet.git
cd warehouse-robot-fleet
./scripts/new-env.sh          # .env with random secrets, prints the 3 login passwords · 무작위 비밀값으로 .env 생성
# (or: cp .env.example .env    # placeholder values for a quick look · 예시 값 그대로)
docker compose up --build
```

Log in at http://localhost:8080 as `admin`, `operator` or `viewer` (passwords in `.env`: `FLEET_*_PASSWORD`). The first start also makes the TLS certificates.
http://localhost:8080 에서 `admin`, `operator`, `viewer`로 로그인합니다(비밀번호는 `.env`의 `FLEET_*_PASSWORD`). 처음 켤 때 TLS 인증서도 만들어집니다.

Upgrading from phase 4: phase 5 needs new `.env` values (`JWT_SECRET`, `MQTT_DEMO_ROBOT_SECRET`, `WMS_HMAC_SECRET`, `WMS_WEBHOOK_SECRET`, the three passwords). Easiest: `docker compose down -v && rm .env && ./scripts/new-env.sh`. Compose names any missing value when you start it.
4단계에서 올라오는 경우 `.env`에 새 값이 필요합니다. 가장 쉬운 방법은 위 명령으로 새로 만드는 것입니다.

Upgrading from phase 5: no new `.env` values; `docker compose up --build` adds the new tables by itself (migration `0005`).
5단계에서 올라오는 경우 `.env`는 그대로 두고 `docker compose up --build`만 하면 됩니다(새 표는 자동으로 추가).

Upgrading from phase 6: phase 8 needs one new `.env` value, the secret the PLC gateways' broker passwords come from. Add it and rebuild (the new tables are added by migration `0006`):
6단계에서 올라오는 경우 `.env`에 값 하나(PLC 게이트웨이 비밀번호용 비밀값)를 추가하고 다시 빌드합니다.

```bash
echo "MQTT_DEMO_PLC_SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
docker compose up -d --build
```

| Open · 주소 | What · 내용 |
| --- | --- |
| http://localhost:8080 | Live dashboard · 실시간 대시보드 |
| http://localhost:8080/#/orders | Orders screen · 주문 화면 |
| http://localhost:8080/#/lines | Packaging lines: OEE, stop timeline, stop reasons, rejects · 포장 라인 대시보드 |
| http://localhost:8080/#/robots/AMR-01 | Robot page: battery history, alerts, pause / charger / maintenance buttons · 로봇 상세 화면 |
| http://localhost:8080/#/setup | Setup screen (admin) · 세팅 화면 |
| http://localhost:8080/#/audit | Audit log and hash-chain check (admin) · 감사 로그 |
| http://localhost:8090 | Fake WMS: orders it sent and the status the webhook reported · 가짜 WMS |
| http://localhost:8000/docs | API docs (Swagger) · API 문서 |
| `localhost:8883` | MQTT broker over TLS (MQTT Explorer, user `backend`, CA from `./scripts/export-ca.sh`) · MQTT 브로커(TLS) |

Stop with `Ctrl+C`, or `docker compose down` (add `-v` to wipe the database). 종료는 `Ctrl+C` 또는 `docker compose down` (`-v`를 붙이면 DB도 지웁니다).

Try these · 해 볼 것:

```bash
docker compose stop simulator     # robots turn grey "Offline" (Last Will) · 로봇이 오프라인으로 바뀜
docker compose start simulator    # they come back · 다시 온라인
SIM_FAST_DRAIN=AMR-02=8 docker compose up -d simulator  # AMR-02 drains 8x faster → battery alerts, charging rules · 배터리 경고와 충전 규칙
SIM_LINK_DROP=AMR-03:60:40 docker compose up -d simulator  # AMR-03 goes silent for 40 s every 100 s → "no response" alert · 통신 끊김 경고
python3 scripts/smoke-ops.py      # pause, maintenance, robot page, radio outage (also runs in CI) · 운영 기능 자동 테스트
PLC_EVENT_SCALE=6 docker compose up -d plc   # packaging lines stop 6x as often (and 6x shorter) · 라인 정지를 자주
python3 scripts/smoke-lines.py    # PLC tags, OEE, stop reasons by role, gateway ACL (also runs in CI) · 포장 라인 자동 테스트
./scripts/acl-demo.sh             # AMR-02 tries to spoof AMR-01's telemetry → blocked · 남의 토픽 쓰기 차단 시연
python3 scripts/smoke-security.py # every attack in the Security section, one line each · 보안 공격 테스트
./scripts/smoke-setup.sh          # whole setup flow end to end (also runs in CI) · 세팅 전체 흐름 자동 테스트
curl -X POST "localhost:8090/send?count=10"   # the fake WMS sends 10 orders now · 주문 10건 바로 보내기
./scripts/smoke-orders.sh         # 11 orders end to end incl. webhooks (CI runs it at SIM_TIME_SCALE=5) · 주문 전체 흐름 자동 테스트
```

The fake WMS sends an order every 20 s on its own (`WMS_AUTO_ORDERS_EVERY_S`, 0 = off). 가짜 WMS는 20초마다 주문을 하나씩 보냅니다(0이면 끔).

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
| At least one drop-off point (orders need one) | warning |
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
- **Per-robot passwords without a broker restart.** The plain password is generated, shown once and never stored (demo robots get one derived per robot, see [Security](#security--보안)); the backend keeps a PBKDF2-SHA512 hash in Mosquitto's own `$7$` format and writes `robots.passwd` to a volume shared with the broker. The broker's entrypoint merges it and sends itself `SIGHUP` when it changes. Re-issuing a password makes the old one fail on the next login (the smoke test checks this).
  비밀번호는 한 번만 보여주고 해시만 저장합니다. 브로커는 재시작 없이 계정 파일을 다시 읽습니다. 재발급하면 옛 비밀번호로는 새로 접속할 수 없습니다.
- **Slots are bay × level.** The WMS code format `A-03-02` has three parts, so a slot is rack letter, bay along the rack and level up the rack; all levels of a bay share one stop point in the aisle, 0.6 m in front of the rack face on the chosen side. (The first design draft used level × side; a bay number fits the three-part code better.)
  코드 형식이 세 부분이라 칸은 선반 글자·베이·단으로 정했습니다. 같은 베이의 모든 단은 통로의 같은 정차 지점을 씁니다.
- **Uploads are checked by content.** Floor plans are accepted only when the first bytes say PNG or JPEG (SVG is refused because it can carry script), at most 8 MB, and served with `nosniff` and a strict CSP.
  도면은 파일 내용(앞부분 바이트)으로 PNG/JPEG만 받습니다. SVG는 스크립트를 담을 수 있어 받지 않습니다.

## Orders & assignment · 주문과 배정

An order from the WMS only says *which location* (`A-03-02`). The backend turns that into a job a robot can drive, picks the robot, and keeps the WMS informed until the item is at a pack station.
WMS 주문에는 로케이션 코드(`A-03-02`)만 있습니다. 백엔드가 이것을 로봇이 갈 수 있는 작업으로 바꾸고, 로봇을 고르고, 물건이 포장대에 도착할 때까지 WMS에 상태를 알려줍니다.

```mermaid
sequenceDiagram
  participant W as Fake WMS
  participant API as Backend (dispatcher)
  participant R as Robot AMR-02
  W->>API: POST /api/wms/orders {wms_order_id, location_code} + HMAC signature
  API-->>W: 201 (same id again → 200, Idempotent-Replayed)
  Note over API: location → stop point, nearest drop-off<br/>A* cost per free robot, lock rows, insert task
  API->>R: cmd assign_task (routes to pickup, drop-off, home)
  R-->>API: cmd/ack accepted
  R-->>API: events task_at_pickup · task_picked · task_completed
  API-->>W: signed webhook for every status change (outbox, retried)
```

![Orders screen: an order the first robot never answered, re-queued and delivered by another robot](docs/orders.png)

**Which robot gets the order · 배정 규칙** (`backend/app/orders/planner.py`, unit tested):

1. Every second, and right away when an order arrives or a robot becomes free, waiting orders are taken by priority (9 first), then oldest first.
   1초마다, 그리고 주문이 들어오거나 로봇이 비면 바로, 우선순위 높은 순·먼저 온 순으로 봅니다.
2. A robot can take it if it is online, has no task, has applied the published layout, isn't in an error state and its battery is above its return level (a robot topping up on the charger counts if it is above its warning level).
   온라인, 작업 없음, 최신 레이아웃 적용, 오류 아님, 배터리가 복귀 기준보다 높은 로봇만 후보입니다.
3. Cost = **A\* path length** robot → pickup + pickup → drop-off, on the same occupancy grid the setup screen uses for its reachability check. Straight-line distance would send the robot on the other side of a 22 m rack.
   비용은 직선이 아니라 선반과 진입 금지 구역을 돌아가는 **A\* 경로 길이**입니다.
4. A robot whose battery would end below its return level after the job **and the drive home** is left out (0.1 % per meter, `BATTERY_PCT_PER_M`).
   작업과 충전소 복귀까지 마친 뒤 배터리가 복귀 기준 아래로 떨어질 로봇은 뺍니다.
5. Lowest cost wins. The order screen shows, for a waiting order, why each robot was skipped ("busy", "battery would drop to 17 %", ...).
   비용이 가장 낮은 로봇이 받습니다. 대기 중인 주문은 로봇별로 왜 못 받았는지 화면에 보입니다.

**When something goes wrong · 실패 처리**

| Situation · 상황 | What happens · 처리 |
| --- | --- |
| No `cmd/ack` within 3 s | the **same `cmd_id`** is sent again, twice (robots handle a cmd_id once, so a lost ack can't start the job twice) |
| Still no answer | task `timed_out`, a `cancel_task` goes to that robot in case it wakes up late, the robot gets no work for 60 s, the order is **re-queued** and the next robot that hasn't failed it takes it |
| Robot refuses (busy, expired, other layout version) or reports `task_failed` before pickup | order re-queued |
| Robot goes offline, or fails, **after it picked the item** | order **failed** — the item is on that robot, so someone has to go and look (no silent hand-over) |
| 3 failed attempts, or every robot failed it | order failed, alert on the dashboard |
| Robot reports a task the backend already closed (it was offline) | backend sends `cancel_task` |

### Design decisions · 설계 결정

- **One active task per robot, enforced by the database.** The assignment runs in one transaction that locks the order (`FOR UPDATE SKIP LOCKED`) and the robot row (`FOR UPDATE`). On top of that, two *partial unique indexes* on `tasks` (`robot_id` and `order_id` `WHERE status IN ('sent','accepted','picking','delivering')`) make a double assignment impossible even if two dispatchers ran at once.
  배정은 주문 행과 로봇 행을 잠그는 한 트랜잭션에서 하고, 부분 유니크 인덱스로 "로봇 하나에 작업 하나"를 DB가 보장합니다.
- **Idempotent intake.** `wms_order_id` is unique and the request body is hashed: the same order sent twice comes back as the first one (`200`, `Idempotent-Replayed: true`), the same id with different content is a `409`. Two identical requests at the same instant are caught by the unique constraint.
  같은 주문을 두 번 보내도 한 번만 저장하고, 같은 ID에 내용이 다르면 409로 거부합니다.
- **Status changes in one function.** `orders/states.py` lists the allowed transitions; every change goes through `set_status`, which writes the timeline entry and the webhook in the same transaction. A late MQTT message can't move a completed order back to assigned, and a missing event is filled in (`task_picked` without `task_at_pickup` passes through *picking*).
  상태 변경은 한 함수에서만 하고 허용되지 않은 전환은 거부합니다. 빠진 단계는 순서대로 채웁니다.
- **Transactional outbox for webhooks.** The webhook row is written with the status change, and a background loop POSTs it, HMAC-signed, with back-off (1, 2, 4 … 60 s). A crash can't lose or invent a notification, and per order the WMS never sees an older status after a newer one. The fake WMS drops repeated `event_id`s.
  웹훅은 상태 변경과 같은 트랜잭션에 저장해 두었다가 보내므로 서버가 죽어도 빠지거나 거짓 알림이 생기지 않고, 주문별 순서도 지켜집니다.
- **The backend plans, the robot follows.** Routes are computed on the server (A\*, then *string pulling* so the robot drives a few straight legs instead of a grid staircase) and sent with the command. Swapping the simulator for a real robot SDK means mapping these points to its navigation goals.
  경로는 서버가 계산해 명령에 담고, 로봇은 그 점들을 따라갑니다.
- **Time is injectable.** The dispatcher takes a clock, so the tests drive ack timeouts and webhook retries without sleeping.
  배정 엔진은 시계를 주입받아서 테스트가 실제로 기다리지 않고 타임아웃을 확인합니다.

**Order states · 주문 상태:** `received → assigned → picking → delivering → completed`, with `requeued` (back in the queue), `failed` and `cancelled`.

Try it · 해 보기:

```bash
curl -X POST "localhost:8090/send?count=10"     # 10 orders from the fake WMS
open http://localhost:8080/#/orders               # or use "Create order" / "10 random orders" there
# a robot that never answers: watch its orders move to the others (restarting the simulator
# resets the robots, so orders they were carrying fail — that's the "item on board" rule)
SIM_DEAF_ROBOTS=AMR-02 docker compose up -d simulator
SIM_FAIL_PCT=20 docker compose up -d simulator   # 20 % of pickups fail ("item not found") → re-queued
SIM_TIME_SCALE=3 docker compose up -d simulator  # everything 3x faster
```

## Operations · 운영 기능

What an operator needs once the robots are working: know when something is wrong, keep batteries out of trouble, take a robot out for repair, and stop everything when someone walks into an aisle.
로봇이 일하기 시작한 뒤 운영자에게 필요한 것: 문제를 바로 알아채고, 배터리가 바닥나지 않게 하고, 수리할 로봇을 빼고, 사람이 통로에 들어가면 전부 세우는 것.

![Dashboard with the fleet bar, a robot in maintenance and open alerts](docs/operations.png)

**Alerts · 경고** — opened and closed by rules that run every second ([`app/ops/alerts.py`](backend/app/ops/alerts.py)). One open alert per problem (kind + robot + order); each opening is also an event in the robot's history.
규칙이 1초마다 돌며 경고를 열고 닫습니다. 같은 문제는 하나만 열리고, 열릴 때마다 로봇 이력에도 남습니다.

| Alert · 경고 | Opens when · 열리는 조건 | Closes · 닫힘 |
| --- | --- | --- |
| Battery low / empty · 배터리 부족 | below the robot's own warning level / at its return level (set per robot on the setup screen), not charging | 5 % above the level, or charging |
| No response · 응답 없음 | nothing heard for **30 s** (robots in maintenance don't count: they may be switched off) | the next telemetry |
| Order late · 주문 지연 | a task runs longer than 1.5 × (route length ÷ speed + 15 s at the stops) + 30 s; **time on pause doesn't count** | the task ends |
| Robot error · 로봇 오류 | the robot reports status `error` | status changes |
| Chargers full · 충전소 부족 | a robot needs to charge and every charger spot is taken | it gets a spot |
| Order failed, command not answered, layout refused · 주문 실패 등 | it happened | an operator acknowledges it |

**Charging rules · 충전 규칙** ([`app/ops/charging.py`](backend/app/ops/charging.py)) — every robot has its own spot on its home charger, plus one spare spot per charger that nobody calls home.
로봇마다 자기 충전 자리가 있고, 충전소마다 주인 없는 여분 자리가 하나 있습니다.

- **Below the warning level** (30 %): no new orders; it finishes the current one and drives to its spot. 경고 기준 아래: 새 주문을 받지 않고, 하던 일을 마친 뒤 충전하러 갑니다.
- **At the return level** (20 %): it gives the order back (the order goes back in the queue for another robot, without counting as a failed attempt) and goes now. With the item already on board it finishes the delivery first, because handing it over is impossible and dropping it would fail the order. 복귀 기준 이하: 주문을 돌려주고(다른 로봇이 받음, 실패 횟수에 안 셈) 바로 갑니다. 물건을 이미 실었으면 배달부터 끝냅니다.
- **Own spot taken**: the nearest free spare spot; none free → it waits on a free cell next to the chargers and takes the first spot that frees up. 자기 자리가 차 있으면 가까운 여분 자리로, 그마저 없으면 충전소 옆에서 기다립니다.
- Back to work once it is 20 % above the warning level, so it doesn't leave with just enough for one order and come straight back. 경고 기준보다 20 % 더 차야 다시 일을 받습니다.

**Pause and maintenance · 일시정지와 정비** — operator or admin only, and every press is in the audit log with the user's name.
운영자 이상만 누를 수 있고, 누를 때마다 감사 로그에 이름과 함께 남습니다.

| Button · 버튼 | What happens · 동작 |
| --- | --- |
| Pause fleet · 전체 일시정지 | every robot stops where it is and keeps its order; WMS orders still arrive and wait; nothing is assigned until resume. 모든 로봇이 그 자리에 멈추고 주문은 유지, 새 주문은 대기. |
| Pause / Resume (robot page) · 로봇 정지 | the same for one robot. 로봇 한 대만. |
| Maintenance mode · 정비 모드 | the robot stops and gets no orders; an order it hasn't picked up yet goes back in the queue. Refused while it carries an item. "End maintenance" puts it back to work. 멈추고 주문을 받지 않으며, 아직 집지 않은 주문은 대기열로. 물건을 실은 중에는 거부. |
| Send to charger · 충전소로 보내기 | drives to its spot and charges until full before taking orders again. 자기 자리로 가서 끝까지 충전. |

The robot is told with a `pause` / `resume` command, and its own telemetry (`status: "paused"`) is the proof: a robot that should be paused but still moves gets the command again every 3 s, and the other way round. The hold is stored in the database, so it survives a backend restart. While a robot is held, its task's clock stops (`tasks.paused_s`), so a paused order is never "late" or timed out.
로봇에는 `pause`/`resume` 명령으로 알리고, 로봇이 보내는 상태(`paused`)로 확인합니다. 멈춰야 할 로봇이 계속 움직이면 3초마다 다시 보냅니다. 정지 상태는 DB에 저장되어 백엔드를 다시 켜도 유지되고, 멈춘 시간은 주문 지연·시간 초과 계산에서 빠집니다.

![Robot page: state, current order, battery over the last hour with its warning and return levels, alerts and events](docs/robot.png)

**Simulator switches for demos · 시연용 시뮬레이터 스위치:** `SIM_FAST_DRAIN=AMR-02=8` (one robot drains 8x faster), `SIM_LINK_DROP=AMR-03:60:40` (after 60 s, 40 s of radio silence, repeating; the robot stays connected, so only the silence tells). `scripts/smoke-ops.py` uses the second one in CI to check that the "no response" alert opens after 30 s and closes by itself.

## Packaging lines · 포장 라인 (OEE)

The robots feed a packaging plant, so the last screen looks at the lines themselves: is each line running, how well, and why not. A virtual **PLC gateway** (`plc/plc_sim.py`) plays two lines, a stand-up pouch line and a flat-bag line, and sends their signals once per second. The backend turns them into production per minute and a list of stops, and `#/lines` shows **OEE** for the current shift or the last 1 / 8 / 24 hours.
로봇이 포장 공장에 자재를 대는 상황을 가정하고, 마지막 화면은 포장 라인 자체를 봅니다. 가상 **PLC 게이트웨이**가 파우치 라인과 평판 봉투 라인 2개의 신호를 1초마다 보내고, 백엔드가 분 단위 생산량과 정지 목록으로 바꾸며, `#/lines` 화면이 현재 근무조 또는 최근 1/8/24시간의 **OEE**를 보여 줍니다.

![Packaging lines: OEE per line, where the time went, state timeline, Pareto of stop reasons, rejects, stops waiting for a reason](docs/lines.png)

**The signals · PLC 신호** follow OMAC **PackML** (ISA-TR88), the state model and tag names packaging machines commonly expose. A real plant would read them from the PLC over OPC UA or Modbus with an edge gateway; here the gateway is simulated and publishes them over MQTT ([`shared/fleet_schemas/plc.py`](shared/fleet_schemas/plc.py)):
신호는 포장 기계가 흔히 쓰는 **PackML** 상태 모델과 태그 이름을 따릅니다. 실제 공장이라면 엣지 게이트웨이가 OPC UA나 Modbus로 PLC에서 읽을 값을, 여기서는 가상 게이트웨이가 MQTT로 보냅니다.

| PackTag | Field | Meaning · 의미 |
| --- | --- | --- |
| `Status.StateCurrent` | `state` | `execute` (producing), `idle`, `held` (fault, e-stop, roll change), `suspended` (no film, case packer full), `stopped` (changeover), `aborted` |
| `Status.CurMachSpeed` / `MachSpeed` | `cur_speed_ppm` / `rated_speed_ppm` | packs per minute now / rated for this product |
| `Admin.ProdProcessedCount` / `ProdDefectiveCount` | `processed_count` / `defective_count` | cumulative counters since the PLC started, rejects also by cause (`seal`, `print`, `weight`, `zipper`) |
| `Admin.StopReason.ID` | `stop_reason` | 1xx machine faults, 2xx material (starved / blocked), 3xx changeovers, 4xx planned stops; 0 = none given |

**OEE · 설비 종합 효율** ([`backend/app/lines/oee.py`](backend/app/lines/oee.py), unit tested):

```text
planned production time = running time + unplanned stop time        (planned stops are left out)
Availability = running time / planned production time                 가동률
Performance  = packs made / packs at rated speed for the running time  성능
Quality      = good packs / packs made                                 품질
OEE          = Availability × Performance × Quality
```

The screen also shows the same numbers as lost time ("where the time went"): unplanned stops, slow running and time spent making rejects, next to fully productive time. Time without PLC data is neither running nor stopped and is shown on its own.
같은 값을 잃어버린 시간으로도 보여 줍니다(계획에 없던 정지, 느린 운전, 불량을 만든 시간, 온전히 생산한 시간). PLC 데이터가 없던 시간은 운전도 정지도 아닌 별도 항목입니다.

**Stops · 정지:** every time a line isn't producing is a stop with a reason: *unplanned* (faults, material, changeovers and roll changes: they count against availability) or *planned* (scheduled break, no production scheduled, cleaning: left out of OEE). A line that stops without a reason code (someone pressed stop on the HMI) is filed as **900 "unknown"** and highlighted; an **operator** picks the real reason from the list, and the change goes to the audit log while the PLC's own reason stays in the record. Turning a stop into a *planned* one raises the availability figure, so only an **admin** may do that.
라인이 생산하지 않는 모든 시간은 사유가 있는 정지입니다. 계획에 없던 정지(고장, 자재, 제품 교체)는 가동률을 깎고, 계획된 정지(휴식, 생산 계획 없음, 청소)는 OEE에서 빠집니다. 사유 없이 멈추면 **900 "원인 불명"**으로 기록되고, **운영자**가 실제 사유를 고르면 감사 로그에 남습니다(PLC가 보낸 원래 사유도 보존). 정지를 "계획된 정지"로 바꾸면 가동률이 좋아 보이므로 **관리자**만 할 수 있습니다.

**Alerts · 경고** (in the same alert list as the robots'): a line stopped (unplanned) for more than **3 minutes**; no PLC data for **30 s**; rejects above **3 %** over the last 10 minutes (at least 100 packs; it closes below 2 %).
경고: 계획에 없던 정지가 3분 넘게 이어질 때, PLC 데이터가 30초 없을 때, 최근 10분 불량률이 3 %를 넘을 때(100개 이상일 때만 판단, 2 % 아래로 내려가면 닫힘).

### Design decisions · 설계 결정

- **Cumulative counters, not "packs since last message".** The backend takes the difference between two messages, so a lost message loses nothing. A new `boot_id` tells it the PLC restarted and its counters began again at 0; the first message ever only sets the baseline.
  PLC 카운터는 누적값이라 두 메시지의 차이로 계산합니다. 메시지 하나를 잃어도 수량은 빠지지 않고, `boot_id`가 바뀌면 PLC 재시작(카운터 0부터)으로 봅니다.
- **Time belongs to the state before the message**, split into calendar minutes with the ideal output for that time (rated speed × time), because the rated speed changes with the product. A gap over 5 s counts as no data, not as running. Tags stamped more than 2 minutes away from the server clock are refused, so a PLC with a wrong clock can't put production into the wrong hour.
  두 메시지 사이의 시간은 앞 메시지의 상태로 계산하고, 제품마다 정격 속도가 달라서 분마다 이론 생산량을 함께 저장합니다. 5초가 넘는 공백은 운전이 아니라 "데이터 없음"이고, 서버 시계와 2분 넘게 차이 나는 메시지는 받지 않습니다.
- **Downtime is computed from the stops, production from the minutes.** That way a stop that gets a new reason (unknown → cutter jam, or unplanned → planned by an admin) changes the OEE of every window it touches, without rewriting stored minutes.
  정지 시간은 정지 목록에서, 생산량은 분 단위 표에서 계산합니다. 그래서 정지 사유를 고치면 관련된 모든 기간의 OEE가 저장값을 고치지 않고도 바로 바뀝니다.
- **Read only towards the machines.** There is no command topic for a line and no API route that writes to one; each gateway's broker account (its own password, from a secret separate from the robots') may publish its own line's tags and status and subscribe to nothing. Starting or stopping a machine stays on its HMI, in line with keeping the control network separate from the reporting side (IEC 62443 zones). `scripts/smoke-lines.py` checks this against the running broker.
  라인에는 명령 토픽도, 쓰기 API도 없습니다. 게이트웨이 계정은 자기 라인 태그와 상태만 쓸 수 있고 아무것도 구독할 수 없습니다. 기계를 켜고 끄는 일은 현장 HMI에 남겨 제어망과 보고용 시스템을 분리합니다.
- **Shifts in the plant's time zone.** `PLANT_TZ` and `SHIFT_STARTS` (default `UTC`, `06:00,14:00,22:00`) define "this shift", with daylight saving handled by `zoneinfo`; the screen shows times in that zone.
  근무조 경계는 공장 시간대(`PLANT_TZ`, `SHIFT_STARTS`) 기준이고, 화면 시각도 그 시간대로 보여 줍니다.

**Simulator switches · 시뮬레이터 스위치:** `PLC_EVENT_SCALE=6` (stops 6x as often and 6x shorter; production itself stays real time), `PLC_DEMO_STOP=PKG-L1:15:20` (after 15 s, one 20 s stop without a reason code, which CI classifies).

## MQTT topics · 토픽

All topics follow `wh/{site}/robots/{robot_id}/...`. 모든 토픽은 한 가지 틀을 씁니다.

| Topic end | Direction | QoS | Retain | Payload |
| --- | --- | --- | --- | --- |
| `telemetry` | robot → server | 0 | no | position, heading, speed, battery, status, `seq` — every second |
| `status` | robot → server | 1 | yes | `online` on connect, `offline` as Last Will |
| `events` | robot → server | 1 | no | task progress: `task_at_pickup`, `task_picked`, `task_completed`, `task_failed` (+ `task_id`); `trip_arrived` (+ `trip_id`) at the end of a `go_to` |
| `config` | server → robot | 1 | **yes** | published layout version + this robot's settings (speed, battery levels, home charger pose), with a `config_id` |
| `config/ack` | robot → server | 1 | no | `config_id` and layout version the robot applied |
| `cmd` | server → robot | 1 | no | `assign_task` (pickup, drop-off, three routes), `cancel_task`, `go_to` (route to a charger or waiting point), `pause`, `resume`, with `cmd_id` and `expires_at`. Only the backend account may write here |
| `cmd/ack` | robot → server | 1 | no | `cmd_id`, accepted or refused with a reason |

Packaging lines use `wh/{site}/lines/{line_id}/...` with `tags` (PLC gateway → server, QoS 0, every second: PackML state, speed, cumulative counters, stop reason, product, work order) and `status` (QoS 1, retained, `offline` as Last Will). There is no topic towards a line. 포장 라인은 `tags`와 `status` 두 토픽만 있고, 라인 쪽으로 가는 토픽은 없습니다.

```json
{"ts": "2027-01-05T09:12:03.120Z", "seq": 18233, "x": 12.5, "y": 4.0, "heading_deg": 90,
 "speed_mps": 1.2, "battery_pct": 67.4, "status": "moving", "task_id": "T-41"}
```

A command (`.../AMR-01/cmd`) and its ack · 명령과 응답:

```json
{"cmd_id": "C-3f9a1c0e7b2d", "type": "assign_task", "task_id": "T-41", "order_id": "WMS-33574-011",
 "issued_at": "2027-01-05T09:12:04Z", "expires_at": "2027-01-05T09:13:04Z", "layout_version": 1,
 "pickup": {"x": 15.0, "y": 15.2, "location_code": "C-04-01"}, "dropoff": {"x": 37.0, "y": 20.0, "zone": "PACK-2"},
 "route_to_pickup": [[2.0, 2.03], [7.75, 15.25], [15.0, 15.2]],
 "route_to_dropoff": [[15.0, 15.2], [32.75, 17.25], [37.0, 20.0]],
 "route_home": [[37.0, 20.0], [29.75, 11.75], [7.75, 10.25], [2.0, 2.03]]}

{"cmd_id": "C-3f9a1c0e7b2d", "task_id": "T-41", "ts": "2027-01-05T09:12:04.210Z", "accepted": true, "reason": null}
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

## Security · 보안

The rule from the design: **if one robot, one password or one captured request leaks, nothing else moves.** Every layer below has an automated attack in [`scripts/smoke-security.py`](scripts/smoke-security.py), which runs in CI on every push.
설계 원칙은 하나입니다. **로봇 하나, 비밀번호 하나, 가로챈 요청 하나가 새어도 그 밖의 것은 움직이지 않게 한다.** 아래 모든 방어에는 CI에서 매번 실행되는 공격 테스트가 있습니다.

| Threat · 위협 | Defense · 막는 방법 | Where · 위치 |
| --- | --- | --- |
| Someone reads or changes MQTT traffic · 통신 엿보기·변조 | **TLS only** (8883, TLS 1.2+); the plain 1883 port is gone. A dev CA is made on first start; clients trust *only* that CA and check the host name | `infra/pki`, `infra/mosquitto/mosquitto.conf` |
| A fake broker · 가짜 브로커 | robots and backend refuse any certificate not signed by our CA, before sending a password | `fleet.py`, `sim.py` (`tls_context`) |
| One robot is stolen · 로봇 한 대 탈취 | every robot has **its own password** (demo robots too, derived per robot); the ACL lets a robot write only its own telemetry/status/events/acks and read only its own cmd/config. Only `backend` may send commands | `infra/mosquitto/acl`, `fleet_schemas/demo_credentials.py` |
| A PLC gateway is taken over, or someone tries to command a machine · PLC 게이트웨이 탈취, 기계 명령 | each line's gateway has its own password from a **separate secret** (knowing it gives no robot password); it may only publish its own line's `tags`/`status` and **subscribe to nothing**; there is no command topic or write route for a line | `infra/mosquitto/acl`, `plc.py`, `smoke-lines.py` |
| Fake commands · 가짜 명령 | robots can't write `cmd` at all, even to themselves; robots drop expired commands and repeated `cmd_id`s | ACL, `sim.py` |
| A dashboard user does too much · 화면 권한 남용 | **JWT with a role**, checked on every route: viewer (look) < operator (orders) < admin (setup, users, audit) | `backend/app/auth/deps.py` |
| Stolen access token · 토큰 탈취 | token lives 15 min, only in page memory (not `localStorage`); algorithm pinned to HS256 (`alg: none` and algorithm swaps are refused) | `auth/tokens.py`, `frontend/src/auth.ts` |
| Stolen refresh token · 리프레시 토큰 탈취 | HttpOnly + SameSite=Strict cookie, path `/api/auth` only, stored as SHA-256; **rotated on every use** and a reused old token **ends the whole login** | `auth/users.py` (`rotate`) |
| CSRF / cross-site WebSocket · 사이트 간 요청 위조 | refresh/logout need an `X-Fleet-Client` header a cross-site form can't send; the WebSocket checks `Origin` and wants the token as its first message | `auth/api.py`, `main.py` |
| Password guessing · 비밀번호 대입 | PBKDF2-SHA256 600 000 iterations; 5 wrong passwords per user name (30 per client) in 15 min → `429`; unknown user and wrong password give the same answer in the same time | `auth/passwords.py`, `auth/throttle.py` |
| Someone poses as the WMS · WMS 사칭 | every WMS call is **HMAC-SHA256 signed** over method, path, body hash, timestamp and nonce; > 5 min old → refused; a nonce seen before → refused (replay) | `fleet_schemas/signing.py`, `orders/api.py` |
| Fake status webhooks to the WMS · 가짜 웹훅 | the backend signs webhooks with a second secret; the WMS checks signature, time and nonce | `orders/engine.py`, `wms/wms.py` |
| Bad input · 이상한 입력 | Pydantic on every MQTT and REST input; WMS bodies ≤ 64 KB; uploads checked by content | everywhere |
| Who did it? · 추적 불가 | **append-only, hash-chained `audit_log`**: logins (also failed), refused WMS calls, layout publishes, robot credentials, orders made or cancelled by people, user changes | `backend/app/audit.py` |
| Browser attacks · 브라우저 공격 | CSP (scripts only from this origin), `frame-ancestors 'none'`, `nosniff`, no referrer | `frontend/nginx.conf` |
| Secrets in Git · 비밀값 유출 | `.env` and keys are git-ignored; certificates are made at start-up into Docker volumes; the backend refuses to start with a missing or short secret | `.env.example`, `main.py` (`check_secrets`) |

![Audit log screen: logins, failed logins, refused WMS signatures; the hash chain is checked on the page](docs/audit.png)

### Why it is built this way · 이렇게 만든 이유

- **Own CA, not the system trust store.** The broker certificate (EC P-256, 397 days, names `mqtt`, `localhost`, `127.0.0.1`) is signed by a CA made on your machine. The CA key stays in a volume only the one-shot `pki` container mounts; the broker gets its own key, every client gets just `ca.crt`. Trusting only this CA means even a valid public certificate for "mqtt" can't impersonate the broker. `docker compose down -v` throws the whole PKI away.
  시스템의 공인 CA가 아니라 내 컴퓨터에서 만든 CA 하나만 믿습니다. CA 키는 `pki` 컨테이너만 보고, 브로커는 자기 키만, 로봇은 `ca.crt`만 받습니다.
- **Per-robot passwords for the demo robots too.** Phase 3 gave robots from the setup screen their own password, but the three demo robots shared one, which quietly broke the ACL: AMR-02's password *was* AMR-01's. Now each is `HMAC(secret, robot id)`, so knowing one tells you nothing about another; the broker holds only PBKDF2 hashes. (One X.509 certificate per robot would be the next step; see "Not done yet".)
  3단계까지 데모 로봇 3대는 비밀번호를 같이 써서, AMR-02의 비밀번호로 AMR-01로 로그인할 수 있었습니다. 이제 로봇마다 다릅니다.
- **Short access token + rotating refresh token.** A JWT can't be revoked before it expires, so it lives 15 minutes and sits in memory where an injected script can't simply read it from storage. The long-lived part is the refresh token, which JavaScript can't read at all, is only good once, and can be revoked in the database (logout, disabling a user, changing a role or password ends every open login). Reuse detection: if an already used refresh token shows up again, one of the two holders is a thief, so the whole login family is revoked. Refreshing never extends a login past 12 hours.
  JWT는 만료 전에는 취소할 수 없어서 15분만 살게 하고 메모리에만 둡니다. 오래 사는 리프레시 토큰은 JavaScript가 못 읽는 쿠키에 있고, 한 번 쓰면 바뀌며, 이미 쓴 토큰이 다시 오면 그 로그인 전체를 끊습니다.
- **HMAC instead of an API key.** An API key travels with every request: one log line or proxy is enough to send orders forever. With a signature the secret never travels; the signature covers `v1\n{timestamp}\n{nonce}\n{METHOD}\n{path}\n{sha256(body)}`, so changing the location code, the path or the method breaks it, and the timestamp plus a nonce stored in PostgreSQL (unique key) stop replays. Signatures are compared with `hmac.compare_digest` (constant time). Key ids let you rotate: the backend accepts `WMS_HMAC_KEYS=new:...,old:...` while the WMS switches. The order and the webhook direction use different secrets.
  API 키는 요청마다 같이 다녀서 한 번 새면 끝입니다. 서명은 비밀값이 오가지 않고, 본문 한 글자만 바뀌어도 깨지며, 시각과 한 번 쓰는 값(nonce)으로 재전송을 막습니다.
- **Audit log that shows tampering.** Each row stores `SHA-256(previous hash + its own content)`; `GET /api/audit/verify` (and the Audit screen) recomputes the chain and names the first changed row. A database trigger refuses `UPDATE`, `DELETE` and `TRUNCATE`, so the application itself can only append. The test switches the trigger off, edits a row, and the check finds it. Honest limit: someone with full control of the server could rewrite the whole chain; the fix is to copy the latest hash somewhere else (a log service, a daily e-mail).
  행마다 앞 행의 해시를 이어 붙여 저장하므로 중간 행을 고치면 그 뒤가 모두 어긋납니다. DB 트리거가 수정·삭제를 막습니다.
- **Same answer for every login failure.** "Wrong user name or password" for both cases, and an unknown user still runs one PBKDF2 against a dummy hash, so response time doesn't reveal which names exist. The reason (unknown user, wrong password, disabled) goes only to the audit log; the typed password never does.
  없는 사용자와 틀린 비밀번호에 같은 답을 같은 시간에 줍니다. 이유는 감사 로그에만 남고, 입력한 비밀번호는 어디에도 남지 않습니다.

### Roles · 역할

| | viewer | operator | admin |
| --- | :-: | :-: | :-: |
| Live map, robots, events, orders · 지도·로봇·주문 보기 | ✅ | ✅ | ✅ |
| Create / cancel orders · 주문 만들기·취소 | | ✅ | ✅ |
| Pause the fleet or a robot, maintenance, send to charger, acknowledge alerts · 정지·정비·충전·경고 확인 | | ✅ | ✅ |
| Setup: layouts, robots, robot passwords · 세팅 | | | ✅ |
| Users, audit log · 사용자·감사 로그 | | | ✅ |

The three users are created on first start from `FLEET_ADMIN_PASSWORD`, `FLEET_OPERATOR_PASSWORD`, `FLEET_VIEWER_PASSWORD` (at least 12 characters). More users: `POST /api/users` as admin, or `docker compose exec -it backend python -m app.auth.cli add alice operator`. Forgot a password: `... python -m app.auth.cli set-password admin`.
사용자 3명은 처음 켤 때 `.env`의 비밀번호로 만들어집니다. 추가·비밀번호 변경은 관리자 API나 위 명령으로 합니다.

### The attack test · 공격 테스트

`python3 scripts/smoke-security.py` against a running stack (CI runs it after the setup and order tests). It prints one line per attack, for example:
실행 중인 스택을 대상으로 공격을 하나씩 시도하고 결과를 한 줄씩 출력합니다.

```text
ok   plain MQTT on 1883 is closed (TLS only)
ok   the broker certificate is only trusted with our own CA
ok   AMR-02's password does not log in as AMR-01 (each robot has its own)
ok   AMR-02 writing AMR-01's telemetry: dropped by the broker (real AMR-01 messages still arrive)
ok   AMR-02 sending a command to AMR-01: dropped (only the backend may write cmd)
ok   forged token, alg none (no signature) -> 401
ok   forged token, viewer token with role edited to admin -> 401
ok   5 wrong passwords, then 429 (also for the right one)
ok   body changed after signing (other location) -> 401 (request signature refused: bad_signature)
ok   the same signed request sent again (replay) -> 401 (request signature refused: replayed_nonce)
ok   fake webhook to the WMS, unsigned -> 401
ok   database refuses: UPDATE on audit_log
...
security smoke test passed: every attack above was blocked
```

The same rules are unit and API tested in `backend/tests/test_security_unit.py` and `test_auth_api.py` (refresh-token reuse, disabled users, the WebSocket handshake, a tampered audit row).
같은 규칙을 백엔드 테스트로도 확인합니다(리프레시 토큰 재사용, 비활성 사용자, WebSocket, 감사 로그 변조).

Try it by hand · 직접 해 보기:

```bash
./scripts/acl-demo.sh                          # AMR-02 spoofs AMR-01 → dropped; no TLS → refused
TOKEN=$(python3 scripts/fleet.py login viewer)
curl -i -X POST localhost:8000/api/orders -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"location_code": "A-03-02"}'          # 403: viewer
python3 scripts/fleet.py wms POST /api/wms/orders '{"wms_order_id": "T-1", "location_code": "A-03-02"}'  # 201: signed
curl -i -X POST localhost:8000/api/wms/orders -H 'content-type: application/json' \
  -d '{"wms_order_id": "T-2", "location_code": "A-03-02"}'                        # 401: not signed
./scripts/export-ca.sh && mosquitto_sub -h localhost -p 8883 --cafile ca.crt \
  -u backend -P "$(grep ^MQTT_BACKEND_PASSWORD= .env | cut -d= -f2)" -t 'wh/#' -v   # watch the robots over TLS
```

**Not done yet · 남은 것:** HTTPS for the dashboard itself (behind an HTTPS reverse proxy or cloud ingress, then `COOKIE_SECURE=true`); X.509 client certificates per robot; secrets in a secret store instead of `.env`; MFA; login throttling by the real client address behind a proxy (today the dashboard's logins all come through nginx, so the per-client limit counts nginx); a revoked login's access token stays valid for up to 15 minutes.
남은 것: 대시보드 HTTPS(HTTPS 프록시 뒤에서), 로봇별 X.509 인증서, 비밀값 저장소, 다중 인증, 프록시 뒤 실제 IP 기준 제한, 로그아웃 후 최대 15분 남는 액세스 토큰.

## Project structure · 폴더 구조

```text
warehouse-robot-fleet/
├─ simulator/          # virtual robots (paho-mqtt): follow routes, ack commands · 가상 로봇
├─ backend/            # FastAPI, MQTT ingest, Alembic migrations, tests · 백엔드
│  ├─ app/auth/        # users, passwords, JWT, refresh sessions, roles, login throttle, CLI · 로그인과 권한
│  ├─ app/audit.py     # hash-chained audit log · 감사 로그
│  ├─ app/setup/       # commissioning: geometry, slots, CSV, validation, configs, API · 세팅 화면 백엔드
│  ├─ app/orders/      # A* (pathfind), robot choice (planner), states, dispatcher (engine), API · 주문 배정
│  ├─ app/ops/         # alert and charging rules, pause / maintenance, robot page API · 운영 기능
│  └─ app/lines/       # PLC tags -> production per minute and stops, OEE, line alerts, API · 포장 라인
├─ frontend/           # React + TS: live map, orders, robot page, lines (src/lines), setup (src/setup), nginx · 화면
├─ plc/                # virtual PLC gateway for the packaging lines (PackML tags) · 가상 PLC
├─ wms/                # fake WMS: sends orders, receives webhooks · 가짜 WMS
├─ shared/
│  ├─ fleet_schemas/   # MQTT message models + topic helpers, PLC tags, HMAC signing, demo passwords · 공용 모델
│  └─ layout/          # warehouse.json: seed layout v1 + demo robots; lines.json: demo lines · 첫 레이아웃, 데모 로봇·라인
├─ infra/mosquitto/    # broker config (TLS), ACL, password bootstrap · 브로커 설정
├─ infra/pki/          # one-shot container: dev CA and broker certificate · 개발용 인증서
├─ scripts/            # demos, end-to-end and attack tests, fleet.py client, new-env.sh · 시연·테스트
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
4. ✅ **Orders & assignment · 주문과 배정** — fake WMS, `POST /api/wms/orders` (idempotent), A* path cost, assignment loop with row locking, ack timeout and re-assignment, WMS webhook (outbox), orders screen and routes on the live map
5. ✅ **Security · 보안** — MQTT over TLS 8883 with a private CA, per-robot credentials (demo robots too), JWT login with viewer/operator/admin roles and rotating refresh tokens, HMAC-signed WMS calls and webhooks with replay protection, hash-chained append-only audit log, automated attack test in CI
6. ✅ **Operations · 운영 기능** — alerts (battery, 30 s silence, late orders, failures) that open and close by rule, charging rules with charger spots and a waiting point, maintenance mode, robot page with battery history, fleet and robot pause that survives restarts, simulator switches for radio outages and fast drain
7. ⏭️ **Azure deployment · 배포 (skipped · 건너뜀)** — left out for now because it costs money to keep running; the stack runs locally with Docker Compose. A cloud deployment (Container Apps, managed PostgreSQL, Key Vault, Event Grid MQTT) stays a possible later step. 비용 때문에 지금은 하지 않았고, 나중에 할 수 있는 선택지로 남겨 둡니다.
8. ✅ **Packaging lines · 포장 라인** — virtual PLC gateway with PackML-style tags for two lines, write-only gateway accounts, production per minute and stops in PostgreSQL, OEE (availability, performance, quality) per shift or window, loss breakdown, state timeline, Pareto of stop reasons, rejects by cause, stop reasons by operators (planned only by admins, audited), line alerts, CI test

## Limits · 한계

Robots don't avoid each other yet: two routes can cross and the simulated robots drive through each other (grid-cell reservation is still to be built; phase 6 covered the operator tools). Charger trips live in the backend's memory: after a backend restart a robot already on its way simply arrives and charges, and the rules send the others again. Assignment is greedy, one order at a time by priority, not a global optimum. The simulator keeps a robot's job in memory, so restarting it drops the jobs (the backend fails or re-queues those orders). No SLAM, one warehouse, one draft at a time, map origin fixed at the plan's top-left corner. Packaging lines are registered from `shared/layout/lines.json` (no screen to add one), the PLC is simulated rather than read over OPC UA, there is no production plan to compare against (OEE uses running time and the PLC's rated speed), and a stop is one reason for its whole length (no splitting). Open security items are listed at the end of [Security](#security--보안).
로봇끼리 충돌 회피는 아직 없어서 경로가 겹치면 가상 로봇이 서로 통과합니다(격자 칸 예약은 아직 만들지 않았고, 6단계는 운영 기능에 집중했습니다). 충전하러 가는 이동은 백엔드 메모리에만 있어서, 백엔드를 다시 켜면 가던 로봇은 그대로 도착해 충전하고 나머지는 규칙이 다시 보냅니다. 배정은 우선순위 순으로 한 건씩 고르는 방식이라 전체 최적은 아닙니다. 시뮬레이터를 다시 켜면 하던 작업을 잊습니다(백엔드가 그 주문을 실패 또는 재배정 처리). SLAM 없음, 창고 하나, 초안 하나, 원점 고정. 보안의 남은 일은 [보안](#security--보안) 끝에 적었습니다. 포장 라인은 `shared/layout/lines.json`으로만 등록하고(추가 화면 없음), PLC는 OPC UA로 읽는 대신 시뮬레이션이며, 생산 계획과 비교하지 않고(운전 시간과 PLC 정격 속도 기준), 정지 하나에는 사유 하나만 붙습니다.
