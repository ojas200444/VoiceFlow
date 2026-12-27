"""Automatic updates for the VoiceFlow desktop app.

Every GitHub build publishes `latest.json` next to the installers:
    {"version": "1.2.7", "notes": "...",
     "mac":     {"url": ".../VoiceFlow-mac.zip",   "sha256": "..."},
     "windows": {"url": ".../VoiceFlow-Setup.exe", "sha256": "..."}}

The app checks it shortly after starting and every few hours, downloads a newer
version in the background, verifies its checksum, and installs it when you're
not using VoiceFlow (on the next start, or when the window is hidden and no
dictation is running). Installing takes a few seconds and VoiceFlow reopens.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

log = logging.getLogger("voiceflow.update")

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"
CHECK_EVERY = 4 * 3600
FIRST_CHECK_AFTER = 20


def parse_version(v: str) -> tuple[int, ...]:
    out = []
    for part in v.split("-")[0].split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Updater:
    def __init__(self, current: str, manifest_url: str, folder: Path, ssl_context,
                 on_change: Callable[[], None] = lambda: None):
        self.current = current
        self.url = manifest_url
        self.folder = folder / "updates"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.ssl = ssl_context
        self.on_change = on_change
        self.status = "idle"          # idle | checking | downloading | ready | up_to_date | error | disabled
        self.available: str | None = None
        self.notes = ""
        self.error = ""
        self.last_check = 0.0
        self._lock = threading.Lock()
        if not manifest_url or not getattr(sys, "frozen", False):
            self.status = "disabled"  # running from source: nothing to update

    # ------------------------------------------------------------ public api
    def snapshot(self) -> dict:
        return {"status": self.status, "current": self.current, "available": self.available,
                "notes": self.notes, "error": self.error, "last_check": self.last_check}

    @property
    def ready(self) -> bool:
        return self.status == "ready" and self._pending() is not None

    def start(self) -> None:
        if self.status == "disabled":
            return
        threading.Thread(target=self._loop, daemon=True, name="updater").start()

    def check_now(self) -> None:
        if self.status != "disabled":
            threading.Thread(target=self._check, daemon=True).start()

    def pending_install(self) -> Path | None:
        """A verified, newer download waiting from an earlier run (installed at startup)."""
        p, meta = self._pending(), self._read_meta()
        if p and meta.get("attempts", 0) < 2 and parse_version(meta.get("version", "0")) > parse_version(self.current):
            return p
        return None

    def install(self, quit_app: Callable[[], None], quietly: bool = False) -> bool:
        """Swap in the new version, relaunch, and quit this one. Returns False if it can't.
        `quietly`: nobody asked for it just now, so (on Windows) come back in the tray, without a window."""
        path = self._pending()
        if not path:
            return False
        meta = self._read_meta()  # count attempts so a failing install can't loop forever
        meta["attempts"] = meta.get("attempts", 0) + 1
        (self.folder / "pending.json").write_text(json.dumps(meta))
        try:
            if IS_MAC:
                self._install_mac(path)
            elif IS_WIN:
                self._install_windows(path, quietly)
            else:
                return False
        except Exception as err:  # noqa: BLE001
            log.exception("Update install failed")
            self.status, self.error = "error", f"Couldn't install the update: {err}"
            self.on_change()
            return False
        log.info("Installing update %s — restarting", self.available)
        quit_app()
        return True

    # ------------------------------------------------------------- internals
    def _loop(self) -> None:
        time.sleep(FIRST_CHECK_AFTER)
        while True:
            self._check()
            time.sleep(CHECK_EVERY)

    def _get(self, url: str, timeout: int = 30):
        req = urllib.request.Request(url, headers={"User-Agent": f"VoiceFlow/{self.current}"})
        return urllib.request.urlopen(req, timeout=timeout, context=self.ssl)

    def _check(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        try:
            self.status, self.error = "checking", ""
            self.on_change()
            with self._get(self.url) as r:
                manifest = json.loads(r.read().decode())
            self.last_check = time.time()
            latest = manifest.get("version", "0")
            entry = manifest.get("mac" if IS_MAC else "windows" if IS_WIN else "", {})
            if parse_version(latest) <= parse_version(self.current) or not entry.get("url"):
                self.status, self.available = "up_to_date", None
                return
            self.available, self.notes = latest, manifest.get("notes", "")
            if self._read_meta().get("version") == latest and self._pending():
                self.status = "ready"
                return
            self._download(latest, entry)
        except Exception as err:  # noqa: BLE001
            log.warning("Update check failed: %s", err)
            self.status, self.error = "error", str(err)[:200]
        finally:
            self._lock.release()
            self.on_change()

    def _download(self, version: str, entry: dict) -> None:
        self.status = "downloading"
        self.on_change()
        name = entry["url"].rsplit("/", 1)[-1]
        tmp = self.folder / (name + ".part")
        with self._get(entry["url"], timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        if entry.get("sha256") and sha256_of(tmp) != entry["sha256"].lower():
            tmp.unlink(missing_ok=True)
            raise ValueError("Downloaded update was damaged (checksum mismatch); will retry later")
        final = self.folder / name
        tmp.replace(final)
        (self.folder / "pending.json").write_text(json.dumps({"version": version, "file": name}))
        self.status = "ready"
        log.info("Update %s downloaded and verified", version)

    def _read_meta(self) -> dict:
        try:
            return json.loads((self.folder / "pending.json").read_text())
        except (OSError, ValueError):
            return {}

    def _pending(self) -> Path | None:
        meta = self._read_meta()
        p = self.folder / meta.get("file", "-")
        return p if meta and p.exists() else None

    # mac: unzip the new VoiceFlow.app next to the current one, then a tiny script
    # waits for us to quit, swaps the two folders and reopens VoiceFlow.
    def _install_mac(self, zip_path: Path) -> None:
        exe = Path(sys.executable).resolve()
        bundle = next((p for p in exe.parents if p.suffix == ".app"), None)
        if not bundle:
            raise RuntimeError("not running from an app bundle")
        if str(bundle).startswith("/Volumes/"):
            raise RuntimeError("VoiceFlow is running from the disk image — drag it into Applications first")
        if not os.access(bundle.parent, os.W_OK):
            raise RuntimeError(f"no permission to update {bundle.parent}")
        stage = self.folder / "stage"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir()
        subprocess.run(["/usr/bin/ditto", "-x", "-k", str(zip_path), str(stage)], check=True)
        new_app = next(stage.glob("*.app"))
        script = self.folder / "apply.sh"
        script.write_text(f"""#!/bin/sh
