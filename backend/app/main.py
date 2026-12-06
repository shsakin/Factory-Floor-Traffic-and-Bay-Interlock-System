from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.api.errors import map_error
from app.api.routes import router
from app.config import Settings, get_settings
from app.controller.simulator import ControllerSimulator
from app.domain.models import JunctionConfig, JunctionState
from app.persistence.db import apply_schema, create_pool
from app.persistence.repository import create_junction, list_junctions
from app.runtime.registry import JunctionRegistry

logger = logging.getLogger(__name__)
LEADER_LOCK_KEY = 731904215

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class RequestSizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int = 64 * 1024):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        size = 0
        chunks: list[Message] = []
        while True:
            message = await receive()
            chunks.append(message)
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
            if size > self.max_bytes:
                body = b'{"error":{"code":"REQUEST_TOO_LARGE","message":"Request body exceeds 64 KB."}}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if chunks:
                return chunks.pop(0)
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay, send)


async def _connect_with_retry(database_url: str) -> None:
    delay = 1.0
    for attempt in range(10):
        try:
            connection = await asyncio.wait_for(
                AsyncConnection.connect(database_url), timeout=10
            )
            await connection.close()
            return
        except Exception:
            if attempt == 9:
                logger.exception("Could not connect to PostgreSQL after 10 attempts")
                raise
            logger.warning("PostgreSQL connection attempt %s failed; retrying", attempt + 1)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


async def _initialize_active(
    pool: AsyncConnectionPool,
    registry: JunctionRegistry,
    settings: Settings,
) -> None:
    await apply_schema(pool)
    existing = await list_junctions(pool)
    if settings.seed_default_junction and not existing:
        config = JunctionConfig()
        await create_junction(
            pool,
            "junction-a",
            "Junction A",
            config,
            JunctionState("junction-a"),
        )
    await registry.load_all()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    await _connect_with_retry(settings.database_url)
    pool = create_pool(settings.database_url, settings.db_pool_max)
    await pool.open(wait=True)
    simulator = ControllerSimulator()
    registry = JunctionRegistry(pool, settings.tick_interval_ms)
    registry.register_actor = simulator.register
    app.state.settings = settings
    app.state.pool = pool
    app.state.simulator = simulator
    app.state.registry = registry
    app.state.role = "standby"
    app.state.leader_connection = None
    supervisor_task = None

    async def acquire_leader() -> bool:
        connection = await pool.getconn()
        try:
            cursor = await connection.execute("SELECT pg_try_advisory_lock(%s)", (LEADER_LOCK_KEY,))
            is_leader = (await cursor.fetchone())[0]
            await connection.commit()
            if is_leader:
                app.state.leader_connection = connection
                await _initialize_active(pool, registry, settings)
                for actor in registry.actors.values():
                    simulator.register(actor)
                app.state.role = "active"
                logger.info("Started as active application instance")
                return True
            await pool.putconn(connection)
            return False
        except Exception:
            if app.state.leader_connection is connection:
                app.state.leader_connection = None
                try:
                    await connection.execute("SELECT pg_advisory_unlock(%s)", (LEADER_LOCK_KEY,))
                    await connection.commit()
                except Exception:
                    logger.exception("Could not release advisory lock after startup failure")
            await pool.putconn(connection)
            raise

    async def supervise_leadership() -> None:
        while True:
            await asyncio.sleep(1)
            if app.state.role == "standby":
                try:
                    await acquire_leader()
                except Exception:
                    logger.exception("Standby leader-lock retry failed")
                continue
            leader = app.state.leader_connection
            if leader is None:
                app.state.role = "standby"
                continue
            try:
                await leader.execute("SELECT 1")
                await leader.commit()
            except Exception:
                logger.exception("Active leader-lock connection was lost; stopping actors")
                app.state.role = "standby"
                app.state.leader_connection = None
                await simulator.close()
                await registry.close()
                try:
                    await pool.putconn(leader)
                except Exception:
                    logger.exception("Could not return lost leader connection to the pool")

    try:
        await acquire_leader()
        supervisor_task = asyncio.create_task(
            supervise_leadership(), name="leader-lock-supervisor"
        )
        yield
    finally:
        if supervisor_task:
            supervisor_task.cancel()
            try:
                await supervisor_task
            except asyncio.CancelledError:
                pass
        await simulator.close()
        await registry.close()
        leader = app.state.leader_connection
        if leader is not None:
            try:
                await leader.execute("SELECT pg_advisory_unlock(%s)", (LEADER_LOCK_KEY,))
                await leader.commit()
            finally:
                await pool.putconn(leader)
        await pool.close()


app = FastAPI(title="Factory Floor Traffic & Bay Interlock System", lifespan=lifespan)
app.add_middleware(RequestSizeLimitMiddleware, max_bytes=64 * 1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "").split(",")
        if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
app.include_router(router)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Request validation failed.",
                "details": jsonable_encoder(exc.errors()),
            }
        },
    )


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    if request.url.path == "/api/health" and isinstance(exc.detail, dict):
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    return JSONResponse(status_code=exc.status_code, content=map_error(exc))


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logger.exception("Unhandled request error")
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": "An internal error occurred."}},
    )


@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    if request.url.path.startswith("/api"):
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "NOT_FOUND", "message": "API route not found."}},
        )
    static_dir = app.state.settings.static_dir if hasattr(app.state, "settings") else None
    root = Path(static_dir).resolve() if static_dir else None
    requested = (root / request.url.path.lstrip("/")).resolve() if root else None
    if root and requested and root in requested.parents and requested.is_file():
        return FileResponse(requested)
    index = root / "index.html" if root else None
    if index and index.is_file():
        return FileResponse(index)
    return JSONResponse(
        status_code=404,
        content={"error": {"code": "NOT_FOUND", "message": "Page not found."}},
    )
