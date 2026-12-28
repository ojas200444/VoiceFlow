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


def without_extra_stop(text: str, profile: str) -> str:
    """Google ends everything with a full stop, also a single word or name. Keep it for sentences only."""
    if not text.endswith(".") or text.endswith("..") or "\n" in text or not re.search(r"\w", text):
        return text
    if re.search(r"\b\w\.\w\.$", text):   # 3 p.m., U.S.
        return text
    few_words = len(text.split()) <= 3
    one_chat_sentence = profile == "messaging" and text.count(".") == 1
    return text[:-1] if few_words or one_chat_sentence else text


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

    async def _for_dictation(self, key: str, loader) -> list[dict]:
        """The dictionary and style lists make dictation better; it must not fail without them."""
        try:
            return await self._cached(key, loader)
        except Exception as err:  # noqa: BLE001
            log.warning("Dictating without the %s list: %s", key, err)
            return []

    async def terms(self) -> list[dict]:
        return await self._for_dictation("terms", self.repo.list_terms)

    async def profile_rules(self) -> list[dict]:
        return await self._for_dictation("profiles", self.repo.list_profiles)

    def _require_gemini(self) -> GeminiService:
        if not self.gemini:
            raise RuntimeError("No Google (Gemini) key yet. Add one to start dictating.")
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
        return without_extra_stop(text, profile), profile

    # ------------------------------------------------------------ live dictation
    HEDGE_AFTER = 1.5   # live text not back this long after you stop → also send the recording

    async def vocabulary(self) -> list[str]:
        return [t["term"] for t in await self.terms() if t.get("term")]

    SURELY_SPEECH = 0.2   # seconds of voice; with less, only the live model decides whether it was words

    async def finish_live(self, d, app: str | None, window: str | None, profile: str | None,
                          speech: float | None = None) -> dict:
        """Text for a streamed dictation. If the live answer is slow or fails, the same audio is
        sent the ordinary way as well, and whichever is ready first is used."""
        t0 = time.monotonic()
        if not profile or profile == "auto":
            profile = await self.resolve_profile(app, window)
        live = asyncio.create_task(d.finish())
        backup: asyncio.Task | None = None
        path, live_error, text = "live", "", None

        doubtful = speech is not None and speech < self.SURELY_SPEECH
        await asyncio.wait({live}, timeout=self.HEDGE_AFTER + d.seconds / 60)
        if doubtful and not live.done() and "connect" in d.timing and not (d.interim or d.text):
            # Hardly any sound, and Google has heard no words either: that was nothing.
            await asyncio.wait({live}, timeout=self.HEDGE_AFTER)
            if not live.done() and not (d.interim or d.text):
                live.cancel()
                d.cancel()
                return {"text": "", "profile": profile, "timing": {"path": "live", "speech": round(d.seconds, 1)}}
        if live.done() and not live.exception():
            text = live.result()
        else:
            live_error = str(live.exception()) if live.done() else "slow"
            from .live import pcm_to_wav, trim_silence

            async def ordinary() -> str:
                wav = pcm_to_wav(await asyncio.to_thread(trim_silence, bytes(d.pcm)))
                return await self._require_gemini().clean_dictation(
                    wav, "audio/wav", profile, app, window, await self.terms())
            backup = asyncio.create_task(ordinary())
            waiting = {backup} if live.done() else {backup, live}
            while waiting and text is None:
                done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.exception():
                        if t is live:
                            live_error = str(t.exception())
                        elif not waiting:
                            raise t.exception()
                    elif text is None:
                        text, path = t.result(), "live" if t is live else "upload"
            for t in (live, backup):
                if not t.done():
                    t.cancel()
            d.cancel()
            if text is None:
                raise RuntimeError(live_error or "no text came back")
        t1 = time.monotonic()
        if path == "live":  # the ordinary way already applies the style
            text = await self.finalize_text(text, profile, app, window)
        timing = {"path": path, "ready_connection": d.preconnected, "speech": round(d.seconds, 1),
                  "text": round(t1 - t0, 2), "tidy": round(time.monotonic() - t1, 2)}
        if live_error:
            timing["live_problem"] = live_error[:200]
        return {"text": without_extra_stop(text, profile), "profile": profile, "timing": timing}

    async def finalize_text(self, text: str, profile: str, app: str | None, window: str | None) -> str:
        """Live text is already cleaned up. A second pass costs time, so it's only used where it's
        really needed — Hindi in Devanagari (→ Roman) and longer emails — and never for long."""
        if not text:
            return ""
        hindi = bool(DEVANAGARI.search(text))
        long_email = profile == "formal_email" and len(text.split()) >= 30
        if (hindi or long_email) and self.gemini:
            try:
                text = await asyncio.wait_for(
                    self.gemini.polish_text(text, profile, app, window, await self.terms()), 4.0 if hindi else 1.5)
            except Exception as err:  # noqa: BLE001 — the text is still good without it
                log.warning("Polish step skipped: %s", err or type(err).__name__)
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
