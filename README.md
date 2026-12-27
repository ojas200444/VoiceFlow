# VoiceFlow

**Wispr Flow-style dictation + Granola-style meeting notes, on free tiers, readable by Instinct.**

**Website:** https://voiceflow-tawny.vercel.app · **Download the app:** [latest release](https://github.com/ojas200444/VoiceFlow/releases/latest)

You get two things that stay in sync, because both use the same Supabase database:

| | What it is |
| --- | --- |
| **VoiceFlow app** (Mac + Windows) | A normal app: window with your dashboard, menu-bar/tray icon, a shortcut key that dictates into any app, the floating pill, starts at login. No Terminal, no config files. |
| **VoiceFlow website** (on Vercel) | The same dashboard in any browser, the bot-free meeting recorder, and the `/instinct-feed` page + MCP server for Instinct. |

```
 Mac app ─┐                        ┌─ Website (Vercel) ─ Instinct
          ├── same Supabase DB ────┤
 PC app ──┘   (dictations, meetings, dictionary, templates, styles)
```

The app runs its own copy of the backend, so dictation never waits for the website to wake up.

---

## Setup (one time, ≈20 minutes)

### 1. Supabase (already done if you used the earlier version)
1. Create a free project at [supabase.com](https://supabase.com).
2. **SQL Editor → New query**: paste all of [`supabase/schema.sql`](supabase/schema.sql) and click **Run**. It's safe to run again.
3. **Project Settings → API**: copy the **Project URL** (ending in `.supabase.co`), the **service_role** key and the **anon** key.

### 2. Gemini key
Create a free key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).

### 3. Put the code on GitHub
Create a **private** repository (e.g. `voiceflow`) on your GitHub account and push this folder to it.
Every push to `main` then automatically:
- builds the **Mac app** (`VoiceFlow-mac.dmg`) and **Windows installer** (`VoiceFlow-Setup.exe`) and puts them on the repo's **Releases** page (about 10 minutes);
- updates the **website** on Vercel (step 4).

On a private repo, Mac builds use GitHub's free monthly minutes faster than Windows ones (about 25 Mac builds a month are free).

### 4. Deploy the website on Vercel
1. Sign in at [vercel.com](https://vercel.com) with the same GitHub account → **Add New → Project** → import the repo. Leave the settings as detected.
2. Under **Environment Variables**, add the same values as `backend/.env.example`:

   | Name | Value |
   | --- | --- |
   | `GEMINI_API_KEY` | your Gemini key |
   | `DICTATION_MODEL` / `MEETING_MODEL` | `gemini-3.5-flash-lite` / `gemini-3.8-flash` |
   | `SUPABASE_URL` | `https://xxxx.supabase.co` (nothing after `.co`) |
   | `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_ANON_KEY` | from Supabase |
   | `OWNER_EMAIL`, `OWNER_NAME` | you |
   | `APP_ACCESS_TOKEN`, `INSTINCT_ACCESS_TOKEN` | the same long random keys you use now |
   | `TIMEZONE` | `Asia/Kolkata` |
   | `PUBLIC_BASE_URL` | your Vercel address, e.g. `https://voiceflow-ojas.vercel.app` |
   | `DOWNLOAD_URL` | `https://github.com/<you>/voiceflow/releases/latest` |
3. Click **Deploy**. Open the address and sign in with your access key.
4. For email sign-in links, add the Vercel address in Supabase → **Authentication → URL Configuration**.

### 5. Install the app on each computer
From the repo's **Releases → Latest**:
- **Mac:** download `VoiceFlow-mac.dmg`, open it, drag **VoiceFlow** into **Applications**, then open it.
  The first time, macOS says it can't verify the app (it isn't signed with a paid Apple developer account): go to **System Settings → Privacy & Security**, scroll down, and click **Open Anyway**.
- **Windows:** run `VoiceFlow-Setup.exe`. If SmartScreen warns, click **More info → Run anyway**.

