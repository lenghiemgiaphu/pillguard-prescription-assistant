import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("OPENAI_API_KEY", "test-key-not-real")
os.environ.setdefault("RATE_LIMIT_PER_MIN", "1000")

import common  # noqa: E402
import app as app_module  # noqa: E402


class FakeOpenAI:
    """Minimal stand-in for the OpenAI SDK client used by the app."""

    def __init__(self):
        self.chat_replies = []          # queue of strings or exceptions
        self.transcript = "xin chào"
        self.calls = []                 # recorded kwargs of chat.completions.create
        self.transcription_calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._chat))
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._transcribe))

    def queue(self, payload):
        self.chat_replies.append(json.dumps(payload) if isinstance(payload, (dict, list)) else payload)

    def _chat(self, **kwargs):
        self.calls.append(kwargs)
        if not self.chat_replies:
            raise AssertionError("FakeOpenAI: no reply queued")
        reply = self.chat_replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])

    def _transcribe(self, **kwargs):
        name = getattr(kwargs["file"], "name", "")
        self.transcription_calls.append(name)
        return SimpleNamespace(text=self.transcript)


@pytest.fixture
def fake(monkeypatch):
    client = FakeOpenAI()
    monkeypatch.setattr(common, "get_client", lambda: client)
    monkeypatch.setattr("worker.text_to_speech", lambda text, voice="": b"MP3DATA")
    return client


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = False  # exercise the real error handlers
    return app_module.app.test_client()
