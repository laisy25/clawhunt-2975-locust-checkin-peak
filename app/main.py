"""FastAPI application for the event check-in peak (S4-PERF-007)."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app.api.checkin import router as checkin_router
from app.db import dispose_engine


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    dispose_engine()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Member space check-in service",
        description="QR check-in for a 300-attendee event; idempotent under concurrent scans.",
        version="2975.1.0",
        lifespan=lifespan,
    )
    app.include_router(checkin_router)

    @app.middleware("http")
    async def measure_request(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.2f}"
        return response

    return app


app = create_app()