When it opens, paste your **invite link**, or choose “Use a web address and access key instead”. That's the whole setup.
Then allow what it asks for: **Microphone**, and on Mac **Accessibility** + **Input Monitoring** for **VoiceFlow** (System Settings → Privacy & Security). Quit and reopen VoiceFlow after granting them.

**Using it:** tap **Control** (Mac) / **Right Ctrl** (Windows), speak, tap again and the text is pasted where your cursor is. Esc cancels.
Change the key, tap/hold, the pill, sounds and open-at-login in the app under **Settings → This computer**.

**Updates are automatic.** Every push to `main` publishes a new version plus `latest.json`. Installed apps check it shortly after starting and every 4 hours, download the new version in the background, verify its checksum, and install it when you're not using VoiceFlow (at the next start, or after the window has been hidden for 2 minutes with no dictation). It reopens by itself in a few seconds. Settings → This computer shows the version and has **Check now** / **Restart now**.

To keep macOS permissions across updates, add the two signing secrets `MACOS_CERT_P12` and `MACOS_CERT_PASSWORD` to the repo (Settings → Secrets and variables → Actions). Without them, builds use a throwaway signature and macOS asks for Accessibility / Input Monitoring again after each update.

### Let friends try it
Everyone gets their own private notes, on the same website and app.

1. In VoiceFlow (app or website) open **Friends**. The first time, it asks you to run [`supabase/friends.sql`](supabase/friends.sql) once in Supabase.
2. Type a name, **Create invite**, send the link.
3. The link takes your friend through the rest: a free Google key of their own, the download, and connecting the app.

What a friend can reach: only their own rows. Their app has no database keys; it saves and reads through the website (`/api/repo`), which limits every query to the person behind the invite key (`backend/app/db.py`, tested against a real Postgres in `backend/tests/test_database.py`). Invite keys are stored as hashes and friends' Google keys encrypted. You see how much each friend uses it and the feedback they send, never their notes in the app, but as the owner of the database you could technically open them.

### 6. Connect Instinct
Website → **Settings → Instinct connection** shows both links, ready to copy:

- **Browser feed:** `https://YOUR-SITE/instinct-feed?token=…&date=YYYY-MM-DD`: a plain server-rendered page (no JavaScript), readable in one load. Add `&format=md` for Markdown or `&format=json` for data.
- **MCP server:** `https://YOUR-SITE/instinct/mcp` (streamable HTTP, stateless), header `Authorization: Bearer <INSTINCT_ACCESS_TOKEN>`.
  Tools: `get_daily_summary_data`, `search_transcripts`, `get_meeting_transcript`, `add_dictionary_term`.

Example end-of-day prompt: *"Open my VoiceFlow feed for today and write my Daily Work Report: meetings with decisions, open action items, and what I worked on, using my dictations."*

### Recording meetings
**In the app (Mac and Windows):** when a call starts in Teams, Zoom, WhatsApp, FaceTime, Slack or a browser tab, a **Take notes** card appears where the dictation pill sits. Click it and VoiceFlow records you and the others; hanging up finishes the recording and writes the minutes. You can also start from the menu-bar icon or **Record meeting**. The app sees that a call started because another app is using the microphone and playing sound; it doesn't listen before you click. On a Mac this needs macOS 14.4+ and the "System Audio Recording Only" permission (Settings → *Hear the other people on a call* → **Check**). **Option + M** or **Fn + M** (Alt + M on Windows) starts and stops recording from anywhere; change it in Settings. The call is transcribed in parts while it's going on (each part of about 4 minutes is one request to the light Gemini model), so when it ends only the minutes are left to write. If a part fails, the whole recording is sent instead. Recordings are written to disk as the call goes on, so a crash or lost connection doesn't lose them. Tell people when you record them.

**On the website:** record in Chrome, Edge, Brave or Arc. The recording uploads straight to your Supabase storage and the minutes are written on the server, so you can close the tab after stopping. If something fails, the meeting page has **Try again**, and the audio is kept until it succeeds.

