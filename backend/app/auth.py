"""Single-user access control.

Three kinds of credentials are accepted:
* Supabase session JWT for OWNER_EMAIL (email magic-link sign-in on the dashboard)
* APP_ACCESS_TOKEN (desktop hotkey app, and passcode sign-in on the dashboard)
* INSTINCT_ACCESS_TOKEN (read-only: /instinct-feed and the MCP server)
"""
from __future__ import annotations

import hmac
import time

from fastapi import HTTPException, Request

from .config import get_settings

_jwt_cache: dict[str, tuple[float, bool]] = {}


def _token_from(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-access-token") or request.query_params.get("token") or ""


def _eq(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


async def _is_owner(request: Request, token: str) -> bool:
    s = get_settings()
    if _eq(token, s.app_access_token):
        return True
    if not token or token.count(".") != 2 or not s.owner_email:
        return False
    now = time.monotonic()
    hit = _jwt_cache.get(token)
    if hit and now - hit[0] < 300:
        return hit[1]
    repo = request.app.state.repo
    email = await repo.user_email_for_jwt(token) if repo else None
    ok = bool(email) and email.lower() == s.owner_email.lower()
    _jwt_cache[token] = (now, ok)
    if len(_jwt_cache) > 200:
        _jwt_cache.clear()
    return ok


async def require_owner(request: Request) -> None:
    if not await _is_owner(request, _token_from(request)):
        raise HTTPException(401, "Not signed in")


async def require_instinct(request: Request) -> None:
    token = _token_from(request)
    if _eq(token, get_settings().instinct_access_token):
        return
    if not await _is_owner(request, token):
        raise HTTPException(401, "Missing or invalid access token")
