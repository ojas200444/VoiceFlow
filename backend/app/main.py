"""VoiceFlow backend — REST API, Instinct feed, MCP server and (optionally) the built dashboard."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from . import feed, mcp_server
from .auth import require_instinct, require_owner
from .config import Settings, get_settings
from .db import Repo, today
from .gemini_service import GeminiService
from .live import LiveService
from .ratelimit import BUSY_MESSAGE, friendly_error
from .services import Services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("voiceflow")

PROFILES = {"messaging", "formal_email", "technical", "general"}
MAX_UPLOAD = 200 * 1024 * 1024


def create_app(repo: Repo | None = None, gemini: GeminiService | None = None,
               settings: Settings | None = None, desktop: Any = None) -> FastAPI:
    """`desktop` is the desktop app's controller when the backend runs inside the app."""
    s = settings or get_settings()
    # Stateless MCP: any server instance can answer any request (needed on Vercel).
    mcp_http = mcp_server.mcp.http_app(path="/mcp", stateless_http=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        r, g = repo, gemini
        if r is None and s.supabase_url and s.supabase_service_role_key:
            r = await Repo.connect(s.supabase_url, s.supabase_service_role_key)
        if g is None and s.gemini_api_key:
            g = GeminiService(s.gemini_api_key, s.dictation_model, s.meeting_model, s.dictation_rpm, s.meeting_rpm,
                              [m.strip() for m in s.meeting_fallback_models.split(",") if m.strip()],
                              [m.strip() for m in s.live_model.split(",") if m.strip()])
        app.state.repo = r
        live_ok = g is not None and s.live_dictation and not s.serverless and hasattr(g, "live_connect")
        app.state.live = LiveService(g.live_connect if live_ok else None, list(getattr(g, "live_models", [])))
        app.state.svc = Services(r, g, s.timezone, s.owner_name) if r else None
        if app.state.svc:
            mcp_server.bind(app.state.svc)
        else:
            log.warning("Supabase is not configured — set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
        resume = None
        if app.state.svc and not s.serverless:
            resume = asyncio.create_task(_resume_interrupted(app.state.svc))
            if desktop is not None and live_ok:
                async def first_connection():  # so even the first dictation after opening the app is quick
                    try:
                        app.state.live.keep_ready(await app.state.svc.vocabulary())
                    except Exception as err:  # noqa: BLE001
                        log.info("Live dictation not warmed up: %s", err)
                warm_task = asyncio.create_task(first_connection())
                app.state.warm_task = warm_task
        async with mcp_http.lifespan(app):
            yield
        if resume and not resume.done():
            resume.cancel()
        app.state.live.shutdown()

    app = FastAPI(title="VoiceFlow", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(
        CORSMiddleware, allow_origins=s.cors_list, allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"],
    )

    def svc(request: Request) -> Services:
        sv = request.app.state.svc
        if sv is None:
            raise HTTPException(503, "Database not configured. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
        return sv

    owner = [Depends(require_owner)]

    @app.exception_handler(RuntimeError)
    async def runtime_error(_: Request, err: RuntimeError):
        return JSONResponse({"detail": str(err)}, status_code=502)

    @app.exception_handler(Exception)
    async def any_error(_: Request, err: Exception):
        # Show the real reason in the dashboard instead of a bare "Internal Server Error".
        log.exception("Unhandled error")
        msg = getattr(err, "message", None) or str(err) or type(err).__name__
        code = str(getattr(err, "code", "") or "")
        if code in ("PGRST205", "42P01") or "schema cache" in msg or "does not exist" in msg:
            msg = (f"Database tables are missing ({msg}). Open Supabase → SQL Editor, paste all of "
                   "supabase/schema.sql and click Run — in the same project as SUPABASE_URL.")
        elif code in ("42501",) or "permission denied" in msg.lower():
            msg = (f"Database refused access ({msg}). SUPABASE_SERVICE_ROLE_KEY must be the service_role "
                   "key, not the anon key.")
        return JSONResponse({"detail": f"Server error: {msg}"}, status_code=500)

    @app.get("/api/diagnostics", dependencies=owner)
    async def diagnostics(request: Request):
        """Checks every table so setup problems are easy to spot."""
        sv = svc(request)
        out = {}
        for table in ("dictations", "meetings", "custom_dictionary", "mom_templates", "app_profiles"):
            try:
                await sv.repo.c.table(table).select("*", count="exact").limit(1).execute()
                out[table] = "ok"
            except Exception as err:  # noqa: BLE001
                out[table] = getattr(err, "message", None) or str(err)
        out["gemini"] = "configured" if sv.gemini else "GEMINI_API_KEY missing"
        return out

    # ------------------------------------------------------------------ public
    @app.get("/api/health")
    async def health(request: Request):
        sv = request.app.state.svc
        return {"ok": True, "database": sv is not None, "gemini": bool(sv and sv.gemini)}

    @app.get("/api/public-config")
    async def public_config():
        return {
            "magic_link": bool(s.supabase_anon_key and s.owner_email),
            "supabase_url": s.supabase_url if s.supabase_anon_key else "",
            "supabase_anon_key": s.supabase_anon_key,
            "passcode": bool(s.app_access_token),
        }

    @app.get("/api/me", dependencies=owner)
    async def me():
        return {"ok": True, "name": s.owner_name, "timezone": s.timezone}

    # --------------------------------------------------------------- dictation
    @app.post("/api/warm", dependencies=owner)
    async def warm(request: Request, background: BackgroundTasks):
        """Dictation just started: get the database lists and the Gemini connection ready while you talk."""
        sv = svc(request)
        if s.serverless:
            await sv.warm()
        else:
            background.add_task(sv.warm)
        return {"ok": True}

    @app.post("/api/dictate", dependencies=owner)
    async def dictate(
        background: BackgroundTasks,
        request: Request,
        audio: UploadFile = File(...),
        app_name: str | None = Form(None),
        window_title: str | None = Form(None),
        profile: str | None = Form(None),
        duration: float | None = Form(None),
        source: str = Form("desktop"),
    ):
        sv = svc(request)
        data = await audio.read()
        if len(data) < 1000:
            return {"text": "", "profile": profile or "general", "skipped": "too short"}
        mime = _mime(audio)
        text, used = await sv.dictate(data, mime, app_name, window_title, profile if profile in PROFILES else None)
        if text:
            row = {
                "cleaned_text": text, "app_context": (app_name or ("Browser" if source == "web" else None)),
                "window_title": window_title, "formatting_profile": used,
                "duration_seconds": round(duration, 2) if duration else None, "source": source,
            }
            if s.serverless:
                await _log_dictation(sv.repo, row)  # nothing runs after the response on Vercel
            else:
                background.add_task(_log_dictation, sv.repo, row)
        return {"text": text, "profile": used}

    # ----------------------------------------------------- streaming dictation
    def _log_row(text, used, app_name, window_title, duration, source):
        return {"cleaned_text": text, "app_context": app_name or None, "window_title": window_title,
                "formatting_profile": used, "duration_seconds": round(duration, 2) if duration else None,
                "source": source}

    @app.post("/api/live/start", dependencies=owner)
    async def live_start(request: Request):
        """Open a streaming dictation. {"id": null} means: not available here, use /api/dictate."""
        svc(request)
        live = request.app.state.live
        if not live.available:
            return {"id": None, "reason": live.last_error or "off"}
        return {"id": live.start().id}

    @app.post("/api/live/{sid}/audio", dependencies=owner)
    async def live_audio(sid: str, request: Request):
        d = request.app.state.live.get(sid)
        if not d:
            raise HTTPException(410, "This live dictation has ended")
        d.push(await request.body())
        return {"ok": True}

    @app.post("/api/live/{sid}/finish", dependencies=owner)
    async def live_finish(sid: str, request: Request, background: BackgroundTasks, body: dict = Body(default={})):
        """Returns the finished text, or {"fallback": true} so the app sends the recording the usual way."""
        sv, live = svc(request), request.app.state.live
        d = live.pop(sid)
        if not d:
            return {"fallback": True, "error": "unknown session"}
        app_name, window = body.get("app_name") or None, body.get("window_title") or None
        profile = body.get("profile") if body.get("profile") in PROFILES else None
        try:
            speech = body.get("speech")
            r = await sv.finish_live(d, app_name, window, profile, float(speech) if speech is not None else None)
        except Exception as err:  # noqa: BLE001
            log.warning("Live dictation fell back: %s", err)
            live.record(False, str(err))
            return {"fallback": True, "error": str(err)[:300]}
        problem = r["timing"].get("live_problem", "")
        live.record(not problem or problem == "slow", problem)
        background.add_task(_after_live, sv, live)
        if r["text"]:
            row = _log_row(r["text"], r["profile"], app_name, window, body.get("duration"), body.get("source", "desktop"))
            background.add_task(_log_dictation, sv.repo, row)
        return {**r, "live": r["timing"]["path"] == "live"}

    async def _after_live(sv: Services, live: LiveService) -> None:
        """Get a connection ready for the next dictation (with any new dictionary words)."""
        try:
            live.keep_ready(await sv.vocabulary())
        except Exception:  # noqa: BLE001
            live.keep_ready()

    @app.post("/api/live/{sid}/cancel", dependencies=owner)
    async def live_cancel(sid: str, request: Request):
        d = request.app.state.live.pop(sid)
        if d:
            d.cancel()
        return {"ok": True}

    @app.get("/api/dictations/recent", dependencies=owner)
    async def recent_dictations(request: Request, limit: int = 20):
        return await svc(request).repo.recent_dictations(min(limit, 100))

    @app.patch("/api/dictations/{id}", dependencies=owner)
    async def patch_dictation(id: str, request: Request, body: dict = Body(...)):
        patch = _pick(body, {"cleaned_text", "tags", "app_context"})
        row = await svc(request).repo.update_dictation(id, patch)
        if not row:
            raise HTTPException(404, "Not found")
        return row

    @app.delete("/api/dictations/{id}", dependencies=owner)
    async def delete_dictation(id: str, request: Request):
        await svc(request).repo.delete_dictation(id)
        return {"ok": True}

    # ---------------------------------------------------------------- activity
    @app.get("/api/activity", dependencies=owner)
    async def activity(request: Request, date: str | None = None):
        sv = svc(request)
        return await sv.daily_data(_valid_date(date) or today(sv.tz), full_transcripts=False)

    @app.get("/api/search", dependencies=owner)
    async def search(request: Request, q: str = Query(..., min_length=2), days: int = 30):
        return await svc(request).search(q, max(1, min(days, 3650)))

    @app.get("/api/action-items", dependencies=owner)
    async def action_items(request: Request, days: int = 14):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        sv = svc(request)
        since = (datetime.now(ZoneInfo(sv.tz)) - timedelta(days=days)).isoformat()
        return await sv.repo.open_action_items(since)

    # ---------------------------------------------------------------- meetings
    # Recordings go straight from the browser to Supabase Storage (no upload-size limits
    # on our server, and it works on Vercel). /process then transcribes from there.
    # A file named <id>.keep.<ext> is kept afterwards; <id>.<ext> is deleted once done.
    @app.post("/api/meetings/start", dependencies=owner)
    async def start_meeting(request: Request, body: dict = Body(...)):
        sv = svc(request)
        row = await sv.repo.insert_meeting(_meeting_row(body))
        path = f"{row['id']}{'.keep' if body.get('keep_audio') else ''}.{_ext(body.get('mime') or '')}"
        url = await sv.repo.recording_upload_url(path)
        row = await sv.repo.update_meeting(row["id"], {"audio_path": path}) or row
        return {"meeting": row, "upload_url": url}

    @app.post("/api/meetings/{id}/process", dependencies=owner)
    async def process_meeting(id: str, request: Request):
        """Transcribe + write minutes. Takes up to a few minutes; the dashboard polls meanwhile."""
        return await _run_pipeline(svc(request), id, auto_retry=not s.serverless)

    @app.post("/api/meetings/{id}/retry", dependencies=owner)
    async def retry(id: str, request: Request, background: BackgroundTasks):
        sv = svc(request)
        m = await sv.repo.get_meeting(id)
        if not m:
            raise HTTPException(404, "Meeting not found")
        if not (m.get("diarized_transcript") or m.get("audio_path")):
            raise HTTPException(400, "The original audio is no longer available. Please record again.")
        await sv.repo.update_meeting(id, {"status": "processing", "error": None})
        if s.serverless:
            await _run_pipeline(sv, id)
        else:
            _retry_count.pop(id, None)  # a manual retry starts the automatic attempts afresh
            background.add_task(_run_pipeline, sv, id, auto_retry=True)
        return {"ok": True}

    # The desktop app transcribes a meeting in parts while it's still going on, so that only the
    # minutes are left to write when it ends.
    @app.post("/api/meetings/part", dependencies=owner)
    async def transcribe_part(request: Request, audio: UploadFile = File(...), offset: float = Form(0),
                              before: str = Form(""), you: str = Form(""), attendees: str = Form("")):
        sv = svc(request)
        g = sv._require_gemini()
        text = await g.transcribe_part(await audio.read(), _mime(audio), offset, before, you, _str_list(attendees),
                                       sv.owner_name, await sv.terms())
        return {"text": text}

    @app.post("/api/meetings/transcript", dependencies=owner)
    async def meeting_from_transcript(request: Request, background: BackgroundTasks, body: dict = Body(...)):
        """The transcript is already there: save it and write the minutes."""
        sv = svc(request)
        transcript = str(body.get("transcript") or "").strip()
        if not transcript:
            raise HTTPException(400, "The transcript is empty")
        row = await sv.repo.insert_meeting({**_meeting_row(body), "diarized_transcript": transcript, "status": "processing"})
        if s.serverless:
            return await _run_pipeline(sv, row["id"])
        background.add_task(_run_pipeline, sv, row["id"], auto_retry=True)
        return row

    @app.post("/api/meetings", dependencies=owner)
    async def create_meeting(
        background: BackgroundTasks,
        request: Request,
        audio: UploadFile = File(...),
        title: str = Form(""),
        attendees: str = Form(""),
        template: str = Form("standard_mom"),
        duration: float = Form(0),
        bookmarks: str = Form("[]"),
        keep_audio: bool = Form(False),
    ):
        """One-shot upload for API clients (small files only on Vercel)."""
        sv = svc(request)
        data = await audio.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "Recording is too large")
        if len(data) < 2000:
            raise HTTPException(400, "The recording is empty")
        mime = _mime(audio)
        try:
            marks = json.loads(bookmarks or "[]")
        except json.JSONDecodeError:
            marks = []
        row = await sv.repo.insert_meeting(_meeting_row({
            "title": title, "attendees": attendees, "template": template, "duration": duration, "bookmarks": marks,
        }))
        path = f"{row['id']}{'.keep' if keep_audio else ''}.{_ext(mime)}"
        await sv.repo.save_recording(path, data, mime)
        row = await sv.repo.update_meeting(row["id"], {"audio_path": path, "status": "processing"}) or row
        if s.serverless:
            return await _run_pipeline(sv, row["id"])
        background.add_task(_run_pipeline, sv, row["id"], auto_retry=True)
        return row

    @app.get("/api/meetings/{id}", dependencies=owner)
    async def get_meeting(id: str, request: Request):
        m = await svc(request).repo.get_meeting(id)
        if not m:
            raise HTTPException(404, "Meeting not found")
        path = m.get("audio_path") or ""
        m["can_retry"] = bool(path or m.get("diarized_transcript"))
        # On the app we know what's running; "processing" with nothing running means it was cut off.
        m["stalled"] = (not s.serverless and m.get("status") == "processing" and id not in ACTIVE_PIPELINES)
        m["has_recording"] = ".keep." in path
        return m

    @app.patch("/api/meetings/{id}", dependencies=owner)
    async def patch_meeting(id: str, request: Request, body: dict = Body(...)):
        patch = _pick(body, {"title", "attendees", "diarized_transcript", "mom_markdown", "action_items", "tags"})
        m = await svc(request).repo.update_meeting(id, patch)
        if not m:
            raise HTTPException(404, "Meeting not found")
        return m

    @app.delete("/api/meetings/{id}", dependencies=owner)
    async def delete_meeting(id: str, request: Request):
        sv = svc(request)
        m = await sv.repo.get_meeting(id)
        if m and m.get("audio_path"):
            try:
                await sv.repo.delete_recording(m["audio_path"])
            except Exception:  # noqa: BLE001
                pass
        await sv.repo.delete_meeting(id)
        return {"ok": True}

    @app.post("/api/meetings/{id}/regenerate", dependencies=owner)
    async def regenerate(id: str, request: Request, body: dict = Body(default={})):
        try:
            return await svc(request).build_mom(id, body.get("template"))
        except ValueError as err:
            raise HTTPException(400, str(err)) from err

    @app.get("/api/meetings/{id}/audio", dependencies=owner)
    async def meeting_audio(id: str, request: Request):
        sv = svc(request)
        m = await sv.repo.get_meeting(id)
        if not m or not m.get("audio_path"):
            raise HTTPException(404, "No saved recording for this meeting")
        return {"url": await sv.repo.recording_url(m["audio_path"])}

    @app.post("/api/ask", dependencies=owner)
    async def ask(request: Request, body: dict = Body(...)):
        sv = svc(request)
        instruction = (body.get("instruction") or "").strip()
        if not instruction:
            raise HTTPException(400, "Write an instruction first")
        if body.get("kind") == "dictation":
            d = await sv.repo.get_dictation(body.get("id", ""))
            content, kind = (d or {}).get("cleaned_text"), "dictation"
        else:
            m = await sv.repo.get_meeting(body.get("id", ""))
            content = m and f"# {m['title']}\n\n{m.get('mom_markdown') or ''}\n\nTRANSCRIPT:\n{m.get('diarized_transcript') or ''}"
            kind = "meeting transcript and minutes"
        if not content:
            raise HTTPException(404, "Nothing to ask about")
        if not sv.gemini:
            raise HTTPException(503, "GEMINI_API_KEY is not configured")
        return {"answer": await sv.gemini.ask(instruction, kind, content)}

    # -------------------------------------------------------------- dictionary
    @app.get("/api/dictionary", dependencies=owner)
    async def list_terms(request: Request):
        return await svc(request).repo.list_terms()

    @app.post("/api/dictionary", dependencies=owner)
    async def add_term(request: Request, body: dict = Body(...)):
        sv = svc(request)
        term = (body.get("term") or "").strip()
        if not term:
            raise HTTPException(400, "Term is required")
        row = await sv.repo.upsert_term({
            "term": term, "category": body.get("category") or "other", "notes": body.get("notes") or None,
            "phonetic_hints": _str_list(body.get("phonetic_hints")),
        })
        sv.invalidate("terms")
        return row

    @app.patch("/api/dictionary/{id}", dependencies=owner)
    async def edit_term(id: str, request: Request, body: dict = Body(...)):
        sv = svc(request)
        patch = _pick(body, {"term", "category", "notes", "phonetic_hints"})
        if "phonetic_hints" in patch:
            patch["phonetic_hints"] = _str_list(patch["phonetic_hints"])
        row = await sv.repo.update_term(id, patch)
        sv.invalidate("terms")
        return row

    @app.delete("/api/dictionary/{id}", dependencies=owner)
    async def delete_term(id: str, request: Request):
        sv = svc(request)
        await sv.repo.delete_term(id)
        sv.invalidate("terms")
        return {"ok": True}

    # --------------------------------------------------------------- templates
    @app.get("/api/templates", dependencies=owner)
    async def list_templates(request: Request):
        return await svc(request).repo.list_templates()

    @app.put("/api/templates/{slug}", dependencies=owner)
    async def save_template(slug: str, request: Request, body: dict = Body(...)):
        slug = re.sub(r"[^a-z0-9_]+", "_", slug.lower()).strip("_")
        if not slug or not (body.get("name") or "").strip():
            raise HTTPException(400, "Name is required")
        return await svc(request).repo.upsert_template({
            "slug": slug, "name": body["name"].strip(), "instructions": (body.get("instructions") or "").strip(),
            "extra_sections": _str_list(body.get("extra_sections")),
        })

    @app.delete("/api/templates/{slug}", dependencies=owner)
    async def delete_template(slug: str, request: Request):
        if slug == "standard_mom":
            raise HTTPException(400, "The standard template can be edited but not deleted")
        await svc(request).repo.delete_template(slug)
        return {"ok": True}

    # ---------------------------------------------------------------- profiles
    @app.get("/api/profiles", dependencies=owner)
    async def list_profiles(request: Request):
        return await svc(request).repo.list_profiles()

    @app.post("/api/profiles", dependencies=owner)
    async def add_profile(request: Request, body: dict = Body(...)):
        sv = svc(request)
        match, profile = (body.get("match") or "").strip(), body.get("profile")
        if not match or profile not in PROFILES:
            raise HTTPException(400, "Give an app name and a valid style")
        row = await sv.repo.add_profile({"match": match, "profile": profile, "priority": int(body.get("priority", 5))})
        sv.invalidate("profiles")
        return row

    @app.delete("/api/profiles/{id}", dependencies=owner)
    async def delete_profile(id: str, request: Request):
        sv = svc(request)
        await sv.repo.delete_profile(id)
        sv.invalidate("profiles")
        return {"ok": True}

    # ------------------------------------------------------- desktop app link
    @app.get("/api/device-config", dependencies=owner)
    async def device_config():
        """Everything the desktop app needs to run its own copy of the backend.
        Owner-only: lets you set up a laptop by typing just the web address and access key."""
        return {
            "gemini_api_key": s.gemini_api_key, "dictation_model": s.dictation_model,
            "meeting_model": s.meeting_model, "supabase_url": s.supabase_url,
            "supabase_service_role_key": s.supabase_service_role_key, "supabase_anon_key": s.supabase_anon_key,
            "owner_email": s.owner_email, "owner_name": s.owner_name, "app_access_token": s.app_access_token,
            "instinct_access_token": s.instinct_access_token, "timezone": s.timezone,
            "public_base_url": s.public_base_url,
        }

    if desktop is not None:
        @app.get("/api/device/settings", dependencies=owner)
        async def device_settings():
            return desktop.get_settings()

        @app.put("/api/device/settings", dependencies=owner)
        async def save_device_settings(body: dict = Body(...)):
            return desktop.update_settings(body)

        @app.post("/api/device/open", dependencies=owner)
        async def device_open(body: dict = Body(...)):
            desktop.open_external(str(body.get("url") or ""))
            return {"ok": True}

        @app.post("/api/device/update/check", dependencies=owner)
        async def device_update_check():
            return desktop.check_updates()

        @app.post("/api/device/update/install", dependencies=owner)
        async def device_update_install():
            return desktop.apply_update()

        @app.get("/api/device/speed", dependencies=owner)
        async def device_speed(request: Request):
            return {"recent": desktop.speed(), "live": request.app.state.live.state()}

        @app.get("/api/device/notes", dependencies=owner)
        async def device_notes():
            return desktop.notes_status()

        @app.post("/api/device/notes/check", dependencies=owner)
        async def device_notes_check():
            return await asyncio.to_thread(desktop.check_call_audio)

        @app.post("/api/device/notes/{action}", dependencies=owner)
        async def device_notes_do(action: str, body: dict = Body(default={})):
            allowed = {"start": {"title", "attendees", "template"}, "mark": {"note"}}.get(action, set())
            details = {k: str(v) for k, v in body.items() if k in allowed}
            try:
                return await asyncio.to_thread(desktop.notes_do, action, details)
            except ValueError as err:
                raise HTTPException(400, str(err)) from err

        @app.post("/api/device/show", dependencies=owner)
        async def device_show():
            desktop.show_window()
            return {"ok": True}

    @app.get("/api/settings/info", dependencies=owner)
    async def settings_info(request: Request):
        sv = svc(request)
        base = (s.public_base_url or str(request.base_url)).rstrip("/")
        return {
            "desktop": desktop is not None,
            "web_url": s.public_base_url,
            "download_url": s.download_url,
            "models": {"dictation": s.dictation_model, "meetings": s.meeting_model},
            "usage": sv.gemini.usage.snapshot() if sv.gemini else None,
            "timezone": s.timezone,
            "feed_url": f"{base}/instinct-feed",
            "mcp_url": f"{base}/instinct/mcp",
            "instinct_token": s.instinct_access_token,
            "instinct_configured": bool(s.instinct_access_token),
        }

    # --------------------------------------------------------- Instinct feed
    @app.get("/instinct-feed", dependencies=[Depends(require_instinct)])
    async def instinct_feed(
        request: Request,
        date: str | None = None,
        format: str = "html",
        transcripts: bool = True,
    ):
        sv = svc(request)
        data = await sv.daily_data(_valid_date(date) or today(sv.tz), full_transcripts=True)
        headers = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
        if format == "json":
            return JSONResponse(data, headers=headers)
        if format in ("md", "markdown", "text"):
            return PlainTextResponse(feed.digest_markdown(data, transcripts), headers=headers,
                                     media_type="text/markdown; charset=utf-8")
        return HTMLResponse(feed.digest_html(data, transcripts), headers=headers)

    # ------------------------------------------------------------- MCP server
    app.mount("/instinct", mcp_server.token_guard(
        mcp_http, lambda: [get_settings().instinct_access_token, get_settings().app_access_token]
    ))

    # ------------------------------------------------- built dashboard (SPA)
    dist = _find_dist(s.frontend_dist)
    if dist:
        app.frontend("/", directory=str(dist), fallback="index.html")

    return app


# ------------------------------------------------------------------ helpers
def _mime(f: UploadFile) -> str:
    ct = (f.content_type or "").split(";")[0].strip()
    if ct.startswith("audio/") or ct.startswith("video/"):
        return "audio/webm" if ct == "video/webm" else ct
    name = (f.filename or "").lower()
    for ext, m in ((".wav", "audio/wav"), (".mp3", "audio/mp3"), (".ogg", "audio/ogg"), (".m4a", "audio/mp4")):
        if name.endswith(ext):
            return m
    return "audio/webm"


def _pick(body: dict, allowed: set[str]) -> dict:
    patch = {k: v for k, v in body.items() if k in allowed}
    if not patch:
        raise HTTPException(400, "Nothing to update")
    return patch


def _str_list(v: Any) -> list[str]:
    if isinstance(v, str):
        v = re.split(r"[,\n]", v)
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def _valid_date(d: str | None) -> str | None:
    if d and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        raise HTTPException(400, "Date must be YYYY-MM-DD")
    return d


async def _log_dictation(repo: Repo, row: dict) -> None:
    try:
        await repo.insert_dictation(row)
    except Exception:  # noqa: BLE001
        log.exception("Could not save dictation")


def _find_dist(setting: str) -> Path | None:
    """The built dashboard: absolute path, or relative to the backend folder or the working dir."""
    p = Path(setting)
    candidates = [p] if p.is_absolute() else [Path(__file__).resolve().parent.parent / p, Path.cwd() / p]
    for c in candidates:
        if (c / "index.html").exists():
            return c.resolve()
    return None


def _ext(mime: str) -> str:
    m = (mime or "").lower()
    return "ogg" if "ogg" in m else "m4a" if "mp4" in m or "m4a" in m else "wav" if "wav" in m \
        else "mp3" if "mp3" in m or "mpeg" in m else "webm"


def _mime_for(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower()
    return {"ogg": "audio/ogg", "m4a": "audio/mp4", "wav": "audio/wav", "mp3": "audio/mp3"}.get(ext, "audio/webm")


def _meeting_row(body: dict) -> dict:
    attendees = body.get("attendees") or ""
    if isinstance(attendees, str):
        attendees = re.split(r"[,\n]", attendees)
    return {
        "title": (body.get("title") or "").strip() or "Untitled meeting",
        "attendees": [a.strip() for a in attendees if a and a.strip()],
        "template_used": body.get("template") or "standard_mom",
        "duration_seconds": int(float(body.get("duration") or 0)),
        "bookmarks": [b for b in (body.get("bookmarks") or []) if isinstance(b, dict)],
        "status": "uploading",
    }


ACTIVE_PIPELINES: set[str] = set()


def pipelines_running() -> bool:
    """True while a meeting is being transcribed or summarised (the app won't update mid-way)."""
    return bool(ACTIVE_PIPELINES)


async def _run_pipeline(sv: Services, meeting_id: str, auto_retry: bool = False) -> dict:
    """Transcript (from the stored recording) → minutes. Safe to call again after a failure."""
    ACTIVE_PIPELINES.add(meeting_id)
    try:
        return await _pipeline(sv, meeting_id, auto_retry)
    finally:
        ACTIVE_PIPELINES.discard(meeting_id)


async def _resume_interrupted(sv: Services) -> None:
    """Desktop app start-up: finish meetings that were cut off (app quit or updated mid-way)."""
    try:
        now = datetime.now(UTC)
        rows = await sv.repo.list_meetings((now - timedelta(days=7)).isoformat(), (now + timedelta(days=1)).isoformat())
    except Exception:  # noqa: BLE001
        log.warning("Could not check for interrupted meetings")
        return
    for m in rows:
        # Skip very new ones: the website may still be working on a meeting recorded there.
        recent = datetime.fromisoformat(m["created_at"]) > now - timedelta(minutes=10)
        if m.get("status") == "processing" and m["id"] not in ACTIVE_PIPELINES and not recent:
            log.info("Resuming interrupted meeting %s", m["id"])
            await _run_pipeline(sv, m["id"], auto_retry=True)


async def _pipeline(sv: Services, meeting_id: str, auto_retry: bool) -> dict:
    m = await sv.repo.get_meeting(meeting_id)
    if not m:
        raise HTTPException(404, "Meeting not found")
    await sv.repo.update_meeting(meeting_id, {"status": "processing", "error": None})
    path = m.get("audio_path") or ""
    if m.get("diarized_transcript"):  # only the minutes step is missing
        try:
            await sv.build_mom(meeting_id)
        except Exception as err:  # noqa: BLE001
            await sv.repo.update_meeting(meeting_id, {"status": "failed", "error": friendly_error(err)})
    elif not path:
        await sv.repo.update_meeting(meeting_id, {"status": "failed", "error": "The recording never arrived. Please record again."})
    else:
        try:
            data = await sv.repo.download_recording(path)
        except Exception as err:  # noqa: BLE001
            await sv.repo.update_meeting(meeting_id, {
                "status": "failed", "error": f"Could not read the uploaded recording: {str(err)[:300]}"})
            return await sv.repo.get_meeting(meeting_id) or {}
        ok = await sv.process_meeting(meeting_id, data, _mime_for(path))
        if ok and ".keep." not in path:
            try:
                await sv.repo.delete_recording(path)
                await sv.repo.update_meeting(meeting_id, {"audio_path": None})
            except Exception:  # noqa: BLE001
                log.warning("Could not delete processed recording %s", path)
    done = await sv.repo.get_meeting(meeting_id) or {}
    if auto_retry:
        done = await _maybe_schedule_retry(sv, done)
    return done


AUTO_RETRY_MINUTES = (3, 10, 30)
_retry_count: dict[str, int] = {}
_retry_tasks: set[asyncio.Task] = set()


async def _maybe_schedule_retry(sv: Services, m: dict) -> dict:
    """On the desktop app (always running), retry a meeting by itself when Gemini was just busy."""
    mid = m.get("id", "")
    if m.get("status") != "failed" or not str(m.get("error") or "").startswith(BUSY_MESSAGE):
        _retry_count.pop(mid, None)
        return m
    n = _retry_count.get(mid, 0)
    if n >= len(AUTO_RETRY_MINUTES):
        _retry_count.pop(mid, None)
        return m
    _retry_count[mid] = n + 1
    wait = AUTO_RETRY_MINUTES[n]
    note = f"{BUSY_MESSAGE} Your recording is saved — VoiceFlow will try again by itself in {wait} minutes."
    m = await sv.repo.update_meeting(mid, {"error": note}) or m

    async def later():
        await asyncio.sleep(wait * 60)
        cur = await sv.repo.get_meeting(mid)
        if cur and cur.get("status") == "failed":  # not already retried by hand
            log.info("Auto-retrying meeting %s (attempt %d)", mid, n + 1)
            await _run_pipeline(sv, mid, auto_retry=True)

    _retry_tasks.add(t := asyncio.create_task(later()))
    t.add_done_callback(_retry_tasks.discard)
    return m


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
