"""Friends: invite links, what they may and may not reach, and a friend's computer working through the website."""
from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

import app.main as main
from app import auth
from app.config import Settings
from app.main import create_app
from tests.test_app import AUDIO, INSTINCT, TOKEN, FakeGemini, FakeRepo, H

GOOGLE_KEY = "AIzaSyFriendsOwnGoogleKey0123456789"
SECRETS = {"supabase_url": "https://abcdefgh.supabase.co", "supabase_service_role_key": "SERVICE-ROLE-SECRET",
           "gemini_api_key": "OWNERS-GOOGLE-KEY", "app_access_token": TOKEN, "instinct_access_token": INSTINCT}


@pytest.fixture(autouse=True)
def google(monkeypatch):
    made = []

    class Gem(FakeGemini):
        def __init__(self, key, *a):
            super().__init__()
            self.key = key
            made.append(key)

    async def key_problem(key, model):
        return "" if key == GOOGLE_KEY else "Google doesn't accept that key."
    monkeypatch.setattr(main, "GeminiService", Gem)
    monkeypatch.setattr(main, "key_problem", key_problem)
    auth.forget_members()
    return made


def website(**kw):
    s = Settings(owner_name="Ojas", frontend_dist="/nonexistent", public_base_url="https://vf.example", _env_file=None, **SECRETS, **kw)
    repo = FakeRepo()
    return create_app(repo=repo, gemini=FakeGemini(), settings=s), repo


@pytest.fixture
def site():
    app, repo = website()
    with TestClient(app) as c:
        c.repo = repo
        yield c


def invite(c, name="Vansh"):
    r = c.post("/api/friends", headers=H, json={"name": name})
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    assert link.startswith("https://vf.example/join#vf_")
    return r.json()["id"], {"Authorization": "Bearer " + link.split("#")[1]}


def test_friend_sees_only_their_own(site):
    site.post("/api/dictate", headers=H, files={"audio": AUDIO}, data={"app_name": "WhatsApp"})
    _, v = invite(site)
    me = site.get("/api/me", headers=v).json()
    assert me["role"] == "friend" and me["name"] == "Vansh" and me["host"] == "Ojas" and not me["has_gemini_key"]
    assert me["download"]["windows"].endswith("/releases/latest/download/VoiceFlow-Setup.exe")
    assert site.get("/api/activity", headers=v).json()["stats"]["dictations"] == 0
    assert site.get("/api/dictations/recent", headers=v).json() == []

    # without their own Google key they can't use the owner's
    r = site.post("/api/dictate", headers=v, files={"audio": AUDIO}, data={"app_name": "Slack"})
    assert r.status_code == 502 and "Google" in r.json()["detail"]
    assert site.put("/api/me/gemini-key", headers=v, json={"key": "nonsense-but-long-enough-key"}).status_code == 400
    assert site.put("/api/me/gemini-key", headers=v, json={"key": GOOGLE_KEY}).json() == {"ok": True}
    stored = next(iter(site.repo.friends.values()))["gemini_key"]
    assert GOOGLE_KEY not in stored
    assert site.post("/api/dictate", headers=v, files={"audio": AUDIO}, data={"app_name": "Slack"}).status_code == 200
    assert site.get("/api/activity", headers=v).json()["stats"]["dictations"] == 1
    assert site.get("/api/activity", headers=H).json()["stats"]["dictations"] == 1   # still just the owner's own


def test_friend_gets_none_of_the_owners_secrets(site):
    _, v = invite(site)
    site.put("/api/me/gemini-key", headers=v, json={"key": GOOGLE_KEY})
    paths = {r.path for r in site.app.routes if getattr(r, "methods", None) and "GET" in r.methods and "{" not in r.path}
    assert "/api/device-config" in paths and "/api/settings/info" in paths
    for p in sorted(paths - {"/api/docs", "/api/openapi.json", "/api/docs/oauth2-redirect"}):
        text = site.get(p, headers=v, params={"q": "xx"}).text
        for name, secret in SECRETS.items():
            assert name == "supabase_url" or secret not in text, (p, name)
    cfg = site.get("/api/device-config", headers=v).json()
    assert cfg["friend"] and cfg["gemini_api_key"] == GOOGLE_KEY and "supabase_url" not in cfg


def test_owner_only_places(site):
    fid, v = invite(site)
    for method, path in (("GET", "/api/friends"), ("POST", "/api/friends"), ("POST", f"/api/friends/{fid}/link"),
                         ("DELETE", f"/api/friends/{fid}"), ("DELETE", "/api/feedback/x"), ("GET", "/api/diagnostics"),
                         ("GET", "/instinct-feed")):
        r = site.request(method, path, headers=v, json={"name": "x"} if method == "POST" else None)
        assert r.status_code == 403, (path, r.status_code)
    assert site.post("/instinct/mcp", headers=v, json={}).status_code == 401
    assert site.post("/api/live/start", headers=v).json()["id"] is None   # that connection is on the owner's key
    for bad in ("add_member", "list_members", "scoped", "member_by_key", "list_feedback", "_run", "c", "__class__"):
        assert site.post(f"/api/repo/{bad}", headers=v, json={}).status_code == 404
    assert site.post("/api/repo/list_terms", headers=H, json={}).status_code == 403
    assert site.post("/api/repo/get_meeting", headers=v, json={"args": []}).status_code == 400
    for h in ({}, {"Authorization": "Bearer vf_made-up"}, {"Authorization": f"Bearer {INSTINCT}"}):
        assert site.post("/api/repo/list_terms", headers=h, json={}).status_code == 401
        assert site.get("/api/friends", headers=h).status_code == 401


