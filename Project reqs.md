# Factory Floor Traffic & Bay Interlock System

Industrial IoT backend and operator console that controls traffic signals for internal factory junctions shared by forklifts, AGVs, trucks and emergency vehicles.

This document is the single source of truth for the project: context, architecture, design decisions, API contract, data model, UI layout, build order and acceptance criteria. It also serves as the submission `README.md`. Sections 1-6 under "Required Submission Sections" map to the six mandatory sections of the assessment; the Implementation Status table is updated as work is completed.

---

## 1. Project Context

- **Origin:** CSI Smart Tech backend developer internship assessment (V3), 5-6 hour window.
- **Primary focus:** event-driven backend, concurrency safety, fault tolerance.
- **Secondary focus:** a functional (not fancy) operator dashboard.
- **Evaluation emphasis:** safety, data consistency, clean architecture, honest documentation. A solid core beats a rushed full feature list. Anything unfinished is listed in Implementation Status.
- **Domain:** a manufacturing plant with narrow corridors. Junction A is the first junction; Junctions B-D follow. Nothing in the domain engine, API or UI may hardcode Junction A.

### Explicitly out of scope

MQTT, WebSocket, SSE, authentication, multi-process or multi-node deployment, and any other "optional/bonus" item. Real-time UI updates use plain polling.

---

## 2. Technology Stack (chosen for simplicity)

| Concern | Choice | Reason |
|---|---|---|
| Backend language | Python 3.11+ | Required |
| Web framework | FastAPI + Uvicorn (single worker) | Async, built-in validation, auto docs at `/docs` |
| Validation | Pydantic v2 | Ships with FastAPI |
| Database | PostgreSQL 16 (Docker Compose) | Required |
| DB driver | `psycopg` 3 (async) + `psycopg_pool`, raw SQL | No ORM, no migration tool; schema applied from `schema.sql` at startup |
| Concurrency | `asyncio` per-junction actor (queue + single worker task) | Simplest strong guarantee |
| Timers | Persisted absolute deadlines + 500 ms tick message | No blocking sleeps, trivial crash recovery |
| Controller | In-process simulator (async task) | No external PLC |
| Tests | `pytest`, `pytest-asyncio`, `httpx` | Standard |
| Frontend | React 18 + Vite (JavaScript), plain CSS, `fetch` | No router, no state library, no UI kit |
| Live updates | Polling (1 s snapshot, 2 s history) | Simplest |
| Docs / API collection | FastAPI `/docs` plus `docs/api.http` (curl-style requests) | Required deliverable |
| Packaging | One multi-stage `Dockerfile` (Node builds the frontend, Python runs the backend) | One deployable unit that runs on any container host |
| Frontend in production | FastAPI serves the built `frontend/dist` as static files from the same origin as `/api` | One service, one URL, no CORS setup |
| Hosting target | Render (Docker web service + managed PostgreSQL) via `render.yaml`; any Docker host with Postgres also works (Railway, Fly.io, VPS) | Git-push deploy, free/cheap tiers |
| Configuration | Environment variables only (12-factor), no config files with secrets | Same image runs locally and hosted |

---

## 3. What the Finished Project Looks Like

### 3.1 Running system

1. `docker compose up -d db` starts PostgreSQL.
2. The backend starts on `http://localhost:8000`, applies `schema.sql`, loads all junctions from the database, starts one actor per junction, and creates a default "Junction A" if no junctions exist.
3. The frontend starts on `http://localhost:5173` and proxies `/api` to the backend.
4. Each junction runs its own automatic signal cycle (GREEN → YELLOW 5 s → ALL_RED 2 s → GREEN), driven by queue sizes, vehicle priority, wait time and starvation protection.
5. Killing and restarting the backend never loses queues, mode or audit log, and never leaves the junction in an unsafe signal state.
6. The same code is deployable as one Docker image on a public host (see section 11): backend, API and operator console share one URL, all configuration comes from environment variables, and platform restarts, redeploys and free-tier sleep/wake cycles are handled by the crash recovery path.

### 3.2 Operator Console (single page)

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ [Error banner: backend offline / command rejected: reason]          (hidden   │
│                                                                      if OK)  │
├──────────────────────────────────────────────────────────────────────────────┤
│ Junction: [ Junction A ▼ ]  [+ New junction]     Mode: [AUTOMATIC]           │
│ Controller: [ONLINE]   Phase: GREEN_NS   Phase ends in: 6.2 s   Last update  │
├───────────────────────────────────────────┬──────────────────────────────────┤
│                                           │  SIMULATION & CONTROL PANEL      │
│        LIVE INTERSECTION (SVG)            │  Vehicle: direction [N▼]         │
│                  N                        │    type [TRUCK▼]  [Arrive]       │
│               (●desired                   │  Present vehicles list with      │
│                ◉actual) Q:3               │    [Clear] button per vehicle    │
│     W  Q:1 ──────┼────── Q:0  E           │  [Emergency arrives from ▼]      │
│                  S   Q:2                  │  Manual: direction, duration,    │
│   Each approach shows:                    │    operator id [Request Green]   │
│   - desired signal (outer ring)           │    [Return to Automatic]         │
│   - actual signal (filled light)          │  Controller sim:                 │
│   - queue count + highest priority       │    [ACK] [NACK] [OFFLINE]        │
│   - mismatch highlight (red outline)      │    [Delayed ACK 1s] [Delayed 5s] │
│   Center: mode badge + score NS vs EW     │  [⚡ Concurrent Stress Test]      │
├───────────────────────────────────────────┴──────────────────────────────────┤
│ AUDIT / EVENT HISTORY   Filters: event type ▼  direction ▼  mode ▼  [Apply]  │
│ id | time | event type | direction | mode | actor | details                  │
└──────────────────────────────────────────────────────────────────────────────┘
```

UI behaviors:
- Snapshot polled every 1 s; history polled every 2 s using server-side filters.
- Buttons are disabled while their request is in flight. Manual-override buttons are also disabled in DEGRADED and EMERGENCY mode, with a tooltip stating the reason.
- A "transition in progress" indicator shows when phase is YELLOW or ALL_RED or a controller command is pending.
- Loading skeleton on first load; red error banner when the backend is unreachable (with "retrying…" and a stale-data marker); amber banner showing the server's message when a command is rejected (HTTP 409/422).
- Creating a junction via a form (id, name) adds it to the selector and selects it.

### 3.3 Concurrent Stress Test button

One click fires five requests in parallel with `Promise.all`:

1. Telemetry: TRUCK arrives from N
2. Telemetry: EMERGENCY arrives from E
3. Command: `MANUAL_GREEN_REQUEST` for S
4. Telemetry: FORKLIFT arrives from W
5. Telemetry: exact duplicate of request 1 (same `event_id`)

Expected, verifiable result: all five requests return a well-formed response; the duplicate is reported as `DUPLICATE`; the manual request is rejected or cancelled because of the emergency (according to arrival order in the serialized queue); the audit log shows the events in one strict serial order; the signal sequence still passes through YELLOW and ALL_RED; no conflicting greens ever appear in desired or actual signals.

---

## 4. Required Submission Sections

### 4.1 Architecture & Concurrency Strategy

#### Layers (strict separation)

```
┌────────────────────────────────────────────────────────────────────┐
│ Transport layer     FastAPI routes, Pydantic schemas, error mapping │
│                     (no business rules)                            │
├────────────────────────────────────────────────────────────────────┤
│ Runtime layer       JunctionActor (queue + worker), registry,      │
│                     ticker, wiring of effects                      │
├───────────────────────────────┬────────────────────────────────────┤
│ Domain engine                 │ Controller adapter                 │
│ Pure Python, no I/O, no       │ Simulated PLC: receives commands,  │
│ FastAPI/DB imports,           │ replies ACK/NACK/OFFLINE/delayed   │
│ injectable clock              │ via async tasks                    │
├───────────────────────────────┴────────────────────────────────────┤
│ Persistence layer   psycopg repository: junction state, vehicles   │
│                     (inside state), processed events, audit log    │
└────────────────────────────────────────────────────────────────────┘
```

Dependency rule: `domain` imports nothing from the other layers. `runtime` calls `domain` and `persistence`. `api` calls `runtime`. The controller adapter talks to the domain only through input messages submitted to the actor.

#### Domain engine contract

```python
step(state: JunctionState, inp: Input, now: datetime, config: JunctionConfig)
    -> StepResult(new_state: JunctionState, audit: list[AuditEntry],
                  effects: list[Effect], response: dict)
