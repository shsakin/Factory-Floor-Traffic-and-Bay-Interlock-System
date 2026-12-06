from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from app.domain.engine import step
from app.domain.models import (
    Axis,
    Direction,
    Input,
    JunctionConfig,
    JunctionState,
    TelemetryEvent,
    Tick,
    VehicleStatus,
)
from app.domain.scheduler import PRIORITY_WEIGHT, axis_score
from app.persistence.repository import DuplicateEvent, save_step
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)


def _utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class _QueueItem:
    message: Input | None
    future: asyncio.Future
    action: str = "step"


class JunctionActor:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        state: JunctionState,
        config: JunctionConfig,
        *,
        tick_interval_ms: int = 500,
        dispatch_effects: Callable[[list[Any]], None] | None = None,
    ):
        self.pool = pool
        self.state = state
        self.config = config
        self.tick_interval = tick_interval_ms / 1000
        self.dispatch_effects = dispatch_effects or (lambda effects: None)
        self._queue: asyncio.Queue[_QueueItem] = asyncio.Queue()
        self._worker_task: asyncio.Task | None = None
        self._ticker_task: asyncio.Task | None = None
        self._stopping = False

    async def start(self) -> None:
        if self._worker_task is not None:
            return
        self._worker_task = asyncio.create_task(self._run(), name=f"actor:{self.state.junction_id}")
        self._ticker_task = asyncio.create_task(self._tick(), name=f"ticker:{self.state.junction_id}")

    async def submit(self, message: Input) -> dict[str, Any]:
        if self._stopping:
            raise RuntimeError(f"Junction actor {self.state.junction_id} is stopping")
        future = asyncio.get_running_loop().create_future()
        await self._queue.put(_QueueItem(message, future))
        return await future

    async def snapshot(self) -> dict[str, Any]:
        if self._stopping:
            raise RuntimeError(f"Junction actor {self.state.junction_id} is stopping")
        future = asyncio.get_running_loop().create_future()
        await self._queue.put(_QueueItem(None, future, "snapshot"))
        return await future

    async def close(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        if self._ticker_task:
            self._ticker_task.cancel()
            try:
                await self._ticker_task
            except asyncio.CancelledError:
                pass
        if self._worker_task:
            future = asyncio.get_running_loop().create_future()
            await self._queue.put(_QueueItem(None, future, "stop"))
            await asyncio.wait_for(future, timeout=5)
            await self._worker_task

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(self.tick_interval)
            try:
                await self.submit(Tick())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Ticker failed for junction %s", self.state.junction_id)

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if item.action == "stop":
                    if not item.future.done():
                        item.future.set_result(None)
                    return
                if item.action == "snapshot":
                    if not item.future.done():
                        item.future.set_result(self._snapshot(datetime.now(timezone.utc)))
                    continue
                await self._process(item)
            finally:
                self._queue.task_done()

    async def _process(self, item: _QueueItem) -> None:
        message = item.message
        if message is None:
            item.future.set_exception(ValueError("Actor message cannot be empty"))
            return
        old_state = self.state
        now = datetime.now(timezone.utc)
        try:
            result = step(old_state, message, now, self.config)
            if result.new_state.version != old_state.version:
                try:
                    await save_step(
                        self.pool,
                        old_state.junction_id,
                        old_state.version,
                        result.new_state,
                        result.audit,
                        message if isinstance(message, TelemetryEvent) else None,
                    )
                except DuplicateEvent:
                    if not isinstance(message, TelemetryEvent):
                        raise
                    duplicate_state = deepcopy(old_state)
                    duplicate_state.processed_events[message.event_id] = "DUPLICATE"
                    result = step(duplicate_state, message, now, self.config)
                    await save_step(
                        self.pool,
                        old_state.junction_id,
                        old_state.version,
                        result.new_state,
                        result.audit,
                        None,
                    )
            self.state = result.new_state
            if result.effects:
                self.dispatch_effects(result.effects)
            if not item.future.done():
                item.future.set_result(result.response)
        except Exception as error:
            logger.exception("Actor step failed for junction %s", old_state.junction_id)
            if not item.future.done():
                item.future.set_exception(error)

    def _snapshot(self, now: datetime) -> dict[str, Any]:
        state = self.state
        present = [
            vehicle for vehicle in state.vehicles.values()
            if vehicle.status == VehicleStatus.PRESENT
        ]
        queues = {}
        for direction in Direction:
            vehicles = [v for v in present if v.direction == direction]
            oldest = min((v.arrived_at for v in vehicles if v.arrived_at), default=None)
            top = max(vehicles, key=lambda v: PRIORITY_WEIGHT[v.vehicle_type], default=None)
            queues[direction.value] = {
                "count": len(vehicles),
                "oldest_wait_s": max(0.0, (now - oldest).total_seconds()) if oldest else 0.0,
                "top_priority": top.vehicle_type.value if top else None,
            }
        emergency = min(
            (v for v in present if v.vehicle_type.value == "EMERGENCY"),
            key=lambda v: (v.arrived_at or now, v.vehicle_id),
            default=None,
        )
        return {
            "id": state.junction_id,
            "server_time": _utc_iso(now),
            "version": state.version,
            "mode": state.mode.value,
            "phase": state.phase.value,
            "phase_status": state.phase_status.value,
            "phase_deadline": _utc_iso(state.phase_deadline),
            "next_axis": state.next_axis.value if state.next_axis else None,
            "desired_signals": {d.value: state.desired_signals[d].value for d in Direction},
            "actual_signals": {
                d.value: state.actual_signals[d].value if state.actual_signals[d] else None
                for d in Direction
            },
            "signals_diverged": state.desired_signals != state.actual_signals,
            "controller": {
                "status": state.controller_status.value,
                "sim_response": getattr(self, "sim_response", "ACK"),
                "sim_delay_ms": getattr(self, "sim_delay_ms", 200),
                "pending_command": (
                    {
                        "command_id": state.pending_command.command_id,
                        "deadline": _utc_iso(state.pending_command.deadline),
                        "kind": state.pending_command.kind,
                    }
                    if state.pending_command
                    else None
                ),
            },
            "queues": queues,
            "scores": {
                axis.value: axis_score(state, axis, now, self.config)
                for axis in Axis
            },
            "manual": (
                {
                    "operator_id": state.manual.operator_id,
                    "target_axis": state.manual.target_axis.value,
                    "expires_at": _utc_iso(state.manual.expires_at),
                }
                if state.manual
                else None
            ),
            "emergency": {
                "active": emergency is not None,
                "direction": emergency.direction.value if emergency else None,
                "vehicle_id": emergency.vehicle_id if emergency else None,
            },
            "degraded_reason": state.degraded_reason,
            "vehicles_present": [
                {
                    "vehicle_id": v.vehicle_id,
                    "vehicle_type": v.vehicle_type.value,
                    "direction": v.direction.value,
                    "sequence_no": v.last_seq,
                    "arrived_at": _utc_iso(v.arrived_at),
                }
                for v in sorted(present, key=lambda vehicle: (vehicle.arrived_at or now, vehicle.vehicle_id))
            ],
        }
