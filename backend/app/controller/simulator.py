from __future__ import annotations

import asyncio
from enum import StrEnum

from app.domain.models import (
    ControllerResponse,
    ControllerResponseType,
    SendControllerCommand,
)
from app.runtime.actor import JunctionActor


class SimulatorMode(StrEnum):
    ACK = "ACK"
    NACK = "NACK"
    OFFLINE = "OFFLINE"
    DELAYED_ACK = "DELAYED_ACK"


class ControllerSimulator:
    def __init__(self):
        self.modes: dict[str, tuple[SimulatorMode, int]] = {}
        self.actors: dict[str, JunctionActor] = {}
        self.tasks: dict[tuple[str, str], asyncio.Task] = {}

    def register(self, actor: JunctionActor) -> None:
        junction_id = actor.state.junction_id
        self.actors[junction_id] = actor
        self.modes.setdefault(junction_id, (SimulatorMode.ACK, 200))
        actor.sim_response = self.modes[junction_id][0].value
        actor.sim_delay_ms = self.modes[junction_id][1]
        actor.dispatch_effects = lambda effects, jid=junction_id: self.dispatch(jid, effects)

    def dispatch(self, junction_id: str, effects: list[SendControllerCommand]) -> None:
        for effect in effects:
            key = (junction_id, effect.command_id)
            self.tasks[key] = asyncio.create_task(
                self._respond(junction_id, effect.command_id),
                name=f"controller:{junction_id}:{effect.command_id}",
            )

    async def _respond(self, junction_id: str, command_id: str) -> None:
        mode, delay_ms = self.modes.get(junction_id, (SimulatorMode.ACK, 200))
        await asyncio.sleep(delay_ms / 1000)
        actor = self.actors.get(junction_id)
        if actor is None:
            return
        response = {
            SimulatorMode.ACK: ControllerResponseType.ACK,
            SimulatorMode.DELAYED_ACK: ControllerResponseType.ACK,
            SimulatorMode.NACK: ControllerResponseType.NACK,
            SimulatorMode.OFFLINE: ControllerResponseType.OFFLINE,
        }[mode]
        await actor.submit(ControllerResponse(command_id, response))

    async def set_mode(
        self,
        junction_id: str,
        mode: SimulatorMode,
        delay_ms: int = 200,
    ) -> bool:
        self.modes[junction_id] = (mode, delay_ms)
        actor = self.actors[junction_id]
        actor.sim_response = mode.value
        actor.sim_delay_ms = delay_ms
        pending = actor.state.pending_command
        if pending is None:
            return False
        key = (junction_id, pending.command_id)
        previous = self.tasks.get(key)
        if previous and not previous.done():
            previous.cancel()
        self.tasks[key] = asyncio.create_task(self._respond(junction_id, pending.command_id))
        return True

    async def close(self) -> None:
        tasks = list(self.tasks.values())
        self.tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
