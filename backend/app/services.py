"""Business logic shared by the REST API and the MCP server."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import prompts
from .db import Repo, day_bounds
from .gemini_service import GeminiService
from .ratelimit import friendly_error

DEVANAGARI = re.compile(r"[\u0900-\u097F]")
log = logging.getLogger("voiceflow")

CACHE_TTL = 60.0


class Services:
    def __init__(self, repo: Repo, gemini: GeminiService | None, tz: str, owner_name: str):
        self.repo = repo
        self.gemini = gemini
        self.tz = tz
        self.owner_name = owner_name
        self._cache: dict[str, tuple[float, list]] = {}
        self._refreshing: set[str] = set()
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ caching
    async def _cached(self, key: str, loader):
        """Return the cached list straight away; if it's older than CACHE_TTL, refresh it in the
        background so a dictation never waits on the database."""
        hit = self._cache.get(key)
        if hit is None:
            val = await loader()
            self._cache[key] = (time.monotonic(), val)
            return val
        if time.monotonic() - hit[0] >= CACHE_TTL and key not in self._refreshing:
            self._refreshing.add(key)

            async def refresh():
                try:
                    self._cache[key] = (time.monotonic(), await loader())
                except Exception:  # noqa: BLE001 — keep serving the old copy
                    log.warning("Could not refresh %s", key)
                finally:
                    self._refreshing.discard(key)

            self._tasks.add(t := asyncio.create_task(refresh()))
            t.add_done_callback(self._tasks.discard)
        return hit[1]

    async def warm(self) -> None:
        """Called when dictation starts: load lists and open the Gemini connection while you speak."""
        jobs = [self.terms(), self.profile_rules()]
        if self.gemini and hasattr(self.gemini, "warm"):
            jobs.append(self.gemini.warm())
        await asyncio.gather(*jobs, return_exceptions=True)

    def invalidate(self, key: str) -> None:
        self._cache.pop(key, None)

    async def terms(self) -> list[dict]:
        return await self._cached("terms", self.repo.list_terms)

    async def profile_rules(self) -> list[dict]:
        return await self._cached("profiles", self.repo.list_profiles)

    def _require_gemini(self) -> GeminiService:
        if not self.gemini:
            raise RuntimeError("GEMINI_API_KEY is not configured on the server")
        return self.gemini

    # ---------------------------------------------------------------- dictation
    async def resolve_profile(self, app: str | None, window: str | None) -> str:
        hay = f"{app or ''} {window or ''}".lower()
        for rule in sorted(await self.profile_rules(), key=lambda r: r.get("priority", 100)):
            if rule["match"].lower() in hay:
                return rule["profile"]
        return "general"

    async def dictate(self, audio: bytes, mime: str, app: str | None, window: str | None,
                      profile: str | None) -> tuple[str, str]:
        if not profile or profile == "auto":
            profile = await self.resolve_profile(app, window)
        text = await self._require_gemini().clean_dictation(audio, mime, profile, app, window, await self.terms())
        return text, profile

    # ------------------------------------------------------------ live dictation
    async def start_live(self, app: str | None, window: str | None, profile: str | None):
        from .live import LiveDictation

        g = self._require_gemini()
        if not profile or profile == "auto":
            profile = await self.resolve_profile(app, window)
        vocab = [t["term"] for t in await self.terms() if t.get("term")]
        return LiveDictation(lambda: g.live_connect(vocab), profile, app, window)

    async def finish_live(self, d) -> str:
        text = await d.finish()
        return await self.finalize_text(text, d.profile, d.app, d.window)

    async def finalize_text(self, text: str, profile: str, app: str | None, window: str | None) -> str:
        """Live transcription is already cleaned; only call Gemini again when the style needs it."""
        if not text:
            return ""
        needs_polish = profile in ("formal_email", "technical") or DEVANAGARI.search(text)
        if needs_polish and self.gemini:
            try:
                text = await self.gemini.polish_text(text, profile, app, window, await self.terms())
            except Exception as err:  # noqa: BLE001 — the unpolished text is still good
                log.warning("Polish step skipped: %s", err)
        if profile == "messaging" and text.endswith(".") and text.count(".") == 1 and "\n" not in text:
            text = text[:-1]  # chat messages: no full stop on a single sentence
        return text

    # ----------------------------------------------------------------- meetings
    def local_dt(self, iso: str) -> datetime:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ZoneInfo(self.tz))

    async def process_meeting(self, meeting_id: str, audio: bytes, mime: str) -> bool:
        """Transcript → MOM → save. Returns True on success; on failure the meeting is marked failed."""
        m = await self.repo.get_meeting(meeting_id)
        if not m:
            return False
        try:
            g = self._require_gemini()
            transcript = await g.transcribe_meeting(
                audio, mime, m.get("attendees") or [], self.owner_name, m.get("bookmarks") or [], await self.terms()
            )
            if not transcript:
                raise RuntimeError("Gemini returned an empty transcript (was the recording silent?)")
            await self.repo.update_meeting(meeting_id, {"diarized_transcript": transcript})
            await self.build_mom(meeting_id)
            return True
        except Exception as err:  # noqa: BLE001
            log.exception("Meeting %s failed", meeting_id)
            await self.repo.update_meeting(meeting_id, {"status": "failed", "error": friendly_error(err)})
            return False

    async def build_mom(self, meeting_id: str, template_slug: str | None = None) -> dict:
        g = self._require_gemini()
        m = await self.repo.get_meeting(meeting_id)
        if not m or not m.get("diarized_transcript"):
            raise ValueError("Meeting has no transcript yet")
        slug = template_slug or m.get("template_used") or "standard_mom"
        template = await self.repo.get_template(slug) or {"name": "Standard MOM", "instructions": "", "slug": slug}
        when = self.local_dt(m["created_at"])
        date_str = when.strftime("%a, %d %b %Y · %I:%M %p").replace(" 0", " ")
        duration = prompts.fmt_duration(m.get("duration_seconds"))
        mom = await g.generate_mom(m["title"], date_str, duration, template, m["diarized_transcript"],
                                   m.get("bookmarks") or [])
        items = [{**a, "done": False} for a in mom.get("action_items") or []]
        title = m["title"]
        if title.lower().startswith("untitled") and mom.get("title"):
            title = mom["title"]
        mom["title"] = title
        patch = {
            "title": title,
            "template_used": slug,
            "mom_data": mom,
            "mom_markdown": prompts.mom_to_markdown(mom, date_str, duration, m.get("attendees") or []),
            "action_items": items,
            "status": "completed",
            "error": None,
        }
        return await self.repo.update_meeting(meeting_id, patch) or {}

    # -------------------------------------------------------------- daily digest
    async def daily_data(self, day: str, full_transcripts: bool = True) -> dict:
        start, end = day_bounds(day, self.tz)
        dictations = await self.repo.list_dictations(start, end)
        meetings = await self.repo.list_meetings(start, end, full=full_transcripts)
        open_items, done_items = [], 0
        for mt in meetings:
            for a in mt.get("action_items") or []:
                if a.get("done"):
                    done_items += 1
                else:
                    open_items.append({**a, "meeting_id": mt["id"], "meeting_title": mt["title"]})
        by_app: dict[str, list[dict]] = {}
        for d in sorted(dictations, key=lambda x: x["created_at"]):
            by_app.setdefault(d.get("app_context") or "Unknown app", []).append(d)
        return {
            "date": day,
            "timezone": self.tz,
            "stats": {
                "meetings": len([m for m in meetings if m.get("status") == "completed"]),
                "meeting_minutes": round(sum((m.get("duration_seconds") or 0) for m in meetings) / 60),
                "dictations": len(dictations),
                "dictated_words": sum(d.get("word_count") or 0 for d in dictations),
                "open_action_items": len(open_items),
                "completed_action_items": done_items,
            },
            "meetings": sorted(meetings, key=lambda x: x["created_at"]),
            "dictations_by_app": by_app,
            "open_action_items": open_items,
        }

    async def search(self, query: str, days_back: int = 7) -> dict:
        since = (datetime.now(ZoneInfo(self.tz)) - timedelta(days=days_back)).isoformat()
        return await self.repo.search(query, since)