```

- Pure and deterministic: same state, input and `now` always produce the same result. No `datetime.now()`, no random, no sleep inside the engine.
- Inputs: `TelemetryEvent`, `OperatorCommand`, `ControllerResponse`, `Tick`, `Startup`.
- Effects: `SendControllerCommand(command_id, desired_signals)`. Effects are executed by the runtime only after the transaction commits.
- `assert_invariants(new_state)` runs after every step. A violation raises `InvariantViolation`; the actor discards the transition, enters DEGRADED (fail-safe) and audits `INVARIANT_VIOLATION`.

#### Concurrency strategy: per-junction actor

- Every junction has exactly one `JunctionActor` with an `asyncio.Queue` and one worker task.
- Telemetry, operator commands, controller responses and timer ticks are all submitted to the same queue as messages. The worker processes one message at a time: load in-memory state → `step()` → DB transaction → run effects → resolve the caller's future.
- HTTP handlers only `await actor.submit(msg)`; they never touch state directly and never sleep.
- Different junctions run in parallel; operations within a junction are strictly serialized, so events arriving milliseconds apart cannot interleave inside the state machine.
- The in-memory state is a cache of the database row. Each step persists state, audit rows and the processed-event id in one transaction. The junction row carries a `version` integer; the update is `UPDATE ... WHERE id=? AND version=?`. A mismatch (which should never happen with a single process) aborts the step, reloads state and enters DEGRADED. This is an optimistic-lock safety net, not the primary mechanism.
- Deployment assumption: exactly one active application instance (one Uvicorn worker). A PostgreSQL advisory lock enforces this even when a host briefly runs two instances during a redeploy (see 11.1). Scaling out to several instances would need DB-level locking (`SELECT ... FOR UPDATE`) or a leader per junction; listed under Next Steps.

#### Timers (non-blocking)

- Phase deadlines are absolute timestamps stored in state (`phase_deadline`, `pending_command.deadline`, `manual.expires_at`).
- One ticker task per actor enqueues a `Tick` message every 500 ms. The engine compares `now` against deadlines. No `sleep()` appears in any request handler, and the only sleeps are in the ticker loop and the controller simulator tasks.
- Ticks that change nothing are not persisted and not audited.

#### Controller adapter (simulated PLC)

- Receives `SendControllerCommand` effects after commit.
- Behavior per junction (`ACK` default, `NACK`, `OFFLINE`, `DELAYED_ACK`) with a base delay of 200 ms in `ACK` mode.
- Responds by scheduling an async task that submits a `ControllerResponse` message to the actor after the delay. It never mutates junction state directly.

#### Desired vs actual state

- `desired_signals`: what the engine has commanded. `actual_signals`: what the controller has acknowledged.
- `actual_signals` changes only on a matching ACK.
- A GREEN command is issued only when `actual_signals` is confirmed ALL_RED (see invariants).
- Divergence (NACK, OFFLINE, ACK timeout, or desired ≠ actual with no pending command) triggers DEGRADED / FAIL_SAFE.

#### Hard safety invariants (enforced in `invariants.py`, tested)

1. Never GREEN on NS directions and EW directions at the same time, in either `desired_signals` or `actual_signals`.
2. The only legal signal sequence per axis is GREEN → YELLOW (5 s) → ALL_RED (2 s) → GREEN. GREEN → GREEN across axes without YELLOW and ALL_RED is forbidden. The same-axis case (GREEN → YELLOW → ALL_RED → GREEN on the same axis) is legal.
3. No API accepts raw signal states. Clients send intents only (telemetry events and commands).
4. `desired_signals` and `actual_signals` are separate; divergence or command timeout means DEGRADED.
5. Queue counts are never negative.

Documented exception: entering DEGRADED/FAIL_SAFE sets desired signals directly to ALL_RED, even from GREEN, because the controller is no longer trusted to execute a clearance sequence. Real PLCs implement this as a hardware conflict monitor.

#### Repository layout

```
.
├── README.md
├── docker-compose.yml              # postgres for local dev; optional "app" service (profile "prod") for a production-like run
├── .env.example                    # every environment variable with a safe default (see 11.1)
├── docs/api.http                   # sample requests (API collection)
├── Dockerfile                      # multi-stage: build frontend, run backend + static files
├── .dockerignore                   # node_modules, .venv, .git, .env, __pycache__
├── render.yaml                     # Render blueprint: web service + managed Postgres
├── backend/
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py                 # FastAPI app, lifespan: connect DB (with retry), take leader lock, apply schema, seed, start actors; mounts static frontend
│   │   ├── config.py               # Settings read from environment variables (single place, safe defaults)
│   │   ├── api/
│   │   │   ├── routes.py           # all endpoints
│   │   │   ├── schemas.py          # Pydantic request/response models
│   │   │   └── errors.py           # error-to-HTTP mapping, uniform error body
│   │   ├── runtime/
│   │   │   ├── actor.py            # JunctionActor: queue, worker, ticker, commit + effects
│   │   │   └── registry.py         # junction_id -> actor, create/load junctions
│   │   ├── domain/                 # NO fastapi / psycopg imports
│   │   │   ├── models.py           # enums, dataclasses: state, inputs, effects, audit entry
│   │   │   ├── config.py           # JunctionConfig defaults
│   │   │   ├── engine.py           # step() and handlers per input type
│   │   │   ├── scheduler.py        # scoring and switch decision
│   │   │   └── invariants.py       # assert_invariants()
│   │   ├── controller/simulator.py # simulated PLC
│   │   └── persistence/
│   │       ├── schema.sql
│   │       ├── db.py               # pool, init
│   │       └── repository.py       # load/save state, processed events, audit queries
│   └── tests/
│       ├── test_engine_*.py        # domain tests, no DB, no HTTP
│       ├── test_scheduler.py
│       └── test_api_*.py           # httpx + test database
└── frontend/
    ├── package.json, vite.config.js   # dev proxy /api -> :8000
    └── src/
        ├── main.jsx, App.jsx, styles.css
        ├── api.js                     # fetch wrappers, ApiError
        ├── hooks/usePolling.js
        └── components/
            ├── ErrorBanner.jsx, JunctionSelector.jsx, CreateJunctionForm.jsx
            ├── StatusBar.jsx, IntersectionView.jsx
            ├── ControlPanel.jsx, StressTestButton.jsx
            └── AuditLog.jsx
