"""Free-tier friendly request pacing for the Gemini API.

* A sliding-window limiter keeps us under the per-minute quota (no 429s in the first place).
* `with_retry` retries 429 / 5xx responses with exponential backoff, honouring the
  server's suggested retry delay when it gives one.
* A small in-memory counter tracks requests per model per day (shown in Settings).
"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Awaitable, Callable, TypeVar
from zoneinfo import ZoneInfo

T = TypeVar("T")


class RateLimiter:
    def __init__(self, rpm: int):
        self.rpm = max(1, rpm)
        self.calls: deque[float] = deque()
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self.lock:
            while True:
                now = time.monotonic()
                while self.calls and now - self.calls[0] >= 60:
                    self.calls.popleft()
                if len(self.calls) < self.rpm:
                    self.calls.append(now)
                    return
                await asyncio.sleep(60 - (now - self.calls[0]) + 0.05)


class UsageCounter:
    """Requests per model, reset at midnight Pacific (when Google resets daily quotas)."""

    def __init__(self) -> None:
        self.day = ""
        self.counts: dict[str, int] = defaultdict(int)

    def _roll(self) -> None:
        d = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        if d != self.day:
            self.day, self.counts = d, defaultdict(int)

    def hit(self, model: str) -> None:
        self._roll()
        self.counts[model] += 1

    def snapshot(self) -> dict:
        self._roll()
        return {"quota_day": self.day, "requests": dict(self.counts)}


def _status(err: Exception) -> int | None:
    return getattr(err, "code", None) or getattr(err, "status_code", None)


def _suggested_delay(err: Exception) -> float | None:
    m = re.search(r"retry(?:Delay| in)[\"':\s]*([\d.]+)s", str(err))
    return float(m.group(1)) if m else None


BUSY_MESSAGE = "Google's Gemini servers were too busy to process this."


def is_overloaded(err: Exception) -> bool:
    """Temporary trouble on Google's side (overloaded / unavailable / per-minute limit)."""
    code = _status(err)
    s = str(err)
    return (code in (500, 502, 503, 504) or (code == 429 and not is_daily_quota_error(err))
            or "UNAVAILABLE" in s or "overloaded" in s.lower())


def friendly_error(err: Exception) -> str:
    if is_overloaded(err):
        return BUSY_MESSAGE + " Your recording is saved."
    if is_daily_quota_error(err):
        return "Today's free Gemini limit is used up. Your recording is saved — tap Try again tomorrow."
    return str(err)[:500]


def is_daily_quota_error(err: Exception) -> bool:
    s = str(err).lower()
    return _status(err) == 429 and ("perday" in s or "per day" in s or "requests_per_day" in s)


async def with_retry(fn: Callable[[], Awaitable[T]], attempts: int = 4, base: float = 1.5) -> T:
    for i in range(attempts):
        try:
            return await fn()
        except Exception as err:  # noqa: BLE001
            code = _status(err)
            retryable = code in (429, 500, 502, 503, 504) and not is_daily_quota_error(err)
            if not retryable or i == attempts - 1:
                raise
            delay = _suggested_delay(err) or base * (2 ** i) + random.uniform(0, 0.5)
            await asyncio.sleep(min(delay, 30))
    raise RuntimeError("unreachable")
