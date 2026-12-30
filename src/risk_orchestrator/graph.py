r"""LangGraph wiring — the ONLY module (with cli.py) that imports the framework.

The business logic lives in stages.py as plain async functions. Here we wrap
them as nodes, add the two conditional edges, and insert the human-in-the-loop
approval gate. Swapping LangGraph for another runner would touch only this file.

Topology:

    START -> ingest -> enrich -> score
      score --[any band == high?]--> deep_dive --> plan
                                 \--> plan
      plan  --[any needs_approval plan?]--> approval_gate --> finalize
                                        \--> finalize
      finalize -> END

The approval gate calls interrupt(): the run pauses there and returns the
pending plans. Resuming with Command(resume={plan_id: bool}) re-runs the gate,
now with the decisions, and continues to finalize.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import stages
from .models import RiskState


# --- the human-in-the-loop gate (framework-coupled, so it lives here) --------

async def approval_gate(state: dict) -> dict:
    """Pause for human decisions on the needs_approval plans.

    Only needs_approval plans go to a human: autonomous plans execute on their
    own and escalate plans are out of this round's scope. If none need approval
    the router skips this node entirely, so reaching it means there is at least
    one — but we guard anyway.
    """
    pending = [p for p in state.get("action_plans", []) if p["tier"] == "needs_approval"]
    if not pending:
        return {"approvals": {}}

    decisions = interrupt({
        "message": f"{len(pending)} plan(s) need approval before execution.",
        "pending": [
            {"plan_id": p["plan_id"], "supplier_name": p["supplier_name"],
             "composite": p["composite"], "estimated_cost_usd": p["estimated_cost_usd"],
             "tier_reason": p["tier_reason"], "recommended_action": p["recommended_action"]}
            for p in pending
        ],
    })

    # decisions is the {plan_id: bool} mapping passed to Command(resume=...).
    decisions = decisions or {}
    return {
        "approvals": {p["plan_id"]: bool(decisions.get(p["plan_id"], False)) for p in pending},
        "events": [{"stage": "approval_gate", "pending": len(pending),
                    "approved": sum(1 for p in pending if decisions.get(p["plan_id"]))}],
    }


# --- routers -----------------------------------------------------------------

def route_after_score(state: dict) -> str:
    return "deep_dive" if any(r["band"] == "high" for r in state.get("scored", [])) else "plan"


def route_after_plan(state: dict) -> str:
    needs = any(p["tier"] == "needs_approval" for p in state.get("action_plans", []))
    return "approval_gate" if needs else "finalize"


# --- builder -----------------------------------------------------------------

def build_graph():
    """Return an uncompiled StateGraph. The caller compiles it with a
    checkpointer (SQLite for real runs, in-memory for tests)."""
    b = StateGraph(RiskState)

    b.add_node("ingest", stages.ingest)
    b.add_node("enrich", stages.enrich)
    b.add_node("score", stages.score)
    b.add_node("deep_dive", stages.deep_dive)
    b.add_node("plan", stages.plan)
    b.add_node("approval_gate", approval_gate)
    b.add_node("finalize", stages.finalize)

    b.add_edge(START, "ingest")
    b.add_edge("ingest", "enrich")
    b.add_edge("enrich", "score")
    b.add_conditional_edges("score", route_after_score,
                            {"deep_dive": "deep_dive", "plan": "plan"})
    b.add_edge("deep_dive", "plan")
    b.add_conditional_edges("plan", route_after_plan,
                            {"approval_gate": "approval_gate", "finalize": "finalize"})
    b.add_edge("approval_gate", "finalize")
    b.add_edge("finalize", END)
    return b


def initial_state(run_id: str, *, offline: bool = True, **extra) -> dict:
    """A fully-populated starting state. The reducer-backed list fields must
    start as lists so the first append has something to merge into."""
    return {
        "run_id": run_id,
        "offline": offline,
        "suppliers": {}, "external": {}, "scored": [], "deep_dive": {},
        "action_plans": [], "approvals": {},
        "unresolved_supplier_refs": [], "excluded_suppliers": [], "events": [],
        **extra,
    }