```

---

### 4.2 Scheduling & State Machine

#### Vocabulary

- **Directions:** `N`, `S`, `E`, `W`. **Axes:** `NS` = {N, S}, `EW` = {E, W}. Signals are tracked per direction; directions on the same axis always share a color.
- **Signal colors:** `RED`, `YELLOW`, `GREEN`.
- **Phases:** `ALL_RED`, `GREEN_NS`, `YELLOW_NS`, `GREEN_EW`, `YELLOW_EW`.
- **Phase status:** `PENDING_ACK` (command sent, awaiting controller) or `ACTIVE` (confirmed; phase timer running). Phase timers start at ACK time.
- **Modes:** `AUTOMATIC`, `MANUAL`, `EMERGENCY`, `DEGRADED` (FAIL_SAFE behavior).
- **Vehicle priority:** `EMERGENCY` > `TRUCK` > `FORKLIFT` > `EMPLOYEE_VEHICLE`.

#### Phase transitions

```
          ┌───────────── (same-axis re-grant allowed) ─────────────┐
          ▼                                                         │
ALL_RED(2s) ──► GREEN_<next_axis> ──► YELLOW_<axis>(5s) ──► ALL_RED(2s)
```

Rules:
- GREEN is entered only from ALL_RED whose ACK is confirmed (`actual_signals` all RED).
- YELLOW lasts exactly 5 s and ALL_RED exactly 2 s, measured from the controller ACK. These durations are never shortened, not even by emergency or manual commands.
- `next_axis` is chosen when leaving GREEN. It may be retargeted by emergency or manual commands while the phase is YELLOW or ALL_RED. If still unset at the end of ALL_RED, it is chosen by score (tie → NS).
- Startup phase is `ALL_RED`; the first GREEN is chosen by score.

#### Automatic scheduling

Per-direction and per-axis score (all weights configurable per junction, defaults below):

```
direction_score(d) = W_QUEUE    * queue_size(d)
                   + W_PRIORITY * max_priority_weight(d)     # 0 if queue empty
                   + W_WAIT     * oldest_wait_seconds(d)     # 0 if queue empty

axis_score(a) = direction_score(first dir) + direction_score(second dir) + starvation_bonus(a)

starvation_bonus(a) = 0                                                   if oldest_wait(a) <= STARVATION_THRESHOLD
                    = 100 + 5 * (oldest_wait(a) - STARVATION_THRESHOLD)   otherwise (only when queue(a) > 0)
