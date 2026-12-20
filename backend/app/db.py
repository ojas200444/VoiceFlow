"""Supabase data access. Every read/write in the app goes through `Repo`."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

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


class Repo:
    def __init__(self, client: AsyncClient):
        self.c = client

    @classmethod
    async def connect(cls, url: str, key: str) -> "Repo":
        return cls(await acreate_client(url, key))

    # ---------------------------------------------------------------- dictations
    async def insert_dictation(self, row: dict[str, Any]) -> dict:
        res = await self.c.table("dictations").insert(row).execute()
        res.data[0].pop("fts", None)
        return res.data[0]

    async def list_dictations(self, start: str, end: str, limit: int = 500) -> list[dict]:
        res = await (
            self.c.table("dictations").select(DICTATION_COLS)
            .gte("created_at", start).lt("created_at", end)
            .order("created_at", desc=True).limit(limit).execute()
        )
        return res.data

    async def recent_dictations(self, limit: int = 20) -> list[dict]:
        res = await self.c.table("dictations").select(DICTATION_COLS).order("created_at", desc=True).limit(limit).execute()
        return res.data

    async def update_dictation(self, id: str, patch: dict) -> dict | None:
        res = await self.c.table("dictations").update(patch).eq("id", id).execute()
        return _clean(res.data[0]) if res.data else None

    async def delete_dictation(self, id: str) -> None:
        await self.c.table("dictations").delete().eq("id", id).execute()

    async def get_dictation(self, id: str) -> dict | None:
        res = await self.c.table("dictations").select(DICTATION_COLS).eq("id", id).limit(1).execute()
        return res.data[0] if res.data else None

    # ------------------------------------------------------------------ meetings
    MEETING_LIST_COLS = (
        "id,created_at,title,attendees,template_used,duration_seconds,action_items,tags,status,error,mom_markdown"
    )

    async def insert_meeting(self, row: dict[str, Any]) -> dict:
        res = await self.c.table("meetings").insert(row).execute()
        res.data[0].pop("fts", None)
        return res.data[0]

    async def update_meeting(self, id: str, patch: dict) -> dict | None:
        res = await self.c.table("meetings").update(patch).eq("id", id).execute()
        return _clean(res.data[0]) if res.data else None

    async def get_meeting(self, id: str) -> dict | None:
        res = await self.c.table("meetings").select(MEETING_COLS).eq("id", id).limit(1).execute()
        return res.data[0] if res.data else None

    async def list_meetings(self, start: str, end: str, full: bool = False) -> list[dict]:
        cols = MEETING_COLS if full else self.MEETING_LIST_COLS
        res = await (
            self.c.table("meetings").select(cols)
            .gte("created_at", start).lt("created_at", end)
            .order("created_at", desc=True).execute()
        )
        return res.data

    async def delete_meeting(self, id: str) -> None:
        await self.c.table("meetings").delete().eq("id", id).execute()

    async def open_action_items(self, since: str) -> list[dict]:
        res = await (
            self.c.table("meetings").select("id,title,created_at,action_items")
            .gte("created_at", since).eq("status", "completed")
            .order("created_at", desc=True).execute()
        )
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
        d = await (
            self.c.table("dictations").select("id,created_at,cleaned_text,app_context,formatting_profile")
            .text_search("fts", query, options=opts).gte("created_at", since)
            .order("created_at", desc=True).limit(limit).execute()
        )
        m = await (
            self.c.table("meetings").select(self.MEETING_LIST_COLS + ",diarized_transcript")
            .text_search("fts", query, options=opts).gte("created_at", since)
            .order("created_at", desc=True).limit(limit).execute()
        )
        return {"dictations": d.data, "meetings": m.data}

    # ---------------------------------------------------------------- dictionary
    async def list_terms(self) -> list[dict]:
        res = await self.c.table("custom_dictionary").select("*").order("term").execute()
        return res.data

    async def upsert_term(self, row: dict) -> dict:
        res = await self.c.table("custom_dictionary").upsert(row, on_conflict="term").execute()
        return res.data[0]

    async def update_term(self, id: str, patch: dict) -> dict | None:
        res = await self.c.table("custom_dictionary").update(patch).eq("id", id).execute()
        return res.data[0] if res.data else None

    async def delete_term(self, id: str) -> None:
        await self.c.table("custom_dictionary").delete().eq("id", id).execute()

    # ----------------------------------------------------------------- templates
    async def list_templates(self) -> list[dict]:
        res = await self.c.table("mom_templates").select("*").order("created_at").execute()
        return res.data

    async def get_template(self, slug: str) -> dict | None:
        res = await self.c.table("mom_templates").select("*").eq("slug", slug).limit(1).execute()
        return res.data[0] if res.data else None

    async def upsert_template(self, row: dict) -> dict:
        res = await self.c.table("mom_templates").upsert(row, on_conflict="slug").execute()
        return res.data[0]

    async def delete_template(self, slug: str) -> None:
        await self.c.table("mom_templates").delete().eq("slug", slug).execute()

    # -------------------------------------------------------------- app profiles
    async def list_profiles(self) -> list[dict]:
        res = await self.c.table("app_profiles").select("*").order("priority").execute()
        return res.data

    async def add_profile(self, row: dict) -> dict:
        res = await self.c.table("app_profiles").insert(row).execute()
        return res.data[0]

    async def delete_profile(self, id: str) -> None:
        await self.c.table("app_profiles").delete().eq("id", id).execute()

    # ------------------------------------------------------------------- storage
    async def save_recording(self, path: str, data: bytes, mime: str) -> str:
        await self.c.storage.from_(RECORDINGS_BUCKET).upload(path, data, {"content-type": mime})
        return path

    async def recording_upload_url(self, path: str) -> str:
        """A one-time URL the browser can PUT the recording to directly."""
        res = await self.c.storage.from_(RECORDINGS_BUCKET).create_signed_upload_url(path)
        return res["signed_url"]

    async def download_recording(self, path: str) -> bytes:
        return await self.c.storage.from_(RECORDINGS_BUCKET).download(path)

    async def recording_url(self, path: str) -> str:
        res = await self.c.storage.from_(RECORDINGS_BUCKET).create_signed_url(path, 3600)
        return res.get("signedURL") or res.get("signedUrl") or ""

    async def delete_recording(self, path: str) -> None:
        await self.c.storage.from_(RECORDINGS_BUCKET).remove([path])

    # ---------------------------------------------------------------------- auth
    async def user_email_for_jwt(self, jwt: str) -> str | None:
        try:
            res = await self.c.auth.get_user(jwt)
        except Exception:
            return None
        return res.user.email if res and res.user else None
