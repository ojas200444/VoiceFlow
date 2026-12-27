"""A friend's computer has no database keys. It asks the website, which knows whose invite key it is
and only ever touches that person's notes (see /api/repo in main.py)."""
from __future__ import annotations

import asyncio
import logging

import httpx

from .db import REMOTE_METHODS

log = logging.getLogger("voiceflow")
SIGNED_OUT = "Your invite link no longer works. Ask for a new one."


class RemoteRepo:
    def __init__(self, url: str, key: str, device: str = "", http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(
            base_url=url.rstrip("/"), headers={"Authorization": f"Bearer {key}", "X-VoiceFlow": device},
            timeout=httpx.Timeout(60, connect=10), limits=httpx.Limits(max_keepalive_connections=5, keepalive_expiry=120))
        self.files = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=15))   # recordings, straight to storage

    async def _ask(self, method: str, path: str, body: dict) -> dict:
        for attempt in (1, 2, 3):
            try:
                r = await self.http.request(method, path, json=body)
                break
            except httpx.ConnectError as err:   # nothing was sent, so trying again is safe
                if attempt == 3:
                    raise RuntimeError("Can't reach the VoiceFlow website. Check your internet connection.") from err
                await asyncio.sleep(attempt)
            except httpx.TimeoutException as err:
                raise RuntimeError("The VoiceFlow website took too long to answer.") from err
        if r.status_code == 401:
            raise RuntimeError(SIGNED_OUT)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            raise RuntimeError(str(data.get("detail") or f"The VoiceFlow website answered with an error ({r.status_code})"))
        return data

    def __getattr__(self, name: str):
        if name not in REMOTE_METHODS:
            raise AttributeError(name)

        async def call(*args, **kwargs):
            return (await self._ask("POST", f"/api/repo/{name}", {"args": args, "kwargs": kwargs}))["result"]
        return call

    async def save_gemini_key(self, key: str) -> None:
        await self._ask("PUT", "/api/me/gemini-key", {"key": key})

    # recordings go straight to storage with a one-time link, not through the website
    async def save_recording(self, path: str, data: bytes, mime: str) -> str:
        r = await self.files.put(await self.recording_upload_url(path), content=data, headers={"content-type": mime})
        if r.status_code >= 400:
            raise RuntimeError(f"The recording couldn't be uploaded ({r.status_code})")
        return path

    async def download_recording(self, path: str) -> bytes:
        r = await self.files.get(await self.recording_url(path))
        if r.status_code >= 400:
            raise RuntimeError(f"The recording couldn't be downloaded ({r.status_code})")
        return r.content

    async def user_email_for_jwt(self, jwt: str) -> str | None:
        return None
