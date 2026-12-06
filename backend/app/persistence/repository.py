from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.domain.models import (
    Axis,
    AuditEntry,
    ControllerStatus,
    Direction,
    JunctionConfig,
    JunctionState,
    ManualControl,
    Mode,
    PendingCommand,
    Phase,
    PhaseStatus,
    Signal,
    TelemetryEvent,
    Vehicle,
    VehicleStatus,
    VehicleType,
)


class ConcurrentStateUpdate(RuntimeError):
    pass


class DuplicateEvent(RuntimeError):
    pass


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key.value if isinstance(key, Enum) else key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def state_to_json(state: JunctionState) -> dict[str, Any]:
    data = asdict(state)
    data.pop("processed_events", None)
    return _json_value(data)


def state_from_json(data: dict[str, Any]) -> JunctionState:
    parse_datetime = lambda value: datetime.fromisoformat(value) if value else None
    vehicles = {
        vehicle_id: Vehicle(
            vehicle_id=item["vehicle_id"],
            vehicle_type=VehicleType(item["vehicle_type"]),
            direction=Direction(item["direction"]),
            status=VehicleStatus(item["status"]),
            last_seq=item["last_seq"],
            arrived_at=parse_datetime(item.get("arrived_at")),
            updated_at=parse_datetime(item.get("updated_at")),
        )
        for vehicle_id, item in data.get("vehicles", {}).items()
    }
    pending_data = data.get("pending_command")
    manual_data = data.get("manual")
    return JunctionState(
        junction_id=data["junction_id"],
        mode=Mode(data["mode"]),
        phase=Phase(data["phase"]),
        phase_status=PhaseStatus(data["phase_status"]),
        current_axis=Axis(data["current_axis"]) if data.get("current_axis") else None,
        next_axis=Axis(data["next_axis"]) if data.get("next_axis") else None,
        phase_started_at=parse_datetime(data.get("phase_started_at")),
        phase_deadline=parse_datetime(data.get("phase_deadline")),
        desired_signals={
            Direction(direction): Signal(signal)
            for direction, signal in data.get("desired_signals", {}).items()
        },
        actual_signals={
            Direction(direction): Signal(signal) if signal is not None else None
            for direction, signal in data.get("actual_signals", {}).items()
        },
        pending_command=PendingCommand(
            pending_data["command_id"],
            parse_datetime(pending_data["deadline"]),
            pending_data["kind"],
        )
        if pending_data
        else None,
        controller_status=ControllerStatus(data["controller_status"]),
        manual=ManualControl(
            manual_data["operator_id"],
            Axis(manual_data["target_axis"]),
            parse_datetime(manual_data["expires_at"]),
        )
        if manual_data
        else None,
        degraded_reason=data.get("degraded_reason"),
        vehicles=vehicles,
        processed_events=dict(data.get("processed_events", {})),
        version=data.get("version", 0),
    )


async def create_junction(
    pool: AsyncConnectionPool,
    junction_id: str,
    name: str,
    config: JunctionConfig,
    state: JunctionState,
) -> None:
    async with pool.connection() as connection:
        async with connection.transaction():
            created_at = datetime.now(timezone.utc)
            await connection.execute(
                """
                INSERT INTO junctions (id, name, config, state, version)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (junction_id, name, Jsonb(_json_value(asdict(config))), Jsonb(state_to_json(state)), state.version),
            )
            await connection.execute(
                """
                INSERT INTO audit_log
                    (junction_id, ts, event_type, direction, mode, phase, actor, details)
                VALUES (%s, %s, 'JUNCTION_CREATED', NULL, 'AUTOMATIC', 'ALL_RED', 'system', %s)
                """,
                (junction_id, created_at, Jsonb({"name": name})),
            )


async def get_junction(pool: AsyncConnectionPool, junction_id: str):
    async with pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT id, name, config, state, version FROM junctions WHERE id = %s",
            (junction_id,),
        )
        return await cursor.fetchone()


async def list_junctions(pool: AsyncConnectionPool):
    async with pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT id, name, state, version FROM junctions ORDER BY id"
        )
        return await cursor.fetchall()


async def load_processed_events(pool: AsyncConnectionPool, junction_id: str) -> dict[str, str]:
    async with pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT event_id, outcome FROM processed_events WHERE junction_id = %s",
            (junction_id,),
        )
        return dict(await cursor.fetchall())


async def save_step(
    pool: AsyncConnectionPool,
    junction_id: str,
    expected_version: int,
    state: JunctionState,
    audit: list[AuditEntry],
    telemetry: TelemetryEvent | None,
) -> None:
    async with pool.connection() as connection:
        async with connection.transaction():
            if telemetry:
                cursor = await connection.execute(
                    """
                    INSERT INTO processed_events (event_id, junction_id, outcome)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (event_id) DO NOTHING
                    RETURNING event_id
                    """,
                    (
                        telemetry.event_id,
                        junction_id,
                        state.processed_events.get(telemetry.event_id, "ACCEPTED"),
                    ),
                )
                if await cursor.fetchone() is None:
                    raise DuplicateEvent(telemetry.event_id)

            cursor = await connection.execute(
                """
                UPDATE junctions
                SET state = %s, version = %s, updated_at = now()
                WHERE id = %s AND version = %s
                """,
                (Jsonb(state_to_json(state)), state.version, junction_id, expected_version),
            )
            if cursor.rowcount != 1:
                raise ConcurrentStateUpdate(f"Optimistic version check failed for {junction_id}")

            for entry in audit:
                await connection.execute(
                    """
                    INSERT INTO audit_log
                        (junction_id, ts, event_type, direction, mode, phase, actor, details)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        junction_id,
                        entry.occurred_at,
                        entry.event_type,
                        entry.direction.value if entry.direction else None,
                        state.mode.value,
                        state.phase.value,
                        entry.actor,
                        Jsonb(_json_value(entry.details)),
                    ),
                )
async def query_history(
    pool: AsyncConnectionPool,
    junction_id: str,
    *,
    event_type: str | None = None,
    direction: str | None = None,
    mode: str | None = None,
    limit: int = 100,
    before_id: int | None = None,
):
    conditions = ["junction_id = %s"]
    values: list[Any] = [junction_id]
    for column, value in (("event_type", event_type), ("direction", direction), ("mode", mode)):
        if value is not None:
            conditions.append(f"{column} = %s")
            values.append(value)
    if before_id is not None:
        conditions.append("id < %s")
        values.append(before_id)
    values.append(min(max(limit, 1), 500) + 1)
    query = f"""
        SELECT id, ts, event_type, direction, mode, phase, actor, details
        FROM audit_log
        WHERE {' AND '.join(conditions)}
        ORDER BY id DESC
        LIMIT %s
    """
    async with pool.connection() as connection:
        cursor = await connection.execute(query, values)
        return await cursor.fetchall()
