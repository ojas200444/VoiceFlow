"""Who is asking?

* The owner: a Supabase session for OWNER_EMAIL (email link on the dashboard) or APP_ACCESS_TOKEN
  (desktop app, passcode sign-in).
* A friend: the key from their invite link. They only ever see their own notes.
* INSTINCT_ACCESS_TOKEN: read-only, the owner's /instinct-feed and the MCP server.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request

from .config import Settings

log = logging.getLogger("voiceflow")
CACHE_FOR = 60.0   # a removed friend is locked out within this many seconds
_jwt_cache: dict[str, tuple[float, bool]] = {}
_member_cache: dict[str, tuple[float, "User | None"]] = {}


@dataclass(frozen=True)
class User:
    id: str | None          # None = the owner
    name: str
    gemini_key: str = ""    # a friend's own Google key

    @property
    def is_owner(self) -> bool:
        return self.id is None


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def token_from(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-access-token") or request.query_params.get("token") or ""


def _eq(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


# ------------------------------------------------------------------ invite keys
def new_member_key() -> tuple[str, str]:
    """(the key for the invite link, what is stored of it)"""
    key = "vf_" + secrets.token_urlsafe(24)
    return key, hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _safe(secret: str):
    """Friends' Google keys are stored encrypted; only the website's own access key opens them."""
    from cryptography.fernet import Fernet
    if not secret:
        raise RuntimeError("APP_ACCESS_TOKEN is not set on the website")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"voiceflow friends' keys:" + secret.encode()).digest()))


def lock(text: str, secret: str) -> str:
    return _safe(secret).encrypt(text.encode()).decode()


def unlock(text: str | None, secret: str) -> str:
    if not text:
        return ""
    try:
        return _safe(secret).decrypt(text.encode()).decode()
    except Exception:  # noqa: BLE001 — the access key was changed: the friend adds their Google key again
        log.warning("A friend's Google key can't be read any more")
        return ""


def forget_members() -> None:
    _member_cache.clear()


async def _member(request: Request, token: str, fresh: bool = False) -> User | None:
    repo, s = request.app.state.repo, _settings(request)
    if not token.startswith("vf_") or repo is None or s.remote_url:
        return None
    key, now = hash_key(token), time.monotonic()
    hit = _member_cache.get(key)
    if hit and not fresh and now - hit[0] < CACHE_FOR:
        return hit[1]
    device = re.fullmatch(r"(mac|windows|linux)/([\w.\-]{1,20})", request.headers.get("x-voiceflow", ""))
    row = await repo.member_by_key(key, {"platform": device[1], "app_version": device[2]} if device else None)
    user = User(row["id"], row["name"], unlock(row.get("gemini_key"), s.app_access_token)) if row else None
    if len(_member_cache) > 500:
        _member_cache.clear()
    _member_cache[key] = (now, user)
    return user


async def _is_owner(request: Request, token: str) -> bool:
    s = _settings(request)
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


# ----------------------------------------------------------------- who may come in
async def _sign_in(request: Request, fresh: bool) -> User:
    token = token_from(request)
    user = User(None, _settings(request).owner_name) if await _is_owner(request, token) else await _member(request, token, fresh)
    if user is None:
        raise HTTPException(401, "Not signed in")
    request.state.user = user
    return user


async def require_user(request: Request) -> User:
    """The owner or a friend; everything they then do is limited to their own notes."""
    return await _sign_in(request, fresh=False)


async def require_user_fresh(request: Request) -> User:
    """The same, but straight from the database (their Google key may have been added a second ago)."""
    return await _sign_in(request, fresh=True)


async def require_owner(request: Request) -> User:
    user = await _sign_in(request, fresh=False)
    if not user.is_owner:
        raise HTTPException(403, "Only the owner can do that")
    return user


async def require_instinct(request: Request) -> None:
    if _eq(token_from(request), _settings(request).instinct_access_token):
        request.state.user = User(None, _settings(request).owner_name)
        return
    await require_owner(request)
