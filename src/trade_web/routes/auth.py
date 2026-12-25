"""Owner authentication endpoints."""

from __future__ import annotations

import hmac
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import is_owner, sign_session
from ..config import ADMIN_PASSWORD, SESSION_COOKIE, SESSION_TTL_SECONDS

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)


@router.post("/login")
def login(body: LoginRequest, response: Response) -> dict[str, Any]:
    if not ADMIN_PASSWORD:
        raise HTTPException(status_code=503, detail="Owner password is not configured on server")
    if not hmac.compare_digest(body.password, ADMIN_PASSWORD):
        raise HTTPException(status_code=401, detail="Invalid password")
    exp = int(time.time()) + SESSION_TTL_SECONDS
    response.set_cookie(
        key=SESSION_COOKIE,
        value=sign_session(exp),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    return {"authenticated": True, "role": "owner", "expiresAt": exp}


@router.post("/logout")
def logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(key=SESSION_COOKIE, path="/")
    return {"authenticated": False, "role": "guest"}


@router.get("/me")
def auth_me(request: Request) -> dict[str, Any]:
    owner = is_owner(request)
    return {"authenticated": owner, "role": "owner" if owner else "guest"}
