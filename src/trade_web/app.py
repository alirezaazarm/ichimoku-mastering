"""FastAPI application entrypoint."""

from __future__ import annotations

from fastapi import FastAPI

from .routes import auth, health, ichimoku, market


def create_app() -> FastAPI:
    application = FastAPI(
        title="Trade Ichimoku Research API",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(market.router)
    application.include_router(ichimoku.router)
    return application


app = create_app()
