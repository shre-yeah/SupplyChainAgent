"""Guardrail tier assignment — the autonomy question.

Autonomy is tied to blast radius and hard preconditions, not to model
confidence. Rules are evaluated in a fixed order and the one that fires is
recorded in `reason`, so an interviewer's "why is this plan autonomous?" is
answered by the record, not by re-deriving the logic.

No I/O, no framework.
"""

from __future__ import annotations

from . import config
from .models import TierDecision


def estimated_cost(open_po_value_usd: float) -> float:
    """Rough switching cost of re-sourcing away from this supplier."""
    return open_po_value_usd * config.RESOURCING_COST_FACTOR


def assign_tier(
    open_po_value_usd: float,
    compliance_status: str,
    has_qualified_alternate: bool,
) -> TierDecision:
    """Return the autonomy tier and the reason the deciding rule fired.

    Order matters and is deliberate:
      1. Too expensive to ever act alone -> escalate.
      2. Preconditions not met (not approved, or no qualified alternate) ->
         needs_approval, *regardless of cost*. This is the override: a cheap
         plan with no fallback supplier is still not autonomous.
      3. Cheap and preconditions met -> autonomous.
      4. Everything else -> needs_approval.
    """
    cost = estimated_cost(open_po_value_usd)

    if cost > config.ESCALATE_COST_USD:
        return TierDecision(
            "escalate",
            f"estimated cost ${cost:,.0f} exceeds escalation limit ${config.ESCALATE_COST_USD:,.0f}",
            cost,
        )

    if compliance_status != "approved":
        return TierDecision(
            "needs_approval",
            f"compliance status is '{compliance_status}', not approved",
            cost,
        )

    if not has_qualified_alternate:
        return TierDecision(
            "needs_approval",
            "no qualified alternate supplier to switch to",
            cost,
        )

    if cost < config.AUTONOMOUS_COST_USD:
        return TierDecision(
            "autonomous",
            f"estimated cost ${cost:,.0f} under autonomous limit "
            f"${config.AUTONOMOUS_COST_USD:,.0f} and preconditions met",
            cost,
        )

    return TierDecision(
        "needs_approval",
        f"estimated cost ${cost:,.0f} in the approval band "
        f"(${config.AUTONOMOUS_COST_USD:,.0f}-${config.ESCALATE_COST_USD:,.0f})",
        cost,
    )
