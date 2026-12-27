"""Supabase data access. Every read/write in the app goes through `Repo`.

A `Repo` belongs to one person: the owner (user_id empty in the database) or a friend. Every query
is limited to that person's rows, and every new row is marked as theirs.
"""
from __future__ import annotations

import asyncio
import re
import time as clock
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from postgrest.exceptions import APIError
from supabase import AsyncClient, acreate_client

RECORDINGS_BUCKET = "recordings"

# Never select the generated `fts` column — it is only for searching.
DICTATION_COLS = (
    "id,created_at,raw_transcript,cleaned_text,app_context,window_title,formatting_profile,"
    "source,duration_seconds,tags,word_count"
)
MEETING_COLS = (
    "id,created_at,title,attendees,template_used,duration_seconds,bookmarks,diarized_transcript,"
    "mom_markdown,mom_data,action_items,tags,audio_path,status,error"
)


def _clean(row: dict) -> dict:
    row.pop("fts", None)
    return row


def day_bounds(day: str | date, tz: str) -> tuple[str, str]:
    """Start/end of a calendar day in the user's timezone, as UTC ISO strings."""
    d = date.fromisoformat(day) if isinstance(day, str) else day
    zone = ZoneInfo(tz)
    start = datetime.combine(d, time.min, tzinfo=zone)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def today(tz: str) -> str:
    return datetime.now(ZoneInfo(tz)).date().isoformat()


RECORDING_PATH = re.compile(r"([0-9a-f-]{36})(\.keep)?\.(webm|ogg|m4a|wav|mp3)")
NOT_SET_UP = {"42703", "PGRST204", "PGRST205", "42P01"}   # friends.sql hasn't been run in this database