def test_new_link_and_removal(site):
    fid, old = invite(site)
    assert site.get("/api/activity", headers=old).status_code == 200
    link = site.post(f"/api/friends/{fid}/link", headers=H).json()["link"]
    new = {"Authorization": "Bearer " + link.split("#")[1]}
    assert site.get("/api/activity", headers=old).status_code == 401
    assert site.get("/api/activity", headers=new).status_code == 200
    site.delete(f"/api/friends/{fid}", headers=H)
    assert site.get("/api/activity", headers=new).status_code == 401


def test_friends_computer_works_through_the_website(google):
    """The real thing: a website on one side, the friend's desktop app (with no database keys) on the other."""
    web, repo = website()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(web, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    try:
        import httpx
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as w:
            link = w.post("/api/friends", headers=H, json={"name": "Vansh"}).json()["link"]
            key = link.split("#")[1]
            mine = {"Authorization": f"Bearer {key}"}

            class Desk:
                saved = None
                def new_gemini_key(self, k): self.saved = k
                def report(self): return {"version": "1.2.18", "problems": []}
            desk = Desk()
            s = Settings(app_access_token=key, remote_url=f"http://127.0.0.1:{port}", remote_device="windows/1.2.18", owner_name="Vansh",
                         host_name="Ojas", frontend_dist="/nonexistent", _env_file=None)
            with TestClient(create_app(settings=s, desktop=desk)) as pc:
                me = pc.get("/api/me", headers=mine).json()
                assert me["role"] == "friend" and me["host"] == "Ojas" and not me["has_gemini_key"]
                assert pc.put("/api/me/gemini-key", headers=mine, json={"key": GOOGLE_KEY}).status_code == 200
                assert desk.saved == GOOGLE_KEY and pc.get("/api/me", headers=mine).json()["has_gemini_key"]
                assert w.get("/api/device-config", headers=mine).json()["gemini_api_key"] == GOOGLE_KEY

                # live dictation on their own connection, saved on the website
                sid = pc.post("/api/live/start", headers=mine).json()["id"]
                assert sid
                pc.post(f"/api/live/{sid}/audio", headers=mine, content=b"\1\0" * 16000)
                r = pc.post(f"/api/live/{sid}/finish", headers=mine, json={"app_name": "WhatsApp", "duration": 2}).json()
                assert r["text"].startswith("Send the VAHDAM deck") and r["live"], r
                assert pc.post("/api/dictate", headers=mine, files={"audio": AUDIO}, data={"app_name": "Notepad"}).status_code == 200
                for _ in range(50):
                    if len(w.get("/api/dictations/recent", headers=mine).json()) == 2:
                        break
                    time.sleep(0.05)
                assert pc.get("/api/activity", headers=mine).json() == w.get("/api/activity", headers=mine).json()   # app = website
                assert w.get("/api/activity", headers=H).json()["stats"]["dictations"] == 0

                # a meeting: transcript in, minutes out
                m = pc.post("/api/meetings/transcript", headers=mine, json={"title": "", "transcript": "[00:00:01] Vansh (You): Hi", "duration": 60}).json()
                for _ in range(100):
                    got = pc.get(f"/api/meetings/{m['id']}", headers=mine).json()
                    if got["status"] == "completed":
                        break
                    time.sleep(0.05)
                assert got["title"] == "VAHDAM contract review" and w.get(f"/api/meetings/{m['id']}", headers=H).status_code == 404

                assert pc.post("/api/dictionary", headers=mine, json={"term": "Wire Media"}).status_code == 200
                assert pc.get("/api/friends", headers=mine).status_code == 403
                assert pc.get("/api/settings/info", headers=mine).json()["instinct_configured"] is False
                assert pc.post("/api/feedback", headers=mine, json={"message": "Love it"}).status_code == 200
                page = w.get("/api/friends", headers=H).json()
                assert page["friends"][0] | {"last_seen": 0} == page["friends"][0] | {
                    "last_seen": 0, "name": "Vansh", "platform": "windows", "app_version": "1.2.18", "dictations": 2, "meetings": 1,
                    "has_gemini_key": True}
                assert page["feedback"][0]["message"] == "Love it" and page["feedback"][0]["details"]["version"] == "1.2.18"

                w.delete(f"/api/friends/{page['friends'][0]['id']}", headers=H)
                r = pc.get("/api/activity", headers=mine)
                assert r.status_code == 502 and "invite link" in r.json()["detail"]
        assert "OWNERS-GOOGLE-KEY" not in google
    finally:
        server.should_exit = True


def test_before_the_database_is_ready():
    app, repo = website()

    async def not_yet(): return False
    repo.friends_ready = not_yet
    with TestClient(app) as c:
        r = c.get("/api/friends", headers=H).json()
        assert r == {"ready": False, "sql_editor": "https://supabase.com/dashboard/project/abcdefgh/sql/new"}


def test_sql_files_match():
    from pathlib import Path
    folder = Path(__file__).resolve().parents[2] / "supabase"
    assert (folder / "friends.sql").read_text() in (folder / "schema.sql").read_text()