```

Defaults: `W_QUEUE=1.0`, `W_PRIORITY=2.0`, `W_WAIT=0.5`, `STARVATION_THRESHOLD=45 s`, priority weights `EMERGENCY=100`, `TRUCK=6`, `FORKLIFT=3`, `EMPLOYEE_VEHICLE=1`.

Switch decision, evaluated on each Tick while `mode == AUTOMATIC`, phase `GREEN_x` is ACTIVE, and no emergency is present. Let `o` be the opposite axis:

1. If `green_elapsed < MIN_GREEN (10 s)` → hold.
2. Else if `queue(o) == 0` → hold (no one is waiting).
3. Else if `green_elapsed >= MAX_GREEN (30 s)` → switch.
4. Else if `queue(x) == 0` → switch.
5. Else if `score(o) > score(x) + SWITCH_MARGIN (2.0)` → switch.
6. Else hold.

"Switch" means: start `YELLOW_x`, set `next_axis = o`. The scheduler is deterministic: no randomness, ties resolved by "hold current, else NS".

Wait time is computed from server receipt time (`arrived_at`) of each present vehicle.

#### Emergency preemption

- Emergency target axis = axis of the earliest-arrived EMERGENCY vehicle still present (first-come-first-served). Recomputed on every evaluation.
- While at least one EMERGENCY vehicle is present, mode is `EMERGENCY` (unless DEGRADED).
- Behavior by current phase:
  - `GREEN` on the target axis → hold green (MAX_GREEN ignored) until all emergencies clear.
  - `GREEN` on the other axis → start YELLOW immediately (MIN_GREEN waived), `next_axis = target`.
  - `YELLOW` or `ALL_RED` → set `next_axis = target`; durations unchanged.
- Emergencies on both axes: the earliest is served; after it clears, the next becomes the target.
- When the last emergency clears, mode returns to `AUTOMATIC`. The new green counts as a fresh start for MIN_GREEN.
- Emergencies cannot preempt in DEGRADED mode (the event is recorded and the queue updated).

#### Manual override policy

Commands (`POST /api/junctions/{id}/commands`):

| Command | Fields | Behavior |
|---|---|---|
| `MANUAL_GREEN_REQUEST` | `direction` (N/S/E/W → its axis), `operator_id`, optional `duration_seconds` (default 60, max 300) | Switches mode to `MANUAL` and drives the requested axis to GREEN through the full clearance sequence; holds it until expiry or return to automatic |
| `RETURN_TO_AUTOMATIC` | `operator_id` | Cancels manual control; mode becomes `AUTOMATIC` |

Arbitration (all commands are serialized by the actor, so "first" means first in queue order):

| Situation | Outcome |
|---|---|
| Mode AUTOMATIC | Accepted |
| Mode MANUAL, same `operator_id` | Accepted; target and expiry replaced |
| Mode MANUAL, different `operator_id` | Rejected, `409 MANUAL_LOCKED` (the owner must release, or the lock expires) |
| Mode EMERGENCY | Rejected, `409 EMERGENCY_ACTIVE` |
| Mode DEGRADED | Rejected, `409 JUNCTION_DEGRADED` |
| Requested axis already green | Accepted; green is held, no transition |
| Requested axis not green | If the other axis is GREEN and ACTIVE, start YELLOW immediately (MIN_GREEN waived). If a YELLOW/ALL_RED is in progress, retarget `next_axis` only |
| `RETURN_TO_AUTOMATIC` in MANUAL | Accepted from any operator (audited with the operator id) |
| `RETURN_TO_AUTOMATIC` in AUTOMATIC | Accepted as no-op (`noop: true`) |
| `RETURN_TO_AUTOMATIC` in EMERGENCY | Accepted; clears any manual state so the junction returns to AUTOMATIC when the emergency ends |
| `RETURN_TO_AUTOMATIC` in DEGRADED | Starts recovery (see Crash Recovery and Degraded recovery) |
| Emergency arrives during MANUAL | Manual control is cancelled (`MANUAL_CANCELLED_BY_EMERGENCY` audited); mode becomes EMERGENCY; after the emergency, mode is AUTOMATIC and the operator must re-request |
| Manual expiry | On the Tick after `expires_at`, mode returns to AUTOMATIC (`MANUAL_EXPIRED` audited); the scheduler takes over |

#### Telemetry processing rules

Payload fields: `event_id`, `junction_id`, `event_type` (`VEHICLE_ARRIVED` | `VEHICLE_CLEARED`), `vehicle_id`, `vehicle_type`, `direction`, `sequence_no`, `timestamp` (ISO-8601). `sequence_no` is monotonic **per `vehicle_id`**.

1. **Validation:** malformed payload (missing field, bad enum, negative sequence, bad timestamp, empty ids) → `422`; nothing is persisted. Unknown junction → `404`.
2. **Deduplication:** `event_id` is unique in `processed_events`. A repeated `event_id` returns `200 {"status": "DUPLICATE"}`, changes no state, and is audited as `DUPLICATE_EVENT_IGNORED`.
3. **Ordering (per vehicle):** each vehicle record keeps `last_seq` and `status` (`PRESENT` | `CLEARED`).
   - `sequence_no <= last_seq` → `STALE`, ignored and audited.
   - `ARRIVED` with a newer sequence → vehicle becomes PRESENT in the queue of its direction.
   - `CLEARED` for a PRESENT vehicle → vehicle becomes CLEARED and leaves the queue.
   - `CLEARED` for an unknown vehicle (arrived-event not yet received) → a tombstone is stored with its sequence and the queue is untouched. A late `ARRIVED` with a lower sequence is then STALE and never enters the queue.
4. **Non-negative queues:** queue size is derived as the count of PRESENT vehicles per direction, so it cannot drop below 0 by construction; a clamp and an invariant check back this up.
5. Cleared/tombstone records are pruned after 10 minutes (on Tick).

#### Controller command lifecycle

```
engine decides signal change
  → desired_signals updated, pending_command {command_id, deadline = now + 3s}, phase status PENDING_ACK
  → (after commit) SendControllerCommand → simulator
simulator response (async) → ControllerResponse(command_id, ACK | NACK | OFFLINE)
  ACK (matching command_id)  → actual_signals = desired_signals; pending cleared; phase ACTIVE; timers start
  NACK                       → DEGRADED (reason NACK)
  OFFLINE                    → controller status OFFLINE; DEGRADED (reason CONTROLLER_OFFLINE)
  no response by deadline    → DEGRADED (reason ACK_TIMEOUT)
  ACK for unknown/expired id → audited as LATE_ACK_IGNORED; state unchanged
