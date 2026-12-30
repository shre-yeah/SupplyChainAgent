"""Thin Tavily web-search client.

Tavily is a search API built for agents: given a query it returns ranked,
already-cleaned result snippets (no HTML scraping on our side). The scan stage
uses it to pull recent public signals about a supplier, which the LLM then turns
into risk numbers.

One function, one HTTP call. Key from TAVILY_API_KEY.
"""

from __future__ import annotations

import os

import httpx


class TavilyError(RuntimeError):
    pass


def search(query: str, *, max_results: int = 5, topic: str = "news",
           days: int = 60, timeout: float = 30.0) -> list[dict]:
    """Return a list of {title, url, content} for a query.

    `topic="news"` with `days` biases toward recent coverage, which is what a
    supplier-risk scan wants — a solvency or sanctions story from last month
    matters, a press release from five years ago does not.
    """
    key = os.getenv("TAVILY_API_KEY")
    if not key:
        raise TavilyError("TAVILY_API_KEY is not set")

    payload = {
        "api_key": key,
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
        "topic": topic,
    }
    if topic == "news":
        payload["days"] = days

    r = httpx.post("https://api.tavily.com/search", json=payload, timeout=timeout)
    if r.status_code >= 400:
        raise TavilyError(f"Tavily HTTP {r.status_code}: {r.text[:300]}")

    return [
        {"title": x.get("title", ""), "url": x.get("url", ""), "content": x.get("content", "")}
        for x in r.json().get("results", [])
    ]
