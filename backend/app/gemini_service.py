"""Gemini calls: dictation cleanup, meeting transcription, MOM synthesis, ad-hoc questions."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time

import httpx
from google import genai
from google.genai import types

from . import prompts
from .ratelimit import RateLimiter, UsageCounter, is_daily_quota_error, is_overloaded, with_retry

log = logging.getLogger("voiceflow.gemini")

INLINE_LIMIT = 15 * 1024 * 1024  # bigger files go through the File API


class GeminiService:
    def __init__(self, api_key: str, dictation_model: str, meeting_model: str,
                 dictation_rpm: int = 10, meeting_rpm: int = 5, fallback_models: list[str] | None = None,
                 live_models: list[str] | None = None):
        # Keep the connection to Google open between dictations (httpx drops idle connections after
        # 5 s by default, so every dictation paid for a fresh DNS + TLS handshake).
        http = httpx.AsyncClient(
            timeout=httpx.Timeout(600, connect=15),
            limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=600),
        )
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(httpx_async_client=http))
        self._last_warm = 0.0
        self.dictation_model = dictation_model
        self.meeting_model = meeting_model
        self.live_models = live_models or ["gemini-transcribe-live-1", "gemini-3.5-transcribe-live"]
        # Tried in order when the meeting model is overloaded or out of quota.
        self.meeting_models = [meeting_model] + [
            m for m in (fallback_models if fallback_models is not None else [dictation_model]) if m != meeting_model]
        self.limiters = {dictation_model: RateLimiter(dictation_rpm), meeting_model: RateLimiter(meeting_rpm)}
        self.usage = UsageCounter()
        self._fast_mode: dict[str, int] = {}  # model → index into _fast_configs that the model accepted

    # ------------------------------------------------------------------ plumbing
    async def _generate_meeting(self, contents, config: types.GenerateContentConfig,
                                fast: bool = False) -> types.GenerateContentResponse:
        """Meeting calls: patient retries, then the backup model(s) if Google is overloaded."""
        for i, model in enumerate(self.meeting_models):
            try:
                return await self._generate(model, contents, config, fast=fast, attempts=5)
            except Exception as err:
                last = i == len(self.meeting_models) - 1
                if last or not (is_overloaded(err) or is_daily_quota_error(err)):
                    raise
                log.warning("%s unavailable (%s); trying %s", model, getattr(err, "code", err),
                            self.meeting_models[i + 1])
        raise RuntimeError("unreachable")

    async def _generate(self, model: str, contents, config: types.GenerateContentConfig,
                        fast: bool = False, attempts: int = 4) -> types.GenerateContentResponse:
        """Rate-limited, retried generate_content. `fast` turns thinking off when the model allows it."""
        limiter = self.limiters.setdefault(model, RateLimiter(5))

        async def call(cfg: types.GenerateContentConfig):
            await limiter.acquire()
            self.usage.hit(model)
            return await self.client.aio.models.generate_content(model=model, contents=contents, config=cfg)

        if fast:
            options = self._fast_configs(model)
            start = self._fast_mode.get(model, 0)
            for i in range(start, len(options)):
                try:
                    cfg_i = config.model_copy(update={"thinking_config": options[i]})
                    resp = await with_retry(lambda c=cfg_i: call(c), attempts=attempts)
                    self._fast_mode[model] = i
                    return resp
                except Exception as err:  # model refuses this thinking setting → try the next one
                    if getattr(err, "code", None) != 400:
                        raise
                    log.info("Model %s rejected %s; trying the next option", model, options[i])
            self._fast_mode[model] = len(options)
        return await with_retry(lambda: call(config), attempts=attempts)

    @staticmethod
    def _fast_configs(model: str) -> list[types.ThinkingConfig]:
        """Least-thinking settings to try, best first. Gemini 3+ uses thinking levels; 2.x uses budgets."""
        opts = [types.ThinkingConfig(thinking_budget=0)]
        if not model.startswith("gemini-2"):
            opts.insert(0, types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL))
        return opts

    async def warm(self) -> None:
        """Open the connection to Google ahead of time (called when you start dictating)."""
        if time.monotonic() - self._last_warm < 20:
            return
        self._last_warm = time.monotonic()
        try:
            await self.client.aio.models.get(model=self.dictation_model)
        except Exception as err:  # noqa: BLE001 — warming is best-effort
            log.debug("warm-up failed: %s", err)

    # ------------------------------------------------------------ live dictation
    def live_connect(self, model: str, vocabulary: list[str]):
        """Async context manager: one Live API session for streaming dictation."""
        from .live import live_config
        return self.client.aio.live.connect(model=model, config=live_config(vocabulary))

    async def polish_text(self, text: str, profile: str, app: str | None, window: str | None,
                          terms: list[dict]) -> str:
        """Quick text-only pass (style, Roman script for Hinglish, dictionary spellings)."""
        cfg = types.GenerateContentConfig(
            system_instruction=prompts.polish_system(profile, app, window, terms),
            temperature=0.2, max_output_tokens=4096,
        )
        t0 = time.monotonic()
        # one try only: waiting out a busy server would take longer than the tidy-up is worth
        resp = await self._generate(self.dictation_model, text, cfg, fast=True, attempts=1)
        log.info("Polish: %.2fs", time.monotonic() - t0)
        return (resp.text or "").strip() or text

    # ----------------------------------------------------------------- dictation
    async def clean_dictation(self, audio: bytes, mime: str, profile: str, app: str | None,
                              window: str | None, terms: list[dict]) -> str:
        cfg = types.GenerateContentConfig(
            system_instruction=prompts.dictation_system(profile, app, window, terms),
            temperature=0.1,
        )
        contents = [types.Part.from_bytes(data=audio, mime_type=mime), "Dictation audio above. Output the final text."]
        t0 = time.monotonic()
        try:
            resp = await self._generate(self.dictation_model, contents, cfg, fast=True)
        except Exception as err:
            # Daily quota used up on the light model → try the bigger one once.
            if is_daily_quota_error(err) and self.meeting_model != self.dictation_model:
                resp = await self._generate(self.meeting_model, contents, cfg, fast=True)
            else:
                raise
        text = (resp.text or "").strip()
        log.info("Gemini dictation: %.2fs for %d KB audio", time.monotonic() - t0, len(audio) // 1024)
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1].strip()
        return text

    # ------------------------------------------------------------------ meetings
    async def _audio_part(self, audio: bytes, mime: str):
        """Small files go inline; large ones via the File API. Returns (part, uploaded_file_name)."""
        if len(audio) <= INLINE_LIMIT:
            return types.Part.from_bytes(data=audio, mime_type=mime), None
        suffix = ".webm" if "webm" in mime else ".ogg" if "ogg" in mime else ".wav" if "wav" in mime else ".mp3"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
            f.write(audio)
            path = f.name
        try:
            uploaded = await self.client.aio.files.upload(file=path, config=types.UploadFileConfig(mime_type=mime))
        finally:
            os.unlink(path)
        for _ in range(60):  # wait until Gemini has processed the file
            state = str(getattr(uploaded, "state", "") or "")
            if "PROCESSING" not in state:
                break
            await asyncio.sleep(2)
            uploaded = await self.client.aio.files.get(name=uploaded.name)
        if "FAILED" in str(getattr(uploaded, "state", "")):
            raise RuntimeError("Gemini could not process the audio file")
        return uploaded, uploaded.name

    async def transcribe_meeting(self, audio: bytes, mime: str, attendees: list[str], owner_name: str,
                                 bookmarks: list[dict], terms: list[dict]) -> str:
        part, file_name = await self._audio_part(audio, mime)
        try:
            cfg = types.GenerateContentConfig(temperature=0.1, max_output_tokens=65536)
            prompt = prompts.transcript_prompt(attendees, owner_name, bookmarks, terms)
            resp = await self._generate_meeting([part, prompt], cfg, fast=True)
            return (resp.text or "").strip()
        finally:
            if file_name:
                try:
                    await self.client.aio.files.delete(name=file_name)
                except Exception:  # noqa: BLE001
                    log.warning("Could not delete Gemini file %s", file_name)

    async def generate_mom(self, title: str, date_str: str, duration: str, template: dict,
                           transcript: str, bookmarks: list[dict]) -> dict:
        cfg = types.GenerateContentConfig(
            temperature=0.2,
            response_mime_type="application/json",
            response_json_schema=prompts.MOM_SCHEMA,
        )
        prompt = prompts.mom_prompt(title, date_str, duration, template, transcript, bookmarks)
        resp = await self._generate_meeting(prompt, cfg)
        return json.loads(resp.text or "{}")

    # ---------------------------------------------------------------- ad-hoc ask
    async def ask(self, instruction: str, kind: str, content: str) -> str:
        cfg = types.GenerateContentConfig(temperature=0.3)
        resp = await self._generate(self.meeting_model, prompts.ask_prompt(instruction, kind, content), cfg)
        return (resp.text or "").strip()
