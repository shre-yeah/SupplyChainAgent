"""The six pipeline stages — plain async functions, NO framework import.

This is the architectural spine of the repo. Each stage takes the run state
(a dict) and returns only the keys it changed. LangGraph wraps these as nodes
in graph.py, but nothing here knows that: the same functions could be Temporal
activities with different glue. Grep this file for `langgraph` — you won't find
it, and that's the point.

Pipeline:  ingest -> enrich(scan) -> score -> [deep_dive] -> plan -> finalize
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config, guardrails, report, scan, scoring

DATA_DIR = Path(__file__).resolve().parent / "data"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


# --- ingest ------------------------------------------------------------------

async def ingest(state: dict) -> dict:
    """Load supplier records; keep complete ones, exclude incomplete ones with a
    reason. A bad record is never silently dropped — it lands in
    `excluded_suppliers` so the output can account for every input row."""
    path = Path(state.get("suppliers_path") or (DATA_DIR / "suppliers.json"))
    raw = json.loads(path.read_text())["suppliers"]

    valid: dict[str, dict] = {}
    excluded: list[dict] = []
    for sid, rec in raw.items():
        missing = [f for f in config.REQUIRED_SUPPLIER_FIELDS
                   if f not in rec or rec[f] is None]
        if missing:
            excluded.append({
                "supplier_id": sid,
                "supplier_name": rec.get("supplier_name", "?"),
                "reason": f"missing required fields: {', '.join(missing)}",
            })
            continue
        valid[sid] = {**rec, "supplier_id": sid}

    return {
        "suppliers": valid,
        "excluded_suppliers": excluded,
        "events": [{"stage": "ingest", "loaded": len(raw),
                    "valid": len(valid), "excluded": len(excluded)}],
    }


# --- enrich (the scan) -------------------------------------------------------

async def enrich(state: dict) -> dict:
    """Attach external risk signals from the scan stage. offline replays the
    committed cache; live hits Tavily + one LLM call. Suppliers with no signals
    come back neutral, recorded by the scan itself."""
    signals, events = scan.scan_suppliers(
        state["suppliers"],
        offline=state.get("offline", True),
        cache_path=state.get("cache_path") or scan.DEFAULT_CACHE,
    )
    return {"external": signals, "events": events}


# --- score -------------------------------------------------------------------

async def score(state: dict) -> dict:
    """Compute compliance + external sub-scores, composite, and band for every
    supplier; return them ranked, riskiest first."""
    scored: list[dict] = []
    for sid, s in state["suppliers"].items():
        signals = state["external"].get(sid)
        sub = scoring.score_supplier(s["compliance_status"], signals)
        scored.append({
            "supplier_id": sid,
            "supplier_name": s["supplier_name"],
            "country": s["country"],
            "compliance_status": s["compliance_status"],
            "has_qualified_alternate": s["has_qualified_alternate"],
            "open_po_value_usd": s["open_po_value_usd"],
            "compliance": sub.compliance,
            "external": sub.external,
            "composite": sub.composite,
            "band": sub.band,
            "signals": signals,
        })
    scored.sort(key=lambda r: r["composite"], reverse=True)
    high = sum(1 for r in scored if r["band"] == "high")
    return {"scored": scored,
            "events": [{"stage": "score", "scored": len(scored), "high": high}]}


# --- deep dive (high-risk only) ----------------------------------------------

async def deep_dive(state: dict) -> dict:
    """For high-band suppliers only: rank their risk drivers and flag
    single-source exposure. Cheap detail that would be wasteful to compute for
    every supplier, which is exactly why it sits behind the conditional edge."""
    dd: dict[str, dict] = {}
    for r in state["scored"]:
        if r["band"] != "high":
            continue
        signals = r.get("signals") or {}
        drivers = sorted(
            ((k, signals.get(k, config.NEUTRAL_SIGNAL)) for k in config.EXTERNAL_WEIGHTS),
            key=lambda kv: kv[1], reverse=True,
        )
        dd[r["supplier_id"]] = {
            "supplier_name": r["supplier_name"],
            "top_drivers": [{"signal": k, "score": v} for k, v in drivers[:3]],
            "has_qualified_alternate": r["has_qualified_alternate"],
            "exposure_note": (
                "No qualified alternate on file — single-source exposure."
                if not r["has_qualified_alternate"]
                else "Qualified alternate available to switch to."
            ),
            "rationale": signals.get("rationale", ""),
        }
    return {"deep_dive": dd, "events": [{"stage": "deep_dive", "analyzed": len(dd)}]}


# --- plan --------------------------------------------------------------------

def _recommend(row: dict, decision) -> str:
    if decision.tier == "escalate":
        return "Escalate to the procurement risk committee; do not act autonomously."
    if decision.tier == "autonomous":
        return "Proceed autonomously: issue mitigation / re-sourcing order."
    alt = ("alternate available" if row["has_qualified_alternate"]
           else "no qualified alternate — qualify one before switching")
    return f"Initiate mitigation / re-sourcing pending approval ({alt})."


async def plan(state: dict) -> dict:
    """Build an action plan for every supplier at or above the watch threshold,
    and assign each a guardrail tier with the reason the rule fired."""
    candidates = [r for r in state["scored"] if r["composite"] >= config.WATCH_THRESHOLD]
    plans: list[dict] = []
    for i, r in enumerate(candidates, start=1):
        decision = guardrails.assign_tier(
            r["open_po_value_usd"], r["compliance_status"], r["has_qualified_alternate"])
        plans.append({
            "plan_id": f"PLAN-{i:03d}",
            "supplier_id": r["supplier_id"],
            "supplier_name": r["supplier_name"],
            "band": r["band"],
            "composite": r["composite"],
            "recommended_action": _recommend(r, decision),
            "tier": decision.tier,
            "tier_reason": decision.reason,
            "estimated_cost_usd": round(decision.estimated_cost_usd, 2),
            "open_po_value_usd": r["open_po_value_usd"],
        })
    return {"action_plans": plans, "events": [{"stage": "plan", "plans": len(plans)}]}


# --- finalize ----------------------------------------------------------------

def _is_executed(plan_row: dict, approvals: dict) -> bool:
    tier = plan_row["tier"]
    if tier == "autonomous":
        return True                              # agent acts alone
    if tier == "needs_approval":
        return bool(approvals.get(plan_row["plan_id"], False))
    return False                                 # escalate: beyond this round


async def finalize(state: dict) -> dict:
    """Apply human decisions, mark each plan executed or held, and write the
    outputs (ranking JSON, analysis JSON, HTML report)."""
    approvals = state.get("approvals") or {}
    plans = state.get("action_plans") or []
    final_plans = [{**p, "executed": _is_executed(p, approvals)} for p in plans]

    out_dir = Path(state.get("output_dir") or (PROJECT_ROOT / "output"))
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "supplier_ranking.json").write_text(
        json.dumps(state.get("scored", []), indent=2, ensure_ascii=False))
    analysis = {
        "run_id": state.get("run_id"),
        "excluded_suppliers": state.get("excluded_suppliers", []),
        "deep_dive": state.get("deep_dive", {}),
        "action_plans": final_plans,
    }
    (out_dir / "risk_analysis.json").write_text(
        json.dumps(analysis, indent=2, ensure_ascii=False))
    report_path = out_dir / "report.html"
    report_path.write_text(report.render(state, final_plans))

    executed = sum(1 for p in final_plans if p["executed"])
    return {
        "action_plans": final_plans,
        "events": [{"stage": "finalize", "executed": executed,
                    "held": len(final_plans) - executed,
                    "report": str(report_path)}],
    }