---

## Hosting notes
- **Vercel (free):** the first request after a quiet spell takes a few seconds. Each request may run up to 5 minutes, which is enough to transcribe roughly an hour of audio. Recordings never pass through Vercel (its upload limit is 4.5 MB); they go directly to Supabase Storage.
- **Supabase (free):** projects pause after a week with no activity; daily use keeps it awake.
- You can still run the backend yourself (`uvicorn app.main:app`, or `docker compose up -d`) and pair the app to that address instead.

## What's different from the SRS, and why

- **Model IDs are configurable, not hard-coded.** The 2.5 models in the SRS are closed to new users. Defaults are `gemini-3.5-flash-lite` (dictation) and `gemini-3.8-flash` (meetings), Google's current recommendations. Change them in `.env` when Google releases newer ones.
- **Check your actual free-tier limits.** Google no longer lists free limits in its docs; you see them in AI Studio → Usage & limits, and they may be lower than the "250–1,500 RPD" in the SRS. The app paces requests (`DICTATION_RPM`, `MEETING_RPM`) and retries on 429. If the light model's daily quota runs out, it falls back to the bigger model. Settings shows how many requests you've made today. Each dictation is 1 request and each meeting is 2.
- **Privacy:** on the free tier, Google **may use your prompts and audio to improve its products**. That includes client meeting audio. If that's a problem for client calls, enable billing on the Gemini key; the paid tier doesn't do this.
- **Audio never touches Supabase by default.** It goes straight to Gemini and is then dropped. Only text is stored. "Keep the audio file" is an opt-in per meeting. If processing fails, the server keeps the audio temporarily so **Try again** works.
- **The feed is rendered on the server** rather than as a React page, so an agent browser doesn't need to run JavaScript.
- **Meetings are processed on the server.** You can close the tab after stopping. Recordings are also backed up in the browser every 5 s, so a crashed tab can be recovered.
- **Speed:** the app keeps a connection to Gemini's live transcription model open and streams your voice while you talk, so most of the wait is Google finishing the text. Settings → *Dictation speed* shows the real time for your last dictations and why any of them were slow. A 45-minute meeting takes roughly 1–3 minutes.
- **Default shortcut is a tap of Control (Mac) / Right Ctrl (Windows)**, not `Option+Space` / `Alt+Space`. Those combos type a special space on Mac and open the window menu on Windows. Change it in the app's Settings.
- Two extra tables: `mom_templates` and `app_profiles` (style rules), both editable in the dashboard. The `dictations` table also has a search index, so `search_transcripts` covers dictations too.

## Development

```bash
cd backend && pytest -q                 # API, feed, MCP tests (in-memory DB, fake Gemini)
python -m tests.demo_server             # dashboard with sample data → http://localhost:8000 (key: demo)
cd frontend && npm run dev              # dashboard on :5173, proxied to the backend on :8000
python desktop_app/voiceflow_app.py     # run the desktop app from source
cd desktop_daemon && python test_hotkey.py
```

```
index.py, vercel.json, pyproject.toml   website on Vercel (backend + dashboard as one function)
backend/app/
  main.py            REST API, /instinct-feed, MCP, device pairing, serves the dashboard
  services.py        dictation + meeting pipeline, daily digest
  gemini_service.py  Gemini calls, File API, quota fallback
  prompts.py         every prompt + MOM schema + Markdown rendering
  ratelimit.py, mcp_server.py, feed.py, db.py, auth.py, config.py
frontend/src/        dashboard (React): Today, Dictate, Record, Meeting, Dictionary, Templates, Settings
desktop_app/         the app: voiceflow_app.py (window, tray, built-in backend, pairing),
                     voiceflow.spec (packaging), installer.iss (Windows), assets/ (icons)
desktop_daemon/      hotkey engine (listener.py) + floating pill (overlay.py), also usable stand-alone
.github/workflows/   automatic Mac + Windows builds → Releases
supabase/schema.sql
```
