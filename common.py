"""Shared configuration, error types, OpenAI client factory and small helpers.

Heavy third-party SDKs (``openai``) are imported lazily so that the app can start,
serve the UI and report a clear configuration error even when no API key is set.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import unicodedata
from collections import deque

log = logging.getLogger("pillguard")

# --------------------------------------------------------------------------- models
VISION_MODEL = os.getenv("PILLGUARD_VISION_MODEL", "gpt-4o")
CHAT_MODEL = os.getenv("PILLGUARD_CHAT_MODEL", "gpt-4o-mini")
STT_MODEL = os.getenv("PILLGUARD_STT_MODEL", "whisper-1")

# --------------------------------------------------------------------------- schedule slots
SLOTS = ("morning", "noon", "afternoon", "evening")

_SLOT_ALIASES = {
    # Vietnamese (with and without diacritics)
    "sáng": "morning", "sang": "morning",
    "trưa": "noon", "trua": "noon",
    "chiều": "afternoon", "chieu": "afternoon",
    "tối": "evening", "toi": "evening", "đêm": "evening", "dem": "evening",
    # English
    "morning": "morning", "am": "morning",
    "noon": "noon", "midday": "noon", "lunch": "noon",
    "afternoon": "afternoon",
    "evening": "evening", "night": "evening", "bedtime": "evening",
}

_NULL_WORDS = {"none", "null", "n/a", "na", "nil", "-", "--"}


def clean_text(value, limit: int = 200, drop_null: bool = True) -> str:
    """Return a trimmed, NFC-normalized string cut to ``limit`` characters.

    With ``drop_null`` (default) placeholders such as "None" or "N/A" become an empty string;
    pass ``drop_null=False`` for free text typed by the user.
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value)).strip()
    if drop_null and text.lower() in _NULL_WORDS:
        return ""
    return text[:limit]


def normalize_slots(value) -> list[str]:
    """Map free text (Vietnamese or English) or a list to canonical slot keys.

    >>> normalize_slots("Sáng, tối")
    ['morning', 'evening']
    >>> normalize_slots("None")
    []
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        text = " ".join(str(v) for v in value)
    else:
        text = str(value)
    tokens = re.findall(r"[^\W\d_]+", unicodedata.normalize("NFC", text).lower())
    found = {_SLOT_ALIASES[t] for t in tokens if t in _SLOT_ALIASES}
    return [slot for slot in SLOTS if slot in found]


# --------------------------------------------------------------------------- errors
class PillGuardError(Exception):
    """Base class for errors that are safe to show to the user."""

    status_code = 500


class BadRequest(PillGuardError):
    status_code = 400


class ConfigError(PillGuardError):
    status_code = 503


class AIServiceError(PillGuardError):
    status_code = 502


# --------------------------------------------------------------------------- OpenAI client
_client = None
_client_lock = threading.Lock()


def get_client():
    """Return a shared OpenAI client, creating it on first use."""
    global _client
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ConfigError("The server has no OPENAI_API_KEY configured.")
    with _client_lock:
        if _client is None:
            from openai import OpenAI  # lazy import

            _client = OpenAI(api_key=api_key, timeout=60.0, max_retries=2)
        return _client


def openai_configured() -> bool:
    return bool(os.getenv("OPENAI_API_KEY"))


# --------------------------------------------------------------------------- rate limiting
class RateLimiter:
    """Tiny in-memory sliding-window limiter (per process, keyed by client address)."""

    def __init__(self, limit: int, window_seconds: float = 60.0):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)``."""
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry = int(self.window - (now - hits[0])) + 1
                return False, max(retry, 1)
            hits.append(now)
            if len(self._hits) > 5000:  # opportunistic cleanup of idle keys
                for k in [k for k, d in self._hits.items() if not d or now - d[-1] >= self.window]:
                    self._hits.pop(k, None)
            return True, 0
