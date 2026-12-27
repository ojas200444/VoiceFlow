"""Friends really can't see each other's (or the owner's) notes: run against a real Postgres + PostgREST.

Skipped unless VF_TEST_DB points at a PostgREST whose database has the *old* tables; VF_TEST_PSQL is the
psql command for the same database, VF_TEST_JWT the service-role token.
"""
from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from app.db import REMOTE_METHODS, Repo

URL = os.environ.get("VF_TEST_DB")
pytestmark = pytest.mark.skipif(not URL, reason="no test database")
SQL = Path(__file__).resolve().parents[2] / "supabase"
DAY = ("2000-01-01", "2100-01-01")


class Storage:
    def __init__(self): self.files, self.log = {}, []
    def from_(self, _bucket): return self
    async def upload(self, path, data, _opts): self.files[path] = data
    async def download(self, path): return self.files[path]
    async def create_signed_upload_url(self, path): return {"signed_url": path}
    async def create_signed_url(self, path, _s): return {"signedURL": path}
    async def remove(self, paths): [self.files.pop(p, None) for p in paths]


class Client:
    def __init__(self):
        from postgrest import AsyncPostgrestClient
        self.pg = AsyncPostgrestClient(URL, headers={"Authorization": f"Bearer {os.environ['VF_TEST_JWT']}"})
        self.table, self.storage = self.pg.from_, Storage()


def sql(file):
    subprocess.run([*shlex.split(os.environ["VF_TEST_PSQL"]), "-f", str(SQL / file)], check=True, capture_output=True)


async def use_everything(r: Repo, word: str) -> dict:
    d = await r.insert_dictation({"cleaned_text": f"{word} dictated banana", "app_context": word})
    m = await r.insert_meeting({"title": f"{word} meeting", "status": "completed", "mom_markdown": "banana",
                                "action_items": [{"item": word, "done": False}]})
    await r.update_meeting(m["id"], {"audio_path": f"{m['id']}.keep.webm"})
    await r.save_recording(f"{m['id']}.keep.webm", word.encode(), "audio/webm")
    await r.upsert_term({"term": "VAHDAM", "notes": word})
    t = await r.upsert_term({"term": "VAHDAM", "notes": word + " again"})
    await r.upsert_template({"slug": "standard_mom", "name": word, "instructions": word})
    p = await r.add_profile({"match": word, "profile": "general"})
    return {"d": d["id"], "m": m["id"], "t": t["id"], "p": p["id"], "path": f"{m['id']}.keep.webm"}


async def everything_seen(r: Repo) -> str:
    out = [await r.list_dictations(*DAY), await r.recent_dictations(), await r.list_meetings(*DAY, full=True),
           await r.list_meetings(*DAY), await r.open_action_items(DAY[0]), await r.search("banana", DAY[0]), await r.list_terms(),
           await r.list_templates(), await r.get_template("standard_mom"), await r.list_profiles()]
    return repr(out)


