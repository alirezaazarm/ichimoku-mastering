"""Health check endpoint."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..config import ADMIN_PASSWORD

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "authConfigured": bool(ADMIN_PASSWORD)}
