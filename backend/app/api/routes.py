from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg.errors import UniqueViolation

from app.api.errors import api_error
from app.api.schemas import (
    CommandRequest,
    ControllerRequest,
    CreateJunctionRequest,
    TelemetryRequest,
)
from app.controller.simulator import SimulatorMode
from app.domain.models import (
    CommandType,
    ControllerResponse,
    Direction,
    OperatorCommand,
    TelemetryEvent,
    VehicleType,
)
from app.persistence.repository import get_junction, list_junctions, query_history

router = APIRouter(prefix="/api")


def _utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _active(request: Request) -> None:
    if request.app.state.role != "active":
        raise api_error(503, "STANDBY", "This instance is standing by for the active application.")


def _actor(request: Request, junction_id: str):
    _active(request)
    actor = request.app.state.registry.get(junction_id)
    if actor is None:
        raise api_error(404, "JUNCTION_NOT_FOUND", f"Junction '{junction_id}' does not exist.")
    return actor


@router.get("/health")
async def health(request: Request):
    pool = request.app.state.pool
    db_status = "up"
    try:
        async with pool.connection() as connection:
            await connection.execute("SELECT 1")
    except Exception:
        db_status = "down"
    response = {"status": "ok" if db_status == "up" else "unavailable", "role": request.app.state.role, "db": db_status}
    if db_status != "up":
        raise HTTPException(status_code=503, detail=response)
    return response


@router.get("/junctions")
async def get_junctions(request: Request):
    _active(request)
    summaries = []
    for junction_id, name, _, _ in await list_junctions(request.app.state.pool):
        actor = request.app.state.registry.get(junction_id)
        if actor is None:
            continue
        snapshot = await actor.snapshot()
        summaries.append(
            {"id": junction_id, "name": name, "mode": snapshot["mode"], "phase": snapshot["phase"]}
        )
    return summaries


@router.post("/junctions", status_code=201)
async def create_junction(body: CreateJunctionRequest, request: Request):
    _active(request)
    try:
        snapshot = await request.app.state.registry.create(
            body.id, body.name, body.junction_config()
        )
    except UniqueViolation:
        raise api_error(409, "JUNCTION_EXISTS", f"Junction '{body.id}' already exists.")
    except ValueError as error:
        raise api_error(422, "INVALID_CONFIG", str(error))
    snapshot["name"] = body.name
    return snapshot


@router.get("/junctions/{junction_id}")
async def get_junction_snapshot(junction_id: str, request: Request):
    actor = _actor(request, junction_id)
    row = await get_junction(request.app.state.pool, junction_id)
    snapshot = await actor.snapshot()
    snapshot["name"] = row[1]
    return snapshot


@router.post("/junctions/{junction_id}/commands")
async def send_command(junction_id: str, body: CommandRequest, request: Request):
    actor = _actor(request, junction_id)
    try:
        command = OperatorCommand(
            CommandType(body.command_type.value),
            body.operator_id,
            Direction(body.direction) if body.direction else None,
            body.duration_seconds,
        )
        result = await actor.submit(command)
    except ValueError as error:
        raise api_error(422, "INVALID_COMMAND", str(error))
    if not result["accepted"]:
        code = str(result["code"])
        messages = {
            "MANUAL_LOCKED": "Junction is under manual control by another operator.",
            "EMERGENCY_ACTIVE": "Manual control is unavailable during an emergency.",
            "JUNCTION_DEGRADED": "Junction is degraded; request recovery instead.",
        }
        raise api_error(409, code, messages.get(code, code))
    return result


@router.post("/telemetry/events")
async def post_telemetry(body: TelemetryRequest, request: Request):
    actor = _actor(request, body.junction_id)
    event = TelemetryEvent(
        event_id=body.event_id,
        junction_id=body.junction_id,
        event_type=body.event_type.value,
        vehicle_id=body.vehicle_id,
        vehicle_type=VehicleType(body.vehicle_type),
        direction=Direction(body.direction),
        sequence_no=body.sequence_no,
        timestamp=body.timestamp,
    )
    return await actor.submit(event)


@router.post("/controller/ack")
async def controller_ack(body: ControllerRequest, request: Request):
    actor = _actor(request, body.junction_id)
    mode = SimulatorMode(body.response.value)
    resolved = await request.app.state.simulator.set_mode(
        body.junction_id, mode, body.delay_ms
    )
    return {"applied": True, "resolved_pending": resolved}


@router.get("/junctions/{junction_id}/history")
async def get_history(
    junction_id: str,
    request: Request,
    event_type: str | None = Query(default=None, max_length=64),
    direction: str | None = Query(default=None, pattern="^(N|S|E|W)$"),
    mode: str | None = Query(default=None, pattern="^(AUTOMATIC|MANUAL|EMERGENCY|DEGRADED)$"),
    limit: int = Query(default=100, ge=1, le=500),
    before_id: int | None = Query(default=None, ge=1),
):
    _actor(request, junction_id)
    rows = await query_history(
        request.app.state.pool,
        junction_id,
        event_type=event_type,
        direction=direction,
        mode=mode,
        limit=limit,
        before_id=before_id,
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {
            "id": row[0],
            "ts": _utc_iso(row[1]),
            "event_type": row[2],
            "direction": row[3],
            "mode": row[4],
            "phase": row[5],
            "actor": row[6],
            "details": row[7],
        }
        for row in rows
    ]
    return {
        "items": items,
        "next_before_id": items[-1]["id"] if has_more and items else None,
    }
