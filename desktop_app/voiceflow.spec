# PyInstaller recipe for the VoiceFlow desktop app (run on the target OS):
#   pyinstaller desktop_app/voiceflow.spec --noconfirm
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "desktop_daemon"), str(ROOT / "desktop_app")]
IS_MAC, IS_WIN = sys.platform == "darwin", sys.platform == "win32"
_v = {}
exec((ROOT / "desktop_app" / "version.py").read_text(), _v)
VERSION = _v["VERSION"].split("-")[0]

datas = [
    (str(ROOT / "frontend" / "dist"), "web"),
    (str(ROOT / "desktop_app" / "assets" / "icon.png"), "desktop_app/assets"),
]
for pkg in ("fastmcp", "mcp", "certifi", "google.genai", "tzdata"):
    datas += collect_data_files(pkg)

hidden = ["listener", "overlay", "speech", "calls", "notes", "soundfile", "updater", "version"]
for pkg in ("app", "uvicorn", "fastmcp", "mcp", "webview", "pystray", "supabase", "postgrest", "storage3",
            "supabase_auth", "realtime", "google.genai", "markdown_it", "websockets", "tzdata"):
    hidden += collect_submodules(pkg, filter=lambda n: ".cli" not in n and ".tests" not in n, on_error="ignore")
hidden += (["pynput.keyboard._darwin", "pynput.mouse._darwin", "ApplicationServices", "Quartz", "AppKit"] if IS_MAC
           else ["pynput.keyboard._win32", "pynput.mouse._win32", "psutil", "pyaudiowpatch", "comtypes", "comtypes.stream", "pycaw.pycaw"])

a = Analysis(
    [str(ROOT / "desktop_app" / "voiceflow_app.py")],
    pathex=[str(ROOT / "backend"), str(ROOT / "desktop_daemon"), str(ROOT / "desktop_app")],
    datas=datas,
    # built by: swiftc desktop_app/mac/SystemAudio.swift (see .github/workflows/desktop.yml)
    binaries=[(str(ROOT / "desktop_app" / "mac" / "vf-sysaudio"), ".")] if IS_MAC else [],
    hiddenimports=hidden,
    excludes=["pytest", "matplotlib", "IPython"] + (["tkinter"] if IS_MAC else []),
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="VoiceFlow",
    console=False,
    icon=str(ROOT / "desktop_app" / "assets" / ("icon.ico" if IS_WIN else "icon.icns" if IS_MAC else "icon.png")),
)
coll = COLLECT(exe, a.binaries, a.datas, name="VoiceFlow")

if IS_MAC:
    app = BUNDLE(
        coll,
        name="VoiceFlow.app",
        icon=str(ROOT / "desktop_app" / "assets" / "icon.icns"),
        bundle_identifier="app.voiceflow.desktop",
        version=VERSION,
        info_plist={
            "CFBundleName": "VoiceFlow",
            "CFBundleDisplayName": "VoiceFlow",
            "CFBundleShortVersionString": VERSION,
            "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.productivity",
            "NSAudioCaptureUsageDescription": "VoiceFlow records the other people on a call only while it takes notes for you.",
            "NSMicrophoneUsageDescription": "VoiceFlow listens to your microphone only while you dictate or record a meeting.",
        },
    )
