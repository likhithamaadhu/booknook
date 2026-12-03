"""Minimal client for any OpenAI-compatible chat API (Groq, Ollama, OpenRouter, ...).

Provider-agnostic on purpose: switching from Groq to a local Ollama model is a change
of two environment variables, not code. Includes timeouts, retry on 429/5xx with
backoff, and a JSON-mode call that validates the model's output.
"""
from __future__ import annotations

import json
import logging
import random
import time
from typing import Any

import httpx

from .config import settings

log = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    pass


def chat_json(system: str, user: str, temperature: float = 0.2, retries: int = 2) -> dict[str, Any]:
    if not settings.llm_enabled:
        raise LLMUnavailable("No LLM configured (set LLM_API_KEY or point LLM_BASE_URL at Ollama)")
    headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
    body = {
        "model": settings.llm_model,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = httpx.post(f"{settings.llm_base_url}/chat/completions", json=body, headers=headers, timeout=60)
            if r.status_code == 200:
                content = r.json()["choices"][0]["message"]["content"]
                return json.loads(content)
            if r.status_code in (429, 500, 502, 503):
                last_error = LLMUnavailable(f"LLM returned {r.status_code}")
                retry_after = float(r.headers.get("retry-after", 0) or 0)
                time.sleep(max(retry_after, 2 ** attempt) + random.random())
                continue
            raise LLMUnavailable(f"LLM error {r.status_code}: {r.text[:200]}")
        except (httpx.HTTPError, json.JSONDecodeError, KeyError) as e:
            last_error = e
            time.sleep(2 ** attempt)
    raise LLMUnavailable(str(last_error))