class Repo:
    def __init__(self, client: AsyncClient, user_id: str | None = None, state: dict | None = None):
        self.c = client
        self.user_id = user_id             # None = the owner
        self._state = state if state is not None else {"single_until": 0.0}

    def scoped(self, user_id: str) -> "Repo":
        """The same database, seen by a friend."""
        return Repo(self.c, user_id, self._state)

    def _only_mine(self, query):
        return query.is_("user_id", "null") if self.user_id is None else query.eq("user_id", self.user_id)

    async def _run(self, build):
        """`build(mine)` makes the query; `mine` limits it to this person's rows.

        Until friends.sql has been run there is no user_id column and nobody but the owner, so the
        owner's queries then go without it. For a friend that is never an option."""
        if self.user_id is None and clock.monotonic() < self._state["single_until"]:
            return await build(lambda q: q).execute()
        try:
            return await build(self._only_mine).execute()
        except APIError as err:
            if self.user_id is not None or err.code not in NOT_SET_UP:
                raise
            res = await build(lambda q: q).execute()
            self._state["single_until"] = clock.monotonic() + 60
            return res

    def _row(self, row: dict) -> dict:
        """What may be written: never someone else's row, whatever the caller sent."""
        row = {k: v for k, v in row.items() if k not in ("id", "user_id")}
        return row if self.user_id is None else {**row, "user_id": self.user_id}

    async def _own_recording(self, path: str) -> str:
        """Recordings are named after their meeting, so a friend may only touch files of their own meetings."""
        if self.user_id is not None:
            m = RECORDING_PATH.fullmatch(path or "")
            if not m or not await self.get_meeting(m[1]):
                raise PermissionError("That recording isn't yours")
        return path

    @classmethod
    async def connect(cls, url: str, key: str) -> "Repo":
        return cls(await acreate_client(url, key))

    # ---------------------------------------------------------------- dictations
    async def insert_dictation(self, row: dict[str, Any]) -> dict:
        res = await self.c.table("dictations").insert(self._row(row)).execute()
        res.data[0].pop("fts", None)
        return res.data[0]

    async def list_dictations(self, start: str, end: str, limit: int = 500) -> list[dict]:
        res = await self._run(lambda mine: mine(self.c.table("dictations").select(DICTATION_COLS))
                              .gte("created_at", start).lt("created_at", end)
                              .order("created_at", desc=True).limit(limit))
        return res.data

    async def recent_dictations(self, limit: int = 20) -> list[dict]:
        res = await self._run(lambda mine: mine(self.c.table("dictations").select(DICTATION_COLS))
                              .order("created_at", desc=True).limit(limit))
        return res.data

    async def update_dictation(self, id: str, patch: dict) -> dict | None:
        res = await self._run(lambda mine: mine(self.c.table("dictations").update(self._row(patch)).eq("id", id)))
        return _clean(res.data[0]) if res.data else None

    async def delete_dictation(self, id: str) -> None:
        await self._run(lambda mine: mine(self.c.table("dictations").delete().eq("id", id)))

    async def get_dictation(self, id: str) -> dict | None:
        res = await self._run(lambda mine: mine(self.c.table("dictations").select(DICTATION_COLS).eq("id", id)).limit(1))
        return res.data[0] if res.data else None

    # ------------------------------------------------------------------ meetings
    MEETING_LIST_COLS = (
        "id,created_at,title,attendees,template_used,duration_seconds,action_items,tags,status,error,mom_markdown"
    )

    async def insert_meeting(self, row: dict[str, Any]) -> dict:
        res = await self.c.table("meetings").insert(self._row(row)).execute()
        res.data[0].pop("fts", None)
        return res.data[0]

    async def update_meeting(self, id: str, patch: dict) -> dict | None:
        res = await self._run(lambda mine: mine(self.c.table("meetings").update(self._row(patch)).eq("id", id)))
        return _clean(res.data[0]) if res.data else None

    async def get_meeting(self, id: str) -> dict | None:
        res = await self._run(lambda mine: mine(self.c.table("meetings").select(MEETING_COLS).eq("id", id)).limit(1))
        return res.data[0] if res.data else None

    async def list_meetings(self, start: str, end: str, full: bool = False) -> list[dict]:
        cols = MEETING_COLS if full else self.MEETING_LIST_COLS
        res = await self._run(lambda mine: mine(self.c.table("meetings").select(cols))
                              .gte("created_at", start).lt("created_at", end).order("created_at", desc=True))
        return res.data

    async def delete_meeting(self, id: str) -> None:
        await self._run(lambda mine: mine(self.c.table("meetings").delete().eq("id", id)))

    async def open_action_items(self, since: str) -> list[dict]:
        res = await self._run(lambda mine: mine(self.c.table("meetings").select("id,title,created_at,action_items"))
                              .gte("created_at", since).eq("status", "completed").order("created_at", desc=True))
        out = []
        for m in res.data:
            for i, a in enumerate(m.get("action_items") or []):
                if not a.get("done"):
                    out.append({**a, "index": i, "meeting_id": m["id"], "meeting_title": m["title"],
                                "meeting_date": m["created_at"]})
        return out

    # -------------------------------------------------------------------- search
    async def search(self, query: str, since: str, limit: int = 25) -> dict[str, list[dict]]:
        opts = {"type": "websearch", "config": "english"}
        # (text_search has to come last: the library can't add more filters after it)
        def find(table: str, cols: str):
            return self._run(lambda mine: mine(self.c.table(table).select(cols)).gte("created_at", since)
                             .order("created_at", desc=True).limit(limit).text_search("fts", query, options=opts))
        d = await find("dictations", "id,created_at,cleaned_text,app_context,formatting_profile")
        m = await find("meetings", self.MEETING_LIST_COLS + ",diarized_transcript")
        return {"dictations": d.data, "meetings": m.data}

    async def _upsert(self, table: str, key: str, row: dict) -> dict:
        """Change this person's row with that word/name, or add it."""
        row = self._row(row)
        res = await self._run(lambda mine: mine(self.c.table(table).update(row).eq(key, row[key])))
        if not res.data:
            res = await self.c.table(table).insert(row).execute()
        return res.data[0]

    # ---------------------------------------------------------------- dictionary
    async def list_terms(self) -> list[dict]:
        res = await self._run(lambda mine: mine(self.c.table("custom_dictionary").select("*")).order("term"))
        return res.data

    async def upsert_term(self, row: dict) -> dict:
        return await self._upsert("custom_dictionary", "term", row)

    async def update_term(self, id: str, patch: dict) -> dict | None:
        res = await self._run(lambda mine: mine(self.c.table("custom_dictionary").update(self._row(patch)).eq("id", id)))
        return res.data[0] if res.data else None

    async def delete_term(self, id: str) -> None:
        await self._run(lambda mine: mine(self.c.table("custom_dictionary").delete().eq("id", id)))

    # ----------------------------------------------------------------- templates
    async def list_templates(self) -> list[dict]:
        res = await self._run(lambda mine: mine(self.c.table("mom_templates").select("*")).order("created_at"))
        return res.data

    async def get_template(self, slug: str) -> dict | None:
        res = await self._run(lambda mine: mine(self.c.table("mom_templates").select("*").eq("slug", slug)).limit(1))
        return res.data[0] if res.data else None

    async def upsert_template(self, row: dict) -> dict:
        return await self._upsert("mom_templates", "slug", row)

    async def delete_template(self, slug: str) -> None:
        await self._run(lambda mine: mine(self.c.table("mom_templates").delete().eq("slug", slug)))

    # -------------------------------------------------------------- app profiles
    async def list_profiles(self) -> list[dict]:
        res = await self._run(lambda mine: mine(self.c.table("app_profiles").select("*")).order("priority"))
        return res.data

    async def add_profile(self, row: dict) -> dict:
        res = await self.c.table("app_profiles").insert(self._row(row)).execute()
        return res.data[0]

    async def delete_profile(self, id: str) -> None:
        await self._run(lambda mine: mine(self.c.table("app_profiles").delete().eq("id", id)))

    # ------------------------------------------------------------------- storage
    async def save_recording(self, path: str, data: bytes, mime: str) -> str:
        await self.c.storage.from_(RECORDINGS_BUCKET).upload(await self._own_recording(path), data, {"content-type": mime})
        return path

    async def recording_upload_url(self, path: str) -> str:
        """A one-time URL the browser can PUT the recording to directly."""
        res = await self.c.storage.from_(RECORDINGS_BUCKET).create_signed_upload_url(await self._own_recording(path))
        return res["signed_url"]

    async def download_recording(self, path: str) -> bytes:
        return await self.c.storage.from_(RECORDINGS_BUCKET).download(await self._own_recording(path))

    async def recording_url(self, path: str) -> str:
        res = await self.c.storage.from_(RECORDINGS_BUCKET).create_signed_url(await self._own_recording(path), 3600)
        return res.get("signedURL") or res.get("signedUrl") or ""

    async def delete_recording(self, path: str) -> None:
        await self.c.storage.from_(RECORDINGS_BUCKET).remove([await self._own_recording(path)])

    # ---------------------------------------------------------------------- auth
    async def user_email_for_jwt(self, jwt: str) -> str | None:
        try:
            res = await self.c.auth.get_user(jwt)
        except Exception:
            return None
        return res.user.email if res and res.user else None

    # ------------------------------------------------------------------ friends
    async def friends_ready(self) -> bool:
        try:
            await self.c.table("members").select("id").limit(1).execute()
            await self.c.table("dictations").select("user_id").limit(1).execute()
            return True
        except APIError as err:
            if err.code in NOT_SET_UP:
                return False
            raise

    async def member_by_key(self, key_hash: str, device: dict | None = None) -> dict | None:
        """Who does this key belong to? Also notes when they were last here, and from what."""
        try:
            res = await (self.c.table("members").update({"last_seen": datetime.now(UTC).isoformat(), **(device or {})})
                         .eq("key_hash", key_hash).execute())
        except APIError as err:
            if err.code in NOT_SET_UP:
                return None
            raise
        return res.data[0] if res.data else None

    async def add_member(self, name: str, key_hash: str) -> dict:
        row = (await self.c.table("members").insert({"name": name, "key_hash": key_hash}).execute()).data[0]
        try:  # start them off with the standard templates and writing styles, not the owner's own
            await self.c.table("mom_templates").insert([{**t, "user_id": row["id"]} for t in STARTER_TEMPLATES]).execute()
            await self.c.table("app_profiles").insert(
                [{"match": m, "profile": p, "priority": n, "user_id": row["id"]} for m, p, n in STARTER_PROFILES]).execute()
        except Exception:
            await self.c.table("members").delete().eq("id", row["id"]).execute()
            raise
        return row

    async def update_member(self, id: str, patch: dict) -> dict | None:
        res = await self.c.table("members").update(patch).eq("id", id).execute()
        return res.data[0] if res.data else None

    async def list_members(self) -> list[dict]:
        """Friends with how much they've used it: counts only, never what they said."""
        res = await self.c.table("members").select("id,created_at,name,last_seen,platform,app_version,gemini_key").order("created_at").execute()

        async def with_counts(m: dict) -> dict:
            n = {}
            for table in ("dictations", "meetings"):
                r = await self.c.table(table).select("id", count="exact").eq("user_id", m["id"]).limit(1).execute()
                n[table] = r.count or 0
            return {**{k: v for k, v in m.items() if k != "gemini_key"}, "has_gemini_key": bool(m.get("gemini_key")), **n}
        return list(await asyncio.gather(*(with_counts(m) for m in res.data)))

    async def delete_member(self, id: str) -> None:
        """Remove a friend with everything they saved."""
        kept = await self.c.table("meetings").select("audio_path").eq("user_id", id).not_.is_("audio_path", "null").execute()
        paths = [m["audio_path"] for m in kept.data]
        if paths:
            await self.c.storage.from_(RECORDINGS_BUCKET).remove(paths)
        await self.c.table("members").delete().eq("id", id).execute()  # their rows go with them

    async def add_feedback(self, message: str, details: dict | None = None) -> dict:
        res = await self.c.table("feedback").insert(self._row({"message": message, "details": details or {}})).execute()
        return res.data[0]

    async def list_feedback(self) -> list[dict]:
        res = await (self.c.table("feedback").select("id,created_at,message,details,members(name)")
                     .order("created_at", desc=True).limit(200).execute())
        return [{**{k: v for k, v in f.items() if k != "members"}, "name": (f.get("members") or {}).get("name")} for f in res.data]

    async def delete_feedback(self, id: str) -> None:
        await self.c.table("feedback").delete().eq("id", id).execute()