while kill -0 {os.getpid()} 2>/dev/null; do sleep 0.3; done
T="{bundle}"; N="{new_app}"
rm -rf "$T.old"
if mv "$T" "$T.old" && mv "$N" "$T"; then
  rm -rf "$T.old"
  rm -f "{self.folder / 'pending.json'}" "{zip_path}"
else
  [ -d "$T" ] || mv "$T.old" "$T"
fi
xattr -dr com.apple.quarantine "$T" 2>/dev/null
open "$T"
""")
        subprocess.Popen(["/bin/sh", str(script)], start_new_session=True,
                         stdout=open(self.folder / "apply.log", "w"), stderr=subprocess.STDOUT)

    # windows: run the installer silently (same folder, no admin needed), then reopen.
    def _install_windows(self, setup: Path, quietly: bool = False) -> None:
        exe = Path(sys.executable).resolve()
        script = self.folder / "apply.cmd"
        # Windows' own tools by their full names: other programs may put a different "find" in front
        sys32, pid = r"%SystemRoot%\System32", os.getpid()
        lines = [
            "@echo off",
            "chcp 65001 >nul",   # folder names in any language
            ":wait",
            f'{sys32}\\tasklist.exe /FI "PID eq {pid}" /NH | {sys32}\\find.exe "{pid}" >nul',
            f"if not errorlevel 1 ({sys32}\\ping.exe -n 2 127.0.0.1 >nul & goto wait)",
            f'"{setup}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS "/LOG={self.folder / 'install.log'}"',
            f'if not errorlevel 1 del "{self.folder / 'pending.json'}"',
            f'start "" "{exe}"{" --background" if quietly else ""}',
        ]
        script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8", newline="")
        flags = 0x00000200 | 0x08000000  # NEW_PROCESS_GROUP | NO_WINDOW (a hidden console, which its tools need)
        with open(self.folder / "apply.log", "w") as out:
            subprocess.Popen(["cmd", "/c", str(script)], creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
