"""
local_llm.py — Minimal JSON-mode LLM client (local Ollama by default)
======================================================================
Talks to the LLM over plain HTTP with `requests`, so no extra LangChain
packages are needed. Used by the Research Agent (queries, cluster labels)
and the Scripting Agent (script writing, hook judging).

Providers (LLM_PROVIDER in .env):
  ollama (default) — local model, no API, no key.
      Install https://ollama.com, then:  ollama pull qwen2.5:3b
  groq             — optional cloud fallback if the supervisor allows it.
      Needs GROQ_API_KEY. Uses Groq's OpenAI-compatible endpoint.

Config (.env, all optional):
  LLM_PROVIDER = ollama | groq
  OLLAMA_HOST  = http://localhost:11434
  OLLAMA_MODEL = qwen2.5:3b
  GROQ_MODEL   = openai/gpt-oss-20b

Callers may pass `model=` to override the provider default for one task
(e.g. a bigger model for scripting). It must be a model of that provider.

If the LLM is unreachable or returns unusable output, chat_json() raises
LocalLLMError and callers fall back or report the error.
"""

from __future__ import annotations

import json
import os
import re
import time

import requests

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
REQUEST_TIMEOUT = 600  # seconds — a full script on a CPU-only laptop can take minutes
GROQ_RATE_LIMIT_RETRIES = 3   # 429 retries, waiting as long as Groq asks


THINKING_MODELS = {"qwen3", "deepseek-r1"}


class LocalLLMError(RuntimeError):
    """Raised when the LLM is unreachable or returns unusable output."""


def _messages(prompt: str, system: str) -> list[dict]:
    """The chat messages for a prompt and optional system text."""
    messages = [{"role": "system", "content": system}] if system else []
    messages.append({"role": "user", "content": prompt})
    return messages


def _thinks(model: str) -> bool:
    """Ollama models with a thinking mode that JSON calls switch off."""
    return model.split(":")[0].lower() in THINKING_MODELS


def _ollama(prompt: str, system: str, temperature: float, max_tokens: int, model: str | None,
            num_ctx: int | None = None) -> str:
    """Ask the local Ollama server."""
    host = os.getenv("OLLAMA_HOST", DEFAULT_HOST).rstrip("/")
    model = model or os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)
    response = requests.post(
        f"{host}/api/chat",
        json={
            "model": model,
            "messages": _messages(prompt, system),
            "format": "json",
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens,
                        **({"num_ctx": num_ctx} if num_ctx else {})},
            # Thinking models (qwen3) would spend the token budget reasoning
            # before the JSON; these calls want the answer only.
            **({"think": False} if _thinks(model) else {}),
        },
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()["message"]["content"]


def _seconds_in(text: str) -> float | None:
    """Parse 'try again in 2.01s' / '750ms' from a Groq rate-limit message."""
    match = re.search(r"try again in ([\d.]+)(ms|s)", text)
    if not match:
        return None
    value = float(match.group(1))
    return value / 1000 if match.group(2) == "ms" else value


def _groq(prompt: str, system: str, temperature: float, max_tokens: int, model: str | None,
          num_ctx: int | None = None) -> str:   # num_ctx: Ollama only
    """Ask the Groq cloud API (only with LLM_PROVIDER=groq)."""
    api_key = os.getenv("GROQ_API_KEY", "")
    if not api_key:
        raise LocalLLMError("LLM_PROVIDER=groq but GROQ_API_KEY is not set")
    model = model or os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)
    body = {
        "model": model,
        "messages": _messages(prompt, system),
        "response_format": {"type": "json_object"},
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if "gpt-oss" in model:
        # Reasoning models otherwise spend the whole token budget thinking
        # and return empty JSON (json_validate_failed).
        body["reasoning_effort"] = "low"
    for attempt in range(GROQ_RATE_LIMIT_RETRIES + 1):
        response = requests.post(GROQ_URL, headers={"Authorization": f"Bearer {api_key}"},
                                 json=body, timeout=REQUEST_TIMEOUT)
        if response.status_code != 429 or attempt == GROQ_RATE_LIMIT_RETRIES:
            break
        # Free tier is ~8k tokens/minute; Groq says how long to wait
        wait = float(response.headers.get("retry-after") or 0) or _seconds_in(response.text) or 5.0
        time.sleep(min(wait + 0.5, 60.0))
    if not response.ok:   # Groq explains 4xx errors in the body (e.g. json_validate_failed)
        raise LocalLLMError(f"Groq HTTP {response.status_code}: {response.text[:300]}")
    return response.json()["choices"][0]["message"]["content"]


def chat_json(prompt: str, system: str = "", temperature: float = 0.3,
              max_tokens: int = 400, model: str | None = None, num_ctx: int | None = None) -> dict:
    """
    Send one prompt in JSON mode and return the parsed object.

    num_ctx: Ollama context window for a long prompt (Ollama's default is a few
    thousand tokens and it silently cuts longer prompts). Unset = model default.

    Raises:
        LocalLLMError: LLM not running, model missing, or invalid JSON.
    """
    provider = os.getenv("LLM_PROVIDER", "ollama").lower()
    call = _groq if provider == "groq" else _ollama
    try:
        content = call(prompt, system, temperature, max_tokens, model, num_ctx)
        result = json.loads(content)
    except LocalLLMError:
        raise
    except (requests.RequestException, KeyError, IndexError, ValueError) as e:
        raise LocalLLMError(f"LLM call failed ({provider}): {e}") from e

    if not isinstance(result, dict):
        raise LocalLLMError(f"LLM returned non-object JSON: {result!r}")
    return result


def release_gpu(model: str | None = None) -> None:
    """
    Ask Ollama to unload models now instead of after their 5-minute keep-alive.
    The Video Agent calls this before LTX / SDXL so they get the whole GPU.
    `model` = just that one; None = every model Ollama has loaded (the video
    prompt writer uses a larger model than OLLAMA_MODEL, and leaving it in
    VRAM made LTX run out of memory).
    No-op for Groq or when Ollama is not running.
    """
    if os.getenv("LLM_PROVIDER", "ollama").lower() != "ollama":
        return
    host = os.getenv("OLLAMA_HOST", DEFAULT_HOST).rstrip("/")
    try:
        if model:
            models = [model]
        else:
            loaded = requests.get(f"{host}/api/ps", timeout=10).json().get("models", [])
            models = [m.get("name") or m.get("model") for m in loaded] or \
                [os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)]
        for name in models:
            if name:
                requests.post(f"{host}/api/generate", json={"model": name, "keep_alive": 0}, timeout=30)
    except (requests.RequestException, ValueError):
        pass
