"""Signed HTTP-only cookie session helpers for owner authentication."""

from __future__ import annotations

import hashlib
import hmac
import time

from fastapi import Request

from .config import SECRET_KEY, SESSION_COOKIE


def sign_session(exp: int) -> str:
    payload = f"owner:{exp}"
    sig = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    try:
        payload, sig = token.rsplit(".", 1)
        expected = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return False
        role, exp_str = payload.split(":", 1)
        return role == "owner" and int(exp_str) > int(time.time())
    except Exception:
        return False


def is_owner(request: Request) -> bool:
    return verify_session(request.cookies.get(SESSION_COOKIE))
