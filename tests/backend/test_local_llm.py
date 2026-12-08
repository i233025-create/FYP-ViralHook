"""
test_local_llm.py — LLM client behaviour without a real LLM (requests is faked).
"""

import json

import pytest

import pipeline.local_llm as llm


class FakeResponse:
    """Stands in for an HTTP response."""

    def __init__(self, status, payload=None, text="", headers=None):
        self.status_code = status
        self.ok = status < 400
        self._payload = payload
        self.text = text or json.dumps(payload or {})
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            raise llm.requests.HTTPError(str(self.status_code))


def _groq_ok(content):
    """A successful Groq answer."""
    return FakeResponse(200, {"choices": [{"message": {"content": content}}]})


@pytest.fixture
def groq_env(monkeypatch):
    """Use Groq with a fake key."""
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)


@pytest.mark.parametrize("text,expected", [
    ("Please try again in 2.01s. Need more", 2.01),
    ("Please try again in 750ms.", 0.75),
    ("no hint here", None),
])
def test_seconds_in(text, expected):
    """Seconds in."""
    assert llm._seconds_in(text) == expected


def test_groq_retries_on_rate_limit(monkeypatch, groq_env):
    """Groq retries on rate limit."""
    responses = iter([FakeResponse(429, text="Rate limit. Please try again in 750ms."),
                      _groq_ok('{"ok": true}')])
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: next(responses))
    assert llm.chat_json("Return JSON") == {"ok": True}


def test_groq_error_body_is_reported(monkeypatch, groq_env):
    """Groq error body is reported."""
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: FakeResponse(
        400, text='{"error": {"code": "json_validate_failed"}}'))
    with pytest.raises(llm.LocalLLMError, match="json_validate_failed"):
        llm.chat_json("Return JSON")


def test_gpt_oss_gets_low_reasoning_effort(monkeypatch, groq_env):
    """Gpt oss gets low reasoning effort."""
    sent = {}

    def capture(url, headers=None, json=None, timeout=None):
        sent.update(json)
        return _groq_ok('{"ok": 1}')
    monkeypatch.setattr(llm.requests, "post", capture)
    llm.chat_json("Return JSON", model="openai/gpt-oss-20b")
    assert sent["reasoning_effort"] == "low"


def test_groq_without_key_fails_clearly(monkeypatch):
    """Groq without key fails clearly."""
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(llm.LocalLLMError, match="GROQ_API_KEY"):
        llm.chat_json("x")


def test_ollama_non_object_json_rejected(monkeypatch):
    """Ollama non object JSON rejected."""
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: FakeResponse(
        200, {"message": {"content": "[1, 2]"}}))
    with pytest.raises(llm.LocalLLMError, match="non-object"):
        llm.chat_json("x")


def test_thinking_models_answer_without_thinking(monkeypatch):
    """Thinking models answer without thinking."""
    import pipeline.local_llm as llm
    sent = {}

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": '{"ok": 1}'}}

    def fake_post(url, json=None, timeout=None):
        sent.update(json)
        return Resp()
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setattr(llm.requests, "post", fake_post)
    llm.chat_json("x", model="qwen3:14b")
    assert sent["think"] is False
    sent.clear()
    llm.chat_json("x", model="qwen2.5:14b")
    assert "think" not in sent


def test_release_gpu_unloads_every_loaded_model(monkeypatch):
    """Release gpu unloads every loaded model."""
    import pipeline.local_llm as llm

    posted = []

    class Resp:
        def json(self):
            return {"models": [{"name": "qwen2.5:14b"}, {"name": "qwen2.5:3b"}]}

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setattr(llm.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(llm.requests, "post", lambda url, json=None, **k: posted.append(json))
    llm.release_gpu()
    assert [p["model"] for p in posted] == ["qwen2.5:14b", "qwen2.5:3b"]
    assert all(p["keep_alive"] == 0 for p in posted)
