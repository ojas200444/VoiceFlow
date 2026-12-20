"""Gemini calls: dictation cleanup, meeting transcription, MOM synthesis, ad-hoc questions."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile

from google import genai
from google.genai import types

from . import prompts
from .ratelimit import RateLimiter, UsageCounter, is_daily_quota_error, with_retry

log = logging.getLogger("voiceflow.gemini")

INLINE_LIMIT = 15 * 1024 * 1024  # bigger files go through the File API


class GeminiService:
    def __init__(self, api_key: str, dictation_model: str, meeting_model: str,
                 dictation_rpm: int = 10, meeting_rpm: int = 5):
        self.client = genai.Client(api_key=api_key)
        self.dictation_model = dictation_model
        self.meeting_model = meeting_model
        self.limiters = {dictation_model: RateLimiter(dictation_rpm), meeting_model: RateLimiter(meeting_rpm)}
        self.usage = UsageCounter()
        self._no_thinking_ok: dict[str, bool] = {}

    # ------------------------------------------------------------------ plumbing
    async def _generate(self, model: str, contents, config: types.GenerateContentConfig,
                        fast: bool = False) -> types.GenerateContentResponse:
        """Rate-limited, retried generate_content. `fast` turns thinking off when the model allows it."""
        limiter = self.limiters.setdefault(model, RateLimiter(5))

        async def call(cfg: types.GenerateContentConfig):
            await limiter.acquire()
            self.usage.hit(model)
            return await self.client.aio.models.generate_content(model=model, contents=contents, config=cfg)

        if fast and self._no_thinking_ok.get(model, True):
            fast_cfg = config.model_copy(update={"thinking_config": types.ThinkingConfig(thinking_budget=0)})
            try:
                resp = await with_retry(lambda: call(fast_cfg))
                self._no_thinking_ok[model] = True
                return resp
            except Exception as err:  # some models refuse thinking_budget=0 → remember and fall back
                if getattr(err, "code", None) != 400:
                    raise
                log.info("Model %s rejected thinking_budget=0; using default thinking", model)
                self._no_thinking_ok[model] = False
        return await with_retry(lambda: call(config))

    # ----------------------------------------------------------------- dictation
    async def clean_dictation(self, audio: bytes, mime: str, profile: str, app: str | None,
                              window: str | None, terms: list[dict]) -> str:
        cfg = types.GenerateContentConfig(
            system_instruction=prompts.dictation_system(profile, app, window, terms),
            temperature=0.1,
        )
        contents = [types.Part.from_bytes(data=audio, mime_type=mime), "Dictation audio above. Output the final text."]
        try:
            resp = await self._generate(self.dictation_model, contents, cfg, fast=True)
        except Exception as err:
            # Daily quota used up on the light model → try the bigger one once.
            if is_daily_quota_error(err) and self.meeting_model != self.dictation_model:
                resp = await self._generate(self.meeting_model, contents, cfg, fast=True)
            else:
                raise
        text = (resp.text or "").strip()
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
            resp = await self._generate(self.meeting_model, [part, prompt], cfg, fast=True)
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
        resp = await self._generate(self.meeting_model, prompt, cfg)
        return json.loads(resp.text or "{}")

    # ---------------------------------------------------------------- ad-hoc ask
    async def ask(self, instruction: str, kind: str, content: str) -> str:
        cfg = types.GenerateContentConfig(temperature=0.3)
        resp = await self._generate(self.meeting_model, prompts.ask_prompt(instruction, kind, content), cfg)
        return (resp.text or "").strip()
