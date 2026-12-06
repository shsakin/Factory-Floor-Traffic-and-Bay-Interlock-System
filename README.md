# Factory Floor Traffic & Bay Interlock System

A local industrial-IoT simulation for managing factory junction signals shared by forklifts, AGVs, trucks, and emergency vehicles. It includes a FastAPI backend, PostgreSQL persistence, a simulated controller, and a React operator console.

> **Safety:** This is a demo simulator, not safety-certified control software. Do not connect it to real traffic signals, PLCs, vehicles, or factory equipment.

## Run the application with Docker

Requirements: Docker Desktop with the Docker Compose plugin.

From the project folder:

```powershell
docker compose --profile prod up --build -d
docker compose --profile prod ps
```

Open:

- Operator console: [http://localhost:8000](http://localhost:8000)
- Interactive API documentation: [http://localhost:8000/docs](http://localhost:8000/docs)
- Health check: [http://localhost:8000/api/health](http://localhost:8000/api/health)

View application logs with `docker compose logs -f app`. Stop the services with `docker compose --profile prod down`. Junction state and audit history are stored in the `factory-postgres` Docker volume and remain when containers stop. **Do not add `-v` to `down` unless you intend to delete that database volume.**

## Run from source (optional)

Requirements: Python 3.11+, Node.js 20+, npm, and Docker Desktop. In PowerShell, from the project folder:

```powershell
Copy-Item .env.example .env
docker compose up -d db
```

In a first terminal:

```powershell
Set-Location backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py -m uvicorn --env-file ..\.env app.main:app --port 8000 --workers 1
```

In a second terminal:

```powershell
Set-Location frontend
npm ci
npm run dev
```

Open [http://localhost:5173](http://localhost:5173); Vite forwards `/api` requests to the backend on port 8000. Run only one backend process/worker at a time. If the Docker `app` service is already running, stop it first with `docker compose --profile prod stop app` before starting the source backend.

## 1. Architecture & Concurrency Strategy

The backend separates transport, runtime, domain, controller simulation, and persistence:

- `backend/app/api` validates HTTP requests with Pydantic and maps domain outcomes to HTTP responses. Clients send telemetry and operator intents; there is no endpoint for setting raw signal colors.
- `backend/app/runtime` owns one `JunctionActor` per junction. Each actor has one `asyncio.Queue`, one worker, and a ticker that submits `Tick` messages.
- `backend/app/domain` holds the state, scheduler, invariants, and deterministic `step(state, input, now, config)` engine. It does not import FastAPI or PostgreSQL code. The same state and input at the same time produce the same transition.
- `backend/app/controller` simulates a PLC. It receives effects only after persistence commits, then submits ACK/NACK/OFFLINE responses to the actor's queue; it never edits state directly.
- `backend/app/persistence` stores junction state/configuration, processed event IDs, and append-only audit history in PostgreSQL.
- `frontend/src` is a React operator console; it polls snapshots every second and filtered history every two seconds.

For a junction, telemetry, commands, controller responses, and timer ticks all enter the same queue and are handled one at a time. The actor computes the transition, commits state, audit entries, and any processed-event record in a database transaction, then dispatches controller effects and returns the result. This serialization prevents requests for one junction from interleaving state changes; separate junction actors can proceed independently. A version-checked update (`WHERE id = ... AND version = ...`) is a secondary consistency guard. A unique database key on `event_id` also protects deduplication across concurrent requests and application restarts.

The application is designed for one active process and one Uvicorn worker. A PostgreSQL advisory lock prevents two app processes from controlling the same database at once; a second process stays in standby and retries acquisition. This is not a multi-process actor implementation. Phase deadlines, manual expiry, and controller ACK deadlines are persisted timestamps. The ticker and simulator use asynchronous delays; request handlers do not block or sleep.

## 2. Scheduling & State Machine

Directions N/S form axis NS; E/W form EW. Both directions on one axis always share a signal. Legal operating phases are `ALL_RED`, `GREEN_NS`, `YELLOW_NS`, `GREEN_EW`, and `YELLOW_EW`. A normal axis change follows:

`GREEN(axis) -> YELLOW(axis) -> ALL_RED -> GREEN(next axis)`

Yellow is fixed at 5 seconds and all-red at 2 seconds. Those timers start when the controller ACKs the phase command, not when it is sent, and are not shortened for an emergency or manual request. Green is issued only from acknowledged all-red. Each direction has a desired signal and a separate controller-confirmed actual signal; only a matching ACK updates actual signals. Conflicting greens, disagreement between directions on one axis, phase/signal mismatches, and invalid pending-command state are checked as invariants.

For each direction `d`, let `Q(d)` be the present-vehicle count, `P(d)` the highest priority weight in that queue (zero when empty), and `W(d)` the age in seconds of its oldest present vehicle (zero when empty):

```text
direction_score(d) = 1.0 * Q(d) + 2.0 * P(d) + 0.5 * W(d)
axis_score(a) = sum(direction_score(d) for d in a) + starvation_bonus(a)

starvation_bonus(a) = 0                                      when oldest_wait(a) <= 45 s
                      100 + 5 * (oldest_wait(a) - 45 s)      otherwise, if a has a vehicle
```

Priority weights are EMERGENCY 100, TRUCK 6, FORKLIFT 3, and EMPLOYEE_VEHICLE 1. Values and thresholds are part of per-junction configuration; yellow/all-red remain fixed. On an automatic green, the scheduler holds for at least 10 seconds. It holds if the opposite axis has no queue; otherwise it switches when the current green has reached 30 seconds, its own queue is empty, or the opposite score exceeds its score by more than 2.0. Axis selection ties resolve to NS.

Emergency vehicles are served first-arrived-first-served across axes. An emergency on the currently green axis keeps that green active; one on the other axis retargets the transition through yellow and all-red immediately (without waiving either clearance duration). During yellow/all-red, the next axis can be retargeted. A manual green request drives its chosen axis through the same clearances and holds it for a default 60 seconds (maximum 300). The same operator may replace their request; another operator is rejected while the lock is active. Emergency arrival cancels manual control. NACK, OFFLINE, ACK timeout, state divergence, or an invariant failure enters `DEGRADED`; desired signals are set to all-red and one fail-safe command is sent. Recovery is an explicit return-to-automatic command followed by an acknowledged all-red.

Telemetry is deduplicated by event ID and ordered by increasing sequence number per vehicle. Stale events are ignored; an early clear creates a tombstone so a late, lower-sequence arrival cannot add a vehicle. Queue counts are derived from present vehicle records rather than decremented counters.

## 3. Crash Recovery Protocol

PostgreSQL is the source of durable state:

- `junctions` stores the configuration, serialized state (phase/mode, desired and actual signals, controller command/deadline, manual state, vehicles and sequence numbers), and optimistic version.
- `processed_events` stores globally unique telemetry event IDs and outcomes.
- `audit_log` stores event history. A database trigger rejects updates and deletes.

Each actor transition commits its junction state, event-deduplication record when applicable, and audit entries atomically. Controller effects are dispatched only after commit. This means a crash before commit leaves the input unapplied; after commit, a retry of telemetry is recognized as a duplicate.

Every process startup treats physical signal state as untrusted. After acquiring the database advisory lock, the service applies the idempotent schema, seeds Junction A if needed, loads each junction and its processed-event IDs, and submits a `Startup` message to its actor. Startup discards pending commands and manual control, marks actual signals unknown, sets desired signals to all-red, and requests controller reconciliation. The engine does not grant green until the all-red ACK and the full two-second all-red clearance have completed. A failed reconciliation leaves the junction degraded. Queues and audit history survive because they are persisted; the signal-cycle timer is restarted from confirmed all-red rather than resumed mid-transition.

If another instance already holds the advisory lock, this process stays standby and retries. On shutdown it stops actor tickers, lets in-flight work finish, closes the pool, and releases the lock. A lost leader connection is treated as loss of leadership: its actors stop and the process returns to standby/retries, rather than continuing to issue commands without the lock.

## 4. Assumptions / Questions / Requirement Issues

| Requirement gap or edge case | Decision |
|---|---|
| Telemetry omitted junction and direction, both needed to route and queue a vehicle | Both are required fields; unknown junctions return 404. |
| Sequence-number scope and out-of-order events were unspecified | Sequence is monotonic per vehicle. `sequence_no <= last_seq` is stale; early clears are retained as tombstones. |
| “Queue” was not defined | It is the count of vehicles whose status is PRESENT for a direction. Cleared records/tombstones are pruned after ten minutes. |
| Client timestamps may be inaccurate | Server receipt time drives waiting and scheduling; supplied timestamps are validated and retained for audit details. |
| Failure signal behavior was unspecified | Degraded mode requests all-red directly, the documented exception to normal clearance sequencing. This simulator is not a hardware safety monitor. |
| An emergency clear event may be lost | There is no automatic emergency expiry; an operator must send a clear event through the simulator. |
| Conflicting operators and manual duration were unspecified | A trusted `operator_id` owns the manual lock; default duration is 60 seconds and maximum is 300. There is no authentication in this demo. |
| Manual interaction with emergency and recovery | Emergency cancels manual control; degraded recovery is explicit via return-to-automatic and requires a controller ACK. |
| The API's controller-ACK endpoint is a simulation control, not a real PLC interface | It changes the simulator's sticky ACK/NACK/OFFLINE/delayed-ACK mode and resolves an outstanding command if present. |
| Process count and concurrent controllers | One worker/active process is assumed and enforced with a PostgreSQL advisory lock. Multi-process actors and distributed scaling are out of scope. |
| Real-world layout and safety protections | Pedestrians, turn lanes, per-lane signals, authentication, rate limiting, and real PLC integration are out of scope. Use only simulated data. |

## 5. Implementation Status & Next Steps

“Done” means the listed behavior is implemented and has focused test coverage. “Partial” means core code exists, but an acceptance area, edge case, or end-to-end check remains.

| Area | Status | Notes |
|---|---|---|
| Domain engine, scheduler, signal invariants | Partial | Core phase, scoring, emergency, manual, and fail-safe behavior implemented; broader state-machine matrix remains. |
| Telemetry validation, dedupe, ordering | Done | Validation, global event-ID dedupe, per-vehicle sequence handling, and early-clear tombstones have focused tests. |
| PostgreSQL schema, state persistence, audit immutability | Done | State/history persistence, append-only audit trigger, and restart behavior have PostgreSQL integration coverage. |
| Junction creation and filtered history API | Done | Creation, duplicate-ID conflict, history filtering, and audit records have API integration coverage. |
| Per-junction actor, ticker, and optimistic-lock recovery | Partial | Requests are serialized and concurrent requests are tested; handling an unexpected version conflict still needs more coverage. |
| Controller simulation and degraded recovery | Partial | ACK/NACK/OFFLINE/delay, timeout, fail-safe, and recovery paths implemented; full failure matrix remains. |
| Crash recovery and advisory-lock standby | Partial | Startup reconciliation, queue/history persistence, and standby takeover are tested; lock-loss behavior needs broader testing. |
| Full API contract coverage | Partial | Core routes are implemented; some command/controller error and boundary cases remain to be tested. |
| Operator console and concurrent stress test | Partial | Polling dashboard, controls, visible controller-simulator selection, and stress test are implemented; full browser acceptance remains. |
| Backend test coverage | Partial | The default run currently passes 13 domain tests. Nine PostgreSQL integration tests are opt-in; rerun them against the Compose PostgreSQL 16 database using the instructions below. |


## Using the operator console

1. Select a junction or create one with a distinct ID and a display name.
2. Use **Vehicle telemetry** to add and clear simulated vehicles. Emergency vehicles change the mode and request priority through the normal clearance sequence.
3. Use **Manual override** to request a green for an axis or return to automatic mode. A different operator ID cannot take over an active manual lock.
4. The **Controller simulator** shows its selected response mode. Choose ACK, NACK, OFFLINE, or a delayed ACK; the selected button and active mode are displayed in the panel.
5. Check the intersection display for desired (commanded) and actual (controller-acknowledged) signals. A mismatch is highlighted. Use the audit filters to inspect events, or run the concurrent stress test.

All controls affect simulated state only. The operator console polls snapshots once per second and history every two seconds.

## API reference

FastAPI's interactive documentation is available at [http://localhost:8000/docs](http://localhost:8000/docs) when the app is running. Additional example requests are in [`docs/api.http`](./docs/api.http).

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/health` | Application role and database health |
| `GET` | `/api/junctions` | List junctions |
| `POST` | `/api/junctions` | Create a junction |
| `GET` | `/api/junctions/{id}` | Read a junction snapshot |
| `POST` | `/api/junctions/{id}/commands` | Request manual green or return to automatic |
| `POST` | `/api/telemetry/events` | Submit a vehicle arrival or clear event |
| `POST` | `/api/controller/ack` | Configure the controller simulator |
| `GET` | `/api/junctions/{id}/history` | Read filtered audit history |

Errors use a JSON envelope such as `{"error":{"code":"MANUAL_LOCKED","message":"..."}}`. Clients submit intents; raw signal states cannot be set through the API.

## Configuration

The backend reads configuration from environment variables. `.env.example` contains local development defaults; copy it to `.env` for the source setup above. Docker Compose supplies the database URL to the containerized app.

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | Required by source backend | PostgreSQL connection string; local example is in `.env.example` |
| `HOST` | `0.0.0.0` | Backend bind address |
| `PORT` | `8000` | Backend port |
| `LOG_LEVEL` | `INFO` | Log verbosity |
| `DB_POOL_MAX` | `5` | Maximum PostgreSQL pool size |
| `TICK_INTERVAL_MS` | `500` | Actor timer interval |
| `WEB_CONCURRENCY` | `1` | Must remain one for the in-process actor design |
| `SEED_DEFAULT_JUNCTION` | `true` | Create Junction A when the database has no junctions |
| `STATIC_DIR` | Unset for source development | Built frontend directory served by the backend |
| `CORS_ORIGINS` | Empty | Optional comma-separated allowed origins; same-origin is the default |

## Tests

From `backend`, run the domain tests (no database required):

```powershell
py -m unittest discover -s tests -v
```

Run the full pytest suite, including PostgreSQL API, persistence, concurrency, restart, and standby tests, against a **separate disposable database**. From the project folder:

```powershell
docker compose up -d db
docker compose exec -T db createdb -U factory factory_test
Set-Location backend
$env:TEST_DATABASE_URL = "postgresql://factory:factory@localhost:5432/factory_test"
py -m pytest -v
Remove-Item Env:\TEST_DATABASE_URL
Set-Location ..
docker compose exec -T db dropdb -U factory factory_test
```

The integration tests create junctions and audit records. Never point `TEST_DATABASE_URL` at a database containing data you need to keep. Without `TEST_DATABASE_URL`, pytest skips those database integration tests.

## Project limitations and next steps

This is a simulation with no authentication and no physical controller connection. The most useful remaining work is to expand edge-case coverage for manual/emergency/controller arbitration, complete browser-driven acceptance checks for the operator workflows and stress test, and add further restart/lock-loss tests. The repository's broader design notes are in [`Project reqs.md`](./Project%20reqs.md).

## AI / Tool Usage

Copilot SDK in VS Code was used for requirements analysis, implementation, and test scaffolding. PowerShell, pytest, npm/Vite, and disposable PostgreSQL databases were used for validation.
