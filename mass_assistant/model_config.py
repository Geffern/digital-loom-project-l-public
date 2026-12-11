"""Model settings shared by the coordinator and RMV specialist."""

import os
from collections.abc import Mapping
from urllib.parse import urlsplit

from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI


def _integer(settings, name, default, *, maximum=None):
    try:
        value = int(settings.get(name, str(default)))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive integer.") from None
    if value < 1 or maximum is not None and value > maximum:
        limit = f" between 1 and {maximum}" if maximum else " greater than zero"
        raise ValueError(f"{name} must be an integer{limit}.")
    return value


def make_model(settings: Mapping[str, str] | None = None):
    settings = os.environ if settings is None else settings
    provider = settings.get("LLM_PROVIDER", "ollama").strip().lower()
    if provider == "ollama":
        base_url = settings.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip()
        try:
            parsed = urlsplit(base_url)
            valid_url = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("OLLAMA_BASE_URL must be an HTTP or HTTPS server URL.")
        thinking = settings.get("OLLAMA_THINK", "false").strip().lower()
        if thinking not in {"true", "false"}:
            raise ValueError("OLLAMA_THINK must be true or false.")
        return ChatOllama(
            #model=settings.get("LLM_MODEL") or "qwen3:8b",
            model=settings.get("LLM_MODEL") or "gemma4:12b",
            base_url=base_url,
            num_ctx=_integer(settings, "OLLAMA_NUM_CTX", 32768),
            temperature=0,
            reasoning=thinking == "true",
            client_kwargs={"timeout": _integer(settings, "OLLAMA_REQUEST_TIMEOUT", 180, maximum=180)},
        )
    if provider == "openai":
        model = settings.get("LLM_MODEL") or "gpt-5-mini"
        if model == "gpt-6-luna":
            return ChatOpenAI(model=model, use_responses_api=True, reasoning={"effort": "low"}, store=False)
        return ChatOpenAI(model=model)
    raise ValueError("LLM_PROVIDER must be ollama or openai.")
