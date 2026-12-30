"""State and typed records that flow through the system.

Two kinds of type live here:

* `RiskState` — the single TypedDict that LangGraph threads through every node.
  Its values are plain JSON-friendly dicts/lists so a checkpointer can persist
  them and a paused run can be reloaded from disk.
* small frozen dataclasses (`SubScores`, `TierDecision`) — the typed return
  values of the pure scoring/guardrail layer. Stages convert these to dicts at
  the boundary before putting them in state.

No framework import here either.
"""

import operator
from dataclasses import dataclass
from typing import Annotated, Literal, TypedDict

# A supplier's overall risk band and a plan's autonomy tier are closed sets;
# Literal makes a typo a type error instead of a silent new category.
Band = Literal["high", "watch", "stable"]
Tier = Literal["autonomous", "needs_approval", "escalate"]


@dataclass(frozen=True)
class SubScores:
    """The output of scoring one supplier. Frozen because a score is a fact
    about fixed inputs — nothing should mutate it after it's computed."""
    compliance: float
    external: float
    composite: float
    band: Band


@dataclass(frozen=True)
class TierDecision:
    """The output of guardrail evaluation for one action plan. `reason` records
    which rule fired, so 'why this tier?' is answered by data, not by re-running
    the logic in your head."""
    tier: Tier
    reason: str
    estimated_cost_usd: float


class RiskState(TypedDict):
    """The one dict that flows through the graph. Nodes return only the keys
    they changed; LangGraph merges the deltas.

    The three `Annotated[..., operator.add]` fields are append-logs: the reducer
    concatenates instead of overwriting, so several nodes can record events
    without clobbering each other.
    """
    run_id: str
    suppliers: dict[str, dict]        # supplier_id -> merged compliance+performance record
    external: dict[str, dict]         # supplier_id -> external signals
    scored: list[dict]                # ranked, highest composite risk first
    deep_dive: dict[str, dict]        # supplier_id -> deep-dive detail (high-risk only)
    action_plans: list[dict]          # one per supplier with composite >= WATCH_THRESHOLD
    approvals: dict[str, bool]        # plan_id -> human decision (filled on resume)
    unresolved_supplier_refs: Annotated[list[str], operator.add]
    excluded_suppliers: Annotated[list[dict], operator.add]
    events: Annotated[list[dict], operator.add]

    # Run configuration — set once in initial_state, read by the stages.
    # They are channels (not extra input keys) so LangGraph keeps them in state.
    offline: bool
    cache_path: str | None
    suppliers_path: str | None
    output_dir: str | None