# What a friend's own computer may ask the website to do for it (always limited to their own rows).
REMOTE_METHODS = frozenset({
    "insert_dictation", "list_dictations", "recent_dictations", "update_dictation", "delete_dictation", "get_dictation",
    "insert_meeting", "update_meeting", "get_meeting", "list_meetings", "delete_meeting", "open_action_items", "search",
    "list_terms", "upsert_term", "update_term", "delete_term", "list_templates", "get_template", "upsert_template",
    "delete_template", "list_profiles", "add_profile", "delete_profile", "recording_upload_url", "recording_url",
    "delete_recording", "add_feedback",
})

STARTER_TEMPLATES = [
    {"slug": "standard_mom", "name": "Standard MOM", "extra_sections": [],
     "instructions": "Balanced minutes for any meeting. Be concise and factual. Capture every concrete commitment as an action item."},
    {"slug": "client_discovery", "name": "Client Discovery Call",
     "extra_sections": ["Client Pain Points", "Budget & Timeline Signals", "Objections Raised"],
     "instructions": "This is a sales / discovery call with a prospective client. Focus on the client's problems, goals, budget "
                     "signals, timeline, decision makers and any objections. Action items should include next steps to move the deal forward."},
    {"slug": "internal_sync", "name": "Internal Team Sync", "extra_sections": ["Blockers"],
     "instructions": "Internal team meeting. Focus on status updates per person, blockers, and who owns what by when. Keep the summary short."},
    {"slug": "vendor_negotiation", "name": "Vendor Negotiation", "extra_sections": ["Commercial Terms Discussed", "Open Points"],
     "instructions": "Negotiation with a vendor or supplier. Capture prices, quantities, terms, concessions offered by each side, and "
                     "open points still to be agreed."},
]
STARTER_PROFILES = [
    ("whatsapp", "messaging", 10), ("slack", "messaging", 10), ("telegram", "messaging", 10), ("teams", "messaging", 20),
    ("messages", "messaging", 30), ("outlook", "formal_email", 10), ("gmail", "formal_email", 10), ("linkedin", "formal_email", 30),
    ("mail", "formal_email", 40), ("code", "technical", 10), ("cursor", "technical", 10), ("terminal", "technical", 10),
    ("iterm", "technical", 10), ("chatgpt", "technical", 20), ("claude", "technical", 20), ("gemini", "technical", 20),
]
