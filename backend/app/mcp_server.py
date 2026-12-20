"""MCP server for Instinct (or any MCP-capable agent).

Mounted inside the FastAPI app at  /instinct/mcp  (streamable HTTP).
Auth: `Authorization: Bearer <INSTINCT_ACCESS_TOKEN>` (or ?token=… if the client can't set headers).

Run standalone over stdio for local agents:
    python -m app.mcp_server
"""
from __future__ import annotations

import hmac
from typing import Any

from fastmcp import FastMCP

from .db import today

mcp = FastMCP(
    "VoiceFlow",
    instructions=(
        "Access to the user's voice dictations, meeting transcripts and Minutes of Meeting. "
        "Use get_daily_summary_data at the end of the day to compile a Daily Work Report. "
        "Dates are YYYY-MM-DD in the user's local timezone."
    ),
)

_state: dict[str, Any] = {"svc": None}


def bind(services) -> None:
    _state["svc"] = services


def _svc():
    if _state["svc"] is None:
        raise RuntimeError("VoiceFlow backend is not connected to the database")
    return _state["svc"]


def _slim_meeting(m: dict, with_transcript: bool) -> dict:
    keep = ["id", "created_at", "title", "attendees", "duration_seconds", "status", "mom_markdown", "action_items"]
    if with_transcript:
        keep.append("diarized_transcript")
    return {k: m.get(k) for k in keep}


@mcp.tool
async def get_daily_summary_data(date: str | None = None, include_transcripts: bool = False) -> dict:
    """All dictations, meeting MOMs, action items and stats for one day.

    Args:
        date: Day as YYYY-MM-DD (user's local timezone). Defaults to today.
        include_transcripts: Also return full meeting transcripts (much longer output).
    """
    svc = _svc()
    data = await svc.daily_data(date or today(svc.tz), full_transcripts=True)
    data["meetings"] = [_slim_meeting(m, include_transcripts) for m in data["meetings"]]
    data["dictations_by_app"] = {
        app: [{"time": d["created_at"], "text": d["cleaned_text"], "words": d.get("word_count")} for d in items]
        for app, items in data["dictations_by_app"].items()
    }
    return data


@mcp.tool
async def search_transcripts(query: str, days_back: int = 7) -> dict:
    """Full-text search across past dictations and meeting transcripts/MOMs.

    Args:
        query: Search words. Supports "quoted phrases", OR, and -exclusions.
        days_back: How many days back to search (default 7).
    """
    res = await _svc().search(query, max(1, min(days_back, 365)))
    return {
        "dictations": res["dictations"],
        "meetings": [
            {"id": m["id"], "created_at": m["created_at"], "title": m["title"], "status": m.get("status"),
             "mom_excerpt": (m.get("mom_markdown") or "")[:1500]}
            for m in res["meetings"]
        ],
    }


@mcp.tool
async def get_meeting_transcript(meeting_id: str) -> dict:
    """Complete diarized transcript and MOM for one meeting (id from the other tools)."""
    m = await _svc().repo.get_meeting(meeting_id)
    if not m:
        return {"error": f"No meeting with id {meeting_id}"}
    return _slim_meeting(m, True) | {"bookmarks": m.get("bookmarks")}


@mcp.tool
async def add_dictionary_term(term: str, category: str = "other", notes: str = "",
                              misheard_as: list[str] | None = None) -> dict:
    """Teach the dictation engine a new name or term so it is always spelled correctly.

    Args:
        term: Exact spelling, e.g. "Binge Labs" or "VAHDAM".
        category: client | product | person | acronym | other
        notes: Optional context.
        misheard_as: Optional list of common misrecognitions, e.g. ["binge labs", "bin jelabs"].
    """
    svc = _svc()
    row = await svc.repo.upsert_term({
        "term": term.strip(), "category": category, "notes": notes or None,
        "phonetic_hints": [h.strip() for h in (misheard_as or []) if h.strip()],
    })
    svc.invalidate("terms")
    return {"ok": True, "term": row}


def token_guard(app, get_token):
    """ASGI wrapper: rejects MCP requests without the Instinct (or app) token."""

    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            auth = headers.get("authorization", "")
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else headers.get("x-access-token", "")
            if not token:
                from urllib.parse import parse_qs
                token = (parse_qs(scope.get("query_string", b"").decode()).get("token") or [""])[0]
            allowed = [t for t in get_token() if t]
            if not any(hmac.compare_digest(token.encode(), t.encode()) for t in allowed):
                body = b'{"error":"unauthorized"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body})
                return
        await app(scope, receive, send)

    return guarded


if __name__ == "__main__":  # stdio mode for local MCP clients
    import asyncio

    from .config import get_settings
    from .db import Repo
    from .gemini_service import GeminiService
    from .services import Services

    async def _main():
        s = get_settings()
        repo = await Repo.connect(s.supabase_url, s.supabase_service_role_key)
        g = GeminiService(s.gemini_api_key, s.dictation_model, s.meeting_model) if s.gemini_api_key else None
        bind(Services(repo, g, s.timezone, s.owner_name))
        await mcp.run_stdio_async()

    asyncio.run(_main())
