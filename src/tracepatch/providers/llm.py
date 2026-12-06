"""Zero-dependency HTTP LLM providers (OpenAI-compatible, Gemini, and local Ollama)."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from tracepatch.models import ContextBundle, TriageReport
from tracepatch.providers.base import SYSTEM_PROMPT, TriageProvider, build_user_prompt

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    """Parse JSON from raw LLM output, tolerating markdown code fences."""
    cleaned = raw_text.strip()
    match = _JSON_BLOCK_RE.search(cleaned)
    if match:
        cleaned = match.group(1)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from LLM provider.")
    return parsed


def _post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: int = 45,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM API HTTP {exc.code}: {err_body[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM API connection failed: {exc.reason}") from exc

    decoded = json.loads(body)
    if not isinstance(decoded, dict):
        raise RuntimeError("Unexpected non-object response from LLM API.")
    return decoded


def _report_from_payload(
    provider_name: str,
    model: str,
    payload: dict[str, Any],
    bundle: ContextBundle,
    default_command: str,
) -> TriageReport:
    confidence_raw = payload.get("confidence", 0.7)
    try:
        confidence = max(0.0, min(1.0, float(confidence_raw)))
    except (TypeError, ValueError):
        confidence = 0.7

    return TriageReport(
        provider=provider_name,
        model=model,
        root_cause=str(payload.get("root_cause", "Unable to determine root cause.")),
        confidence=confidence,
        explanation=str(payload.get("explanation", "")),
        proposed_patch=str(payload.get("proposed_patch", "")).strip(),
        regression_test=str(payload.get("regression_test", "")).strip(),
        verification_command=str(payload.get("verification_command") or default_command),
        context_bundle=bundle,
    )


class OpenAICompatibleProvider(TriageProvider):
    """Provider for OpenAI and OpenAI-compatible endpoints (Groq, Together, DeepSeek, etc.)."""

    name = "openai"

    def __init__(self, model: str | None = None) -> None:
        self.api_key = os.getenv("OPENAI_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not set.")
        self.base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.model = model or os.getenv("TRACEPATCH_MODEL") or "gpt-4o-mini"

    def analyze(self, bundle: ContextBundle, verification_command: str) -> TriageReport:
        prompt = build_user_prompt(bundle, verification_command)
        response = _post_json(
            url=f"{self.base_url}/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            payload={
                "model": self.model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
            },
        )
        content = response["choices"][0]["message"]["content"]
        parsed = _extract_json_payload(str(content))
        return _report_from_payload(self.name, self.model, parsed, bundle, verification_command)


class GeminiProvider(TriageProvider):
    """Provider for Google Gemini Generative Language API."""

    name = "gemini"

    def __init__(self, model: str | None = None) -> None:
        self.api_key = os.getenv("GEMINI_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is not set.")
        self.model = model or os.getenv("TRACEPATCH_MODEL") or "gemini-2.5-flash"

    def analyze(self, bundle: ContextBundle, verification_command: str) -> TriageReport:
        prompt = build_user_prompt(bundle, verification_command)
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        response = _post_json(
            url=url,
            headers={"Content-Type": "application/json"},
            payload={
                "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            },
        )
        content = response["candidates"][0]["content"]["parts"][0]["text"]
        parsed = _extract_json_payload(str(content))
        return _report_from_payload(self.name, self.model, parsed, bundle, verification_command)


class OllamaProvider(TriageProvider):
    """Provider for 100% local models served via Ollama."""

    name = "ollama"

    def __init__(self, model: str | None = None) -> None:
        self.host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        self.model = model or os.getenv("TRACEPATCH_MODEL") or "qwen2.5-coder:7b"

    def analyze(self, bundle: ContextBundle, verification_command: str) -> TriageReport:
        prompt = build_user_prompt(bundle, verification_command)
        response = _post_json(
            url=f"{self.host}/api/chat",
            headers={"Content-Type": "application/json"},
            payload={
                "model": self.model,
                "stream": False,
                "format": "json",
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=90,
        )
        content = response["message"]["content"]
        parsed = _extract_json_payload(str(content))
        return _report_from_payload(self.name, self.model, parsed, bundle, verification_command)
