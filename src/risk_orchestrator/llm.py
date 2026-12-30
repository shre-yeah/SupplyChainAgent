"""One LLM interface, several providers, no vendor SDK.

The whole system makes at most one LLM call per run — in the scan stage, to turn
unstructured news into structured risk numbers. Everything downstream is pure
arithmetic. So this module is deliberately tiny: a single `complete()` that
talks raw REST to whichever provider `LLM_PROVIDER` names, plus a `complete_json`
helper that parses a JSON reply.

Why raw HTTP instead of each vendor's SDK: it keeps the dependency to just httpx,
and it answers "how do you handle vendor lock-in?" with code — switching
providers is an env var, not a rewrite.

Providers: anthropic (default) | openai | groq | gemini | ollama
Keys come from the matching *_API_KEY env var; ollama is local and needs none.
"""

from __future__ import annotations

import json
import os

import httpx


class LLMError(RuntimeError):
    """Raised for a missing key, an HTTP error, or an unparseable reply."""


# Sensible, overridable defaults. Set LLM_MODEL to use a different one.
_DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5-6",
    "openai": "gpt-4o-mini",
    "groq": "llama-3.3-70b-versatile",
    "gemini": "gemini-2.0-flash",
    "ollama": "llama3.1",
}

# These three speak the OpenAI chat-completions shape, so one adapter covers them.
_OPENAI_COMPATIBLE = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "ollama": os.getenv("OLLAMA_HOST", "http://localhost:11434") + "/v1",
}


def _provider() -> str:
    return os.getenv("LLM_PROVIDER", "anthropic").strip().lower()


def _model(provider: str) -> str:
    return os.getenv("LLM_MODEL") or _DEFAULT_MODELS[provider]


def _key(env_name: str) -> str:
    val = os.getenv(env_name)
    if not val:
        raise LLMError(f"{env_name} is not set (needed for LLM_PROVIDER={_provider()})")
    return val


def complete(system: str, user: str, *, temperature: float = 0.0,
             max_tokens: int = 2000, timeout: float = 60.0) -> str:
    """Send one system+user prompt, return the model's text reply."""
    provider = _provider()
    if provider == "anthropic":
        return _anthropic(system, user, temperature, max_tokens, timeout)
    if provider == "gemini":
        return _gemini(system, user, temperature, max_tokens, timeout)
    if provider in _OPENAI_COMPATIBLE:
        return _openai_compatible(provider, system, user, temperature, max_tokens, timeout)
    raise LLMError(f"unknown LLM_PROVIDER={provider!r}; "
                   f"expected one of {', '.join(_DEFAULT_MODELS)}")


def complete_json(system: str, user: str, **kw):
    """Like complete(), but parse the reply as JSON. Tolerates a reply wrapped
    in ```json fences or with prose around the object."""
    raw = complete(system, user, **kw)
    return _parse_json(raw)


# --- provider adapters -------------------------------------------------------

def _anthropic(system, user, temperature, max_tokens, timeout) -> str:
    r = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": _key("ANTHROPIC_API_KEY"),
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": _model("anthropic"),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        },
        timeout=timeout,
    )
    _raise_for_status(r)
    return r.json()["content"][0]["text"]


def _openai_compatible(provider, system, user, temperature, max_tokens, timeout) -> str:
    base = _OPENAI_COMPATIBLE[provider]
    headers = {"content-type": "application/json"}
    if provider != "ollama":  # ollama local needs no auth
        key_env = {"openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY"}[provider]
        headers["authorization"] = f"Bearer {_key(key_env)}"
    r = httpx.post(
        f"{base}/chat/completions",
        headers=headers,
        json={
            "model": _model(provider),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        },
        timeout=timeout,
    )
    _raise_for_status(r)
    return r.json()["choices"][0]["message"]["content"]


def _gemini(system, user, temperature, max_tokens, timeout) -> str:
    model = _model("gemini")
    r = httpx.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"content-type": "application/json"},
        params={"key": _key("GEMINI_API_KEY")},
        json={
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"parts": [{"text": user}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
        },
        timeout=timeout,
    )
    _raise_for_status(r)
    return r.json()["candidates"][0]["content"]["parts"][0]["text"]


# --- helpers -----------------------------------------------------------------

def _raise_for_status(r: httpx.Response) -> None:
    if r.status_code >= 400:
        raise LLMError(f"{_provider()} HTTP {r.status_code}: {r.text[:300]}")


def _parse_json(raw: str):
    text = raw.strip()
    if text.startswith("```"):  # strip ```json ... ``` fences
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # last resort: grab the outermost {...} span
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise LLMError(f"could not parse JSON from reply: {raw[:300]}")