```

Divergence check on every Tick: `desired_signals != actual_signals` with no pending command → DEGRADED (reason STATE_DIVERGENCE).

Entering DEGRADED: mode = DEGRADED, manual state cleared, desired signals = ALL_RED, a fail-safe command is sent once. A failed fail-safe ACK keeps the junction in DEGRADED and is audited; there is no retry loop.

Degraded recovery: `RETURN_TO_AUTOMATIC` in DEGRADED sends an ALL_RED command. On ACK, phase = ALL_RED ACTIVE and mode = AUTOMATIC (`DEGRADED_RECOVERED` audited). On failure the junction stays DEGRADED.

Controller simulator API semantics (`POST /api/controller/ack`): the call sets the junction's simulator response mode (sticky until changed) and, if a command is currently pending, resolves it with the new response.

| `response` | Effect |
|---|---|
| `ACK` | Healthy mode: future commands acknowledged after ~200 ms |
| `NACK` | Pending/future commands rejected |
| `OFFLINE` | Controller reports offline for pending/future commands |
| `DELAYED_ACK` + `delay_ms` | ACK arrives after `delay_ms`. Values below the 3 s timeout succeed late-but-valid; values above cause a timeout and then a `LATE_ACK_IGNORED` |

#### Default configuration (per junction, overridable at creation)

| Key | Default |
|---|---|
| `yellow_seconds` | 5 (fixed by spec) |
| `all_red_seconds` | 2 (fixed by spec) |
| `min_green_seconds` | 10 |
| `max_green_seconds` | 30 |
| `ack_timeout_seconds` | 3 |
| `manual_default_seconds` / `manual_max_seconds` | 60 / 300 |
| `switch_margin` | 2.0 |
| `starvation_threshold_seconds` | 45 |
| Weights | as in scoring section |

---

### 4.3 Crash Recovery Protocol

#### What is persisted (PostgreSQL)

| Table | Contents |
|---|---|
| `junctions` | `id`, `name`, `config` (JSONB), `state` (JSONB: mode, phase, phase status, current/next axis, phase start and deadline, desired and actual signals, pending command, manual state, controller status, vehicles with sequences), `version`, timestamps |
| `processed_events` | `event_id` (PK), `junction_id`, `outcome`, `received_at` |
| `audit_log` | append-only: `id` (bigserial), `junction_id`, `ts`, `event_type`, `direction`, `mode`, `phase`, `actor`, `details` (JSONB) |

Every engine step commits `junctions.state` + new audit rows + `processed_events` row in **one transaction**. Controller effects run only after the commit succeeds. A trigger on `audit_log` rejects UPDATE and DELETE, making it immutable.

#### Startup recovery

1. Load all junctions. Rebuild actors with the persisted state.
2. Any junction whose stored phase was mid-transition (`YELLOW_*`, `ALL_RED`, `PENDING_ACK`, or any pending command) or in any state where `actual_signals` cannot be trusted is treated as having unknown physical state. The engine receives a `Startup` input.
3. `Startup` handling: `actual_signals` is marked unknown, `desired_signals` is set to ALL_RED, a reconciliation command is sent, and `CRASH_RECOVERY` is audited with the previous phase and mode. No GREEN is issued until the ALL_RED ACK arrives.
4. On ACK, phase = ALL_RED ACTIVE (full 2 s clearance restarts), mode = AUTOMATIC, queues are intact, and the scheduler selects the next green. If the ACK fails, the junction becomes DEGRADED.
5. A persisted MANUAL state is dropped on restart (audited); persisted EMERGENCY mode is recomputed from the persisted vehicle list (an emergency still present reapplies preemption after reconciliation).

#### Crash windows

| Crash point | Result |
|---|---|
| Before commit | The step never happened; client request fails and may be retried (idempotent telemetry via `event_id`) |
| After commit, before the controller command is sent | Startup reconciliation sends ALL_RED; physical state is never assumed |
| After the command is sent, before the ACK is processed | Same: pending command is discarded, reconciliation issues ALL_RED |
| Mid-YELLOW or mid-ALL_RED | Phase timer is not trusted; recovery restarts from confirmed ALL_RED |

---

### 4.4 Assumptions / Questions / Requirement Issues

| # | Ambiguity or gap | Decision |
|---|---|---|
| 1 | Telemetry payload has no `junction_id` or `direction` although both are needed | Both added as required fields |
| 2 | `sequence_no` scope is unspecified | Monotonic per `vehicle_id` |
| 3 | Out-of-order handling is unspecified | Stale (≤ last seq) ignored; early CLEARED stored as tombstone |
| 4 | Meaning of "queue" | Count of PRESENT vehicles per direction |
| 5 | Vehicle wait time source | Server receipt time, not the client timestamp (client clocks are untrusted); the client timestamp is stored in audit details |
| 6 | Telemetry `timestamp` use | Validated for format only |
| 7 | Fail-safe signal pattern | ALL_RED (flashing red is not modeled); direct GREEN → ALL_RED is the sole exception to the clearance sequence, applied only in DEGRADED/recovery |
| 8 | How an operator ends an emergency whose CLEARED event is lost | Operator clears the vehicle via the simulation panel (sends CLEARED); no auto-expiry in this version |
| 9 | Manual override expiry | Per-request duration, default 60 s, max 300 s |
| 10 | Whether emergency suspends or cancels manual | Cancels (simpler, deterministic) |
| 11 | Conflicting operators | Single lock owner by `operator_id`; no authentication, so ids are trusted labels |
| 12 | `POST /api/controller/ack` semantics | Sets sticky simulator mode and resolves the pending command |
| 13 | Phase timers start at ACK, not at send time | Guarantees clearance durations on the physical signal |
| 14 | MQTT, WebSocket/SSE, auth | Out of scope |
| 15 | Single process | One active instance (one Uvicorn worker), enforced by a Postgres advisory lock so overlapping deploys cannot run two active engines; scale-out would require DB row locking |
| 16 | Pedestrians, turning lanes, per-lane signals | Not modeled; one signal group per axis |
| 17 | Public hosting without authentication | The live deployment is a demo: all endpoints are open, CORS is closed by default, request sizes and string lengths are limited. No real data should be stored. Authentication and rate limiting are listed under Next Steps |
| 18 | Host restarts, redeploys and free-tier sleep | Every process start is treated as a crash: the Startup reconciliation path runs. While a sleeping host is down the signal cycle is paused; on wake the junction passes through confirmed ALL_RED before any GREEN |
| 19 | Hosting vendor | Render is the documented target, but nothing in the code depends on it; only the `render.yaml` file is vendor-specific. Free-tier limits change over time and are not relied upon |

---

### 4.5 Implementation Status & Next Steps

Update this table as work progresses. Status values: `Done`, `Partial`, `Not started`.

| Area | Status | Notes |
|---|---|---|
| Domain engine: state machine + invariants | Partial | Core transitions and fail-safe invariants implemented; broader state-machine test coverage remains |
| Scheduler scoring + switch decision | Partial | Configurable scoring and green-switch policy implemented; edge-case coverage remains |
| Telemetry ingestion (validation, dedupe, ordering) | Partial | API validation, event-ID dedupe, per-vehicle sequence handling and tombstones implemented |
| Emergency preemption | Partial | Preemption/cancellation and FIFO target selection implemented; comprehensive scenarios remain unverified |
| Manual override arbitration | Partial | Lock owner, return-to-auto and expiry implemented; full arbitration matrix tests remain |
| Per-junction actor + ticker | Partial | Queue worker and async ticker implemented; PostgreSQL-backed concurrent requests tested |
| Controller simulator + ACK endpoint | Partial | ACK/NACK/OFFLINE/delayed simulator and endpoint implemented; full controller failure matrix remains |
| DEGRADED / FAIL_SAFE + recovery | Partial | Fail-safe, timeout, divergence, recovery, and single-shot timeout behavior tested; full controller matrix remains |
| PostgreSQL persistence + audit immutability | Partial | Transactional state/audit writes and immutable trigger tested against disposable PostgreSQL 18; PostgreSQL 16/Docker validation remains |
| Crash recovery (startup reconciliation) | Partial | Startup reconciliation, queue/history persistence, and standby takeover tested against PostgreSQL 18 |
| History endpoint with filters | Partial | Filtered history API and UTC response timestamps tested against PostgreSQL |
| Create junction endpoint | Partial | Configurable junction creation, duplicate conflict, and creation audit tested against PostgreSQL |
| Backend tests | Partial | 21 tests pass, including API, 50 concurrent requests, dedupe, restart, standby, history, and immutability; broader state-machine matrix remains |
| Operator console (all four panels) | Partial | Polling console, status/intersection, controls, creation, stress test, and audit panel implemented; browser end-to-end verification remains |
| Concurrent Stress Test button | Partial | Five concurrent operations with duplicate-event handling implemented; UI-driven acceptance run remains |
| API collection (`docs/api.http`) | Partial | Initial examples added; full contract coverage remains |
| Environment-based config (`config.py`) | Partial | Environment settings and validation implemented; deployment configuration remains unverified |
| Dockerfile (single image: API + static frontend) | Partial | Multi-stage image definition added; Docker build not run because Docker Engine is unavailable |
| Startup resilience (DB retry, idempotent schema/seed, leader lock, graceful shutdown) | Partial | Retry, seed/schema, advisory lock/standby, and shutdown paths implemented; standby takeover tested; lock-loss behavior needs deployment verification |
| `render.yaml` + live deployment | Partial | Blueprint added; deployment not started. Live URL: _to be filled after deployment_ |

Next steps beyond this scope: multi-process safety (`SELECT ... FOR UPDATE` or per-junction leader election), authentication and operator identity, emergency auto-expiry, flashing-red fail-safe, per-lane signals, metrics, MQTT telemetry ingestion, SSE for the console.

---

### 4.6 AI / Tool Usage

Copilot SDK in VS Code: requirements analysis, implementation, and test scaffolding. PowerShell, pytest, npm/Vite, and a disposable local PostgreSQL instance were used for validation.

---

## 5. API Contract

Base path `/api`. JSON in, JSON out. Errors use one shape:

```json
{ "error": { "code": "MANUAL_LOCKED", "message": "Junction is under manual control by operator-1" } }
```

| Method & path | Purpose | Success | Errors |
|---|---|---|---|
| `GET /api/health` | Host health check (liveness + readiness) | `200 {"status":"ok","role":"active\|standby","db":"up"}`; returns `503` only if the process cannot reach the database after startup | |
| `GET /api/junctions` | List junction summaries (id, name, mode, phase) | `200` | |
| `POST /api/junctions` | Create junction `{id, name, config?}`; starts at ALL_RED, then AUTOMATIC | `201` snapshot | `409` id exists, `422` |
| `GET /api/junctions/{id}` | Full snapshot (see below) | `200` | `404` |
| `POST /api/junctions/{id}/commands` | Operator intent | `200 {accepted, mode, noop?}` | `409` (MANUAL_LOCKED / EMERGENCY_ACTIVE / JUNCTION_DEGRADED), `422`, `404` |
| `POST /api/telemetry/events` | Vehicle event | `200 {status: ACCEPTED \| DUPLICATE \| STALE, queues}` | `422`, `404` |
| `POST /api/controller/ack` | Simulate controller response `{junction_id, response, delay_ms?}` | `200 {applied, resolved_pending}` | `422`, `404` |
| `GET /api/junctions/{id}/history` | Audit log, newest first; query: `event_type`, `direction`, `mode`, `limit` (default 100, max 500), `before_id` | `200 {items, next_before_id}` | `404` |

Command request examples:

```json
{ "command_type": "MANUAL_GREEN_REQUEST", "direction": "S", "operator_id": "op-1", "duration_seconds": 60 }
{ "command_type": "RETURN_TO_AUTOMATIC", "operator_id": "op-1" }
```

Snapshot (`GET /api/junctions/{id}`):

```json
{
  "id": "junction-a", "name": "Junction A", "server_time": "…", "version": 128,
  "mode": "AUTOMATIC", "phase": "GREEN_NS", "phase_status": "ACTIVE",
  "phase_deadline": "…", "next_axis": null,
  "desired_signals": { "N": "GREEN", "S": "GREEN", "E": "RED", "W": "RED" },
  "actual_signals":  { "N": "GREEN", "S": "GREEN", "E": "RED", "W": "RED" },
  "signals_diverged": false,
  "controller": { "status": "ONLINE", "sim_response": "ACK", "pending_command": null },
  "queues": { "N": { "count": 2, "oldest_wait_s": 4.1, "top_priority": "TRUCK" }, "S": {…}, "E": {…}, "W": {…} },
  "scores": { "NS": 18.5, "EW": 7.0 },
  "manual": null,
  "emergency": { "active": false, "direction": null, "vehicle_id": null },
  "degraded_reason": null,
  "vehicles_present": [ { "vehicle_id": "v1", "vehicle_type": "TRUCK", "direction": "N", "arrived_at": "…" } ]
}
```

Audit event types: `JUNCTION_CREATED`, `VEHICLE_ARRIVED`, `VEHICLE_CLEARED`, `DUPLICATE_EVENT_IGNORED`, `STALE_EVENT_IGNORED`, `PHASE_CHANGED`, `MODE_CHANGED`, `COMMAND_ACCEPTED`, `COMMAND_REJECTED`, `EMERGENCY_PREEMPTION`, `MANUAL_EXPIRED`, `MANUAL_CANCELLED_BY_EMERGENCY`, `CONTROLLER_COMMAND_SENT`, `CONTROLLER_ACK`, `CONTROLLER_NACK`, `CONTROLLER_OFFLINE`, `CONTROLLER_TIMEOUT`, `LATE_ACK_IGNORED`, `DEGRADED_ENTERED`, `DEGRADED_RECOVERED`, `CRASH_RECOVERY`, `INVARIANT_VIOLATION`.

---

## 6. Database Schema (summary)

```sql
CREATE TABLE IF NOT EXISTS junctions (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  config JSONB NOT NULL, state JSONB NOT NULL,
  version BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS processed_events (
  event_id TEXT PRIMARY KEY, junction_id TEXT NOT NULL REFERENCES junctions(id),
  outcome TEXT NOT NULL, received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS audit_log (
  id BIGSERIAL PRIMARY KEY, junction_id TEXT NOT NULL REFERENCES junctions(id),
  ts TIMESTAMPTZ NOT NULL, event_type TEXT NOT NULL, direction TEXT,
  mode TEXT NOT NULL, phase TEXT, actor TEXT NOT NULL, details JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_junction_id_idx ON audit_log (junction_id, id DESC);
-- trigger: BEFORE UPDATE OR DELETE ON audit_log -> RAISE EXCEPTION 'audit_log is append-only'
```

---

## 7. Build Order

1. **Scaffold:** repo layout, `docker-compose.yml` (Postgres), `schema.sql`, FastAPI app with `/api/health`, Vite app with proxy.
2. **Domain models + invariants:** enums, state dataclasses, `assert_invariants`, `JunctionConfig`.
3. **Engine core:** phase machine with ACK-gated transitions and deadlines; unit tests for clearance sequence and no conflicting greens.
4. **Telemetry rules:** validation models, dedupe, per-vehicle ordering, derived queues; unit tests.
5. **Scheduler:** scoring, switch decision, starvation; unit tests.
6. **Emergency and manual:** preemption, arbitration table, expiry; unit tests.
7. **Controller flow:** pending command, ACK/NACK/OFFLINE/timeout, DEGRADED and recovery; simulator; unit tests.
8. **Persistence + runtime:** repository, actor with queue and ticker, transaction per step, startup reconciliation, registry.
9. **API:** all endpoints, uniform errors, history filters; API tests including a parallel-request test and a restart test.
10. **Frontend:** polling hook and API client → intersection view → status bar → control panel → audit log → junction selector/create form → error handling and disabled states → stress test button.
11. **Hosting readiness:** `config.py` environment settings, static frontend serving with SPA fallback, DB connect retry, leader advisory lock, graceful shutdown, `Dockerfile`, `.dockerignore`, `render.yaml`; build and run the image locally against the compose database; deploy and run the acceptance checklist against the public URL.
12. **Docs:** `docs/api.http`, fill the Implementation Status table (including the live URL) and AI / Tool Usage section, verify the acceptance checklist.

---

## 8. Testing Requirements

Domain tests (no database, no HTTP, injected clock):
- No conflicting greens across a long simulated run, including a seeded randomized sequence of arrivals, commands and controller responses (invariants checked after every step).
- GREEN → GREEN across axes never occurs; YELLOW is 5 s and ALL_RED is 2 s from ACK.
- Duplicate `event_id` changes nothing; stale sequence ignored; early CLEARED tombstone blocks a late ARRIVED; queue never below 0.
- Scheduler: priority weighting, starvation bonus overrides larger queue, MIN_GREEN and MAX_GREEN, tie behavior.
- Emergency: preempts from the other axis through YELLOW and ALL_RED; holds green on the same axis; FIFO between two emergencies; cancels manual.
- Manual: each arbitration row; expiry returns to AUTOMATIC.
- Controller: NACK, OFFLINE and ACK timeout → DEGRADED with desired = ALL_RED; late ACK ignored; recovery via `RETURN_TO_AUTOMATIC`.
- Startup reconciliation from every persisted phase.

API tests (httpx against a test database):
- 50 concurrent mixed requests to one junction leave a consistent state and a strictly ordered audit log.
- Malformed telemetry returns 422; duplicate returns `DUPLICATE`.
- History filters work; audit rows cannot be updated or deleted.
- State, queues and audit survive an actor/app restart.
- Hosting behavior: `postgres://` URLs are normalized; settings fall back to defaults; schema and seed are idempotent; a second instance stays in standby (health 200, other routes 503) while the first holds the advisory lock and takes over when it exits; unknown non-`/api` paths return the SPA `index.html`, unknown `/api` paths return the JSON error shape.

---

## 9. Acceptance Checklist (definition of done)

- [ ] `docker compose up -d db`, backend and frontend start with documented commands.
- [ ] Junction A auto-cycles with correct YELLOW (5 s) and ALL_RED (2 s) timing and never shows conflicting greens, desired or actual.
- [ ] Posting the same `event_id` twice changes nothing and reports `DUPLICATE`.
- [ ] CLEARED before ARRIVED and repeated CLEARED events never produce a negative queue.
- [ ] Emergency arrival preempts through YELLOW → ALL_RED → GREEN for its direction; mode shows EMERGENCY.
- [ ] Manual request, conflicting operator rejection, expiry and RETURN_TO_AUTOMATIC behave as documented.
- [ ] NACK, OFFLINE and a delayed ACK beyond 3 s put the junction in DEGRADED with all-red desired state; the UI shows desired/actual divergence; recovery works.
- [ ] Stress test button produces a consistent result and a readable audit trail.
- [ ] Creating Junction B from the UI works and runs independently of Junction A.
- [ ] Killing the backend mid-transition and restarting preserves queues and audit log, and reconciles through ALL_RED before any GREEN.
- [ ] Audit history filters by event type, direction and mode.
- [ ] No `time.sleep()` / blocking sleep exists in any request path.
- [ ] Backend offline produces a visible error banner and recovers automatically when the backend returns.
- [ ] `docker build .` produces one image; `docker run` with only `DATABASE_URL` set serves the console at `/` and the API at `/api` on the same origin.
- [ ] The app reads `PORT` from the environment, binds `0.0.0.0`, logs to stdout and needs no files written to disk.
- [ ] The app starts cleanly when Postgres is slow to become ready, and repeated starts do not duplicate the schema or the seeded Junction A.
- [ ] Restarting or redeploying the hosted service reconciles through ALL_RED and keeps queues and audit log; two overlapping instances never both run the engine.
- [ ] `GET /api/health` is usable as the host health check.
- [ ] The public URL runs the full demo script (stress test, NACK, emergency, restart) with no code changes versus local.
- [ ] README sections 4.1-4.6 are complete and honest about unfinished items.

---

## 10. Local Setup (target commands)

```bash
# database
docker compose up -d db

# backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env          # DATABASE_URL=postgresql://factory:factory@localhost:5432/factory
uvicorn app.main:app --port 8000    # single worker (required by the concurrency design)
pytest

# frontend
cd frontend
npm install
npm run dev                         # http://localhost:5173
```

Production-like local run (same image the host runs):

```bash
docker build -t factory-interlock .
docker compose up -d db
docker run --rm -p 8000:8000 --network host \
  -e DATABASE_URL=postgresql://factory:factory@localhost:5432/factory \
  factory-interlock                 # console + API at http://localhost:8000
```

---

## 11. Hosting & Deployment (live-hosting requirements)

### 11.1 Design requirements

**Single deployable, single origin.** The Docker image contains the API and the built operator console. FastAPI serves `frontend/dist` at `/` (with SPA fallback to `index.html` for non-`/api` paths); everything else is under `/api`. The frontend calls a relative `/api` base URL by default, so no CORS and no per-environment frontend rebuild are needed. `VITE_API_BASE_URL` is an optional build-time override for split hosting, together with `CORS_ORIGINS` on the backend. Local development keeps the Vite dev server with an `/api` proxy.

**Configuration through environment variables only** (all read in `app/config.py`, with the defaults shown):

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | none (required) | PostgreSQL connection string. Both `postgres://` and `postgresql://` schemes are accepted and normalized. Managed hosts usually require TLS; `?sslmode=require` in the URL is honored |
| `PORT` | `8000` | Port injected by the host |
| `HOST` | `0.0.0.0` | Bind address |
| `LOG_LEVEL` | `INFO` | Log verbosity; logs go to stdout as plain lines |
| `CORS_ORIGINS` | empty | Comma-separated allowed origins; empty means same-origin only |
| `STATIC_DIR` | `/srv/static` in the image, unset locally | Where the built frontend lives; if unset or missing the API runs without serving a UI |
| `SEED_DEFAULT_JUNCTION` | `true` | Create "Junction A" if it does not exist |
| `DB_POOL_MAX` | `5` | Small pool so small managed databases are not exhausted |
| `TICK_INTERVAL_MS` | `500` | Actor tick period |
| `WEB_CONCURRENCY` | `1` | Must stay 1 (single active engine) |

No secrets are committed. `.env` is git-ignored; `.env.example` lists the variables above with placeholder values.

**Startup resilience** (hosts start the app and database in arbitrary order):
- Connect to PostgreSQL with retries (about 10 attempts, exponential backoff capped at 30 s) before exiting with a clear error.
- Schema creation (`CREATE ... IF NOT EXISTS`, trigger created idempotently) and seeding of Junction A (`INSERT ... ON CONFLICT DO NOTHING`) are safe to run on every start.
- The startup sequence is: connect → acquire leader lock → apply schema → seed → load junctions → run `Startup` reconciliation for every junction → start actors and tickers.

**Single active instance via advisory lock.** Many hosts start the new version before stopping the old one. A dedicated database connection holds `pg_try_advisory_lock(<fixed app key>)`. An instance that fails to get the lock stays in **standby**: `/api/health` answers `200` with `"role":"standby"` so the host keeps the deploy alive, while every other `/api` route answers `503 STANDBY`, and the instance retries the lock every second. When the old instance exits, its connection closes, the lock is released, and the standby instance becomes active and runs `Startup` reconciliation. An active instance that loses its lock connection exits so the host restarts it. The optimistic `version` check on `junctions` remains as a second guard.

**Graceful shutdown.** On SIGTERM: stop accepting requests, stop the tickers, let each actor finish the message in flight (up to 5 s), close the pool, release the lock. Anything lost to a hard kill is covered by crash recovery.

**Restart, redeploy and sleep are all crashes.** No in-memory state is required to survive. The container filesystem is ephemeral and unused; PostgreSQL is the only store. Free-tier hosts that sleep an idle service pause the signal cycle until the next request wakes it, after which reconciliation passes through confirmed ALL_RED. This is expected demo behavior and is documented, not hidden.

**Time handling.** The server stores and returns UTC ISO-8601 timestamps (with `Z`). The UI displays local time and computes countdowns from `server_time` (offset against the browser clock) so client clock skew does not distort phase timers.

**Public demo hygiene.** Request bodies are limited to 64 KB, strings have maximum lengths, `limit` on history is capped at 500, and error bodies never contain stack traces. No authentication exists in this version (see Assumptions #17); the deployment holds only simulated data.

### 11.2 Required deployment files

`Dockerfile`:

```dockerfile
FROM node:20-alpine AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 STATIC_DIR=/srv/static WEB_CONCURRENCY=1
WORKDIR /srv
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY --from=web /web/dist ./static
RUN useradd -m app && chown -R app /srv
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/api/health'%os.environ.get('PORT','8000'))"
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
```

`render.yaml`:

```yaml
services:
  - type: web
    name: factory-interlock
    runtime: docker
    plan: free              # plan names and limits change; adjust as needed
    healthCheckPath: /api/health
    envVars:
      - key: DATABASE_URL
        fromDatabase:
          name: factory-db
          property: connectionString
      - key: LOG_LEVEL
        value: INFO
databases:
  - name: factory-db
    plan: free              # free databases may be time-limited; use a paid plan for long-lived demos
```

`docker-compose.yml` keeps the `db` service for development and adds an `app` service under the profile `prod` that builds the same `Dockerfile`, so the hosted image can be tested locally.

### 11.3 Deployment steps (target procedure)

1. Push the repository to GitHub.
2. In Render, create a new Blueprint from the repository; it provisions the database and the web service from `render.yaml`.
3. Wait for the health check to pass, then open the service URL: the operator console loads at `/`, API docs at `/docs`.
4. Smoke test: `curl https://<host>/api/health`, create a junction from the UI, press the Concurrent Stress Test button.
5. Record the live URL in the Implementation Status table.

Any other Docker host follows the same pattern: provide `DATABASE_URL`, route traffic to `$PORT`, keep the instance count at 1, use `/api/health` as the health check.
