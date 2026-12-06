"""Reasoning providers for tracepatch (OpenAI, Gemini, Ollama, and offline heuristic)."""

from __future__ import annotations

import os
from pathlib import Path

from tracepatch.providers.base import TriageProvider
from tracepatch.providers.heuristic import HeuristicProvider
from tracepatch.providers.llm import GeminiProvider, OllamaProvider, OpenAICompatibleProvider


def resolve_provider(
    provider_name: str,
    repo_root: Path,
    model: str | None = None,
) -> TriageProvider:
    """Resolve the requested provider, or auto-select based on available credentials."""
    choice = provider_name.lower().strip()

    if choice == "auto":
        if os.getenv("OPENAI_API_KEY"):
            choice = "openai"
        elif os.getenv("GEMINI_API_KEY"):
            choice = "gemini"
        elif os.getenv("OLLAMA_HOST"):
            choice = "ollama"
        else:
            choice = "heuristic"

    if choice == "heuristic":
        return HeuristicProvider(repo_root=repo_root)
    if choice == "openai":
        return OpenAICompatibleProvider(model=model)
    if choice == "gemini":
        return GeminiProvider(model=model)
    if choice == "ollama":
        return OllamaProvider(model=model)

    raise ValueError(
        f"Unknown provider {provider_name!r}. Choose from: auto, openai, gemini, ollama, heuristic."
    )


__all__ = [
    "TriageProvider",
    "HeuristicProvider",
    "OpenAICompatibleProvider",
    "GeminiProvider",
    "OllamaProvider",
    "resolve_provider",
]
