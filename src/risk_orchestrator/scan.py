"""The scan stage: gather external risk signals from the internet.

This is the ONLY place the system touches the network or an LLM. For each
supplier it runs a Tavily news search, then a single batched LLM call turns all
of that unstructured coverage into four 0-100 risk numbers per supplier plus a
one-line rationale. Everything downstream is pure arithmetic over those numbers.

Design decisions worth defending:
  * One LLM call per run, not one per supplier. Fewer calls, cheaper, and the
    model can calibrate suppliers against each other in a single pass.
  * The LLM only *reads evidence and scores it* -- it never makes the risk
    decision or the action decision. Those stay deterministic.
  * --offline replays a committed cache, so the demo and the eval run with no
    keys, no network, and identical results every time.

The scores are illustrative, derived from public news at scan time. They are
not an authoritative rating of any company.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config, llm, tavily

# The four signal keys the scoring layer blends. Must match config.EXTERNAL_WEIGHTS.
SIGNAL_KEYS = tuple(config.EXTERNAL_WEIGHTS.keys())

DATA_DIR = Path(__file__).parent / "data"
DEFAULT_CACHE = DATA_DIR / "scan_cache.json"   # committed; the --offline source

_SYSTEM = (
    "You are a supply-chain risk analyst. You are given recent public news "
    "snippets about a set of suppliers. For EACH supplier, assign four integer "
    "risk scores from 0 (no risk) to 100 (severe risk):\n"
    "  financial_risk     - solvency, credit, liquidity, layoffs\n"
    "  geopolitical_risk  - tariffs, sanctions, export controls, regional instability\n"
    "  logistics_risk     - shipping, port, capacity, supply disruption\n"
    "  news_risk          - overall negativity/volume of recent coverage\n"
    "Score ONLY from the evidence given. If evidence is thin or neutral, score "
    "near 50 (unknown), not 0. Add a one-sentence rationale grounded in the "
    "evidence. Return ONLY JSON of the form:\n"
    '{"SUP-1001": {"financial_risk": int, "geopolitical_risk": int, '
    '"logistics_risk": int, "news_risk": int, "rationale": str}, ...}'
)


# --- cache I/O ---------------------------------------------------------------

def load_cache(path: Path = DEFAULT_CACHE) -> dict:
    if not Path(path).exists():
        raise FileNotFoundError(
            f"offline scan cache not found at {path}; run a live scan first "
            f"or restore the committed cache"
        )
    return json.loads(Path(path).read_text())


def save_cache(path: Path, signals: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(signals, indent=2, ensure_ascii=False))


# --- signal construction -----------------------------------------------------

def _clamp(value, default: float = float(config.NEUTRAL_SIGNAL)) -> int:
    try:
        return int(max(0, min(100, round(float(value)))))
    except (TypeError, ValueError):
        return int(default)


def normalize(sid: str, raw: dict | None) -> dict:
    """Coerce one supplier's LLM output into a clean signal record: every key
    present, every score an int in 0-100, rationale a string."""
    raw = raw or {}
    out = {k: _clamp(raw.get(k)) for k in SIGNAL_KEYS}
    out["rationale"] = str(raw.get("rationale", "")).strip() or "No evidence returned; scored neutral."
    return out


def structure_signals(suppliers: dict, evidence: dict, complete_json=llm.complete_json) -> dict:
    """One batched LLM call: evidence for all suppliers -> scored signals."""
    user = json.dumps({
        sid: {
            "supplier_name": s["supplier_name"],
            "country": s["country"],
            "evidence": evidence.get(sid, []),
        }
        for sid, s in suppliers.items()
    }, ensure_ascii=False)

    raw = complete_json(_SYSTEM, user)
    return {sid: normalize(sid, raw.get(sid)) for sid in suppliers}


# --- orchestrator ------------------------------------------------------------

def scan_suppliers(
    suppliers: dict,
    *,
    offline: bool,
    cache_path: Path = DEFAULT_CACHE,
    search=tavily.search,
    complete_json=llm.complete_json,
) -> tuple[dict, list[dict]]:
    """Return (signals, events).

    offline: replay the committed cache, zero network/LLM.
    live: Tavily-search each supplier, one batched LLM call, write the cache.

    `search` and `complete_json` are injectable so tests can run live-path logic
    with fakes instead of real network calls.
    """
    events: list[dict] = []

    if offline:
        signals = load_cache(cache_path)
        events.append({"stage": "scan", "mode": "offline", "suppliers": len(signals)})
        # a supplier with no cached entry still gets a neutral record
        return {sid: signals.get(sid) or normalize(sid, None) for sid in suppliers}, events

    evidence: dict[str, list] = {}
    for sid, s in suppliers.items():
        query = (
            f"{s['supplier_name']} {s['country']} supplier financial distress "
            f"sanctions tariffs export controls supply disruption"
        )
        try:
            evidence[sid] = search(query)
        except tavily.TavilyError as e:
            evidence[sid] = []
            events.append({"stage": "scan", "supplier_id": sid, "warning": f"search failed: {e}"})

    signals = structure_signals(suppliers, evidence, complete_json)
    save_cache(cache_path, signals)
    events.append({"stage": "scan", "mode": "live", "suppliers": len(signals),
                   "llm_calls": 1, "searches": len(suppliers)})
    return signals, events
