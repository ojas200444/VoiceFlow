"""All settings come from environment variables (or backend/.env)."""
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "backend/.env"), extra="ignore")

    # --- Google Gemini -------------------------------------------------------
    gemini_api_key: str = ""
    # Model IDs change often — see ai.google.dev/gemini-api/docs/models for current ones.
    # Pin a specific ID (e.g. gemini-3.5-flash-lite) here if you prefer.
    dictation_model: str = "gemini-3.5-flash-lite"
    meeting_model: str = "gemini-3.8-flash"
    # Backup model(s) for meetings when the main one is overloaded (comma-separated).
    meeting_fallback_models: str = "gemini-3.5-flash-lite"
    # Streaming dictation on the desktop app (text is ready the moment you stop talking).
    live_dictation: bool = True
    live_model: str = "gemini-transcribe-live-1,gemini-3.5-transcribe-live"  # tried in order
    dictation_rpm: int = 10           # stay under your free-tier per-minute quota
    meeting_rpm: int = 5

    # --- Supabase ------------------------------------------------------------
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    supabase_anon_key: str = ""       # only needed for email magic-link sign-in

    # --- Access --------------------------------------------------------------
    owner_email: str = ""             # the only email allowed to sign in
    owner_name: str = "You"           # used to label you in transcripts
    app_access_token: str = ""        # desktop app + passcode sign-in
    instinct_access_token: str = ""   # read access for Instinct (feed + MCP)

    # --- A friend's computer (set by the desktop app) ---------------------------
    remote_url: str = ""              # the website that keeps their notes; no database keys on this computer
    remote_device: str = ""           # e.g. "windows/1.2.18"
    host_name: str = ""               # who invited them

    # --- Misc ----------------------------------------------------------------
    timezone: str = "Asia/Kolkata"
    public_base_url: str = ""         # e.g. https://voiceflow.example.com (shown in Settings)
    download_url: str = "https://github.com/ojas200444/VoiceFlow/releases/latest"  # where to get the desktop app
    cors_origins: str = "http://localhost:5173"
    frontend_dist: str = "../frontend/dist"
    vercel: str = ""                  # set automatically by Vercel ("1")

    @property
    def serverless(self) -> bool:
        """On Vercel, work can't continue after a response is sent, so it is done inline."""
        return bool(self.vercel)

    @field_validator("supabase_url")
    @classmethod
    def _clean_supabase_url(cls, v: str) -> str:
        # Accept the "RESTful endpoint" form too: https://xxx.supabase.co/rest/v1/ → https://xxx.supabase.co
        v = v.strip().rstrip("/")
        for suffix in ("/rest/v1", "/auth/v1", "/storage/v1"):
            if v.endswith(suffix):
                v = v[: -len(suffix)]
        return v

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
