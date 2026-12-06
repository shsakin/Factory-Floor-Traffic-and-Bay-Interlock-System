from __future__ import annotations

from typing import Callable

from app.domain.models import JunctionConfig, JunctionState, Startup
from app.persistence.repository import (
    create_junction,
    get_junction,
    list_junctions,
    load_processed_events,
    state_from_json,
)
from app.runtime.actor import JunctionActor
from psycopg_pool import AsyncConnectionPool


class JunctionRegistry:
    def __init__(self, pool: AsyncConnectionPool, tick_interval_ms: int = 500):
        self.pool = pool
        self.tick_interval_ms = tick_interval_ms
        self.actors: dict[str, JunctionActor] = {}
        self.register_actor: Callable[[JunctionActor], None] | None = None

    async def load_all(self) -> None:
        for junction_id, _, _, _ in await list_junctions(self.pool):
            row = await get_junction(self.pool, junction_id)
            _, _, config_data, full_state, _ = row
            config = JunctionConfig(**config_data)
            state = state_from_json(full_state)
            state.processed_events = await load_processed_events(self.pool, junction_id)
            actor = JunctionActor(
                self.pool,
                state,
                config,
                tick_interval_ms=self.tick_interval_ms,
            )
            self.actors[junction_id] = actor
            if self.register_actor:
                self.register_actor(actor)
            await actor.start()
            await actor.submit(Startup())

    async def create(self, junction_id: str, name: str, config: JunctionConfig | None = None):
        config = config or JunctionConfig()
        state = JunctionState(junction_id)
        await create_junction(self.pool, junction_id, name, config, state)
        actor = JunctionActor(
            self.pool,
            state,
            config,
            tick_interval_ms=self.tick_interval_ms,
        )
        self.actors[junction_id] = actor
        if self.register_actor:
            self.register_actor(actor)
        await actor.start()
        await actor.submit(Startup())
        return await actor.snapshot()

    def get(self, junction_id: str) -> JunctionActor | None:
        return self.actors.get(junction_id)

    async def close(self) -> None:
        actors = list(self.actors.values())
        self.actors.clear()
        for actor in actors:
            await actor.close()
