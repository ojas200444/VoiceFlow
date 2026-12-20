# VoiceFlow desktop helper

Dictate into **any** app — WhatsApp, Outlook, Slack, VS Code, ChatGPT — with one key.

| Do this | What happens |
| --- | --- |
| **Hold** Fn (Mac) / Right Alt (Windows), speak, release | Clean text is pasted where your cursor is |
| **Double-tap** the key | Hands-free: keep talking, tap once more to finish |
| Floating pill (bottom of screen) | Moving bars = listening · spinner = writing · red = something went wrong |
| Tray / menu-bar icon | Grey = ready · Red = listening · Orange = writing |

Your writing style adapts to the app you're in (chatty in WhatsApp, formal in Outlook, exact in VS Code). Change the rules in the dashboard → Settings.

## Setup (5 minutes)

1. Install Python 3.11+ (Mac: `brew install python`, Windows: python.org — tick "Add to PATH").
2. Open `config.yaml` and set:
   - `backend_url` — where your VoiceFlow backend runs
   - `access_token` — your `APP_ACCESS_TOKEN` from `backend/.env`
3. Start it:
   - **Mac:** double-click `start_mac.command` (first time: right-click → Open).
   - **Windows:** double-click `start_windows.bat`.

### macOS permissions (one time)
When asked, allow — or add manually in **System Settings → Privacy & Security** — for **Terminal** (or whichever app launches Python):
- **Microphone** — to hear you
- **Accessibility** and **Input Monitoring** — to see the hotkey and paste
- *(optional)* **Screen Recording** — lets it read window titles (e.g. which site is open in Chrome) for better style matching

Restart the helper after granting permissions.

**Using Fn:** go to System Settings → Keyboard and set **"Press 🌐 key to"** to **Do Nothing**. Otherwise macOS opens the emoji picker or its own dictation when you press Fn.

### Start automatically at login
- **Mac:** System Settings → General → Login Items → **+** → choose `start_mac.command`.
- **Windows:** press `Win + R`, type `shell:startup`, and put a shortcut to `start_windows.bat` in that folder.

## Tips & troubleshooting
- Fn + another key (Fn+arrow, Fn+F-keys) still works normally; the helper ignores those combos. Same for Right Option accents if you switch to `alt_r`.
- Windows keyboards handle Fn inside the keyboard itself, so Windows can't see it. That's why Windows uses Right Alt.
- Don't want the floating pill? Set `overlay: false`.
- Prefer another key? Set `hotkey_mac` / `hotkey_windows`, e.g. `f13`, `ctrl_r` or `ctrl+shift+space`.
- Logs and any failed recordings are in `~/.voiceflow/` (tray menu → *Open log folder*).
- Clipboard restore keeps plain text. If you had an image on the clipboard, it's replaced by the dictated text.
- The first word gets cut off? Set `keep_mic_open: true`.
