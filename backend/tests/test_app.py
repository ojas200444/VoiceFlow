"""End-to-end tests with an in-memory database and a fake Gemini. Run:  pytest -q"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import mcp_server
from app.config import Settings
from app.main import create_app
from app.ratelimit import UsageCounter

TOKEN, INSTINCT = "app-token-123", "instinct-token-456"


class FakeRepo:
    def __init__(self):
        self.files = {}
        self.t = {"dictations": [], "meetings": [], "custom_dictionary": [], "mom_templates": [
            {"slug": "standard_mom", "name": "Standard MOM", "instructions": "", "extra_sections": []}],
            "app_profiles": [{"id": "p1", "match": "whatsapp", "profile": "messaging", "priority": 10}]}

    def _new(self, table, row):
        row = {"id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), **row}
        if table == "dictations":
            row["word_count"] = len(row["cleaned_text"].split())
        self.t[table].append(row)
        return dict(row)

    def _find(self, table, id, key="id"):
        return next((r for r in self.t[table] if r[key] == id), None)

    def _between(self, table, start, end):
        return [dict(r) for r in self.t[table] if start <= _norm(r["created_at"]) < end]

    async def insert_dictation(self, row): return self._new("dictations", row)
    async def list_dictations(self, start, end, limit=500): return self._between("dictations", start, end)
    async def recent_dictations(self, limit=20): return self.t["dictations"][-limit:]
    async def get_dictation(self, id): return self._find("dictations", id)
    async def update_dictation(self, id, patch):
        r = self._find("dictations", id); r and r.update(patch); return r
    async def delete_dictation(self, id): self.t["dictations"] = [r for r in self.t["dictations"] if r["id"] != id]

    async def insert_meeting(self, row): return self._new("meetings", row)
    async def get_meeting(self, id):
        r = self._find("meetings", id); return dict(r) if r else None
    async def update_meeting(self, id, patch):
        r = self._find("meetings", id); r and r.update(patch); return dict(r) if r else None
    async def list_meetings(self, start, end, full=False): return self._between("meetings", start, end)
    async def delete_meeting(self, id): self.t["meetings"] = [r for r in self.t["meetings"] if r["id"] != id]
    async def open_action_items(self, since): return []

    async def search(self, query, since, limit=25):
        q = query.lower()
        return {"dictations": [r for r in self.t["dictations"] if q in r["cleaned_text"].lower()],
                "meetings": [r for r in self.t["meetings"] if q in (r.get("diarized_transcript") or "").lower()]}

    async def list_terms(self): return self.t["custom_dictionary"]
    async def upsert_term(self, row):
        old = self._find("custom_dictionary", row["term"], "term")
        if old:
            old.update(row); return old
        return self._new("custom_dictionary", row)
    async def update_term(self, id, patch): ...
    async def delete_term(self, id): ...
    async def list_templates(self): return self.t["mom_templates"]
    async def get_template(self, slug): return self._find("mom_templates", slug, "slug")
    async def upsert_template(self, row): self.t["mom_templates"].append(row); return row
    async def delete_template(self, slug): ...
    async def list_profiles(self): return self.t["app_profiles"]
    async def add_profile(self, row): return self._new("app_profiles", row)
    async def delete_profile(self, id): ...
    files: dict = {}
    async def save_recording(self, path, data, mime): self.files[path] = data; return path
    async def recording_upload_url(self, path): return f"https://storage.test/upload/{path}?token=x"
    async def download_recording(self, path):
        if path not in self.files: raise RuntimeError("Object not found")
        return self.files[path]
    async def recording_url(self, path): return "https://example/" + path
    async def delete_recording(self, path): self.files.pop(path, None)
    async def user_email_for_jwt(self, jwt): return None

    # friends: each gets a little database of their own
    def _friends(self): return self.__dict__.setdefault("friends", {})
    def scoped(self, user_id): return self._friends()[user_id]["repo"]
    async def friends_ready(self): return True
    async def member_by_key(self, key_hash, device=None):
        m = next((m for m in self._friends().values() if m["key_hash"] == key_hash), None)
        if m:
            m.update(device or {}, last_seen=datetime.now(timezone.utc).isoformat())
        return m
    async def add_member(self, name, key_hash):
        mine = FakeRepo()
        mine.feedback, mine.name = self.__dict__.setdefault("feedback", []), name
        m = {"id": str(uuid.uuid4()), "name": name, "key_hash": key_hash, "repo": mine, "last_seen": None,
             "platform": None, "app_version": None, "created_at": datetime.now(timezone.utc).isoformat()}
        self._friends()[m["id"]] = m
        return m
    async def update_member(self, id, patch):
        m = self._friends().get(id); m and m.update(patch); return m
    async def delete_member(self, id): self._friends().pop(id, None)
    async def list_members(self):
        return [{k: m[k] for k in ("id", "name", "created_at", "last_seen", "platform", "app_version")} |
                {"has_gemini_key": bool(m.get("gemini_key")), "dictations": len(m["repo"].t["dictations"]),
                 "meetings": len(m["repo"].t["meetings"])} for m in self._friends().values()]
    async def add_feedback(self, message, details=None):
        self.feedback.insert(0, {"id": str(uuid.uuid4()), "message": message, "details": details or {}, "name": self.name,
                                 "created_at": datetime.now(timezone.utc).isoformat()})
    async def list_feedback(self): return self.__dict__.setdefault("feedback", [])
    async def delete_feedback(self, id): self.feedback[:] = [f for f in self.feedback if f["id"] != id]


def _norm(iso):
    return datetime.fromisoformat(iso).astimezone(timezone.utc).isoformat()


class FakeGemini:
    def __init__(self):
        self.usage = UsageCounter()
        self.calls = []

    async def clean_dictation(self, audio, mime, profile, app, window, terms):
        self.calls.append(("dictate", profile, [t["term"] for t in terms]))
        return "Let's meet Thursday at 3 PM with Binge Labs"

    async def transcribe_meeting(self, audio, mime, attendees, owner_name, bookmarks, terms):
        return "[00:00:01] Agam (You): Let's finalise the VAHDAM contract.\n[00:00:05] Divye: Agreed, send it by Friday."

    async def generate_mom(self, title, date_str, duration, template, transcript, bookmarks):
        return {"title": "VAHDAM contract review", "executive_summary": ["Contract to be finalised."],
                "topics": [{"topic": "Contract", "points": ["Final review pending"]}],
                "decisions": ["Send contract by Friday"],
                "action_items": [{"item": "Send VAHDAM contract", "owner": "Agam", "timeline": "Friday"}],
                "follow_up_email": "Subject: Next steps\n\nHi all, ..."}

    async def ask(self, instruction, kind, content):
        return f"Answer about {kind}"

    async def transcribe_part(self, audio, mime, offset, before, you, attendees, owner_name, terms):
        self.calls.append(("part", offset, before, you, attendees))
        from app import prompts
        return prompts.shift_times("[00:02] Agam (You): Part text.", offset)

    # live dictation
    live_script = None  # set by a test: what the fake Live session says back

    live_models = ["gemini-transcribe-live-1", "gemini-3.5-transcribe-live"]

    def live_connect(self, model, vocabulary):
        self.calls.append(("live", model, vocabulary))
        return FakeLiveSession(self.live_script or {"final": "Send the VAHDAM deck by Friday."})

    async def polish_text(self, text, profile, app, window, terms):
        self.calls.append(("polish", profile, text))
        return "main kal aaunga" if "मैं" in text else text + " [polished]"


class FakeLiveSession:
    """Stands in for client.aio.live.connect(): interim text while audio arrives, final after activity_end."""

    def __init__(self, script):
        self.script, self.sent, self.out = script, [], asyncio.Queue()

    async def __aenter__(self):
        await asyncio.sleep(self.script.get("connect", 0))
        if self.script.get("connect_error"):
            raise RuntimeError(self.script["connect_error"])
        return self

    async def __aexit__(self, *exc):
        await asyncio.sleep(self.script.get("goodbye", 0))
        return False

    async def send_realtime_input(self, audio=None, activity_start=None, activity_end=None, **kw):
        from google.genai import types
        if audio is not None:
            self.sent.append(audio.data)
            msg = types.LiveServerMessage(server_content=types.LiveServerContent(
                interim_input_transcription=types.Transcription(text="send the vahdam")))
            await self.out.put(msg)
        if activity_end is not None and not self.script.get("never_answer"):
            async def later():
                await asyncio.sleep(self.script.get("delay", 0.05))
                for early in self.script.get("cumulative", []):   # each final repeats everything so far
                    await self.out.put(types.LiveServerMessage(server_content=types.LiveServerContent(
                        input_transcription=types.Transcription(text=early))))
                await self.out.put(types.LiveServerMessage(server_content=types.LiveServerContent(
                    input_transcription=types.Transcription(text=self.script["final"]))))
                if self.script.get("turn_complete", True):
                    await self.out.put(types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True)))
            asyncio.create_task(later())

    async def receive(self):
        while True:
            msg = await self.out.get()
            yield msg
            if msg.server_content and msg.server_content.turn_complete:
                return


@pytest.fixture
def client():
    s = Settings(app_access_token=TOKEN, instinct_access_token=INSTINCT, owner_name="Agam",
                 timezone="Asia/Kolkata", frontend_dist="/nonexistent", _env_file=None)
    from app import config
    config.get_settings.cache_clear()
    import os
    os.environ.update(APP_ACCESS_TOKEN=TOKEN, INSTINCT_ACCESS_TOKEN=INSTINCT)
    repo, gem = FakeRepo(), FakeGemini()
    app = create_app(repo=repo, gemini=gem, settings=s)
    with TestClient(app) as c:
        c.repo, c.gem = repo, gem
        yield c


H = {"Authorization": f"Bearer {TOKEN}"}
AUDIO = ("clip.webm", b"\x1a\x45\xdf\xa3" + b"\0" * 5000, "audio/webm")


def test_auth_required(client):
    assert client.get("/api/activity").status_code == 401
    assert client.get("/api/activity", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/instinct-feed").status_code == 401
    assert client.get("/api/health").status_code == 200


def test_dictation_flow(client):
    client.post("/api/dictionary", headers=H, json={"term": "Binge Labs", "category": "client",
                                                     "phonetic_hints": "binge labs, bin jelabs"})
    r = client.post("/api/dictate", headers=H, files={"audio": AUDIO},
                    data={"app_name": "WhatsApp", "window_title": "Chat with Divye", "duration": "3.2"})
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Let's meet Thursday at 3 PM with Binge Labs", "profile": "messaging"}
    assert client.gem.calls[-1] == ("dictate", "messaging", ["Binge Labs"])
    act = client.get("/api/activity", headers=H).json()
    assert act["stats"]["dictations"] == 1 and act["stats"]["dictated_words"] == 9
    assert "WhatsApp" in act["dictations_by_app"]


def test_meeting_flow_and_feed(client):
    r = client.post("/api/meetings", headers=H, files={"audio": AUDIO},
                    data={"title": "", "attendees": "Divye, Aditya", "duration": "1800",
                          "bookmarks": '[{"t": 65, "note": "pricing"}]'})
    assert r.status_code == 200, r.text
    mid = r.json()["id"]
    m = client.get(f"/api/meetings/{mid}", headers=H).json()
    assert m["status"] == "completed", m
    assert m["title"] == "VAHDAM contract review"
    assert "| Send VAHDAM contract | Agam | Friday |" in m["mom_markdown"]
    assert m["attendees"] == ["Divye", "Aditya"]

    # toggle action item done
    items = m["action_items"]; items[0]["done"] = True
    client.patch(f"/api/meetings/{mid}", headers=H, json={"action_items": items})

    html = client.get(f"/instinct-feed?token={INSTINCT}")
    assert html.status_code == 200 and "<table>" in html.text and "<script" not in html.text
    md = client.get("/instinct-feed?format=md", headers={"Authorization": f"Bearer {INSTINCT}"}).text
    assert "## Meetings" in md and "Divye: Agreed" in md and "completed today: 1" in md

    assert m["audio_path"] is None and not client.repo.files  # audio deleted after processing
    ans = client.post("/api/ask", headers=H, json={"kind": "meeting", "id": mid, "instruction": "objections?"})
    assert ans.json()["answer"].startswith("Answer about meeting")


def test_feed_escapes_html(client):
    client.repo._new("dictations", {"cleaned_text": "<script>alert(1)</script> hello", "app_context": "Slack"})
    html = client.get(f"/instinct-feed?token={INSTINCT}").text
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_mcp_tools(client):
    from fastmcp import Client

    client.post("/api/dictate", headers=H, files={"audio": AUDIO}, data={"app_name": "Outlook"})

    async def run():
        async with Client(mcp_server.mcp) as c:
            names = {t.name for t in await c.list_tools()}
            assert names == {"get_daily_summary_data", "search_transcripts", "get_meeting_transcript",
                             "add_dictionary_term"}
            res = await c.call_tool("get_daily_summary_data", {})
            assert res.data["stats"]["dictations"] == 1
            res = await c.call_tool("add_dictionary_term", {"term": "VAHDAM", "category": "client"})
            assert res.data["ok"]
            res = await c.call_tool("search_transcripts", {"query": "thursday"})
            assert len(res.data["dictations"]) == 1

    asyncio.run(run())
    assert any(t["term"] == "VAHDAM" for t in client.repo.t["custom_dictionary"])


def test_mcp_http_requires_token(client):
    r = client.post("/instinct/mcp", json={})
    assert r.status_code == 401
    r = client.post("/instinct/mcp", headers={"Authorization": f"Bearer {INSTINCT}",
                                              "Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}}})
    assert r.status_code == 200, r.text


def test_browser_upload_flow_and_retry(client):
    r = client.post("/api/meetings/start", headers=H, json={
        "title": "Sync", "attendees": "Divye", "duration": 600, "bookmarks": [{"t": 5}],
        "keep_audio": True, "mime": "audio/webm;codecs=opus"})
    assert r.status_code == 200, r.text
    mid, url = r.json()["meeting"]["id"], r.json()["upload_url"]
    assert url.startswith("https://storage.test/upload/") and ".keep.webm" in url
    assert r.json()["meeting"]["status"] == "uploading"

    # processing before the upload landed → failed, but retryable once the file exists
    m = client.post(f"/api/meetings/{mid}/process", headers=H).json()
    assert m["status"] == "failed" and "Could not read" in m["error"]
    client.repo.files[f"{mid}.keep.webm"] = b"audio" * 1000          # browser PUT arrives
    assert client.get(f"/api/meetings/{mid}", headers=H).json()["can_retry"]
    assert client.post(f"/api/meetings/{mid}/retry", headers=H).status_code == 200
    m = client.get(f"/api/meetings/{mid}", headers=H).json()
    assert m["status"] == "completed" and m["has_recording"]                # kept on request
    assert f"{mid}.keep.webm" in client.repo.files


def test_device_config_requires_owner(client):
    assert client.get("/api/device-config").status_code == 401
    assert client.get("/api/device-config", headers={"Authorization": f"Bearer {INSTINCT}"}).status_code == 401
    cfg = client.get("/api/device-config", headers=H).json()
    assert cfg["app_access_token"] == TOKEN and "supabase_service_role_key" in cfg


def test_desktop_hooks():
    from app.config import Settings
    from app.main import create_app

    class Desk:
        def __init__(self): self.s = {"hotkey": "ctrl"}; self.opened = []
        def get_settings(self): return self.s
        def update_settings(self, b): self.s.update(b); return self.s
        def open_external(self, url): self.opened.append(url)
        def show_window(self): self.opened.append("show")

    d = Desk()
    s = Settings(app_access_token=TOKEN, frontend_dist="/nonexistent", _env_file=None)
    app = create_app(repo=FakeRepo(), gemini=FakeGemini(), settings=s, desktop=d)
    with TestClient(app) as c:
        assert c.put("/api/device/settings", headers=H, json={"hotkey": "fn"}).json()["hotkey"] == "fn"
        c.post("/api/device/open", headers=H, json={"url": "http://x/record"})
        assert d.opened == ["http://x/record"]
        assert c.get("/api/settings/info", headers=H).json()["desktop"] is True


def test_warm_endpoint(client):
    assert client.post("/api/warm", headers=H).json() == {"ok": True}
    assert client.post("/api/warm").status_code == 401


def test_meeting_falls_back_when_model_busy():
    from app.gemini_service import GeminiService
    from google.genai import errors

    g = GeminiService("x", "lite", "big")
    calls = []

    async def fake(model, contents, config, fast=False, attempts=4):
        calls.append(model)
        if model == "big":
            raise errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})
        return type("R", (), {"text": "[00:00:01] A: hi"})()

    g._generate = fake
    out = asyncio.run(g.transcribe_meeting(b"x" * 10, "audio/webm", [], "Agam", [], []))
    assert out == "[00:00:01] A: hi" and calls == ["big", "lite"]


def test_busy_error_is_friendly():
    from app.ratelimit import BUSY_MESSAGE, friendly_error
    from google.genai import errors

    err = errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})
    assert friendly_error(err).startswith(BUSY_MESSAGE)


def test_busy_meeting_schedules_auto_retry(client):
    from google.genai import errors

    from app import main as main_mod

    async def busy(*a, **k):
        raise errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})

    client.gem.transcribe_meeting = busy
    r = client.post("/api/meetings/start", headers=H, json={"title": "Long", "duration": 3300, "mime": "audio/webm"})
    mid = r.json()["meeting"]["id"]
    client.repo.files[r.json()["meeting"]["audio_path"]] = b"audio" * 1000
    m = client.post(f"/api/meetings/{mid}/process", headers=H).json()
    assert m["status"] == "failed" and "by itself in 3 minutes" in m["error"]
    assert main_mod._retry_count[mid] == 1 and main_mod._retry_tasks
    assert client.get(f"/api/meetings/{mid}", headers=H).json()["can_retry"]
    for t in list(main_mod._retry_tasks):
        t.cancel()


def test_interrupted_meeting_resumes_and_reports_stalled(client):
    from app import main as main_mod

    r = client.post("/api/meetings/start", headers=H, json={"title": "Cut off", "duration": 3300, "mime": "audio/webm"})
    mid = r.json()["meeting"]["id"]
    old = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - 3600, timezone.utc).isoformat()
    asyncio.run(client.repo.update_meeting(mid, {"status": "processing", "diarized_transcript": "[00:00:01] A: hi",
                                                 "created_at": old}))
    m = client.get(f"/api/meetings/{mid}", headers=H).json()
    assert m["status"] == "processing" and m["stalled"] is True       # nothing is working on it
    asyncio.run(main_mod._resume_interrupted(client.app.state.svc))   # what app start-up does
    m = client.get(f"/api/meetings/{mid}", headers=H).json()
    assert m["status"] == "completed" and not main_mod.pipelines_running()



SPEECH = (b"\x00\x10\x00\xf0" * 800)   # 0.1 s of something loud


def _google_says(client, script):
    client.gem.live_script = script
    client.app.state.live._drop_spare()  # forget the connection made with the previous script


def _live_roundtrip(client, chunks=3, **finish):
    sid = client.post("/api/live/start", headers=H, json={}).json()["id"]
    assert sid
    for _ in range(chunks):
        assert client.post(f"/api/live/{sid}/audio", headers=H, content=SPEECH).json() == {"ok": True}
    return client.post(f"/api/live/{sid}/finish", headers=H,
                       json={"duration": 2.5, "app_name": "WhatsApp", **finish}).json()


def test_live_dictation_returns_text_and_logs_it(client):
    _google_says(client, {"final": "Send the VAHDAM deck by Friday."})
    r = _live_roundtrip(client)
    assert r["live"] and r["text"] == "Send the VAHDAM deck by Friday" and r["profile"] == "messaging"  # chat: no full stop
    assert ("live", "gemini-transcribe-live-1", []) in client.gem.calls
    rows = client.get("/api/dictations/recent", headers=H).json()
    assert len(rows) == 1 and rows[0]["cleaned_text"] == "Send the VAHDAM deck by Friday" and rows[0]["app_context"] == "WhatsApp"


def test_live_tidy_up_only_where_needed(client):
    _google_says(client, {"final": "मैं कल आऊंगा"})
    assert _live_roundtrip(client)["text"] == "main kal aaunga"
    _google_says(client, {"final": "Hi Divye, sharing the deck."})  # short email: no second pass
    r = _live_roundtrip(client, app_name="Mail", profile="formal_email")
    assert r["text"] == "Hi Divye, sharing the deck." and r["profile"] == "formal_email"
    _google_says(client, {"final": "word " * 40})
    assert _live_roundtrip(client, app_name="Mail", profile="formal_email")["text"].endswith("[polished]")


def test_live_failure_uses_the_recording_instead(client):
    _google_says(client, {"connect_error": "network down"})
    r = _live_roundtrip(client)
    assert r["text"] and not r["live"] and r["timing"]["path"] == "upload" and "network down" in r["timing"]["live_problem"]
    assert len(client.get("/api/dictations/recent", headers=H).json()) == 1
    assert client.post("/api/live/nope/finish", headers=H, json={}).json()["fallback"]
    assert client.post("/api/live/nope/audio", headers=H, content=b"x").status_code == 410


def test_live_model_not_offered_switches_to_the_older_one(client):
    _google_says(client, {"connect_error": "1008 model not found"})
    _live_roundtrip(client)
    _google_says(client, {"final": "Hello there."})
    assert _live_roundtrip(client)["live"]
    assert ("live", "gemini-3.5-transcribe-live", []) in client.gem.calls


def test_live_pauses_after_repeated_failures(client):
    _google_says(client, {"connect_error": "503 overloaded"})
    _live_roundtrip(client)
    _live_roundtrip(client)
    # two failures in a row → the app is told to use the normal upload for a while
    r = client.post("/api/live/start", headers=H, json={}).json()
    assert r["id"] is None and "503" in r["reason"]
    client.app.state.live.paused_until = 0
    _google_says(client, {"final": "Back to normal."})
    assert _live_roundtrip(client)["live"]


def _run_live(script, model="gemini-transcribe-live-1", warm=True, seconds=1.0, finish_early=False):
    """Dictate through LiveService with a pretend Google; returns (text, wait after stopping, dictation)."""
    from app.live import LiveService

    async def go():
        scripts = script if isinstance(script, list) else [script]
        opened = []

        def connect(_model, _vocab):
            opened.append(1)
            return FakeLiveSession(scripts[min(len(opened), len(scripts)) - 1])
        sv = LiveService(connect, [model])
        if warm:
            sv.keep_ready([])
            await asyncio.sleep(scripts[0].get("connect", 0) + 0.1)
        d = sv.start()
        for _ in range(int(seconds * 10)):
            d.push(SPEECH)
            await asyncio.sleep(0 if finish_early else 0.02)
        t0 = asyncio.get_running_loop().time()
        text = await d.finish()
        took = asyncio.get_running_loop().time() - t0
        sv.shutdown()
        return text, took, d
    return asyncio.run(go())


def test_live_is_ready_before_you_speak_and_never_waits_for_the_goodbye():
    slow_network = {"final": "Hi", "connect": 0.6, "delay": 0.05, "goodbye": 1.0, "turn_complete": False}
    text, took, d = _run_live(slow_network, finish_early=True)
    assert text == "Hi" and d.preconnected and took < 0.25, took


def test_live_text_that_repeats_itself_is_not_pasted_twice():
    script = {"cumulative": ["Send it", "Send it on Friday"], "final": "Send it on Friday, please."}
    assert _run_live(script)[0] == "Send it on Friday, please."
    # the older model sends pieces, which belong together
    pieces = {"cumulative": ["Send it"], "final": "on Friday."}
    assert _run_live(pieces, model="gemini-3.5-transcribe-live")[0] == "Send it on Friday."


def test_live_stale_connection_is_replaced_without_losing_words():
    class Dead(FakeLiveSession):
        async def send_realtime_input(self, **kw):
            raise RuntimeError("connection lost")
    from app.live import LiveService

    async def go():
        made = []

        def connect(_m, _v):
            made.append(Dead({"final": ""}) if not made else FakeLiveSession({"final": "All words kept."}))
            return made[-1]
        sv = LiveService(connect, ["gemini-transcribe-live-1"])
        sv.keep_ready([])
        await asyncio.sleep(0.1)
        d = sv.start()
        for _ in range(5):
            d.push(SPEECH)
        text = await d.finish()
        sv.shutdown()
        return text, sum(len(x) for x in made[-1].sent)
    text, sent = asyncio.run(go())
    assert text == "All words kept." and sent == 5 * len(SPEECH)


def test_slow_live_answer_is_overtaken_by_the_recording(client):
    from app.services import Services
    old, Services.HEDGE_AFTER = Services.HEDGE_AFTER, 0.2
    try:
        _google_says(client, {"never_answer": True, "final": ""})
        r = _live_roundtrip(client)
        assert r["text"] and r["timing"]["path"] == "upload" and r["timing"]["live_problem"] == "slow"
    finally:
        Services.HEDGE_AFTER = old


def test_silence_trimming():
    from app.live import trim_silence
    quiet = b"\x05\x00" * 16000
    out = trim_silence(quiet + SPEECH * 10 + quiet)
    assert 1.0 <= len(out) / 32000 <= 1.8
    assert trim_silence(SPEECH * 10) == SPEECH * 10


def test_app_name_never_reaches_the_model():
    """Silence used to come back as the name of the app ("Claude", "Safari") because the prompt named it."""
    import inspect

    from app import prompts
    from app.gemini_service import GeminiService
    from google.genai import types

    assert "app" not in inspect.signature(prompts.dictation_system).parameters
    sent = []
    g = GeminiService("x", "lite", "big")

    async def fake(model, contents, config, fast=False, attempts=4):
        sent.append(str(config.system_instruction) + str(contents[1:]))
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(parts=[types.Part(text=" [No speech]. ")]))])
    g._generate = fake
    out = asyncio.run(g.clean_dictation(b"x", "audio/wav", "technical", "Claude", "My chat - Safari", []))
    assert out == "" and "Claude" not in sent[0] and "Safari" not in sent[0]
    assert prompts.without_marker("No speech today, please.") == "No speech today, please."


def test_barely_any_sound_and_no_words_is_nothing(client):
    from app.services import Services
    old, Services.HEDGE_AFTER = Services.HEDGE_AFTER, 0.1
    try:
        class Deaf(FakeLiveSession):   # connected, but no words come back
            async def send_realtime_input(self, **kw): ...
        client.app.state.live._drop_spare()
        client.app.state.live.connect = lambda *_: Deaf({})
        r = _live_roundtrip(client, speech=0.12)
        assert r["text"] == "" and client.get("/api/dictations/recent", headers=H).json() == []
        r = _live_roundtrip(client, speech=1.4)      # clearly talking: the recording is sent as a backup
        assert r["text"] and r["timing"]["path"] == "upload"
    finally:
        Services.HEDGE_AFTER = old


def test_meeting_transcribed_in_parts(client):
    r = client.post("/api/meetings/part", headers=H, files={"audio": ("part.mp3", b"x" * 100, "audio/mp3")},
                    data={"offset": 3725, "before": "[00:00:01] Divye: Hi", "you": "0:03–0:09", "attendees": "Divye, Aditya"})
    assert r.json()["text"] == "[01:02:07] Agam (You): Part text."
    assert client.gem.calls[-1] == ("part", 3725.0, "[00:00:01] Divye: Hi", "0:03–0:09", ["Divye", "Aditya"])
    r = client.post("/api/meetings/transcript", headers=H, json={"transcript": "[00:00:01] Divye: Send it by Friday.", "duration": 61.4})
    m = client.get(f"/api/meetings/{r.json()['id']}", headers=H).json()
    assert m["status"] == "completed" and m["title"] == "VAHDAM contract review" and m["duration_seconds"] == 61
    assert client.post("/api/meetings/transcript", headers=H, json={"transcript": " "}).status_code == 400


def test_part_prompt_keeps_speakers_together():
    from app import prompts
    p = prompts.part_prompt(["Divye"], "Agam", "[00:00:01] Agam (You): Hi\n[00:00:04] Speaker 2: Hello", "0:03–0:09", [])
    assert "Speakers so far: Agam (You), Speaker 2" in p and "0:03–0:09" in p
    assert prompts.shift_times("[00:05] A: x\n[00:01:10] B: [inaudible] at [10:30]", 60) == "[00:01:05] A: x\n[00:02:10] B: [inaudible] at [10:30]"


def test_live_connects_under_v1beta():
    """The library's default address (v1) refuses live connections with 404."""
    from app.gemini_service import GeminiService
    assert GeminiService("x", "a", "b").live_client._api_client._http_options.api_version == "v1beta"


def test_live_state_is_visible(client):
    import time as _t
    _google_says(client, {"connect_error": "API key not valid"})
    client.app.state.live.connect = client.gem.live_connect
    _live_roundtrip(client)
    assert "API key not valid" in client.app.state.live.state()["problem"]
    _google_says(client, {"final": "Hi"})
    for _ in range(40):
        client.get("/api/health")
        if client.app.state.live.state()["ready"]:
            break
        _live_roundtrip(client)
        _t.sleep(0.2)
    st = client.app.state.live.state()
    assert st["ready"] and st["problem"] == ""


def test_full_stop_only_after_sentences():
    from app.services import without_extra_stop as f
    for said, want in (("Invoice.", "Invoice"), ("Binge Labs.", "Binge Labs"), ("Please send the invoice today.", "Please send the invoice today."),
                       ("3 p.m.", "3 p.m."), ("Wait...", "Wait..."), (".", "."), ("", ""), ("Really?", "Really?"),
                       ("Yes. Send the invoice today.", "Yes. Send the invoice today."), ("- One\n- Two.", "- One\n- Two.")):
        for profile in ("general", "formal_email", "technical"):
            assert f(said, profile) == want, said
    assert f("I will send the invoice today.", "messaging") == "I will send the invoice today"