def test_friends_are_separate():
    async def run():
        owner = Repo(Client())
        # today's database, before friends.sql: the owner notices nothing
        assert not await owner.friends_ready() and await owner.member_by_key("x") is None
        await use_everything(owner, "before")
        assert "before dictated" in await everything_seen(owner)
        await owner.update_meeting((await owner.list_meetings(*DAY))[0]["id"], {"title": "renamed"})

        sql("friends.sql")
        sql("friends.sql")      # safe to run twice
        sql("schema.sql")
        for _ in range(50):
            if await owner.friends_ready():
                break
            await asyncio.sleep(0.1)
        assert owner._state["single_until"] > 0
        owner._state["single_until"] = 0          # (a minute later)
        assert "before dictated" in await everything_seen(owner), "the owner's own notes are still there"

        a, b = await owner.add_member("Asha", "hash-a"), await owner.add_member("Bala", "hash-b")
        assert (await owner.member_by_key("hash-a", {"platform": "windows"}))["name"] == "Asha"
        assert await owner.member_by_key("nobody") is None
        people = {"owner": owner, "asha": owner.scoped(a["id"]), "bala": owner.scoped(b["id"])}
        assert len(await people["asha"].list_templates()) == 4 and len(await people["asha"].list_profiles()) == 16
        ids = {who: await use_everything(r, who) for who, r in people.items()}
        for who, r in people.items():
            seen = await everything_seen(r)
            for other in people:
                assert (f"{other} dictated" in seen) == (other == who), (who, other)
                assert (f"{other} meeting" in seen) == (other == who), (who, other)
                assert (f"{other} again" in seen) == (other == who), (who, other)
            assert len([t for t in await r.list_terms() if t["term"] == "VAHDAM"]) == 1
            assert (await r.get_template("standard_mom"))["name"] == who

        # someone else's ids are of no use
        for who, r in people.items():
            for other, i in ids.items():
                if other == who:
                    continue
                assert await r.get_dictation(i["d"]) is None and await r.get_meeting(i["m"]) is None
                assert await r.update_dictation(i["d"], {"cleaned_text": "stolen"}) is None
                assert await r.update_meeting(i["m"], {"title": "stolen"}) is None
                assert await r.update_term(i["t"], {"notes": "stolen"}) is None
                await r.delete_dictation(i["d"])
                await r.delete_meeting(i["m"])
                await r.delete_term(i["t"])
                await r.delete_profile(i["p"])
                if who != "owner":
                    for f in (r.recording_url, r.recording_upload_url, r.download_recording, r.delete_recording):
                        with pytest.raises(PermissionError):
                            await f(i["path"])
        for who, r in people.items():
            assert (await r.get_meeting(ids[who]["m"]))["title"] == f"{who} meeting"
            assert (await r.get_dictation(ids[who]["d"]))["cleaned_text"] == f"{who} dictated banana"
            assert await r.download_recording(ids[who]["path"]) == who.encode()

        asha = people["asha"]
        # …nor is claiming to be someone else, or pointing your own meeting at their recording
        x = await asha.insert_dictation({"cleaned_text": "sneaky", "user_id": b["id"], "id": ids["bala"]["d"]})
        assert "sneaky" not in await everything_seen(people["bala"]) and await asha.get_dictation(x["id"])
        await asha.update_dictation(x["id"], {"cleaned_text": "sneaky", "user_id": None})
        assert "sneaky" not in await everything_seen(owner)
        await asha.update_meeting(ids["asha"]["m"], {"audio_path": ids["bala"]["path"]})
        with pytest.raises(PermissionError):
            await asha.download_recording((await asha.get_meeting(ids["asha"]["m"]))["audio_path"])
        for bad in ("../x.webm", "", ids["bala"]["path"] + "?a", f"{ids['asha']['m']}.webm/../{ids['bala']['path']}"):
            with pytest.raises(PermissionError):
                await asha.recording_url(bad)
        await asha.update_meeting(ids["asha"]["m"], {"audio_path": ids["asha"]["path"]})

        await asha.add_feedback("love it", {"version": "1"})
        await people["bala"].add_feedback("too slow")
        assert [(f["name"], f["message"]) for f in await owner.list_feedback()] == [("Bala", "too slow"), ("Asha", "love it")]
        got = {m["name"]: m for m in await owner.list_members()}
        assert got["Asha"]["dictations"] == 2 and got["Bala"]["meetings"] == 1 and got["Asha"]["platform"] == "windows"
        assert "gemini_key" not in got["Asha"] and "key_hash" not in got["Asha"]

        await owner.delete_member(a["id"])
        assert "asha" not in await everything_seen(asha) and ids["asha"]["path"] not in owner.c.storage.files
        assert ids["bala"]["path"] in owner.c.storage.files
        assert "bala dictated" in await everything_seen(people["bala"]) and "owner dictated" in await everything_seen(owner)

        for name in REMOTE_METHODS:
            assert callable(getattr(Repo, name))
        assert not {m for m in REMOTE_METHODS if "member" in m or m in ("list_feedback", "delete_feedback", "scoped", "connect")}

    asyncio.run(run())
